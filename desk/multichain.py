"""Multi-chain volume scanner, SHADOW ONLY (Jack, Dec 8 12:28 PM CT: "go where the volume's at... opportunities across all
chains"; example 0xb87f... "Buy and retire" on the Robinhood chain, +763% since its pair opened).

Every `interval_s` it reads DexScreener's cross-chain attention feeds (latest profiles, latest/top boosts), looks up the
non-Solana tokens' pairs per chain, and logs:
  MULTICHAIN_SNAPSHOT  chain ranking by 1h volume + the top movers per chain
  MULTICHAIN_GRADE     each token followed for `follow_h` hours from first sight: max multiple, end multiple, rugged?
The grade is what tells us whether our runner reads (volume burst, buyers leading, pool holding, crowd) carry over to
other chains before any buying there. No trading here; execution on other chains belongs to the separate trading-bot build.
"""
import json, logging, threading, time

from . import data

log = logging.getLogger("desk.multichain")

# PAPER entries on other chains through the trader engine (Jack, Dec 8 12:55 PM CT: "incorporate some of that into paper").
# Tag mc_runner so its dollars stay separate from the Solana desk. First-pass rule, graded daily like everything else.
CHAIN_MAP = {"base": "base", "bsc": "bsc", "ethereum": "eth", "arbitrum": "arb",
             # Jack Dec 9 10:44 PM CT "add as many chains... I want all the opportunities": every chain KyberSwap can
             # route AND GoPlus can rug-check (no check = no buy).
             "polygon": "polygon", "avalanche": "avax", "optimism": "op", "sonic": "sonic"}
PAPER = {"enabled": True, "size_usd": 10.0, "min_liq": 15000, "min_vol_1h": 20000, "buy_ratio": 1.3, "min_chg_1h": 15.0,
         "max_chg_1h": 500.0, "min_age_h": 0.25, "min_avg_trade_usd": 20.0, "max_mcap": 5_000_000, "max_open": 5,
         "exits": {"tp": [[30, 0.5]], "sl_pct": 15, "trail_pct": 20, "trail_arm_pct": 20, "max_minutes": 240}}
# Hyperliquid wallets copied on paper (Grok, Dec 8 19:00Z, from the HL leaderboard: long public records, not HFT/makers).
# $10 margin each, 5x max; graded on fill vs theirs and PnL under source "copy".
COPY_WALLETS = [["0x6859da14835424957a1e6b397d8026b1d9ff7e1e", "hl_6859 20/32 green months"],
                ["0x7a6d5fc57f6906f337c48fe2763c3a501304f79c", "hl_7a6d calm book 17/25"],
                ["0xfeec88b13fc0be31695069f02bac18538a154e9c", "hl_feec BTC 13/17"]]
HP_CHAIN = {"eth": 1, "bsc": 56, "base": 8453}   # honeypot.is has no Arbitrum (400 Invalid chain, Grok 19:02Z)
# GoPlus token security (free, no key) covers the chains honeypot.is doesn't. NO RUGS (Jack Dec 9 8:14 PM CT): a token
# that no checker covers is not bought (Arbitrum used to trade "unchecked").
GP_CHAIN = {"arb": 42161, "polygon": 137, "avax": 43114, "op": 10, "sonic": 146}
DEFAULTS = {"enabled": True, "copy_wallets": COPY_WALLETS, "copy_usd": 10.0, "copy_max_lev": 5.0, "max_tax_pct": 10.0, "interval_s": 600, "follow_h": 3.0, "max_follow": 400, "top_n": 5, "paper": PAPER,
            "feeds": ["token-profiles/latest/v1", "token-boosts/latest/v1", "token-boosts/top/v1"],
            # organic volume leaders the promo feeds miss (Grok, Dec 8 19:25Z): GeckoTerminal free API, paced
            "gecko": True, "gecko_per_cycle": 2, "gecko_pause_s": 6.0}
