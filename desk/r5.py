"""Round-5 upgrades (paper only; data only, never sends a trade anywhere). Each upgrade runs in SHADOW first and is switched on
only at a round start (rounds.end_round -> on_round_start) when its own evidence is positive, then sits under the learner's
revert watch (kind "r5_flag": if the next 30 trades average >= 3 pts worse than the 30 before, it is switched back off).

1. rt_exits  - real-time exits. The desk marks open positions from DexScreener, whose price only moves every ~25-30 s, so
               stops "gap" (R3+R4: 50 stop-loss exits filled at -24.6% on a -12% stop; 42% of them within a minute of entry).
               The smart-money stream (desk/smartmoney.py, read only here) sees pump.fun / PumpSwap trades as they happen.
               Once a second this checks every open position's live on-chain price (SOL price x SOL/USD, sanity-checked
               against the DexScreener mark) against the SAME stop / trail / scalp-target levels. Shadow: record the
               first trigger and its would-be P&L, compare with the actual exit when the trade closes (table r5_rt).
2. rt_flow   - early exit on live sell flow: down >= 6% and >= 3x more SOL sold than bought (>= 0.5 SOL) in the last 20 s,
               before the trail arms. Same shadow comparison.
2b. gt_young - graduated_trend only on pairs younger than 1 day (older ones never move: see REPLAY). Replay-positive in both
               chronological halves -> switched on at the round-5 start; also a shadow-lab variant for ongoing measurement.
3. ml_gate   - learned entry model: ridge regression on every closed trade's entry features (+ narrative tags) predicting
               P&L %, refit every 30 trades; the gate skips the bottom quarter. Shadow-lab variant.
4. chase_cap - skip vertical spikes (5m change >= 40%). Shadow-lab variant.
5. second_wave - new playbook (graduated / older coins that already ran, pulled back 15-40% from their 1h high, fresh 5m buy
               flow). Shadow-lab only (no live path yet).
Narrative tags (animal / ai / celebrity / political / crypto-meta / meme-culture / tech-brand) are stored on every trade and
decision and reported per narrative; they feed the ml_gate model, nothing gates on them directly."""
import collections, json, logging, math, re, threading, time

from . import clock, strategy

log = logging.getLogger("desk.r5")

DEFAULTS = {"enabled": True, "rt_interval_s": 1.0, "rt_fresh_s": 15, "rt_max_dev": 0.5, "rt_max_up_anchored": 2.0, "flow_window_s": 20,
            "flow_ratio": 3.0, "rt_anchor_n": 15, "rt_anchor_fresh_s": 2.0, "flow_min_sol": 0.5, "flow_dd_pct": 6.0, "flow_grace_min": 3.0, "rug_pool_ratio": 1.0, "early_flow_dd_pct": 3.0, "rt_min_n": 8, "rt_min_gain_pct": 2.0,
            "ml_alpha": 300.0, "ml_min_trades": 100, "ml_skip_q": 0.25, "chase_cap_pct": 40.0,
            "sw_min_age_min": 60, "sw_dd_lo": -40.0, "sw_dd_hi": -15.0, "sw_min_bsp": 0.2, "sw_min_vol5": 2000,
            "sw_min_hist": 10, "sw_max_per_scan": 1, "sw_lab_room": 60,
            # live paper test (Dec 8): the in-sample best slice goes live; everything else stays shadow-only
            "sw_live": False, "sw_live_min_bsp": 0.62, "sw_live_max_vol5": 6250.0, "sw_live_per_scan": 1,
            # higher-low entry tag (Dec 8, Grok's Tookie test: 1,057 trades -8.54% vs pop -12.16%, better 4 of 5 days):
            # after a pop (5m >= +12%, liq >= $16k, age >= 10m), wait up to 30 min for an 8%+ pullback that holds above the
            # pre-pop price, enter on the first print 4% off that low. Runs NEXT TO the pop entry (adds trades, cuts none).
            "hl_live": True, "hl_pop_pct": 12.0, "hl_min_liq": 16000.0, "hl_min_age_min": 10.0, "hl_window_min": 30.0,
            "hl_pullback_pct": 8.0, "hl_bounce_pct": 4.0, "hl_per_scan": 2, "gt_max_age_min": 1440}
FLAGS = ("rt_exits", "rt_flow", "ml_gate", "chase_cap", "gt_young")
# the replay / held-out evidence behind each upgrade (research in /workspace/r5-research; shown in /api/summary)
REPLAY = {
    "rt_exits": "no tick history to replay; ceiling if stops filled at -16%: R3+R4 177 trades -7.1% -> -4.7%/trade "
                "(-$33.3 -> -$23.0). Enable rule: >= 8 shadow triggers on closed trades, >= +2 pts better than the actual exit.",
    "rt_flow": "no tick history to replay. Same enable rule as rt_exits.",
    "ml_gate": "walk-forward (train on all earlier trades, predict next 30) on trades passing today's gates: n=107, "
               "-4.74% -> -4.75%/trade (no gain); without the gates -8.38% -> -7.38%. Snapshot model (8,547 entries, "
               "435 coins, time-split 60/40): top 20% -4.6% vs -6.4% base. Enable rule: shadow-lab promotion.",
    "chase_cap": "gated trades with 5m change >= 40%: n=71, 59% gapped stops, -15.7%/trade, -$56.8; but the newer half "
                 "barely has any (cap 40 newer half -4.95% -> -5.26%). Enable rule: shadow-lab promotion.",
    "second_wave": "snapshot replay (+10% / -12% / 45m, 5% round-trip costs): n=146 entries on 28 coins, older half "
                   "-5.85%, newer -5.76%/trade vs -6.4% for any scanned coin and -9.5% for the brain's candidates. "
                   "Shadow only.",
    "gt_young": "graduated_trend on pairs >= 1 day old: 65 trades, 12% win rate, -4.4%/trade, -$10.1; older half n=32 "
                "-3.39%/trade (-$3.46), newer half n=33 -5.40%/trade (-$6.65, 1 win); median MFE +1.4% - they never move enough "
                "to beat ~5% round-trip costs (exits: volume faded 43, sell spike 16, no follow-through 10 of 85). Pairs < 1 day: "
                "n=20, -7.1% older / +3.7% newer half. Since the 7:31 PM CT rules: 0 for 13, -$3.87. Enable rule: replay "
                "positive in both halves -> on at the round-5 start.",
    "narrative": "8,547 snapshot entries: animal -7.3%, celebrity -6.5%, crypto-meta -7.0%, meme -6.7%, tech-brand -2.7% "
                 "(7 coins), none -6.8%/trade; 377 trades: no narrative clearly better. Logged + model input only.",
}

