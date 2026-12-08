"""Revival strategy (PAPER only): older Solana memecoins that are picking back up.

Universe: Solana memecoins (pump.fun origin or not) older than ~3 days, liquidity >= ~$50k, mcap ~ $500k-$100M,
excluding majors / stables / LSTs. Discovery from free DexScreener lists (token-boosts latest/top, token-profiles,
community-takeovers) and GeckoTerminal trending pools, cached so request rates stay polite.

Signal: volume spike (5m or 1h volume vs the 24h hourly average), breakout (1h up, 5m positive, not already +100% in 1h),
healthy buy/sell ratio, txn count rising. Social proxy (free): DexScreener boost activity, socials/website in the
profile, trending-list presence -> a 0-100 score logged on the trade.

Pipeline: same role agents SCOUT -> ANALYST -> SKEPTIC -> RISK -> EXECUTOR -> LOGGER, with revival-specific signal,
exits and budget. Every trade is tagged strategy='revival' (existing pump.fun strategy = 'pump').

X sentiment hook: reads env X_BEARER_TOKEN; disabled when unset. No X API calls are implemented (paid).
"""
import contextvars
import datetime
import logging
import math
import os
import threading
import time

from . import clock, data, strategy
from .agents import Analyst, Candidate, Executor, Risk, Scout, Skeptic

log = logging.getLogger("desk.revival")

NAME = "revival"
PUMP = "pump"

# strategy currently running a pipeline in this thread/context (None -> pump)
CURRENT = contextvars.ContextVar("desk_strategy", default=None)

DEFAULTS = {
    "enabled": True,
    "scan_interval_s": 120,
    "discovery_cache_s": 600,
    "universe": {
        "min_age_days": 3,
        "min_liquidity_usd": 50000,
        "min_mcap_usd": 500000,
        "max_mcap_usd": 100000000,
        "dex_sources": ["token-boosts/latest/v1", "token-boosts/top/v1", "token-profiles/latest/v1",
                        "community-takeovers/latest/v1"],
        "gecko_sources": ["trending_pools?page=1", "trending_pools?page=2", "trending_pools?page=1&duration=6h"],
        "max_lookup_mints": 120,
    },
    "signal": {
        "min_vol_spike_5m": 3.0,
        "min_vol_spike_1h": 3.0,
        "min_chg_1h_pct": 3.0,
        "min_chg_5m_pct": 0.0,
        "max_chg_1h_pct": 100.0,
        "buy_sell_ratio_min": 1.0,
        "buy_sell_ratio_max": 6.0,
        "min_txn_accel": 1.2,
        "min_txns_1h": 30,
        "min_avg_trade_usd": 20,   # Grok Dec 8: ACR printed 2,835 buys on $9k (~$2.50/trade) = micro-buy bot, not buyers
        "min_social_score": 0,
    },
    "exits": {"stop_pct": 8, "activation_pct": 15, "trail_pct": 7, "time_stop_minutes": 90},
    "budget": {"max_share_pct_of_equity": 30, "per_trade_pct_of_equity": 10, "max_open": 3},
    "cooldown_minutes": 180,
    "max_candidates_per_scan": 3,
    "slippage_pct": 1.0,
    "fee_pct": 0.3,
}

MAJORS = ["SOL", "WSOL", "USDC", "USDT", "USD1", "PYUSD", "USDS", "USDE", "DAI", "FDUSD", "USDH",
                        "MSOL", "JITOSOL", "BSOL", "STSOL", "JUPSOL", "INF", "CBBTC", "WBTC", "BTC", "ETH", "WETH",
                        "ZEC", "JUP", "RAY", "JTO", "PYTH", "W", "TRUMP", "HNT", "RENDER", "BONK-USD"]

MAJORS_MINTS = {
    "So11111111111111111111111111111111111111112",   # wSOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",   # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",   # USDT
}