GECKO = "https://api.geckoterminal.com/api/v2/networks"
# (gecko network id, DexScreener chainId)
GECKO_NETS = [("base", "base"), ("bsc", "bsc"), ("eth", "ethereum"), ("arbitrum", "arbitrum"), ("polygon_pos", "polygon"),
              ("avax", "avalanche"), ("optimism", "optimism"), ("sonic", "sonic")]
GECKO_KINDS = ["trending_pools?duration=1h", "new_pools"]
STABLES = {"USDC", "USDT", "DAI", "USDE", "FDUSD", "USD1", "USDS", "PYUSD", "TUSD", "WETH", "WBNB", "ETH", "BNB", "WBTC", "CBBTC"}
META_KEY = "multichain_follow"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def best_pair(pairs):
    pairs = [p for p in pairs or [] if p]
    return max(pairs, key=lambda p: _f((p.get("liquidity") or {}).get("usd")) or 0) if pairs else None


def row_of(p, now_ms):
    vol, chg, txns = p.get("volume") or {}, p.get("priceChange") or {}, p.get("txns") or {}
    h1 = txns.get("h1") or {}
    return {"chain": p.get("chainId"), "token": (p.get("baseToken") or {}).get("address"),
            "symbol": (p.get("baseToken") or {}).get("symbol"), "name": (p.get("baseToken") or {}).get("name"),
            "dex": p.get("dexId"), "quote": (p.get("quoteToken") or {}).get("symbol"),
            "px": _f(p.get("priceUsd")), "mcap": _f(p.get("marketCap") or p.get("fdv")),
            "liq": _f((p.get("liquidity") or {}).get("usd")), "vol_1h": _f(vol.get("h1")), "vol_24h": _f(vol.get("h24")),
            "chg_1h": _f(chg.get("h1")), "chg_24h": _f(chg.get("h24")),
            "buys_1h": h1.get("buys"), "sells_1h": h1.get("sells"),
            "age_h": round((now_ms - p["pairCreatedAt"]) / 3.6e6, 2) if p.get("pairCreatedAt") else None}


def rank(rows, top_n=5):
    by = {}
    for r in rows:
        c = by.setdefault(r["chain"], {"chain": r["chain"], "tokens": 0, "vol_1h": 0.0, "top": []})
        c["tokens"] += 1
        c["vol_1h"] += r.get("vol_1h") or 0
        c["top"].append(r)
    out = sorted(by.values(), key=lambda c: -c["vol_1h"])
    for c in out:
        c["vol_1h"] = round(c["vol_1h"])
        c["top"] = [{k: r.get(k) for k in ("symbol", "token", "mcap", "liq", "vol_1h", "chg_1h", "age_h", "buys_1h", "sells_1h")}
                    for r in sorted(c["top"], key=lambda r: -(r.get("vol_1h") or 0))[:top_n]]
    return out


def update_follow(follow, rows, now, cfg):
    """Track each token from first sight; returns the grades that completed."""
    done = []
    seen = {}
    for r in rows:
        if r.get("token") and r.get("px"):
            seen[(r["chain"], r["token"])] = r
    for key, r in seen.items():
        k = "|".join(key)
        f = follow.get(k)
        if f is None:
            if len(follow) < cfg["max_follow"]:
                follow[k] = {"chain": r["chain"], "token": r["token"], "symbol": r["symbol"], "t0": now, "px0": r["px"],
                             "max_px": r["px"], "last_px": r["px"], "first": {x: r.get(x) for x in
                             ("mcap", "liq", "vol_1h", "chg_1h", "age_h", "buys_1h", "sells_1h")}}
        else:
            f["max_px"] = max(f["max_px"], r["px"])
            f["last_px"] = r["px"]
            f["last_liq"] = r.get("liq")
    for k in [k for k, f in follow.items() if now - f["t0"] >= cfg["follow_h"] * 3600]:
        f = follow.pop(k)
        done.append({**{x: f[x] for x in ("chain", "token", "symbol", "first")},
                     "max_x": round(f["max_px"] / f["px0"], 3), "end_x": round(f["last_px"] / f["px0"], 3),
                     "rugged": (f["last_px"] / f["px0"]) < 0.1})
    return done