NARR = {
    "animal": r"dog|doge|inu|shib|cat\b|kitty|meow|frog|pepe|monkey|ape\b|bear|bull\b|fish|bird|duck|goat|pig\b|hamster|penguin|"
              r"wif|bonk|horse|cow\b|lion|tiger|wolf|fox\b|rat\b|mouse|panda|chimp|gorilla|snake|whale|shark|bunny|rabbit|turtle|owl\b",
    "ai": r"\bai\b|ai$|^ai|gpt|agent|bot\b|neural|robot|agi\b|llm|grok|claude|openai|cyber|quant",
    "celebrity": r"elon|musk|trump|melania|barron|kanye|drake|taylor|swift|tate\b|ansem|mrbeast|biden|obama|vance|saylor|toly|rfk|kennedy",
    "political": r"maga|usa|america|\bgov|president|vote|election|congress|tariff|patriot|freedom|waste|nation",
    "crypto_meta": r"btc|bitcoin|\beth\b|\bsol\b|solana|pump|moon|lambo|hodl|degen|chad|based|wagmi|rug|jeet|bags|coin|token|strategy|reserve|treasury",
    "meme_culture": r"lol|lmao|cope|wojak|giga|sigma|rizz|skibidi|npc|brainrot|kek|troll|chill|meme|69|420|fart|piss|poop|butt|jerk|mog\b",
    "tech_brand": r"tesla|spacex|apple|nvidia|google|amazon|gta|nintendo|sony|starship|neuralink|xai\b",
}
NARR_RX = {k: re.compile(v, re.I) for k, v in NARR.items()}


def narratives(*texts):
    s = " ".join(str(t) for t in texts if t)
    return [k for k, rx in NARR_RX.items() if rx.search(s)]


def _l1p(x):
    try:
        return math.log1p(max(float(x or 0), 0.0))
    except (TypeError, ValueError):
        return 0.0


def model_x(d):
    """Entry features from a normalised dict (see from_trade / from_tok)."""
    b5, s5, b1, s1 = (d.get(k) or 0 for k in ("b5", "s5", "b1", "s1"))
    mc, lq = d.get("mcap") or 0, d.get("liq") or 0
    x = {"grad": 1.0 if d.get("stage") == "graduated" else 0.0,
         "chg5": max(min((d.get("chg5") or 0) / 50, 3), -2), "chg1h": max(min(_l1p(d.get("chg1h")) / 6, 2), 0),
         "bsp5": math.log((b5 + 1) / (s5 + 1)), "bsp1h": math.log((b1 + 1) / (s1 + 1)),
         "lvol1h": _l1p(d.get("vol1h")) / 12, "lvol5": _l1p(d.get("vol5")) / 10, "age": _l1p(d.get("age")) / 7,
         "lmcap": _l1p(mc) / 13, "liqr": min(lq / mc, 2) if mc else 0.0, "act5": _l1p(b5 + s5) / 8}
    ns = narratives(d.get("symbol"))
    for k in NARR:
        x["n_" + k] = 1.0 if k in ns else 0.0
    return x


def from_trade(t):
    sg = t.get("signal")
    if isinstance(sg, str):
        try:
            sg = json.loads(sg)
        except Exception:
            try:
                import ast
                sg = ast.literal_eval(sg)
            except Exception:
                sg = {}
    sg = sg if isinstance(sg, dict) else {}
    return {"stage": t.get("stage"), "chg5": t.get("entry_chg_5m"), "chg1h": t.get("entry_chg_1h"), "vol1h": t.get("entry_vol_1h"),
            "vol5": t.get("entry_vol_5m"), "age": t.get("entry_pair_age_min"), "b5": t.get("entry_buys_5m"),
            "s5": t.get("entry_sells_5m"), "b1": sg.get("buys_1h"), "s1": sg.get("sells_1h"),
            "mcap": t.get("mcap_at_entry") or sg.get("mcap"), "liq": t.get("liq_at_entry") or sg.get("liq"), "symbol": t.get("symbol")}


def from_tok(tok):
    return {"stage": tok.get("stage"), "chg5": tok.get("chg_5m"), "chg1h": tok.get("chg_1h"), "vol1h": tok.get("vol_1h"),
            "vol5": tok.get("vol_5m"), "age": tok.get("pair_age_min"), "b5": tok.get("buys_5m"), "s5": tok.get("sells_5m"),
            "b1": tok.get("buys_1h"), "s1": tok.get("sells_1h"), "mcap": tok.get("mcap"), "liq": tok.get("liq_usd"),
            "symbol": tok.get("symbol")}