def cfg_of(cfg):
    """Revival config merged over DEFAULTS (one level deep for nested dicts)."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    for k, v in (cfg.get(NAME) or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


# ------------------------------------------------------------------ X sentiment hook (future)
def x_sentiment(mint, symbol=None):
    """Hook for a future X (Twitter) sentiment input.

    Disabled unless X_BEARER_TOKEN is set, and even then no API call is made yet (X API access is paid), so the
    result only records that a token is configured. Returns {"enabled": bool, "score": None|float, "status": str}.
    """
    if not os.environ.get("X_BEARER_TOKEN"):
        return {"enabled": False, "score": None, "status": "disabled (X_BEARER_TOKEN unset)"}
    return {"enabled": True, "score": None, "status": "configured; X API calls not implemented"}


# ------------------------------------------------------------------ discovery (cached)
_CACHE = {}
_CACHE_LOCK = threading.Lock()


def _cached(key, ttl, fn):
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), val)
    return val


def _link_kinds(links):
    kinds = set()
    for l in links or []:
        if not isinstance(l, dict):
            continue
        t = (l.get("type") or l.get("label") or "").lower()
        u = (l.get("url") or "").lower()
        if "twitter" in t or "x.com/" in u or "twitter.com/" in u:
            kinds.add("twitter")
        elif "telegram" in t or "t.me/" in u:
            kinds.add("telegram")
        elif "website" in t or (not t and u):
            kinds.add("website")
        elif t:
            kinds.add(t)
    return kinds


def discover(rcfg):
    """Collect candidate mints + social hints from free lists. Returns ({mint: hints}, by_source, errors)."""
    u = rcfg["universe"]
    ttl = float(rcfg.get("discovery_cache_s", 600))
    found, src, errs = {}, {}, []

    def add(m, source, links=None, boost=None, trending=False):
        if not m or m in MAJORS_MINTS:
            return
        h = found.setdefault(m, {"sources": set(), "links": set(), "boost": 0.0})
        if source not in h["sources"]:
            h["sources"].add(source)
            src[source] = src.get(source, 0) + 1
        h["links"] |= _link_kinds(links)
        if boost:
            h["boost"] = max(h["boost"], float(boost))
        if trending:
            h["trending"] = True

    for path in u.get("dex_sources", []):
        label = "dex:" + path.split("/")[0]
        try:
            d = _cached("dex:" + path, ttl, lambda p=path: data.get_json(f"{data.DEX}/{p}"))
        except Exception as e:
            errs.append(f"{label}: {str(e)[:60]}")
            continue
        for it in d if isinstance(d, list) else []:
            if it.get("chainId") != "solana":
                continue
            boost = it.get("totalAmount") if "boosts" in path else None
            add(it.get("tokenAddress"), label + ("/trending" if "top" in path else ""), it.get("links"), boost)
    # GeckoTerminal: one call per discovery refresh, rotating through the configured sources; every source keeps its
    # last good result (also after a 429), so the union of sources stays available. Shares the per-host limiter
    # with the pump.fun strategy's Gecko rotation (that one calls ~1/45s).
    gsrc = list(u.get("gecko_sources", []))
    if gsrc:
        with _CACHE_LOCK:
            fresh = _CACHE.get("gecko_refresh")
            due = not fresh or time.time() - fresh[0] >= ttl
            if due:
                _CACHE["gecko_refresh"] = (time.time(), None)
                i = _CACHE.get("gecko_rot", (0, 0))[1]
                _CACHE["gecko_rot"] = (0, (i + 1) % len(gsrc))
        if due:
            path = gsrc[i % len(gsrc)]
            try:
                with _CACHE_LOCK:
                    _CACHE["gecko:" + path] = (time.time(), data.get_json(f"{data.GECKO}/{path}"))
            except Exception as e:
                errs.append(f"gecko:{path.split('?')[0]}: {str(e)[:60]}")
    for path in gsrc:
        label = "gecko:" + path.split("?")[0]
        with _CACHE_LOCK:
            hit = _CACHE.get("gecko:" + path)
        if not hit:
            continue
        d = hit[1]
        for p in (d or {}).get("data") or []:
            bid = (((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id") or ""
            if bid.startswith("solana_"):
                add(bid[len("solana_"):], label, trending=True)
    return found, src, errs


def token_pairs(mints, ttl=45):
    """Raw DexScreener pairs per mint via the shared per-mint cache in desk.data (no duplicate requests)."""
    return data.token_pairs(mints, ttl=ttl)


def enrich(tok, pairs, hints=None, now_ms=None):
    """Add revival fields: token age (oldest pool), 24h/6h txns, profile socials, boosts, discovery sources."""
    now_ms = now_ms or time.time() * 1000
    created = [p.get("pairCreatedAt") for p in pairs if p.get("pairCreatedAt")]
    tok["token_age_days"] = (now_ms - min(created)) / 86400000 if created else None
    best = next((p for p in pairs if p.get("pairAddress") == tok.get("pair")), pairs[0] if pairs else {})
    tx = lambda w, s: int(((best.get("txns") or {}).get(w) or {}).get(s, 0) or 0)
    tok["buys_6h"], tok["sells_6h"] = tx("h6", "buys"), tx("h6", "sells")
    tok["buys_24h"], tok["sells_24h"] = tx("h24", "buys"), tx("h24", "sells")
    info = best.get("info") or {}
    links = [{"url": w.get("url"), "label": w.get("label") or "website"} for w in info.get("websites") or []]
    links += list(info.get("socials") or [])
    h = hints or {}
    tok["links"] = sorted(_link_kinds(links) | set(h.get("links") or []))
    tok["boost"] = max(float((best.get("boosts") or {}).get("active") or 0), float(h.get("boost") or 0))
    tok["sources"] = sorted(h.get("sources") or [])
    tok["trending"] = bool(h.get("trending"))
    return tok


# ------------------------------------------------------------------ universe + signal
def universe_fails(tok, rcfg):
    u = rcfg["universe"]
    f = []
    sym = (tok.get("symbol") or "").upper()
    if sym in {s.upper() for s in list(MAJORS) + list(u.get("exclude_symbols", []))} or tok.get("mint") in MAJORS_MINTS:
        f.append(f"major/stable excluded ({sym})")
    if tok.get("stage") == "bonding_curve":
        f.append("still on bonding curve")
    if "comeback" in (tok.get("sources") or []):   # proven coin on the comeback watchlist: younger/smaller allowed
        cb = tok.get("comeback_cfg") or {}
        u = {**u, **{k: cb[k] for k in ("min_age_days", "min_mcap_usd", "min_liquidity_usd") if k in cb}}
    age = tok.get("token_age_days")
    if age is None or age < u["min_age_days"]:
        f.append(f"too young ({'?' if age is None else f'{age:.1f}'}d < {u['min_age_days']}d)")
    liq = tok.get("liq_usd") or 0
    if liq < u["min_liquidity_usd"]:
        f.append(f"liquidity {strategy.kfmt(liq)} < {strategy.kfmt(u['min_liquidity_usd'])}")
    mc = tok.get("mcap") or 0
    if mc < u["min_mcap_usd"] or mc > u["max_mcap_usd"]:
        f.append(f"mcap {strategy.kfmt(mc)} outside {strategy.kfmt(u['min_mcap_usd'])}-{strategy.kfmt(u['max_mcap_usd'])}")
    return f


def social_score(tok):
    """Free social proxy, 0-100: DexScreener boosts, profile socials/website, trending-list presence."""
    parts = {}
    b = tok.get("boost") or 0
    parts["boosts"] = 0 if b <= 0 else min(40, 15 + 10 * math.log10(max(b, 1) / 10 + 1) * 2)
    links = set(tok.get("links") or [])
    parts["socials"] = (10 if "twitter" in links else 0) + (8 if "telegram" in links else 0) + (7 if "website" in links else 0)
    srcs = set(tok.get("sources") or [])
    parts["trending"] = (20 if tok.get("trending") else 0) + (15 if any(s == "dex:token-boosts/trending" for s in srcs) else 0)
    score = min(100, sum(parts.values()))
    return round(score, 1), {k: round(v, 1) for k, v in parts.items()}


def signal(tok, rcfg):
    """Revival signal. Returns (signal|None, reasons_if_none)."""
    s = rcfg["signal"]
    why = []
    v24 = tok.get("vol_24h") or 0
    hourly = v24 / 24 if v24 else 0
    spike_5m = (tok.get("vol_5m") or 0) * 12 / hourly if hourly else 0.0
    spike_1h = (tok.get("vol_1h") or 0) / hourly if hourly else 0.0
    c1h, c5 = tok.get("chg_1h"), tok.get("chg_5m")
    b1, s1 = tok.get("buys_1h") or 0, tok.get("sells_1h") or 0
    t1 = b1 + s1
    t24 = (tok.get("buys_24h") or 0) + (tok.get("sells_24h") or 0)
    txn_accel = t1 / (t24 / 24) if t24 else 0.0
    ratio = b1 / s1 if s1 else (float("inf") if b1 else 0.0)
    if spike_5m < s["min_vol_spike_5m"] and spike_1h < s["min_vol_spike_1h"]:
        why.append(f"no volume spike (5m {spike_5m:.1f}x, 1h {spike_1h:.1f}x)")
    if c1h is None or c1h < s["min_chg_1h_pct"]:
        why.append(f"1h not breaking out ({'-' if c1h is None else f'{c1h:+.1f}%'})")
    elif c1h >= s["max_chg_1h_pct"]:
        why.append(f"already ran (1h {c1h:+.0f}%)")
    if c5 is None or c5 < s["min_chg_5m_pct"]:
        why.append(f"5m not positive ({'-' if c5 is None else f'{c5:+.1f}%'})")
    if not s["buy_sell_ratio_min"] <= ratio <= s["buy_sell_ratio_max"]:
        why.append(f"buy/sell 1h {ratio:.2f} not healthy")
    avg_trade = (tok.get("vol_1h") or 0) / t1 if t1 else 0.0
    if t1 and avg_trade < s.get("min_avg_trade_usd", 20):
        why.append(f"micro-buy bot: avg trade ${avg_trade:.2f} < ${s.get('min_avg_trade_usd', 20)}")
    if t1 < s["min_txns_1h"]:
        why.append(f"only {t1} txns/1h")
    if txn_accel < s["min_txn_accel"]:
        why.append(f"txn count not rising ({txn_accel:.1f}x)")
    soc, soc_parts = social_score(tok)
    if soc < s.get("min_social_score", 0):
        why.append(f"social score {soc:.0f} < {s['min_social_score']}")
    if why:
        return None, why
    cb = tok.get("comeback")
    strength = (max(spike_5m, spike_1h) + min(c1h, 50) / 5 + (min(ratio, 3) - 1) * 2 + txn_accel + soc / 25)
    return {"strategy": NAME, "strength": round(strength, 2), "vol_spike_5m": round(spike_5m, 2),
            "vol_spike_1h": round(spike_1h, 2), "chg_1h": c1h, "chg_5m": c5, "buy_sell_1h": round(ratio, 2),
            "txn_accel": round(txn_accel, 2), "txns_1h": t1, "social_score": soc, "social_parts": soc_parts,
            "boost": tok.get("boost"), "links": tok.get("links"), "sources": tok.get("sources"),
            "token_age_days": round(tok["token_age_days"], 1) if tok.get("token_age_days") is not None else None,
            "liq": tok.get("liq_usd"), "mcap": tok.get("mcap"),
            "comeback": cb,
            "text": ((f"[revival] comeback (peak {strategy.kfmt(cb['peak'])}, -{cb['drawdown_pct']:.0f}% to low, "
                      f"{cb['off_low_x']}x off low, {cb['h_since_peak']}h since peak) " if cb else "[revival] ") +
                     f"vol spike 5m {spike_5m:.1f}x / 1h {spike_1h:.1f}x, 1h {c1h:+.1f}%, 5m {c5:+.1f}%, "
                     f"buys/sells 1h {b1}/{s1}, txns {txn_accel:.1f}x, social {soc:.0f}")}, None


# ------------------------------------------------------------------ role agents (same pipeline, revival rules)
class RevivalScout(Scout):
    name = "SCOUT"

    def __init__(self, desk, rcfg):
        super().__init__(desk)
        self.rcfg = rcfg

    def scan(self, tokens, held_mints, recent_mints):
        rows, cands = [], []
        for tok in tokens:
            uf = universe_fails(tok, self.rcfg)
            sig, why = (None, []) if uf else signal(tok, self.rcfg)
            if tok["mint"] in held_mints:
                verdict, reasons = "holding", ["already in a trade"]
            elif tok["mint"] in recent_mints:
                verdict, reasons = "cooldown", ["revival cooldown"]
            elif uf:
                verdict, reasons = "skip", uf
            elif not sig:
                verdict, reasons = "waiting", why
            else:
                verdict, reasons = "candidate", [sig["text"]]
            rows.append({"tok": tok, "sig": sig, "verdict": verdict, "reasons": reasons})
            if verdict == "candidate":
                cands.append(Candidate(tok["mint"], tok["symbol"], tok["stage"], tok, sig, clock.iso()))
        cands.sort(key=lambda c: -c.signal["strength"])
        cands = cands[: self.rcfg.get("max_candidates_per_scan", 3)]
        for c in cands:
            self.log(c.mint, c.symbol, "PROPOSE", [c.signal["text"]], {"strategy": NAME, "signal": c.signal})
        return cands, rows


class RevivalAnalyst(Analyst):
    name = "ANALYST"

    def __init__(self, desk, rcfg):
        super().__init__(desk)
        self.rcfg = rcfg

    def review(self, c):
        from .agents import Analysis
        tok = self.md.lookup([c.mint]).get(c.mint)
        if not tok:
            a = Analysis(c, "NOISE", c.token, 0, 0, {}, ["price data vanished"])
            self.log(c.mint, c.symbol, a.verdict, a.reasons, {"strategy": NAME})
            return a
        enrich(tok, token_pairs([c.mint]).get(c.mint, []), {"sources": c.token.get("sources"), "links": c.token.get("links"),
                                                             "boost": c.token.get("boost"), "trending": c.token.get("trending")})
        sig, why = signal(tok, self.rcfg)
        uf = universe_fails(tok, self.rcfg)
        drift = abs(tok["price_usd"] - c.token["price_usd"]) / c.token["price_usd"] * 100
        checks = {"signal_still_present": sig is not None, "universe_ok": not uf,
                  "price_drift_ok": drift <= self.cfg["strategy"]["max_entry_drift_pct"]}
        reasons = []
        if not checks["signal_still_present"]:
            reasons.append("signal gone: " + "; ".join(why))
        if uf:
            reasons.append("universe: " + "; ".join(uf))
        if not checks["price_drift_ok"]:
            reasons.append(f"price moved {drift:.1f}% since scout")
        px = tok["price_usd"]
        ex = self.rcfg["exits"]
        a = Analysis(c, "SUPPORTED" if all(checks.values()) else "NOISE", tok,
                     stop=px * (1 - ex["stop_pct"] / 100), activation_price=px * (1 + ex["activation_pct"] / 100),
                     checks=checks, reasons=reasons or [sig["text"]])
        self.log(c.mint, c.symbol, a.verdict, a.reasons, {"strategy": NAME, "checks": checks, "price": px})
        return a


class RevivalSkeptic(Skeptic):
    """Same RugCheck role. Hard-unsellable rejects only (mint/freeze authority, honeypot); the pump.fun-origin and
    pump stage filters do not apply to revival coins (they may be non-pump memecoins)."""
    name = "SKEPTIC"

    def review(self, a):
        from .agents import SkepticReport
        sk = self.cfg["skeptic"]
        hard, soft = [], []
        if a.verdict != "SUPPORTED":
            hard.append("analyst called it noise")
        hc = self.md.holder_check(a.candidate.mint) if not hard else {"available": False, "error": "skipped (already rejected)"}
        if not hc.get("available"):
            if not hard:
                (hard if sk.get("require_rugcheck", True) else soft).append(
                    f"RugCheck unavailable ({hc.get('error')}) - holders/authorities unchecked")
        else:
            for key, label in (("mint_authority", "mint authority not revoked"), ("freeze_authority", "freeze authority not revoked")):
                if hc.get(key):
                    hard.append(label)
            kws = [k.lower() for k in sk.get("hard_risk_keywords", ["honeypot"])]
            hits = [r for r in (hc.get("danger_risks") or []) + (hc.get("warn_risks") or [])
                    if any(k in (r or "").lower() for k in kws)]
            if hits:
                hard.append("honeypot risk: " + ", ".join(hits[:3]))
            if not sk.get("hard_only"):
                hard.append("revival requires skeptic.hard_only mode")
            soft += self._soft_flags(hc, sk)
        verdict = "REJECTED" if hard else "CHALLENGED" if soft else "CLEARED"
        r = SkepticReport(verdict, hard, soft, hc)
        self.log(a.candidate.mint, a.candidate.symbol, verdict, hard + soft or ["no objections"], {"strategy": NAME})
        return r


class RevivalRisk(Risk):
    """Own budget: revival exposure <= max_share_pct_of_equity, ~per_trade_pct_of_equity per trade, plus the book's
    cash and total-exposure limits."""
    name = "RISK"

    def __init__(self, desk, rcfg):
        super().__init__(desk)
        self.rcfg = rcfg

    def revival_cash(self):
        """Cash available to revival = all cash, including the slice reserved for it against the pump.fun strategy."""
        return self.book.cash

    def revival_exposure(self):
        return sum(t["size_usd"] for t in self.book.open.values() if (t.get("strategy") or PUMP) == NAME)

    def review(self, a, sk):
        import re
        from .agents import Ticket, _RISK_SEAL
        c = a.candidate
        reject = lambda reasons: (self.log(c.mint, c.symbol, "REJECTED", reasons, {"strategy": NAME}), None)[1]
        if sk.verdict == "REJECTED" or a.verdict != "SUPPORTED":
            return reject(["upstream rejection"])
        locked, why = self.book.lock_state()
        if locked:
            return reject([why])
        tok = self.md.lookup([c.mint]).get(c.mint)
        if not tok:
            return reject(["price data vanished"])
        b = self.rcfg["budget"]
        n_open = sum(1 for t in self.book.open.values() if (t.get("strategy") or PUMP) == NAME)
        if n_open >= b.get("max_open", 3):
            return reject([f"revival already holds {n_open} positions (max {b.get('max_open', 3)})"])
        slip, fee = self.rcfg["slippage_pct"] / 100, self.rcfg["fee_pct"] / 100
        entry = tok["price_usd"] * (1 + slip)
        stop = a.stop
        if tok["price_usd"] <= stop:
            return reject(["price already through the stop"])
        r = self.cfg["risk"]
        eq = self.book.equity()
        loss_frac_ = (entry - stop * (1 - slip)) / entry + 2 * fee
        caps = {"revival_per_trade": eq * b["per_trade_pct_of_equity"] / 100,
                # risk-based size (Dec 8, CLAUDIA $49.90 lost $4.89 = 6x a meme loss; Grok): a revival ticket risks about
                # what a meme ticket risks at its stop, instead of growing with the book's equity
                "revival_risk": float(b.get("risk_usd") or 0.85) / max(loss_frac_, 0.01),
                "revival_budget": max(0.0, eq * b["max_share_pct_of_equity"] / 100 - self.revival_exposure()),
                "total_exposure": max(0.0, eq * r["max_total_exposure_pct"] / 100 - self.book.exposure()),
                "revival_cash": max(0.0, self.revival_cash() / (1 + fee)),
                "liquidity": (tok.get("liq_usd") or 0) / 20}
        binding = min(caps, key=caps.get)
        size = round(caps[binding], 2)
        if size < r["min_trade_usd"]:
            return reject([f"size ${size:.2f} below minimum ({binding} binding)"])
        loss_frac = (entry - stop * (1 - slip)) / entry + 2 * fee
        tid = f"RV-{re.sub('[^A-Za-z0-9]', '', c.symbol)[:8] or 'X'}-{c.mint[:4]}-{clock.now():%Y%m%d%H%M%S}"
        t = Ticket(tid, a, sk, tok, size, stop, {k: round(v, 2) for k, v in caps.items()}, binding,
                   round(size * loss_frac, 2), self.rcfg["slippage_pct"], self.rcfg["fee_pct"],
                   clock.iso(clock.now() + datetime.timedelta(seconds=60)), seal=_RISK_SEAL, tuner=None)
        self.log(c.mint, c.symbol, "APPROVED", [f"${size:.2f} ({binding} binding)"], {"strategy": NAME, "caps": t.caps}, ref=tid)
        return t


class RevivalExecutor(Executor):
    """Paper fills via the shared EXECUTOR; the revival exit params are applied by the strategy hook on open."""
    name = "EXECUTOR"


# ------------------------------------------------------------------ hooks into shared code
def is_revival(trade):
    return (trade.get("strategy") or PUMP) == NAME


def apply_open_tags(trade, rcfg):
    """Called from Book._open: tag strategy and, for revival trades, apply revival exit params."""
    cur = CURRENT.get()
    trade.setdefault("strategy", cur or PUMP)
    if is_revival(trade):
        ex = rcfg["exits"]
        px = trade["entry_ref"]
        trade["stop"] = px * (1 - ex["stop_pct"] / 100)
        trade["activation_price"] = px * (1 + ex["activation_pct"] / 100)
        trade["trail_pct"] = ex["trail_pct"]
        trade["time_stop_minutes"] = ex["time_stop_minutes"]
        trade["exit_variant"] = "revival"
        trade["no_green_minutes"] = None
    return trade


def per_trade_time_stop(pos, cfg):
    v = pos.get("time_stop_minutes")
    return float(v) if v else float(cfg["strategy"]["time_stop_minutes"])


def reserved_for_revival(desk):
    """Unused part of revival's budget share (max_share_pct_of_equity of equity minus revival's open exposure)."""
    rcfg = cfg_of(desk.cfg)
    if not rcfg.get("enabled", True):
        return 0.0
    eq = desk.book.equity()
    used = sum(t["size_usd"] for t in desk.book.open.values() if is_revival(t))
    return max(0.0, eq * rcfg["budget"]["max_share_pct_of_equity"] / 100 - used)


# ------------------------------------------------------------------ the strategy runner
class RevivalStrategy:
    def __init__(self, desk):
        self.desk = desk
        self.db = desk.db
        self.rcfg = cfg_of(desk.cfg)
        self.scout = RevivalScout(desk, self.rcfg)
        self.analyst = RevivalAnalyst(desk, self.rcfg)
        self.skeptic = RevivalSkeptic(desk)
        self.risk = RevivalRisk(desk, self.rcfg)
        self.executor = RevivalExecutor(desk)
        self.last = {}
        self.scan_no = 0

    # cooldown: revival proposals + closed revival trades
    def recent(self):
        since = clock.iso(clock.now() - datetime.timedelta(minutes=self.rcfg.get("cooldown_minutes", 180)))
        m = {r["mint"] for r in self.db.query(
            "SELECT DISTINCT mint FROM signals WHERE ts >= ? AND agent='SCOUT' AND verdict='PROPOSE' AND reasons LIKE ?",
            (since, "%[revival]%"))}
        m |= {r["mint"] for r in self.db.query("SELECT DISTINCT mint FROM trades WHERE closed_at >= ? AND strategy=?", (since, NAME))}
        return m

    def held_or_recent_any(self):
        """Mints held by either strategy, plus mints the pump.fun strategy traded/proposed recently (shared cooldown)."""
        m = {t["mint"] for t in self.desk.book.open.values()}
        try:
            m |= set(self.desk.recent_mints())
        except Exception:
            pass
        return m

    def load_universe(self):
        found, src, errs = discover(self.rcfg)
        cb = getattr(self.desk, "comeback", None)
        if cb is not None:   # re-read watched coins that fell off the main scan (else their low/now freeze; Grok Dec 8)
            stale = cb.stale()
            if stale:
                try:
                    sp = token_pairs(stale)
                    for m in stale:
                        data.allow_any_origin(m)
                        if m not in sp:                 # this chunk's request failed: unknown, not dead
                            cb.checked(m, None)
                            continue
                        if not sp[m]:                   # DexScreener answered: no pairs at all
                            cb.checked(m, False)
                            continue
                        t = data.build_token(m, sp[m])
                        if t and t.get("mcap"):
                            cb.update(m, t["mcap"], liq=t.get("liq_usd"), vol24=t.get("vol_24h"))
                            cb.checked(m, True)
                        else:
                            cb.checked(m, None)         # has pairs but no mcap parsed: not evidence of death
                except Exception as e:
                    log.warning("comeback refresh: %s", str(e)[:80])
        back = cb.pulled_back() if cb is not None else []
        for m in back:   # watched proven coins that pulled back: always looked up, ahead of the discovery lists
            found.setdefault(m, {"sources": set(), "links": set(), "boost": 0.0})["sources"].add("comeback")
        if back:
            src["comeback"] = len(back)
        mints = (back + [m for m in found if m not in set(back)])[: self.rcfg["universe"].get("max_lookup_mints", 120) + len(back)]
        pairs = token_pairs(mints) if mints else {}
        toks = []
        for m in mints:
            data.allow_any_origin(m)
            ps = pairs.get(m, [])
            t = data.build_token(m, ps)
            if not t or not t.get("price_usd"):
                continue
            t = enrich(t, ps, found.get(m))
            if cb is not None and m in cb.coins:
                cb.update(m, t.get("mcap"), liq=t.get("liq_usd"), vol24=t.get("vol_24h"))
                if "comeback" in t["sources"]:
                    t["comeback"], t["comeback_cfg"] = cb.stats(m), cb.cfg
            toks.append(t)
        return toks, {"discovered": len(found), "looked_up": len(mints), "usable": len(toks), "by_source": src}, errs

    def cycle(self):
        if not self.rcfg.get("enabled", True):
            return
        d = self.desk
        self.scan_no += 1
        try:
            toks, stats, errs = self.load_universe()
        except Exception as e:   # e.g. DexScreener 429 with nothing cached: skip this scan quietly, try next time
            log.warning("revival scan skipped: %s", str(e)[:120])
            self.last = {**(self.last or {}), "at": clock.iso(), "scan": self.scan_no, "errors": [str(e)[:100]]}
            return
        held = {t["mint"] for t in d.book.open.values()}
        cands, rows = self.scout.scan(toks, held, self.held_or_recent_any() | self.recent())
        in_uni = [r for r in rows if not universe_fails(r["tok"], self.rcfg)]
        opened = []
        token = CURRENT.set(NAME)
        try:
            locked, why = d.book.lock_state()
            for c in cands:
                if locked:
                    self.risk.log(c.mint, c.symbol, "REJECTED", [why], {"strategy": NAME})
                    continue
                try:
                    a = self.analyst.review(c)
                    sk = self.skeptic.review(a)
                    if sk.verdict == "REJECTED" or a.verdict != "SUPPORTED":
                        continue
                    with d.book.lock:
                        t = self.risk.review(a, sk)
                        if t:
                            tr = self.executor.execute(t)
                            if tr:
                                opened.append(tr)
                except Exception:
                    log.exception("revival pipeline error for %s", c.symbol)
        finally:
            CURRENT.reset(token)

        def brief(r):
            t = r["tok"]
            soc, _ = social_score(t)
            return {"symbol": (t["symbol"] or "").strip(), "mint": t["mint"], "url": t.get("url"), "verdict": r["verdict"],
                    "reasons": r["reasons"][:3], "age_days": round(t["token_age_days"], 1) if t.get("token_age_days") else None,
                    "liq": t.get("liq_usd"), "mcap": t.get("mcap"), "chg_1h": t.get("chg_1h"), "chg_5m": t.get("chg_5m"),
                    "social_score": soc, "sources": t.get("sources")}
        ranked = sorted(in_uni, key=lambda r: (r["verdict"] != "candidate", -((r["sig"] or {}).get("strength") or 0)))
        self.last = {"at": clock.iso(), "scan": self.scan_no, "universe": stats, "in_universe": len(in_uni),
                     "candidates": len(cands), "opened": [t["id"] for t in opened], "errors": errs[:5],
                     "top": [brief(r) for r in ranked[:10]]}
        try:
            self.db.set_meta("revival_last_scan", self.last)
        except Exception:
            pass
        log.info("revival scan %s: %s discovered, %s usable, %s in universe, %s candidates, %s opened%s, %s errors",
                 self.scan_no, stats["discovered"], stats["usable"], len(in_uni), len(cands), len(opened),
                 (" [" + ", ".join(t["symbol"] for t in opened) + "]") if opened else "", len(errs))


def install(desk):
    """Wire the revival strategy into the desk with minimal edits to shared modules."""
    if getattr(desk, "revival", None) is not None:
        return desk.revival
    rcfg = cfg_of(desk.cfg)
    # 1) open trades: allow non-pump revival tokens to be priced by data.lookup (marks/exits)
    orig_lookup = desk.md.lookup

    def lookup(mints, *a, **kw):
        for t in list(desk.book.open.values()):
            if is_revival(t):
                data.allow_any_origin(t["mint"])
        return orig_lookup(mints, *a, **kw)

    if desk.md is data:
        data.lookup = lookup
    else:
        desk.md.lookup = lookup
    # 1b) reserve revival's unused budget share in cash so the pump.fun strategy cannot starve it
    risk = desk.risk
    if not getattr(risk, "_revival_reserve", False):
        def pump_cash():
            return max(0.0, desk.book.cash - reserved_for_revival(desk))
        risk.pump_cash = pump_cash
        risk._revival_reserve = True
    # 2) tag strategy on every opened trade (+ revival exits)
    book = desk.book
    if not getattr(book, "_strategy_tag", False):
        orig_open = book._open

        def _open(t, *a, **kw):
            apply_open_tags(t, rcfg)
            return orig_open(t, *a, **kw)

        book._open = _open
        book._strategy_tag = True
    rv = RevivalStrategy(desk)
    desk.revival = rv
    # 3) its own scan loop, on the leader only (started from Desk.start)
    orig_start = desk.start

    def start():
        orig_start()
        if rcfg.get("enabled", True):
            threading.Thread(target=desk._loop, args=(rv.cycle, rcfg.get("scan_interval_s", 120), "revival"),
                             name="revival", daemon=True).start()
            log.info("revival strategy loop started (every %ss, paper)", rcfg.get("scan_interval_s", 120))

    desk.start = start
    # 4) expose in /api/summary
    orig_summary = desk.summary

    def summary():
        s = orig_summary()
        try:
            s["revival"] = revival_summary(desk)
        except Exception as e:
            s["revival"] = {"error": str(e)[:200]}
        return s

    desk.summary = summary
    return rv


def revival_summary(desk):
    rv = getattr(desk, "revival", None)
    last = (rv.last if rv and rv.last else None) or desk.db.get_meta("revival_last_scan") or {}
    opens = [t for t in desk.book.open.values() if is_revival(t)]
    eq = desk.book.equity()
    rcfg = cfg_of(desk.cfg)
    return {"enabled": rcfg.get("enabled", True), "last_scan": last,
            "open_positions": len(opens), "exposure_usd": round(sum(t["size_usd"] for t in opens), 2),
            "budget_usd": round(eq * rcfg["budget"]["max_share_pct_of_equity"] / 100, 2),
            "exits": rcfg["exits"], "budget": rcfg["budget"], "x_sentiment": x_sentiment(None)}


def revival_digest_line(rv):
    """Minute-digest line: revival scan counts + top candidate."""
    if not rv or rv.get("error") or not rv.get("enabled", True):
        return None
    ls = rv.get("last_scan") or {}
    if not ls:
        return "🔁 Revival: no scan yet"
    import html
    top = (ls.get("top") or [None])[0]
    t = ""
    if top:
        t = f" · top {html.escape(str(top['symbol']))} ({html.escape(str(top['verdict']))}: {html.escape('; '.join(top.get('reasons') or [])[:90])})"
    return (f"🔁 Revival scan: {ls.get('universe', {}).get('discovered', 0)} discovered · {ls.get('in_universe', 0)} in universe · "
            f"{ls.get('candidates', 0)} candidates · {rv.get('open_positions', 0)} open "
            f"(${rv.get('exposure_usd', 0):.2f}/${rv.get('budget_usd', 0):.2f} budget){t}")