def honeypot(chain, token, timeout=10):
    """honeypot.is (free, no key; Grok, Dec 8): (ok, info). A token that can't be sold, or whose sell simulation fails,
    fills on paper but never exits in reality, so it is skipped."""
    import urllib.request
    cid = HP_CHAIN.get(chain)
    if not cid:
        if chain in GP_CHAIN:
            return goplus(chain, token, timeout=timeout)
        return False, {"unchecked": True}
    url = f"https://api.honeypot.is/v2/IsHoneypot?address={token}&chainID={cid}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (desk)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    hp = (d.get("honeypotResult") or {}).get("isHoneypot")
    sim = d.get("simulationResult") or {}
    info = {"honeypot": hp, "sim_ok": bool(d.get("simulationSuccess", bool(sim))), "buy_tax": sim.get("buyTax"),
            "sell_tax": sim.get("sellTax")}
    return (not hp and info["sim_ok"]), info


def goplus_verdict(d, token, max_sell_tax_pct=10.0):
    """(ok, info) from a GoPlus token_security response. Missing data fails closed."""
    res = ((d or {}).get("result") or {})
    t = res.get((token or "").lower()) or res.get(token or "")
    if not isinstance(t, dict) or not t:
        return False, {"goplus": "no data"}
    def f(k):
        try:
            return float(t.get(k) or 0) * 100
        except (TypeError, ValueError):
            return 0.0
    flags = [k for k in ("is_honeypot", "cannot_sell_all", "transfer_pausable", "owner_change_balance", "hidden_owner",
                         "can_take_back_ownership", "is_blacklisted") if str(t.get(k)) == "1"]
    info = {"goplus": "ok", "flags": flags, "buy_tax": round(f("buy_tax"), 2), "sell_tax": round(f("sell_tax"), 2)}
    return (not flags and info["sell_tax"] <= max_sell_tax_pct), info


def goplus(chain, token, timeout=10):
    import urllib.request
    url = f"https://api.gopluslabs.io/api/v1/token_security/{GP_CHAIN[chain]}?contract_addresses={token}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (desk)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    return goplus_verdict(d, token)


def not_a_meme(sym):
    """Stables/majors and tokenized stocks (NVDAc, MSTRc...) sit atop the volume lists; they are not what we trade."""
    s = (sym or "").strip()
    return s.upper() in STABLES or (2 <= len(s) <= 6 and s[:-1].isupper() and s.endswith("c"))