def _solve(A, b):
    """Gauss-Jordan solve (small dense system, pure python)."""
    n = len(A)
    M = [row[:] + [bb] for row, bb in zip(A, b)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        if abs(M[c][c]) < 1e-12:
            continue
        piv = M[c][c]
        M[c] = [v / piv for v in M[c]]
        for r in range(n):
            if r != c and M[r][c]:
                f = M[r][c]
                M[r] = [a - f * bb for a, bb in zip(M[r], M[c])]
    return [M[i][n] for i in range(n)]


def fit_ridge(X, y, alpha):
    keys = sorted(X[0])
    n = len(X)
    mu = {k: sum(r[k] for r in X) / n for k in keys}
    sd = {k: (math.sqrt(sum((r[k] - mu[k]) ** 2 for r in X) / n) or 1.0) for k in keys}
    Z = [[(r[k] - mu[k]) / sd[k] for k in keys] for r in X]
    ym = sum(y) / n
    A = [[sum(z[i] * z[j] for z in Z) + (alpha if i == j else 0.0) for j in range(len(keys))] for i in range(len(keys))]
    bvec = [sum(z[i] * (yy - ym) for z, yy in zip(Z, y)) for i in range(len(keys))]
    w = _solve(A, bvec)
    return {"keys": keys, "mu": mu, "sd": sd, "w": dict(zip(keys, w)), "b": ym}


def ridge_predict(m, x):
    return m["b"] + sum(m["w"][k] * ((x.get(k, m["mu"][k]) - m["mu"][k]) / m["sd"][k]) for k in m["keys"])


SW_PLAN = {"stop_pct": 12.0, "partial_tp_pct": 10.0, "partial_frac": 1.0, "activation_pct": 10.0, "trail_pct": 10.0,
           "time_stop_minutes": 45}


def register_lab_variants():
    """Add the round-5 candidates to the shadow lab (idempotent)."""
    from . import shadowlab
    shadowlab.VARIANTS.setdefault("ml_gate", {"require": lambda d: d.get("ml_ok") is not False, "flag": "ml_gate"})
    shadowlab.VARIANTS.setdefault("chase_cap_40", {"require": lambda d: not d.get("chase"), "flag": "chase_cap"})
    shadowlab.VARIANTS.setdefault("gt_young", {"require": lambda d: not d.get("gt_old"), "flag": "gt_young"})
    shadowlab.VARIANTS.setdefault("second_wave", {"only_tagged": True})


class R5:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("r5") or {})}
        self.flags = {k: False for k in FLAGS}
        self.flags.update({k: bool(v) for k, v in (self.db.get_meta("r5_flags") or {}).items() if k in FLAGS})
        # TRADE MORE (Jack Dec 9 9:42 AM CT: "we are missing opportunities"): gates whose own evidence shows no gain stay off.
        # ml_gate's walk-forward was -4.74% -> -4.75%/trade on gated trades (no gain) yet it was skipping ~1 in 3 candidates.
        for k in self.cfg.get("never_on") or ():
            if k in self.flags:
                self.flags[k] = False
        self.state = self.db.get_meta("r5_state") or {"evaluations": []}
        self.trig = {"rt_exits": {}, "rt_flow": {}, "rt_flow_early": {}}   # rule -> trade_id -> first trigger (persisted: deploys are frequent)
        for k, v in (self.db.get_meta("r5_trig") or {}).items():
            if k in self.trig and isinstance(v, dict):
                self.trig[k].update(v)
        self.cov = collections.Counter()
        self.anchor, self.devs = {}, collections.deque(maxlen=500)
        self.last_live = {}   # trade id -> (live price, swap time) of the previous distinct swap (high confirmation)
        self.swap_ts = {}
        self.model, self.model_n, self.model_thr = None, 0, None
        self.hist = {}     # mint -> deque[(ts, price)] for second_wave
        self.sw_picks = []  # live second_wave candidates from the last scan: [(tok, signal)]
        self.hl = {}        # higher-low watch: mint -> {pre, hi, low, t0}
        self.hl_picks = []
        self._eval_round = None
        self._stop = threading.Event()
        self.lock = threading.RLock()
        register_lab_variants()

    # ---------------------------------------------------------------- flags
    def set_flag(self, name, on):
        self.flags[name] = bool(on)
        self.db.set_meta("r5_flags", self.flags)

    # ---------------------------------------------------------------- entry side
    def _ensure_model(self):
        try:
            rows = [t for t in self.db.trades("status='closed'", order="opened_at ASC", limit=5000)
                    if (t.get("strategy") or "pump") == "pump" and t.get("pnl_pct") is not None]
        except Exception:
            return
        if len(rows) < self.cfg["ml_min_trades"] or (self.model is not None and len(rows) - self.model_n < 30):
            return
        X = [model_x(from_trade(t)) for t in rows]
        y = [max(min(float(t["pnl_pct"]), 100.0), -60.0) for t in rows]
        m = fit_ridge(X, y, self.cfg["ml_alpha"])
        p = sorted(ridge_predict(m, x) for x in X)
        self.model, self.model_n = m, len(rows)
        self.model_thr = p[int(len(p) * self.cfg["ml_skip_q"])]

    def annotate(self, tok, d):
        """Add narrative / model / chase info to a brain decision (before the shadow lab sees it)."""
        if not d:
            return d
        try:
            if time.time() - getattr(self, "_model_try", 0) > 600:
                self._model_try = time.time()
                self._ensure_model()
            ns = narratives(tok.get("symbol"), tok.get("name"))
            extra = {"narrative": ",".join(ns) or None, "chase": (tok.get("chg_5m") or 0) >= self.cfg["chase_cap_pct"],
                     "gt_old": d.get("playbook") == "graduated_trend" and (tok.get("pair_age_min") or 0) >= self.cfg["gt_max_age_min"]}
            if self.model is not None:
                pred = ridge_predict(self.model, model_x(from_tok(tok)))
                extra.update(ml_pred=round(pred, 2), ml_ok=pred >= self.model_thr)
            return {**d, **extra}
        except Exception as e:
            log.warning("r5 annotate failed: %s", e)
            return d

    def entry_block(self, d):
        """Live gates, only for switched-on flags. Returns a reject reason or None."""
        if self.flags.get("ml_gate") and d.get("ml_ok") is False:
            return f"entry model: predicted {d.get('ml_pred'):+.1f}% is in the bottom quarter (r5 ml_gate)"
        if self.flags.get("gt_young") and d.get("gt_old"):
            return f"graduated_trend on a pair older than {self.cfg['gt_max_age_min'] / 60:.0f}h (r5 gt_young: 65 such trades, 12% wins)"
        if self.flags.get("chase_cap") and d.get("chase"):
            return f"vertical spike: 5m change >= {self.cfg['chase_cap_pct']:.0f}% (r5 chase_cap)"
        return None

    @staticmethod
    def trade_tags(d):
        return {"narrative": (d or {}).get("narrative"), "ml_pred": (d or {}).get("ml_pred")}

    # ---------------------------------------------------------------- second wave (shadow lab only)
    def hl_scan(self, toks, held, now):
        """Higher-low entry tag: pop -> pullback that holds above the pre-pop price -> first bounce."""
        c = self.cfg
        if not c.get("hl_live"):
            return []
        picks = []
        for m in [k for k, w in self.hl.items() if now - w["t0"] > c["hl_window_min"] * 60]:
            self.hl.pop(m, None)
        for m, tok in toks.items():
            px = tok.get("price_usd")
            if not px or tok.get("stage") != "graduated":
                continue
            w = self.hl.get(m)
            if w is None:
                if ((tok.get("chg_5m") or 0) >= c["hl_pop_pct"] and (tok.get("liq_usd") or 0) >= c["hl_min_liq"]
                        and (tok.get("pair_age_min") or 0) >= c["hl_min_age_min"]):
                    self.hl[m] = {"pre": px / (1 + tok["chg_5m"] / 100), "hi": px, "low": None, "t0": now}
                continue
            if px <= w["pre"]:                                   # pullback broke the pre-pop price: no higher low
                self.hl.pop(m, None)
                continue
            if w["low"] is None:
                w["hi"] = max(w["hi"], px)
                if px <= w["hi"] * (1 - c["hl_pullback_pct"] / 100):
                    w["low"] = px
                continue
            if px < w["low"]:
                w["low"] = px
                continue
            if px >= w["low"] * (1 + c["hl_bounce_pct"] / 100):
                self.hl.pop(m, None)
                if m not in held and len(picks) < c["hl_per_scan"]:
                    picks.append((tok, {"strength": 50.0, "source": "higher_low",
                                        "text": f"higher low: pop high {w['hi']:.4g}, pulled back to {w['low']:.4g} "
                                                f"({(w['low'] / w['hi'] - 1) * 100:+.0f}%) above the pre-pop {w['pre']:.4g}, "
                                                f"bounced to {px:.4g}"}))
        return picks

    def on_scan(self, toks):
        now = time.time()
        lab = getattr(self.desk, "lab", None)
        held = {t["mint"] for t in self.desk.book.open.values()}
        sent = 0
        self.sw_picks = []
        self.hl_picks = self.hl_scan(toks, held, now)
        for m, tok in toks.items():
            px = tok.get("price_usd")
            if not px:
                continue
            h = self.hist.setdefault(m, collections.deque(maxlen=150))
            h.append((now, px))
            while h and now - h[0][0] > 3600:
                h.popleft()
            if lab is None or sent >= self.cfg["sw_max_per_scan"] or m in held or len(lab.active) >= self.cfg["sw_lab_room"]:
                continue
            c = self.cfg
            if len(h) < c["sw_min_hist"] or (tok.get("pair_age_min") or 0) < c["sw_min_age_min"] or (tok.get("vol_5m") or 0) < c["sw_min_vol5"]:
                continue
            dd = (px / max(p for _, p in h) - 1) * 100
            bsp = math.log(((tok.get("buys_5m") or 0) + 1) / ((tok.get("sells_5m") or 0) + 1))
            if (c["sw_live"] and m not in held and len(self.sw_picks) < c["sw_live_per_scan"] and c["sw_dd_lo"] <= dd <= c["sw_dd_hi"]
                    and bsp > c["sw_live_min_bsp"] and (tok.get("vol_5m") or 0) <= c["sw_live_max_vol5"]):
                self.sw_picks.append((tok, {"strength": 50.0, "source": "second_wave", "playbook": "second_wave",
                                            "text": f"{dd:+.0f}% off the 1h high, buyers back (bsp {bsp:.2f}), 5m vol "
                                                    f"${tok.get('vol_5m') or 0:,.0f}"}))
            if c["sw_dd_lo"] <= dd <= c["sw_dd_hi"] and bsp >= c["sw_min_bsp"]:
                d = {"pre_gate": "enter", "playbook": "second_wave", "plan": dict(SW_PLAN), "bsp": bsp,
                     "inputs": {"stage": tok.get("stage")}, "only": ["second_wave"]}
                try:
                    if lab.observe(tok, d):
                        sent += 1
                except Exception as e:
                    log.warning("second_wave observe failed: %s", e)
        if len(self.hist) > 3000:
            for m in [m for m, h in self.hist.items() if not h or now - h[-1][0] > 3600]:
                self.hist.pop(m, None)

    # ---------------------------------------------------------------- real-time exits
    def promote_now(self):
        """One time (round-6 fix, Dec 8): switch on the real-time exits mid-round instead of waiting for a round start,
        when their shadow comparison is at least directionally better (avg and newer half > 0). Evidence at the fix:
        rt_exits n=80, +0.24 pts/trade (newer half +0.09; rt -11.35% vs actual -11.59%); rt_flow n=48, +2.45 pts/trade
        (newer half +1.30; -14.45% vs -16.91%). Same learner revert watch as a round-start switch-on."""
        done = self.db.get_meta("r5_promote_now") or {}
        if done.get("done"):
            return []
        ev = {k: self.rt_evidence(k) for k in ("rt_exits", "rt_flow")}
        learner = getattr(self.desk, "learner", None)
        trades = learner.closed_pump() if learner is not None else []
        base = sum(t["pnl_pct"] for t in trades[-30:]) / len(trades[-30:]) if trades else 0.0
        on = []
        for name, e in ev.items():
            if self.flags.get(name) or not e["n"] or (e["avg_gain_pct"] or 0) <= 0 or (e["newer_half_gain_pct"] or 0) <= 0:
                continue
            self.set_flag(name, True)
            on.append(name)
            if learner is not None:
                learner._pending("r5_flag", name, False, True, len(trades), base)
                learner._decide("r5_flag", "adopt", f"switched on {name} now (real-time on-chain price, 1 s): shadow "
                                f"n={e['n']}, {e['avg_gain_pct']:+.2f} pts/trade vs the DexScreener exit (newer half "
                                f"{e['newer_half_gain_pct']:+.2f})", {"key": name})
        self.db.set_meta("r5_promote_now", {"done": True, "ts": clock.iso(), "enabled": on, "evidence": ev})
        try:
            if learner is not None:
                self.desk.tuner._save()
        except Exception:
            pass
        log.info("r5 promote_now: enabled %s (evidence %s)", on or "none", ev)
        return on

    def start(self):
        try:
            self.promote_now()
        except Exception:
            log.exception("r5 promote_now failed")
        if self.cfg["enabled"]:
            self._running = True
            threading.Thread(target=self._run, name="r5-rt", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
                ai = getattr(self.desk, "aitrader", None)
                if ai is not None:   # AI positions get the same 1 s rug-dump exit (Grok #8 Dec 9 23:24Z)
                    try:
                        ai.rug_watch()
                    except Exception:
                        log.exception("ai rug watch failed")
                    try:   # first green + runner trail on the live tick (Jack Dec 9 7:39 PM CT "quit losing green")
                        ai.green_watch()
                    except Exception:
                        log.exception("ai green watch failed")
                if self._eval_round is not None:
                    rnd, self._eval_round = self._eval_round, None
                    self.evaluate_round(rnd)
            except Exception:
                log.exception("r5 tick failed")
            self._stop.wait(self.cfg["rt_interval_s"])

    @staticmethod
    def _pct_at(t, px):
        fill = px * (1 - (t.get("slippage_pct") or 0) / 100)
        proceeds = (t.get("qty") or 0) * fill
        fee = proceeds * (t.get("fee_pct") or 0) / 100 + (t.get("fixed_fee_usd") or 0)
        size = t.get("size_usd") or 0
        pnl = (t.get("realized_usd") or 0) + proceeds - fee - size - (t.get("entry_fee") or 0)
        return round(pnl / size * 100, 2) if size else None

    def _price_rule(self, t, px, minutes_open):
        c = dict(t)     # same stop / trail logic as the mark loop, on a copy (the live position is not touched)
        reason, _ = strategy.check_exit(c, px, minutes_open, self.desk.cfg)
        if reason and (reason.startswith("stop loss") or reason.startswith("trailing stop") or reason.startswith("profit lock")):
            return reason.split(" - ")[0]
        tp, frac = t.get("partial_tp_pct"), t.get("partial_frac")
        if tp and frac and frac >= 0.999 and not t.get("partial_taken") and px >= t["entry_ref"] * (1 + tp / 100):
            return f"scalp take-profit (+{tp:.0f}% target hit, sold all)"
        rtp = t.get("runner_tp_pct")
        if rtp and t.get("partial_taken") and px >= t["entry_ref"] * (1 + rtp / 100):
            return f"runner target (+{rtp:.0f}% hit)"
        return None

    def _flow_rule(self, t, flow, px, now, dd_pct=None):
        c = self.cfg
        if t.get("deep_hold"):   # deep hold rides sell-offs; only a rug-size dump (or the thesis exits) closes it
            liq = t.get("last_liq") or t.get("liq_at_entry")
            cut = now - c["flow_window_s"]
            try:   # #98: only selling AFTER our fill counts (Whopper/Delfiance closed 1-2 s after entry on the dump we bought)
                cut = max(cut, clock.parse(t["opened_at"]).timestamp())
            except Exception:
                pass
            sold = sum(x[2] for x in flow if x[0] >= cut and not x[1])
            bought = sum(x[2] for x in flow if x[0] >= cut and x[1])
            # GROSS selling decides (Grok #8 Dec 9, after #134 was reverted): Cupsey looked like a false rug (-1%, 894 buyers
            # vs 187 sellers) but went -78% in 6 min and -99% (pool $26.8k -> $1.5k). Of 16 rug-dump closes, a price/drain
            # gate would have held all 9 that fell 26-99% and still sold the 3 that rebounded. A flat price under heavy
            # selling is the dev distributing into small buyers. Net SOL is logged in the reason for the day-end grade.
            ratio = sold / (liq / 1000) if liq else 0.0
            if ratio < c["rug_pool_ratio"]:
                return None
            return f"rug dump ({sold:.1f} SOL sold vs {bought:.1f} bought in {c['flow_window_s']}s = {ratio:.2f} SOL per " \
                   f"$1k pool, {(px / t['entry_ref'] - 1) * 100:+.0f}%)"
        dd = c["flow_dd_pct"] if dd_pct is None else dd_pct
        if t.get("trade_style") == "core_hold" and dd_pct is None:   # a core rides normal dips; only a deep dump exits
            dd = max(dd, 18.0)
        if t.get("trail_armed") or px > t["entry_ref"] * (1 - dd / 100):
            return None
        cut = now - c["flow_window_s"]
        buy = sum(s for ts, b, s, _ in flow if ts >= cut and b)
        sell = sum(s for ts, b, s, _ in flow if ts >= cut and not b)
        if sell >= c["flow_min_sol"] and sell >= c["flow_ratio"] * max(buy, 0.01):
            return f"sell flow ({sell:.1f} SOL sold vs {buy:.1f} bought in {c['flow_window_s']}s, {(px / t['entry_ref'] - 1) * 100:+.0f}%)"
        return None

    def live_price(self, t, now=None):
        """(usd_price, flow) from the on-chain stream, or (None, why)."""
        sm = getattr(self.desk, "smart", None)
        if sm is None or not getattr(sm, "sol_usd", None):
            return None, "no stream"
        now = now or time.time()
        lock = getattr(sm, "lock", None)
        with (lock if lock is not None else threading.RLock()):
            st = sm.led.mints.get(t["mint"])
            if not st or not st.get("px"):
                return None, "unseen"
            if now - (st.get("last") or 0) > self.cfg["rt_fresh_s"]:
                return None, "stale"
            px, flow = st["px"] * sm.sol_usd, list(st.get("flow") or ())
            self.swap_ts[t["id"]] = st.get("last")   # which swap this price came from (high confirmation)
        ref = t.get("last_mark") or t.get("entry_ref")
        # per-trade anchor: median of (DexScreener mark / stream price) over this trade's samples, so a biased SOL/USD
        # estimate or a pool-specific price unit cannot shift the stop; the median keeps one stale mark from moving it
        anc = self.anchor.setdefault(t["id"], collections.deque(maxlen=60))
        raw = px
        if len(anc) >= 3:   # anchor from earlier samples only (a stale mark during a live drop must not move it)
            px = raw * sorted(anc)[len(anc) // 2]
        try:   # learn only right after a mark refresh (Grok, #8): a stale entry mark would freeze a biased offset
            mark_age = now - clock.parse(t["last_mark_at"]).timestamp() if t.get("last_mark_at") else None
        except Exception:
            mark_age = None
        fresh = mark_age is not None and mark_age <= self.cfg["rt_anchor_fresh_s"]
        if ref and raw and fresh and len(anc) < self.cfg["rt_anchor_n"]:
            # learn the offset only from the first samples near entry, then freeze it (Grok, Dec 8: during a run the
            # DexScreener mark is up to ~30 s stale, so mark/live ratios learned mid-run pulled the anchored live price
            # 3-6% under the truth and under-raised the trail; the SOL/USD offset does not change mid-trade)
            r = ref / raw
            if 0.5 <= r <= 2.0:   # a SOL/USD offset is learned; a wrong pool mapping (far off) is not; median rejects outliers
                anc.append(r)
        # once the anchor is set the pool mapping is verified, so a run of > +50% between two ~30 s marks is real: allow
        # up to +200% vs the stale mark so the ticks that set the high still raise the trail (Grok, Dec 8: WELPBOY shape).
        # The downside band stays as is.
        up = self.cfg["rt_max_up_anchored"] if len(anc) >= 3 else self.cfg["rt_max_dev"]
        if ref and not (1 - self.cfg["rt_max_dev"] <= px / ref <= 1 + up):
            return None, "mismatch"
        self.devs.append(round(px / ref - 1, 3) if ref else 0.0)
        return px, flow

    def tick(self, now=None):
        now = now or time.time()
        book = self.desk.book
        open_ids = set()
        for t in list(book.open.values()):
            try:   # one bad trade row must never stop live exits for every other open trade (Snowflake, Dec 8)
                self._tick_one(t, now, book, open_ids)
            except Exception:
                log.exception("r5 tick failed for %s", t.get("symbol"))
        for tid in [k for k in self.anchor if k not in open_ids]:
            self.anchor.pop(tid, None)
        for tid in [k for k in self.last_live if k not in open_ids]:
            self.last_live.pop(tid, None)
            self.swap_ts.pop(tid, None)
        done = False
        for rule, d in self.trig.items():
            for tid in [k for k in d if k not in open_ids]:
                tr = d.pop(tid)
                done = True
                try:
                    row = self.db.one("SELECT pnl_pct, exit_reason, status FROM trades WHERE id=?", (tid,))
                    row = dict(row) if row else None
                except Exception:
                    row = None
                if not row or row.get("status") != "closed" or row.get("pnl_pct") is None or tr["rt_pct"] is None:
                    continue
                self.db.insert("r5_rt", {"ts": clock.iso(), "trade_id": tid, "symbol": tr["symbol"], "stage": tr["stage"],
                                         "rule": rule, "reason": tr["reason"], "at_min": tr["at_min"], "rt_pct": tr["rt_pct"],
                                         "actual_pct": row["pnl_pct"], "actual_reason": (row.get("exit_reason") or "")[:80]})
        if done:
            self._save_trig()

    def _pullback_shadow(self, t, px, flow, mins, now):
        """PULLBACK ENTRY, SHADOW (Grok #8, Dec 8 night). Instead of buying the signal tick, wait for a >= dip_pct dip from
        the post-signal high, then a higher low that holds hold_s with 30 s flow >= min_ratio and >= min_buyers buyers;
        if no pullback within window_min but flow still holds, take it at window_min (a real runner). Records the price it
        would have paid (t["pullback"]) for the Dec 9 grade vs our actual fill; never trades."""
        c = {"dip_pct": 5.0, "hold_s": 15.0, "min_ratio": 1.3, "min_buyers": 30, "window_min": 3.0, **(self.cfg.get("pullback") or {})}
        pb = t.get("pullback")
        if not isinstance(pb, dict):
            pb = t["pullback"] = {"hi": t.get("fill_price") or t["entry_ref"]}
        if pb.get("px") or pb.get("miss") or mins > c["window_min"] + 0.5:
            return
        pb["hi"] = max(pb["hi"], px)
        cut = now - 30
        b = sum(x[2] for x in flow if x[0] >= cut and x[1])
        s_ = sum(x[2] for x in flow if x[0] >= cut and not x[1])
        nb = len({x[3] for x in flow if x[0] >= cut and x[1]})
        flow_ok = b >= c["min_ratio"] * max(s_, 0.01) and nb >= c["min_buyers"]
        if px <= pb["hi"] * (1 - c["dip_pct"] / 100):
            if pb.get("lo") is None or px < pb["lo"]:
                pb["lo"], pb["lo_ts"] = px, now
        elif pb.get("lo") is not None and px > pb["lo"] and now - pb["lo_ts"] >= c["hold_s"] and flow_ok:
            pb.update(px=px, at_min=round(mins, 2), how="pullback")
        if not pb.get("px") and mins >= c["window_min"]:
            if flow_ok and pb.get("lo") is None:
                pb.update(px=px, at_min=round(mins, 2), how="runner")
            else:
                pb["miss"] = True
        if pb.get("px"):
            f = t.get("fill_price") or t["entry_ref"]
            pb["vs_fill_pct"] = round((pb["px"] / f - 1) * 100, 2)

    def _tick_one(self, t, now, book, open_ids):
        if (t.get("strategy") or "pump") != "pump" or not t.get("entry_ref"):
            return
        open_ids.add(t["id"])
        px, flow = self.live_price(t, now)
        rc = t.get("rt_cov")   # per-trade live-price coverage (Grok, Dec 8: grade locks/stops by coverage)
        if not isinstance(rc, dict):   # a trade reloaded from the db carries rt_cov None: this crashed every tick (Snowflake, Dec 8)
            rc = t["rt_cov"] = {}
        if px is None:
            self.cov[flow] += 1
            rc[flow] = rc.get(flow, 0) + 1
            return
        self.cov["live"] += 1
        rc["live"] = rc.get("live", 0) + 1
        mins = clock.minutes_since(t["opened_at"])
        try:
            self._pullback_shadow(t, px, flow, mins, now)
        except Exception:
            log.exception("pullback shadow failed")
        # a new high must hold for two live ticks (SHITCAT 13:55 CT: one +68% tick 3 s after entry raised the core lock to
        # +20%, the next normal tick "broke" it and closed the trade at -7.6% in 11 s). The confirmed high is the lower of
        # this tick and the previous one, so a one-tick spike never moves the stop; a real run lags by one tick (~1 s).
        # Grok (#8): the stream price only changes on a swap and stays fresh 15 s, so a lone bad print is re-read on every
        # 1 s tick; confirm only against an EARLIER swap, never the same print read twice.
        cur_ts = self.swap_ts.get(t["id"])
        prev = self.last_live.get(t["id"])
        conf = None
        if prev is None or prev[1] != cur_ts:
            if prev is not None:
                conf = min(px, prev[0])
            self.last_live[t["id"]] = (px, cur_ts)
        if conf and conf > (t.get("high_water") or t["entry_ref"]):
            px_hi, px = px, conf
            # live highs move the REAL position (Dec 8 10:20 AM CT, un-gated 11:15 AM CT: it sat behind the rt_exits
            # flag, which is off, so it never ran live): before, the trail / profit locks only saw the
            # 25-30 s DexScreener marks, so a spike and dump between two marks never raised the stop
            # (ONEGIF MFE +112% -> +38%, EOM +49% -> +15%, MIM +21% -> -0.3%).
            with book.lock:
                if t["id"] in book.open:
                    strategy.update_marks(t, px)
            try:   # Grok's exit tells, shadow (Dec 8): snapshot the flow at each new high
                if isinstance(flow, list):
                    from . import exittells
                    sm = getattr(self.desk, "smart", None)
                    st_ = sm.led.mints.get(t["mint"]) if sm is not None else None
                    exittells.on_high(t, flow, self._pct_at(t, px) or 0.0, now,
                                      watch=(st_ or {}).get("watch"), crowd=list(((st_ or {}).get("crowd") or {}).get("new") or ()))
            except Exception:
                log.exception("exit tells failed")
            px = px_hi
        if conf:
            try:
                spike_half(self.desk, t, conf)
            except Exception:
                log.exception("spike half failed")
        # shadow only (Dec 8): the same sell-flow rule at a smaller drawdown. Live sell-flow exits fire after ~-9% and
        # close at -16..-22% net; record what selling at the first heavy sell flow (-3%) would have paid, graded on close.
        early = self._flow_rule(t, flow, px, now, dd_pct=self.cfg["early_flow_dd_pct"])
        if early and t["id"] not in self.trig["rt_flow_early"]:
            self.trig["rt_flow_early"][t["id"]] = {"reason": early, "at_min": round(mins, 2), "px": px,
                                                   "rt_pct": self._pct_at(t, px), "symbol": t.get("symbol"),
                                                   "stage": t.get("stage")}
            self._save_trig()
        for rule, reason in (("rt_exits", self._price_rule(t, px, mins)), ("rt_flow", self._flow_rule(t, flow, px, now))):
            if not reason:
                continue
            # a profit lock / trail hit while the trade is green closes at the live price whatever the flag: the
            # lock was raised by live highs, so waiting 25-30 s for the next mark gives the gain back. Stop-loss
            # closes stay behind rt_exits and its evidence.
            # Dec 8 1 PM CT (Grok: 7 lock exits ran +16% avg MFE and paid +0.2%, 4 gapped through the +5% lock): a lock or
            # trail hit closes at the live price even when the tick already gapped under the fill -- the next 25-30 s
            # mark is never better than the live price at the moment the lock broke.
            lock_hit = rule == "rt_exits" and (reason.startswith("profit lock") or reason.startswith("trailing stop"))
            if rule == "rt_flow":
                # Grok's instant-rug tell, SHADOW (Dec 8): SOL sold in the flow window per $1k of pool. JACKPOTCAT 1.21
                # (rugged), STC 3.26; recoveries 0.05-0.80. Candidate: >= 1.0 -> cut instantly. Graded Dec 9.
                try:
                    liq = t.get("last_liq") or t.get("liq_at_entry")
                    cut = now - self.cfg["flow_window_s"]
                    sold = sum(x[2] for x in flow if x[0] >= cut and not x[1])
                    if liq:
                        t["sf_pool_ratio"] = max(t.get("sf_pool_ratio") or 0.0, round(sold / (liq / 1000), 3))
                except Exception:
                    pass
            if rule == "rt_flow" and mins < self.cfg["flow_grace_min"] and (t.get("sf_pool_ratio") or 0) < self.cfg["rug_pool_ratio"] \
                    and (not t.get("stop") or px > t["stop"]):
                # SHAKEOUT GRACE (Dec 8 2 PM CT, Jack: "why do you keep jumping in and out so fast"). In the first 3 min a
                # 20 s burst of 0.5+ SOL selling at -6% closed the trade: 13 sell-flow exits today, 11 traded 12-73% above
                # our exit within 30 min (GRINDOOR +73, HOE +73/+69, NOTHING +66); the 2 that died (JACKPOTCAT, STC) had
                # sold-SOL per $1k pool >= 1.2. So early on only a rug-size dump (sf_pool_ratio >= 1.0) or the real stop
                # closes; normal shakeouts are held. Graded at day end by flow_grace trades vs POST_EXIT.
                t["flow_grace"] = (t.get("flow_grace") or 0) + 1
                if t["flow_grace"] == 1:
                    log.info("GRACE %s: held through early sell flow (%s, pool ratio %.2f)", t.get("symbol"), reason,
                             t.get("sf_pool_ratio") or 0)
                continue
            if rule == "rt_flow" and self.cfg.get("flow_conviction", True) and hasattr(self.desk, "hold_check") \
                    and not t.get("deep_hold"):
                # CONVICTION before a sell-flow exit (Dec 8 12:30 PM CT, Jack: "where is the conviction?"). Sell flow
                # used to close in seconds with no hold check: NOTHING 4 s -21%, then the dip recovered and we rebought
                # higher; 5 of 7 sell-flow exits with 30-min follow-up traded above our exit (GRINDOOR +64%, Lucy +17%).
                # Same reason-to-hold as the -12 stop: runner + pool intact + 4 of 5 evidence -> hold, -25% floor.
                try:
                    hold, note = self.desk.hold_check(t, None, px)
                except Exception:
                    log.exception("flow hold check failed")
                    hold, note = False, ""
                if hold:
                    t["flow_held"] = (t.get("flow_held") or 0) + 1
                    if t["flow_held"] == 1:
                        log.info("HOLD %s through sell flow (%s): %s", t.get("symbol"), reason, note)
                    continue
            if self.flags.get(rule) or lock_hit:
                with book.lock:
                    if t["id"] in book.open:
                        strategy.update_marks(t, px)
                        self.desk.executor.close(t, px, f"{reason} [real-time price]")
                        log.info("r5 %s closed %s at real-time price: %s", rule, t.get("symbol"), reason)
                break
            if t["id"] not in self.trig[rule]:
                self.trig[rule][t["id"]] = {"reason": reason, "at_min": round(mins, 2), "px": px,
                                            "rt_pct": self._pct_at(t, px), "symbol": t.get("symbol"), "stage": t.get("stage")}
                self._save_trig()

    def _save_trig(self):
        try:
            self.db.set_meta("r5_trig", self.trig)
        except Exception as e:
            log.warning("r5 trigger save failed: %s", e)

    # ---------------------------------------------------------------- evidence + round-start switch-on
    def rt_evidence(self, rule):
        rows = [dict(r) for r in self.db.query("SELECT rt_pct, actual_pct, ts FROM r5_rt WHERE rule=? ORDER BY id ASC", (rule,))]
        n = len(rows)
        gains = [r["rt_pct"] - r["actual_pct"] for r in rows]
        newer = gains[n // 2:]
        g = sum(gains) / n if n else None
        ok = n >= self.cfg["rt_min_n"] and g is not None and g >= self.cfg["rt_min_gain_pct"] and newer and sum(newer) / len(newer) > 0
        return {"n": n, "avg_gain_pct": round(g, 2) if g is not None else None,
                "newer_half_gain_pct": round(sum(newer) / len(newer), 2) if newer else None,
                "rt_avg_pct": round(sum(r["rt_pct"] for r in rows) / n, 2) if n else None,
                "actual_avg_pct": round(sum(r["actual_pct"] for r in rows) / n, 2) if n else None, "ok": bool(ok)}

    def lab_evidence(self, variant):
        lab = getattr(self.desk, "lab", None)
        if lab is None:
            return {"ok": False, "why": "no lab"}
        rep = lab.report()
        s = rep["variants"].get(variant) or {}
        return {"trades": s.get("trades"), "usd_per_obs": s.get("usd_per_obs"), "avg_pct": s.get("avg_pct"),
                "current_usd_per_obs": (rep["variants"].get("current") or {}).get("usd_per_obs"),
                "ok": variant in rep["promotable"]}

    # replay / held-out results that were positive in both chronological halves (static: computed from the trade history)
    REPLAY_OK = {"gt_young": {"n_skipped": 65, "older_half_skipped_avg_pct": -3.39, "newer_half_skipped_avg_pct": -5.40,
                              "usd_saved": 10.11, "ok": True}}

    def evidence(self):
        return {"rt_exits": self.rt_evidence("rt_exits"), "rt_flow": self.rt_evidence("rt_flow"),
                "rt_flow_early": self.rt_evidence("rt_flow_early"),
                "ml_gate": self.lab_evidence("ml_gate"), "chase_cap": self.lab_evidence("chase_cap_40"),
                "gt_young": dict(self.REPLAY_OK["gt_young"], lab=self.lab_evidence("gt_young"))}

    def on_round_start(self, rnd):
        """Hooked from rounds.end_round (book lock held) -> evaluated on the r5 thread right after."""
        if getattr(self, "_running", False) and not self._stop.is_set():
            self._eval_round = rnd
        else:
            self.evaluate_round(rnd)

    def evaluate_round(self, rnd):
        with self.lock:
            if self.state.get("last_round") == rnd:
                return None
            ev = self.evidence()
            learner = getattr(self.desk, "learner", None)
            trades = learner.closed_pump() if learner is not None else []
            base = sum(t["pnl_pct"] for t in trades[-30:]) / len(trades[-30:]) if trades else 0.0
            enabled = []
            for name in FLAGS:
                if ev[name]["ok"] and not self.flags.get(name) and name not in (self.cfg.get("never_on") or ()):
                    self.set_flag(name, True)
                    enabled.append(name)
                    if learner is not None:
                        learner._pending("r5_flag", name, False, True, len(trades), base)
                        learner._decide("r5_flag", "adopt", f"round {rnd} start: switched on {name} "
                                        f"(evidence {json.dumps(ev[name], default=str)})", {"key": name})
            rec = {"round": rnd, "ts": clock.iso(), "enabled": enabled, "flags": dict(self.flags), "evidence": ev}
            self.state["last_round"] = rnd
            self.state["evaluations"] = (self.state.get("evaluations") or [])[-9:] + [rec]
            self.db.set_meta("r5_state", self.state)
            if learner is not None:
                if not enabled:
                    learner._decide("r5_flag", "keep", f"round {rnd} start: no round-5 upgrade had positive evidence yet "
                                    f"(all stay in shadow)", {"evidence": ev}, notify=False)
                try:
                    self.desk.tuner._save()
                except Exception:
                    pass
            try:
                self.desk.audit.append("LEARNER", "R5_ROUND_START", None, rec)
            except Exception:
                pass
            log.info("r5 round %s start: enabled %s; flags %s", rnd, enabled or "none", self.flags)
            return rec

    # ---------------------------------------------------------------- reporting
    def narrative_stats(self):
        rows = self.db.query("SELECT narrative, pnl_pct FROM trades WHERE status='closed' AND narrative IS NOT NULL")
        agg = {}
        for r in rows:
            for k in (r["narrative"] or "").split(","):
                a = agg.setdefault(k, [0, 0, 0.0])
                a[0] += 1
                a[1] += 1 if (r["pnl_pct"] or 0) > 0 else 0
                a[2] += r["pnl_pct"] or 0
        return {k: {"n": a[0], "win_rate": round(100 * a[1] / a[0], 1), "avg_pct": round(a[2] / a[0], 2)} for k, a in agg.items()}

    def summary(self):
        out = {"flags": dict(self.flags), "replay_evidence": REPLAY, "rt_coverage": dict(self.cov),
               "rt_open_triggers": {k: len(v) for k, v in self.trig.items()},
               "rt_vs_mark_median_dev": sorted(self.devs)[len(self.devs) // 2] if self.devs else None,
               "rt_vs_mark_dev_p10_p50_p90": ([sorted(self.devs)[int(len(self.devs) * q)] for q in (0.1, 0.5, 0.9)]
                                              if self.devs else None),
               "model": {"trained_on": self.model_n, "skip_below_pct": round(self.model_thr, 2) if self.model_thr is not None else None},
               "last_evaluation": (self.state.get("evaluations") or [None])[-1],
               "rule": "switched on at a round start only when its evidence is positive; learner revert watch (r5_flag)"}
        for k, fn in (("evidence", self.evidence), ("narratives", self.narrative_stats)):
            try:
                out[k] = fn()
            except Exception as e:
                out[k] = {"error": str(e)[:120]}
        return out

    def text(self):
        on = [k for k, v in self.flags.items() if v]
        ev = self.evidence()
        rt = ev["rt_exits"]
        return (f"Round-5 upgrades: on {', '.join(on) or 'none (all shadow)'}; real-time exits {rt['n']} shadow triggers, "
                f"avg {rt['avg_gain_pct'] if rt['avg_gain_pct'] is not None else '-'} pts vs actual; live coverage "
                f"{self.cov.get('live', 0)} checks")


def spike_half(desk, t, px):
    """SELL INTO THE SPIKE (Grok #8, Dec 9 4:22 AM CT): winners spike once and gap back through the trail (trail aimed
    +28.7/+29.4%, filled +8.6/+1.3%). Selling half at the first confirmed +20% beat the actual exits on both halves
    (H1 +$3.61 -> +$9.64, H2 -$5.60 -> -$2.17). The other half keeps its exits. Config spike_half {pct, frac}; off when pct 0."""
    c = (desk.cfg or {}).get("spike_half") or {}
    pct, frac = float(c.get("pct") or 0), float(c.get("frac") or 0.5)
    if t.get("spike_pct"):   # conviction plan sets its own spike sell (desk/plans.py: long hold sells a third at +50)
        pct, frac = float(t["spike_pct"]), float(t.get("spike_frac") or frac)
    if pct <= 0 or t.get("spike_half_taken") or t.get("partial_taken"):
        return False
    if (t.get("partial_frac") or 0) >= 0.999:   # scalps sell everything at their own target
        return False
    if px < t["entry_ref"] * (1 + pct / 100):
        return False
    book = desk.book
    with book.lock:
        if t["id"] not in book.open:
            return False
        t["spike_half_taken"] = 1
        desk.executor.partial(t, px, frac, f"sold {frac:.0%} into the spike (+{pct:.0f}% hit), the rest rides")
    return True