def gecko_tokens(d, net_prefix):
    """Base-token addresses from a GeckoTerminal pools response."""
    out = []
    for p in (d or {}).get("data") or []:
        bid = (((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id") or ""
        if bid.startswith(net_prefix + "_"):
            out.append(bid[len(net_prefix) + 1:])
    return out


def paper_pick(r, cfg):
    """None if the row passes the mc_runner rule, else the reason it doesn't."""
    if r.get("chain") not in CHAIN_MAP:
        return "chain not tradeable"
    if not_a_meme(r.get("symbol")):
        return "stable/major/tokenized stock"
    txns = (r.get("buys_1h") or 0) + (r.get("sells_1h") or 0)
    if txns and (r.get("vol_1h") or 0) / txns < cfg.get("min_avg_trade_usd", 20):
        return "micro-buy bot (avg trade < $%g)" % cfg.get("min_avg_trade_usd", 20)
    checks = (((r.get("liq") or 0) >= cfg["min_liq"], "pool"), ((r.get("vol_1h") or 0) >= cfg["min_vol_1h"], "volume"),
              ((r.get("buys_1h") or 0) >= cfg["buy_ratio"] * max(r.get("sells_1h") or 0, 1), "buyers lead"),
              (cfg["min_chg_1h"] <= (r.get("chg_1h") or -1e9) <= cfg["max_chg_1h"], "1h move"),
              ((r.get("age_h") or 0) >= cfg["min_age_h"], "age"), ((r.get("mcap") or 0) <= cfg["max_mcap"], "mcap"))
    bad = [n for ok, n in checks if not ok]
    return ", ".join(bad) if bad else None


class MultiChain:
    def __init__(self, desk, cfg=None):
        self.desk = desk
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.follow = {}
        self.last = None
        self.gecko_i = 0
        self.sleep = time.sleep

    def gecko_fetch(self, toks):
        """A couple of GeckoTerminal calls per cycle, rotating network x (trending 1h | new pools); ~1 call per 6 s."""
        if not self.cfg.get("gecko"):
            return
        combos = [(n, k) for n in GECKO_NETS for k in GECKO_KINDS]
        for j in range(int(self.cfg.get("gecko_per_cycle", 2))):
            (gnet, dchain), kind = combos[self.gecko_i % len(combos)]
            self.gecko_i += 1
            if j:
                self.sleep(float(self.cfg.get("gecko_pause_s", 6.0)))
            try:
                d = data.get_json(f"{GECKO}/{gnet}/{kind}", headers={"Accept": "application/json"}, ttl=300)
                for a in gecko_tokens(d, gnet)[:20]:
                    toks.setdefault(dchain, set()).add(a)
            except Exception as e:
                log.warning("multichain gecko %s/%s: %s", gnet, kind.split("?")[0], str(e)[:80])

    def fetch(self):
        toks = {}
        for path in self.cfg["feeds"]:
            try:
                for x in data.get_json(f"{data.DEX}/{path}", ttl=120) or []:
                    if x.get("chainId") and x.get("chainId") != "solana" and x.get("tokenAddress"):
                        toks.setdefault(x["chainId"], set()).add(x["tokenAddress"])
            except Exception as e:
                log.warning("multichain feed %s: %s", path, str(e)[:80])
        self.gecko_fetch(toks)
        # keep following tokens we already track even after they drop off the feeds
        for f in self.follow.values():
            toks.setdefault(f["chain"], set()).add(f["token"])
        rows, now_ms = [], time.time() * 1000
        for chain, addrs in toks.items():
            addrs = sorted(addrs)
            for i in range(0, len(addrs), 30):
                try:
                    pairs = data.get_json(f"{data.DEX}/tokens/v1/{chain}/" + ",".join(addrs[i:i + 30]), ttl=120) or []
                except Exception as e:
                    log.warning("multichain lookup %s: %s", chain, str(e)[:80])
                    continue
                by = {}
                for p in pairs:
                    by.setdefault((p.get("baseToken") or {}).get("address"), []).append(p)
                for a, ps in by.items():
                    bp = best_pair(ps)
                    if bp:
                        rows.append(row_of(bp, now_ms))
        return rows

    def cycle(self, now=None):
        now = now or time.time()
        rows = self.fetch()
        ranking = rank(rows, self.cfg["top_n"])
        self.last = {"at": now, "chains": ranking}
        log.info("MULTICHAIN_SNAPSHOT %s", json.dumps({"chains": ranking}, default=str))
        for g in update_follow(self.follow, rows, now, self.cfg):
            log.info("MULTICHAIN_GRADE %s", json.dumps(g, default=str))
        try:
            from . import copycat
            copycat.observe({r["token"]: {"symbol": r.get("symbol"), "name": r.get("name"), "mcap": r.get("mcap"),
                                          "pair_age_min": (r.get("age_h") or 0) * 60} for r in rows if r.get("token")}, now=now)
        except Exception:
            pass
        try:
            self.copy_setup()
        except Exception:
            log.exception("multichain copy setup failed")
        try:
            self.paper_trade(rows)
        except Exception:
            log.exception("multichain paper trade failed")
        try:
            self.desk.db.set_meta(META_KEY, self.follow)
        except Exception:
            pass

    hp_check = staticmethod(honeypot)

    def copy_setup(self, api=None):
        if getattr(self, "_copy_done", False) or not self.cfg.get("copy_on", False):   # HL copy off (US geo-block, Jack Dec 8)
            return
        if api is None:
            from trader import api
        for addr, label in self.cfg.get("copy_wallets") or []:
            r = api.watch(addr, label, self.cfg["copy_usd"], self.cfg["copy_max_lev"])
            log.info("MULTICHAIN_COPY %s %s", label, json.dumps(r, default=str))
            if not (r or {}).get("ok"):
                return
        self._copy_done = True

    def paper_trade(self, rows, api=None):
        pc = {**PAPER, **(self.cfg.get("paper") or {})}
        if not pc["enabled"]:
            return []
        if api is None:
            try:
                from trader import api
            except Exception:
                return []
        st = api.status()
        if not st or st.get("ok") is False:
            return []
        held = {(p["chain"], (p["token"] or "").lower()) for p in st.get("positions") or []}
        open_n = sum(1 for p in st.get("positions") or [] if p.get("source") == "brain:mc_runner")
        out = []
        from . import copycat
        for r in sorted(rows, key=lambda r: -(r.get("vol_1h") or 0)):
            if open_n >= pc["max_open"]:
                break
            if paper_pick(r, pc):
                continue
            chain = CHAIN_MAP[r["chain"]]
            if (chain, (r["token"] or "").lower()) in held:
                continue
            cc = copycat.check(r["token"], {"symbol": r.get("symbol"), "name": r.get("name"), "mcap": r.get("mcap"),
                                            "pair_age_min": (r.get("age_h") or 0) * 60})
            if cc:
                log.info("MULTICHAIN_SKIP %s %s: %s", r["chain"], r.get("symbol"), cc)
                continue
            try:
                ok, hpi = self.hp_check(chain, r["token"])
                why = "honeypot" if not ok else None
            except Exception as e:   # fail closed on checked chains, but count it as an error, not a honeypot
                ok, hpi, why = False, {"error": str(e)[:80]}, "hp_error"
            tax = (hpi.get("buy_tax") or 0) + (hpi.get("sell_tax") or 0)
            if ok and tax > self.cfg["max_tax_pct"]:
                ok, why = False, "tax"
            if not ok:
                log.info("MULTICHAIN_SKIP %s %s: %s %s", r["chain"], r.get("symbol"), why, json.dumps(hpi, default=str))
                continue
            r = {**r, "honeypot": hpi}
            res = api.submit({"side": "buy", "chain": chain, "token": r["token"], "size_usd": pc["size_usd"], "kind": "market",
                              "exits": pc["exits"], "symbol": (r.get("symbol") or "").strip(), "source": "brain:mc_runner",
                              # the engine books the tax in the fills (fewer tokens, smaller proceeds); tag keeps it for grading
                              "buy_tax_pct": float(hpi.get("buy_tax") or 0), "sell_tax_pct": float(hpi.get("sell_tax") or 0),
                              "tag": f"mc_runner;tax={tax:g};hp={'goplus' if hpi.get('goplus') else 'ok'}"})
            log.info("MULTICHAIN_BUY %s", json.dumps({"row": r, "result": res}, default=str))
            if res and res.get("ok"):
                open_n += 1
                out.append(r["token"])
        return out

    def _loop(self):
        try:
            self.follow = self.desk.db.get_meta(META_KEY) or {}
        except Exception:
            self.follow = {}
        while not self.desk.stop_event.is_set():
            if getattr(self.desk, "is_leader", False):
                try:
                    self.cycle()
                except Exception:
                    log.exception("multichain cycle failed")
            self.desk.stop_event.wait(self.cfg["interval_s"])

    def start(self):
        if self.cfg["enabled"]:
            threading.Thread(target=self._loop, name="multichain", daemon=True).start()
