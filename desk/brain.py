"""Entry brain for the pump.fun strategy (paper only): multi-factor scoring, setup playbooks and a richer decision set.

1. FEATURES: several factors combined, with interactions -- 5m and 1h momentum, the "chase zone" (bonding curve already
   +30..120% in 5m), pullback after a big 1h pump, distance from the recent high (from scan snapshots), buy/sell pressure
   and its interaction with a pullback, volume acceleration, mcap, liquidity (graduated), stage, age, RugCheck soft flags,
   and whether the entry came after a wait/confirmation.
2. MODEL: a linear expected-return model (predicted net % per trade) = ridge regression on closed trades, shrunk toward
   an evidence-based prior. With few trades it stays near the prior; with more it follows the data. Refit every 30
   closed trades by the learner (desk/learner.py) and only adopted if it beats the current model on held-out recent trades.
3. PLAYBOOKS: named setups, each with its own exit plan (stop, trail arm/give-back, time stop, no-follow-through exit,
   partial take-profit, sell-pressure exit): fresh_launch, curve_momentum, curve_dip, post_migration, graduated_trend.
4. DECISIONS: enter (full), enter_small, wait_pullback (setup is at the top: wait for a retrace + bounce), wait_confirm
   (weak score: wait for a fresh higher print with buyers in control), skip (only clear disasters). ~15% of waits/skips
   are explored at minimum size so the model can rediscover setups. Every decision records its reasons (top factors).
RISK still applies all of its caps; the brain can only shrink a trade, defer it or skip it.

Research-based core rules (Dec 7 research pass; sources in the report / docs):
  R1 never buy an extended green move near the local high: 5m change >= 30% AND price within 5% of its 15-minute high
     -> no immediate entry (no exploration either); the setup goes on the waitlist for a pullback + higher-low bounce.
  R2 a pullback entry needs confirmation, not a falling knife: dip >= 12% off the high, but not deeper than 40%, then two
     consecutive higher prints off the low (>= 3% bounce) with buyers >= sellers in the last 5m.
  R3 post-migration: no entry in the first 10 minutes after a coin graduates (migration buy-back pump, then the early-holder
     dump; median coin is -60% ten minutes after graduation) -> wait for a confirmed higher print instead.
  R4 thin crowds: fewer than 50 holders is a red flag (feature); RugCheck concentration rules stay as SKEPTIC hard rejects.
"""
import json, logging, math, random, threading, time

from . import entryread

from . import clock

log = logging.getLogger("desk.brain")

FEATURES = ["bias", "curve", "m5", "chase", "h1", "pullback", "dist_high", "bs", "bs_x_pull", "volacc", "lmcap",
            "lliq", "young", "flags", "confirmed", "few_holders", "fresh_grad",
            "c_avail", "c_above_vwap", "c_reclaim", "c_hl", "c_rg", "c_run3", "c_voltrend"]

# Prior weights (net % per trade per unit of feature), from the first 125 closed trades (Dec 7):
#  - curve coins bought +30..120% in 5m ("chase"): n=40, -25.7%/trade (t=-7.5), held in both halves of the sample
#  - curve mcap < 5k: -20.8%/trade vs -9.3% for the rest (n=41)
#  - age < 3 min: -17.8% vs -11.6%
# Other weights start small; the learner moves them with data.
PRIOR = {"bias": -6.0, "curve": -3.0, "m5": 0.0, "chase": -14.0, "h1": 1.0, "pullback": 4.0, "dist_high": 6.0,
         "bs": 1.0, "bs_x_pull": 4.0, "volacc": 0.5, "lmcap": 4.0, "lliq": 2.0, "young": -4.0, "flags": -2.0,
         "confirmed": 3.0, "few_holders": -6.0, "fresh_grad": -8.0,
         # 1m-candle structure (stage 2, research priors; learner moves them): above VWAP, VWAP reclaim, higher low,
         # reds-then-two-greens confirmation, 3-candle run-up (chasing), volume trend
         "c_avail": 0.0, "c_above_vwap": 2.0, "c_reclaim": 3.0, "c_hl": 3.0, "c_rg": 3.0, "c_run3": -10.0, "c_voltrend": 1.0}

FEATURE_TEXT = {"curve": "bonding-curve coin", "m5": "5m momentum", "chase": "already pumping hard (top of move)",
                "h1": "1h momentum", "pullback": "pulling back after a big 1h pump", "dist_high": "distance below recent high",
                "bs": "buy/sell pressure", "bs_x_pull": "buyers stepping in on the pullback", "volacc": "volume accelerating",
                "lmcap": "market cap", "lliq": "liquidity", "young": "very new coin (<3m)", "flags": "RugCheck warnings",
                "confirmed": "confirmed after waiting", "few_holders": "fewer than 50 holders",
                "fresh_grad": "migrated under 10 minutes ago", "c_above_vwap": "above 30m VWAP",
                "c_reclaim": "reclaimed VWAP", "c_hl": "higher low on 1m candles", "c_rg": "reds then two greens",
                "c_run3": "3-candle run-up", "c_voltrend": "1m volume trend"}

# Exit plans per playbook. vol_fade_frac: exit (before the trail arms, after 5 min) when the rolling 5m volume falls under
# that fraction of the entry-time 5m volume -- "sell when volume dries up" (research pass, Dec 7).
# Exit plans per playbook. Curve plans add a 3-minute no-follow-through exit and a half take-profit at +25%:
# replay on 31 recorded curve paths: -20.0%/trade vs -24.7% baseline (older 60%: -17.9 vs -23.1; newest 40%: -22.9 vs -27.0).
# Wins pass (Dec 7, 263 recorded paths): post_migration / curve_momentum scalps sell EVERYTHING at +10% (partial_frac 1.0)
# instead of half at +25% -- too many went +10-20% green then closed red. Replay R3+R4 (n=138): win rate 25.4% -> 32.6%,
# avg -8.9% -> -6.0%/trade; held-out newest 79: 24.1% -> 31.6%, -8.9% -> -6.0%. post_migration alone (n=30): 40% -> 70% WR,
# -12.3% -> -1.8%. Hold-style trades keep the conviction HOLD plan (a third out at 2x).
SCALP_TP = {"partial_tp_pct": 10, "partial_frac": 1.0}
# RIDE WINNERS (Dec 8 9:05 AM CT, Jack: "focus on learning to win"). 56 trades 7:58-8:55 AM CT: 12 ran +10% or more,
# averaging about +28% at their high but kept about +9% (NI +40% -> +18%, SHT +40% -> +10%), and 3 of them (+13 to +30%)
# still closed red (INFINITE, STICKLIT, LIANG). Old-bot lesson: letting runners run beat early full takes on every replay.
# So: bank HALF at +10%, trail the rest (arms at +15%, 10% off the high), and ratchet the stop once a trade is up so a
# winner cannot turn into a loser: +10% high -> stop at +5%, +20% -> +12%, +35% -> +22% (on the entry reference).
RIDE = {"partial_tp_pct": 10, "partial_frac": 0.5, "activation_pct": 15, "trail_pct": 10,
        "profit_locks": [[15.0, 5.0], [20.0, 12.0], [35.0, 22.0]]}
# Dec 8 2 PM CT (Grok replay, 32 non-core trades, 1-min candles): the +10 -> +5 rung was a breakeven stop that gapped
# through (8 first-rung exits avg -1.6%, 5 of them inside 2 min = Jack's "in and out so fast"); first rung now +15 -> +5:
# -$7.51 -> -$4.48. Same-day tune: [10,5] stays the variant to grade on Dec 9.
# Dec 8 (Claude, old-bot lesson): no "not green in 3-5 min" exit. The old bot (Tookie, Oct 31) tested faster exits on
# never-green trades (sell at -8 to -20% if never +3/5/10%) on 1,617 practice trades and 58 real-path trades: worse on
# every variant, both halves -- dips that recover outnumber the ones that bleed. Exits stay on evidence: live sell flow
# (r5 rt_flow), sell-pressure spike, volume faded, the stop, and the time stop.
PLAYBOOKS = {
    "fresh_launch":    {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 15, "no_green_minutes": None,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 2.5, "vol_fade_frac": 0.3},
    "curve_momentum":  {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 30, "no_green_minutes": None,
                        **SCALP_TP, "sell_spike_ratio": 2.5, "vol_fade_frac": 0.3},
    "curve_dip":       {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 30, "no_green_minutes": None,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 2.5, "vol_fade_frac": 0.3},
    "post_migration":  {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 45, "no_green_minutes": None,
                        **SCALP_TP, "sell_spike_ratio": 3.0, "vol_fade_frac": 0.3},
    "graduated_trend": {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 45, "no_green_minutes": None,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 3.0, "vol_fade_frac": 0.3},
}
# second_wave (Dec 8, Grok + Claude): older coins that already ran, pulled back 15-40% from the 1h high, buyers back.
# Live paper TEST on the in-sample best slice (bsp > 0.62 and 5m volume <= $6,250: n44, +4.76% older / -3.65% newer half);
# rides winners like every playbook (half at +10%, trail the rest). The shadow lab keeps grading the sell-all-at-+10% plan.
PLAYBOOKS["second_wave"] = {"stop_pct": 12, "activation_pct": 15, "trail_pct": 10, "time_stop_minutes": 45,
                            "no_green_minutes": None, "partial_tp_pct": 10, "partial_frac": 0.5, "sell_spike_ratio": 3.0,
                            "vol_fade_frac": 0.3}
for _pb in PLAYBOOKS.values():
    _pb.update(RIDE)
# Grok's Tookie replay (Dec 8 9:35 AM CT, own-pool, by day): on second_wave entries the half-then-trail plan is WORSE than
# all out at +10 (slice -6.34% vs -5.05%, wins 35% vs 48%): the second half gives the +10 back. second_wave sells all at +10.
PLAYBOOKS["second_wave"].update({"partial_frac": 1.0, "activation_pct": 10})

DEFAULTS = {"shadow_weight": 0.5, "enabled": True, "explore_pct": 0.15, "ridge_lambda": 40.0, "clip_lo": -50.0, "clip_hi": 80.0,
            "q_full": 0.65, "q_small": 0.25, "skip_ev_pct": -35.0, "pullback_pct": 12.0, "bounce_pct": 3.0,
            "confirm_up_pct": 3.0, "wait_minutes": 15, "recent_high_minutes": 15, "min_bs_confirm": 1.0,
            "ext_5m_pct": 30.0, "ext_candle_pct": 15.0, "near_high_pct": 5.0,
            "candles": True, "candle_wait_s": 4.0, "candle_calls_per_scan": 4, "max_dip_pct": 40.0, "confirm_ticks": 2, "fresh_grad_minutes": 10,
            # wins pass 2 (Dec 7) entry gates, replay on 258 trades (older/newer halves both improve, see commit):
            #   R5 skip confirmed-pullback entries on bonding-curve coins (21 trades, 24% WR, -18%/trade, -$0.40/trade)
            #   R6 need buyers >= ~1.1x sellers over 5m: log((buys+1)/(sells+1)) >= 0.1 (below that: 92 trades -13%/trade)
            "skip_curve_confirmed": True, "min_bsp_5m": 0.1}


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _num(x, d=0.0):
    try:
        return float(x) if x is not None else d
    except (TypeError, ValueError):
        return d


def features(f):
    """f: dict with stage, chg_5m, chg_1h, mcap, liq, buys_5m, sells_5m, age_min, vol_accel, flags, dist_high, confirmed."""
    curve = 1.0 if f.get("stage") == "bonding_curve" else 0.0
    c5, c1 = _num(f.get("chg_5m")), _num(f.get("chg_1h"))
    b, s = _num(f.get("buys_5m")), _num(f.get("sells_5m"))
    bs = _clip(math.log((b + 1) / (s + 1)), -1.5, 1.5)
    pull = 1.0 if c1 >= 80 and c5 <= 10 else 0.0
    mcap = max(_num(f.get("mcap")), 1.0)
    liq = max(_num(f.get("liq")), 1.0)
    return {"bias": 1.0, "curve": curve, "m5": _clip(c5 / 100, -0.5, 3.0),
            "chase": 1.0 if curve and 30 <= c5 < 120 else 0.0,
            "h1": _clip(math.log1p(max(c1, -90) / 100), -2.3, 2.5), "pullback": pull,
            "dist_high": _clip(_num(f.get("dist_high")), -0.6, 0.0) * -1.0,   # 0 at the high, up to 0.6 when 60% below
            "bs": bs, "bs_x_pull": bs * pull, "volacc": _clip(_num(f.get("vol_accel"), 1.0), 0, 6),
            "lmcap": _clip(math.log10(mcap) - 4.0, -1.5, 2.5),
            "lliq": (0.0 if curve else _clip(math.log10(liq) - 4.5, -1.5, 1.5)),
            "young": 1.0 if _num(f.get("age_min"), 99) < 3 else 0.0,
            "flags": min(3.0, _num(f.get("flags"))), "confirmed": 1.0 if f.get("confirmed") else 0.0,
            "few_holders": 1.0 if f.get("holders") is not None and _num(f.get("holders")) < 50 else 0.0,
            "fresh_grad": 1.0 if not curve and _num(f.get("age_min"), 1e9) < 10 else 0.0,
            **_candle_x(f.get("candles"))}


def _candle_x(c):
    if not c:
        return {"c_avail": 0.0, "c_above_vwap": 0.0, "c_reclaim": 0.0, "c_hl": 0.0, "c_rg": 0.0, "c_run3": 0.0, "c_voltrend": 0.0}
    return {"c_avail": 1.0, "c_above_vwap": 1.0 if c.get("above_vwap") else 0.0, "c_reclaim": 1.0 if c.get("reclaim") else 0.0,
            "c_hl": 1.0 if c.get("higher_low") else 0.0, "c_rg": 1.0 if c.get("red_green") else 0.0,
            "c_run3": _clip(_num(c.get("run3")), -0.5, 1.5), "c_voltrend": _clip(math.log(max(_num(c.get("vol_trend"), 1.0), 0.05)), -2, 2)}


def candle_features(rows, price=None, now=None):
    """1-minute candle structure from GeckoTerminal OHLCV rows (oldest first: ts, o, h, l, c, v). None if too few."""
    if not rows or len(rows) < 6:
        return None
    o = [r[1] for r in rows]; h = [r[2] for r in rows]; l = [r[3] for r in rows]; c = [r[4] for r in rows]
    v = [max(r[5], 0.0) for r in rows]
    px = price or c[-1]
    tv = sum(v)
    vwap = sum(((hh + ll + cc) / 3) * vv for hh, ll, cc, vv in zip(h, l, c, v)) / tv if tv > 0 else sum(c) / len(c)
    k = 2 / (9 + 1)
    ema = c[0]
    for x in c[1:]:
        ema = x * k + ema * (1 - k)
    now = now or rows[-1][0]
    recent = [r for r in rows if r[0] >= now - 15 * 60] or rows[-15:]
    hi15 = max(max(r[2] for r in recent), px)
    green = [cc > oo for oo, cc in zip(o, c)]
    rg = len(green) >= 6 and green[-1] and green[-2] and sum(1 for g in green[-6:-2] if not g) >= 3
    swing_low = min(l[-6:-2])
    hl = min(l[-2:]) >= swing_low and swing_low <= hi15 * 0.92   # pulled back >= 8%, then the last two candles hold above that low
    reclaim = px > vwap and any(cc < vwap for cc in c[-6:-1])
    run3 = px / o[-3] - 1 if o[-3] > 0 else 0.0
    vt = (sum(v[-3:]) / 3) / (sum(v[-10:-3]) / max(1, len(v[-10:-3]))) if len(v) >= 6 and sum(v[-10:-3]) > 0 else 1.0
    last_body = c[-1] / o[-1] - 1 if o[-1] > 0 else 0.0
    return {"n": len(rows), "vwap": vwap, "ema9": ema, "above_vwap": px > vwap, "above_ema": px > ema, "reclaim": reclaim,
            "higher_low": hl, "red_green": rg, "run3": round(run3, 4), "vol_trend": round(vt, 3),
            "dist_high": round(px / hi15 - 1, 4), "last_body": round(last_body, 4)}


def extended_green(f, cfg):
    """R1: an extended green move sitting near its local high (5m change, or a big last 1m candle, near the 15m high)."""
    near = _num(f.get("dist_high")) >= -cfg["near_high_pct"] / 100
    c = f.get("candles") or {}
    big_candle = _num(c.get("last_body")) >= cfg["ext_candle_pct"] / 100 or _num(c.get("run3")) >= cfg["ext_5m_pct"] / 100
    return near and (_num(f.get("chg_5m")) >= cfg["ext_5m_pct"] or big_candle)


def trade_inputs(t):
    """Feature inputs for a stored trade row (for training)."""
    sig = t.get("signal") if isinstance(t.get("signal"), dict) else {}
    flags = t.get("rugcheck_flags")
    nflags = len(flags) if isinstance(flags, list) else 0
    return {"stage": t.get("stage"), "chg_5m": t.get("entry_chg_5m"), "chg_1h": t.get("entry_chg_1h"),
            "mcap": t.get("mcap_at_entry"), "liq": t.get("liq_at_entry"), "buys_5m": t.get("entry_buys_5m"),
            "sells_5m": t.get("entry_sells_5m"), "age_min": t.get("entry_pair_age_min"), "vol_accel": (sig or {}).get("accel"),
            "flags": nflags, "dist_high": t.get("entry_dist_high"), "confirmed": bool(t.get("confirmed")),
            "holders": ((sig or {}).get("holders") or {}).get("total_holders"),
            "candles": _json_or(t.get("entry_candles"))}


def _json_or(v):
    if isinstance(v, str):
        try:
            import json
            return json.loads(v)
        except Exception:
            return None
    return v


def playbook_for(f, x):
    if x["curve"]:
        if x["pullback"]:
            return "curve_dip"
        if _num(f.get("age_min"), 99) < 10:
            return "fresh_launch"
        return "curve_momentum"
    return "post_migration" if _num(f.get("age_min"), 1e9) < 180 else "graduated_trend"


def solve(A, b):
    """Gaussian elimination with partial pivoting (small dense systems)."""
    n = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-12:
            continue
        M[c], M[p] = M[p], M[c]
        for r in range(n):
            if r != c and M[r][c]:
                k = M[r][c] / M[c][c]
                for j in range(c, n + 1):
                    M[r][j] -= k * M[c][j]
    return [M[i][n] / M[i][i] if abs(M[i][i]) > 1e-12 else 0.0 for i in range(n)]


def ridge_fit(X, y, prior, lam, wts=None):
    """argmin sum w_i (x_i w - y_i)^2 + lam * ||w - prior||^2 (bias shrunk 10x less). wts: optional row weights."""
    k = len(prior)
    wts = wts or [1.0] * len(y)
    A = [[sum(ww * r[i] * r[j] for r, ww in zip(X, wts)) for j in range(k)] for i in range(k)]
    bvec = [sum(ww * r[i] * yy for r, yy, ww in zip(X, y, wts)) for i in range(k)]
    for i in range(k):
        li = lam * (0.1 if i == 0 else 1.0)
        A[i][i] += li
        bvec[i] += li * prior[i]
    return solve(A, bvec)


class Brain:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("brain") or {})}
        self.full_cfg = cfg
        self.lock = threading.RLock()
        self.rng = random.Random()
        st = self.db.get_meta("brain_state")
        if not st or "weights" not in st:
            st = {"version": 1, "weights": dict(PRIOR), "n_trained": 0, "exit_overrides": {}, "fits": []}
            self.db.set_meta("brain_state", st)
        for k, v in PRIOR.items():
            st["weights"].setdefault(k, v)
        # config-seeded playbook switches (applied once per configured set, so a learner revert is not undone on restart)
        seed = list(self.cfg.get("disabled_playbooks") or [])
        if seed and st.get("playbooks_seeded") != seed:
            st["disabled_playbooks"] = sorted(set(st.get("disabled_playbooks") or []) | set(seed))
            st["playbooks_seeded"] = seed
            self.db.set_meta("brain_state", st)
        self.state = st
        self.waitlist = {}           # mint -> dict (in memory; a restart simply drops pending waits)
        self.recent_scores = []      # rolling candidate EVs for relative thresholds
        self.candle_calls = 0

    def save(self):
        self.db.set_meta("brain_state", self.state)

    # ------------------------------------------------------------------ scoring
    def predict(self, x, weights=None):
        w = weights or self.state["weights"]
        return sum(w.get(k, 0.0) * x[k] for k in FEATURES)

    def contributions(self, x):
        w = self.state["weights"]
        out = [(k, w.get(k, 0.0) * x[k]) for k in FEATURES if k != "bias" and x[k]]
        return sorted(out, key=lambda kv: -abs(kv[1]))

    def recent_high(self, mint, price):
        try:
            since = clock.iso(clock.now() - __import__("datetime").timedelta(minutes=self.cfg["recent_high_minutes"]))
            r = self.db.one("SELECT MAX(price) AS hi FROM snapshots WHERE mint=? AND ts>=?", (mint, since))
            hi = max(_num((r or {}).get("hi")), price)
            return price / hi - 1.0 if hi > 0 else 0.0
        except Exception:
            return 0.0

    def candles_for(self, tok):
        """1m candle features for a shortlisted coin, within a per-scan call budget (cached per pool ~50s)."""
        md = getattr(self.desk, "md", None)
        if not self.cfg["candles"] or not hasattr(md, "candles") or not tok.get("pair"):
            return None
        if self.candle_calls >= self.cfg["candle_calls_per_scan"]:
            return None
        self.candle_calls += 1
        try:
            rows = md.candles(tok["pair"], max_wait_s=self.cfg["candle_wait_s"])
        except Exception:
            rows = None
        return candle_features(rows, tok.get("price_usd"), time.time()) if rows else None

    def trade_all(self):
        """brain.trade_all (Jack, Dec 8: "trade as much as possible, good or bad, to learn as much as possible"): no
        picky bar and no switched-off playbooks, whatever the saved learner state says. Entries still wait for a
        better price (pullback / confirmation); they are not thrown away."""
        return bool(self.cfg.get("trade_all"))

    def picky(self):
        if self.trade_all():
            return False
        m = (self.state.get("mode") or {}).get("picky", self.cfg.get("picky", False))
        return bool(m)

    def q(self, name):
        """Decision band quantile: learner override (state['bands']) or config."""
        return float((self.state.get("bands") or {}).get(name, self.cfg[name]))

    def new_scan(self):
        self.candle_calls = 0

    def inputs_from_tok(self, tok, flags=0, confirmed=False, holders=None, candles=None):
        return {"stage": tok.get("stage"), "chg_5m": tok.get("chg_5m"), "chg_1h": tok.get("chg_1h"), "mcap": tok.get("mcap"),
                "liq": tok.get("liq_usd"), "buys_5m": tok.get("buys_5m"), "sells_5m": tok.get("sells_5m"),
                "age_min": tok.get("pair_age_min"),
                "vol_accel": ((tok.get("vol_5m") or 0) / ((tok.get("vol_1h") or 0) / 12)) if tok.get("vol_1h") else 1.0,
                "vol_5m": tok.get("vol_5m"),
                "flags": flags, "dist_high": self._dist_high(tok, candles), "confirmed": confirmed,
                "holders": holders, "candles": candles}

    def _dist_high(self, tok, candles):
        if candles and candles.get("dist_high") is not None:
            return candles["dist_high"]        # 1m candle highs over 15m: the real local high, wicks included
        return self.recent_high(tok["mint"], tok["price_usd"])   # fallback: 60s scan snapshots

    def _quantile(self, q):
        xs = sorted(self.recent_scores)
        if len(xs) < 20:
            return None
        return xs[min(len(xs) - 1, int(q * len(xs)))]

    # ------------------------------------------------------------------ decisions
    def decide(self, tok, signal=None, flags=0):
        """Returns a decision dict: action, size_mult, playbook, plan, ev, reasons, explore, inputs."""
        if not self.cfg["enabled"]:
            return None
        with self.lock:
            confirmed = bool((signal or {}).get("source") == "waitlist")
            holders = ((signal or {}).get("holders") or {}).get("total_holders")
            cf = self.candles_for(tok)
            f = self.inputs_from_tok(tok, flags, confirmed, holders, cf)
            x = features(f)
            ev = self.predict(x)
            pb = playbook_for(f, x)
            plan = {**PLAYBOOKS[pb], **(self.state.get("exit_overrides") or {}).get(pb, {})}
            contrib = self.contributions(x)
            top = [f"{FEATURE_TEXT.get(k, k)} {v:+.0f}" for k, v in contrib[:3]]
            if not confirmed:
                self.recent_scores = (self.recent_scores + [ev])[-300:]
            qf, qs = self._quantile(self.q("q_full")), self._quantile(self.q("q_small"))
            if qf is None:   # not enough history yet: absolute bands
                qf, qs = -5.0, -18.0
            rule = None
            disabled = pb in (self.state.get("disabled_playbooks") or []) and not confirmed and not self.trade_all()
            if disabled:   # picky mode (round 3): a playbook the data shows keeps losing -> wait for a pullback + bounce
                action, mult, rule = "wait_pullback", 0.0, "playbook_off"
            elif self.picky() and not confirmed:
                if extended_green(f, self.cfg):
                    action, mult, rule = "wait_pullback", 0.0, "R1"
                elif x["fresh_grad"]:
                    action, mult, rule = "wait_confirm", 0.0, "R3"
                elif ev >= qf:
                    action, mult = "enter", 1.0
                else:
                    action, mult = "wait_confirm", 0.0
            elif self.picky() and confirmed:
                action, mult = ("enter", 1.0) if ev >= qs else ("wait_confirm", 0.0)
                if action == "wait_confirm":
                    rule = "low_score"
            elif confirmed:
                action, mult = ("enter", 1.0) if ev >= qs else ("enter_small", 0.5)
            elif extended_green(f, self.cfg) and entryread.strong_crowd(f, self.full_cfg):
                # STARTER (Dec 9, Jack: percentages are killing us): heavy crowd on the pump -> small buy now, not only wait
                action, mult, rule = "enter_small", entryread.conf(self.full_cfg)["starter_mult"], "starter"
            elif extended_green(f, self.cfg):
                action, mult, rule = "wait_pullback", 0.0, "R1"
            elif x["fresh_grad"]:
                action, mult, rule = "wait_confirm", 0.0, "R3"
            elif ev <= self.cfg["skip_ev_pct"]:
                action, mult = "skip", 0.0
            elif x["chase"] and ev < qf:
                action, mult = "wait_pullback", 0.0
            elif ev >= qf:
                action, mult = "enter", 1.0
            elif ev >= qs:
                action, mult = "enter_small", 0.5
            else:
                action, mult = "wait_confirm", 0.0
            pre_gate = action                       # shadow lab: what the brain wanted before the R5/R6 gates
            bsp = math.log((_num(f.get("buys_5m")) + 1) / (_num(f.get("sells_5m")) + 1))
            gates = self.gates()
            if action in ("enter", "enter_small"):
                if confirmed and f.get("stage") == "bonding_curve" and gates["skip_curve_confirmed"]:
                    # Dec 9 (Jack "trade more"; no buys 9:30-11:05 AM CT): R5 skipped EVERY confirmed curve entry, so the
                    # #139/#140 judgment waits on curve coins could never fire. Now a half-size try (curve_confirmed_mult,
                    # 0 = the old skip), tagged R5_small and graded at day end against the old -18%/trade history.
                    cm = float(self.cfg.get("curve_confirmed_mult", 0.5) or 0.0)
                    action, mult, rule = ("enter_small", cm, "R5_small") if cm > 0 else ("skip", 0.0, "R5")
                elif gates["min_bsp_5m"] is not None and bsp < gates["min_bsp_5m"]:
                    action, mult, rule = ("skip" if confirmed else "wait_confirm"), 0.0, "R6"
            cell = f"{pb}|{'confirmed' if confirmed else 'direct'}"
            cmult = float((self.state.get("cell_mult") or {}).get(cell, 1.0))
            explore = False
            if rule != "playbook_off" and rule is None and action in ("skip", "wait_pullback", "wait_confirm") and self.rng.random() < self.cfg["explore_pct"]:
                explore, mult = True, 0.25
                if action != "skip":
                    self._add_wait(tok, action, pb, ev, top)   # still watch it: a later confirmation is a separate trade
                action = "explore"
            elif action in ("wait_pullback", "wait_confirm"):
                self._add_wait(tok, action, pb, ev, top)
            why = {"enter": "score in the top band", "enter_small": "middling score: small size",
                   "wait_pullback": "at the top of a pump: waiting for a pullback + bounce",
                   "wait_confirm": "weak score: waiting for a higher print with buyers in control",
                   "skip": "clear disaster profile", "explore": "exploration trade at minimum size"}.get(action, action)
            if rule == "R1":
                why = (f"rule R1: extended green ({_num(f.get('chg_5m')):+.0f}% in 5m) and {abs(_num(f.get('dist_high'))) * 100:.0f}% "
                       f"from the 15m high - never buy that; waiting for a pullback + higher low")
            elif rule == "playbook_off":
                why = f"playbook {pb} switched off (keeps losing): only a confirmed pullback + bounce can enter"
            elif rule == "low_score":
                why = "confirmed after waiting, but the score is below the picky bar"
            elif self.picky() and action == "wait_confirm" and rule is None and not confirmed:
                why = f"picky mode: score {ev:+.1f} is not in the top band (need {qf:+.1f}): waiting for a higher print"
            elif rule == "R3":
                why = f"rule R3: migrated {_num(f.get('age_min')):.0f}m ago (post-migration dump window) - waiting for a higher print"
            elif rule == "starter":
                why = (f"starter: heavy crowd on the pump (5m buys {_num(f.get('buys_5m')):.0f} vs sells "
                       f"{_num(f.get('sells_5m')):.0f}) - small buy now instead of only waiting for a dip")
            elif rule == "R5_small":
                why = "confirmed pullback on a bonding-curve coin: half-size try (these lost -18%/trade before; graded daily)"
            elif rule == "R5":
                why = "rule R5: confirmed pullbacks on bonding-curve coins keep losing (-18%/trade) - skipped"
            elif rule == "R6":
                why = (f"rule R6: sellers in control (5m buys {_num(f.get('buys_5m')):.0f} vs sells {_num(f.get('sells_5m')):.0f}) - "
                       f"need buyers ahead first")
            if confirmed and rule not in ("R5", "R6"):
                why = f"confirmed after waiting ({(signal or {}).get('wait_kind', 'wait')}; {(signal or {}).get('confirm_how') or 'price'})"
            if (signal or {}).get("source") == "second_wave":   # r5 second_wave live test: its own playbook, always a full try
                pb, cell = "second_wave", "second_wave|direct"
                plan = {**PLAYBOOKS[pb], **(self.state.get("exit_overrides") or {}).get(pb, {})}
                action, mult, rule, explore = "enter", 1.0, None, False
                cmult = float((self.state.get("cell_mult") or {}).get(cell, 1.0))
                why = f"second wave: {(signal or {}).get('text', '')}"
            if (signal or {}).get("source") == "higher_low":   # higher-low entry tag: a full try on the brain's playbook
                action, mult, rule, explore = "enter", 1.0, None, False
                cell = f"{pb}|higher_low"
                why = f"higher low: {(signal or {}).get('text', '')}"
            if mult > 0 and not explore:
                mult = round(mult * cmult, 3)     # learner: playbook x entry-kind size multiplier
            return {"action": action, "size_mult": mult, "cell": cell, "cell_mult": cmult, "playbook": pb, "plan": plan, "ev": round(ev, 2),
                    "reasons": [why] + top, "explore": explore, "inputs": f, "version": self.state["version"],
                    "dist_high": f["dist_high"], "confirmed": confirmed, "rule": rule, "pre_gate": pre_gate, "bsp": round(bsp, 4),
                    "candles": {k: (round(v, 8) if isinstance(v, float) else v) for k, v in cf.items()} if cf else None}

    def gates(self):
        """Entry gates R5/R6: config values, overridden by a variant the shadow lab promoted (brain_state.gate_overrides)."""
        g = {"skip_curve_confirmed": bool(self.cfg.get("skip_curve_confirmed")), "min_bsp_5m": self.cfg.get("min_bsp_5m")}
        g.update({k: v for k, v in (self.state.get("gate_overrides") or {}).items() if k in g})
        return g

    def _add_wait(self, tok, kind, pb, ev, top):
        m = tok["mint"]
        if m in self.waitlist:
            return
        px = tok["price_usd"]
        self.waitlist[m] = {"mint": m, "symbol": tok.get("symbol"), "kind": kind, "playbook": pb, "since": time.time(),
                            "ref": px, "high": px, "low": px, "last": px, "ev": ev, "why": top, "up_ticks": 0}
        entryread.start(self.waitlist[m], tok)

    def check_waitlist(self, toks):
        """Update waiting setups with fresh prices; return the tokens whose confirmation fired (and drop expired ones)."""
        fired = []
        with self.lock:
            for m, w in list(self.waitlist.items()):
                er_on = entryread.conf(self.full_cfg)["enabled"]
                if not er_on and time.time() - w["since"] > self.cfg["wait_minutes"] * 60:
                    self.waitlist.pop(m, None)
                    try:   # grade: did the coin run without us (never pulled back) or fade? (Jack Dec 9: trading more)
                        last = (toks.get(m) or {}).get("price_usd") or w["last"]
                        log.info("WAIT_EXPIRED %s", json.dumps({"mint": m, "symbol": w.get("symbol"), "kind": w["kind"],
                                 "playbook": w.get("playbook"), "vs_ref_pct": round((last / w["ref"] - 1) * 100, 1),
                                 "high_pct": round((w["high"] / w["ref"] - 1) * 100, 1),
                                 "low_pct": round((w["low"] / w["ref"] - 1) * 100, 1)}))
                    except Exception:
                        pass
                    continue
                tok = toks.get(m)
                if not tok or not tok.get("price_usd"):
                    continue
                px = tok["price_usd"]
                prev = w["last"]
                new_low = px < w["low"]
                w["high"], w["low"], w["last"] = max(w["high"], px), min(w["low"], px), px
                w["up_ticks"] = 0 if (new_low or px <= prev) else w.get("up_ticks", 0) + 1
                b, s = _num(tok.get("buys_5m")), _num(tok.get("sells_5m"))
                buyers = (b + 1) / (s + 1) >= self.cfg["min_bs_confirm"]
                if px < w["ref"] * 0.5:
                    self.waitlist.pop(m, None)      # collapsed: forget it
                    continue
                ok = False
                if er_on:
                    if w["kind"] == "wait_pullback" and w["low"] < w["high"] * (1 - self.cfg["max_dip_pct"] / 100):
                        self.waitlist.pop(m, None)  # rug-safety backstop: a 40%+ dump is a falling knife, not a pullback
                        continue
                    verdict, why = entryread.read(w, tok, self.full_cfg, (time.time() - w["since"]) / 60)
                    if verdict == "drop":
                        self.waitlist.pop(m, None)
                        log.info("WAIT_EXPIRED %s", json.dumps({"mint": m, "symbol": w.get("symbol"), "kind": w["kind"],
                                 "why": why, "vs_ref_pct": round((px / w["ref"] - 1) * 100, 1),
                                 "high_pct": round((w["high"] / w["ref"] - 1) * 100, 1),
                                 "low_pct": round((w["low"] / w["ref"] - 1) * 100, 1)}))
                        continue
                    if w["kind"] == "wait_pullback":
                        ok = verdict == "buy"
                        if ok:
                            w["confirm_how"] = "entry read: " + why
                        elif buyers and px < w["high"]:
                            # the 1m chart can see a floor the ~45 s scan reads miss: higher low + (reds then two greens,
                            # or a VWAP reclaim) closing above the 9-EMA. A chart read, no fixed dip size.
                            cf = self.candles_for(tok)
                            if cf:
                                w["candles"] = cf
                                ok = cf["higher_low"] and (cf["red_green"] or cf["reclaim"]) and cf["above_ema"]
                                if ok:
                                    w["confirm_how"] = "entry read, 1m candles: higher low + " + (
                                        "reds then two greens" if cf["red_green"] else "VWAP reclaim")
                    else:   # wait_confirm: higher prints with buyers in control, no fixed % up
                        ok = px > w["ref"] and px > prev and buyers
                        if ok:
                            w["confirm_how"] = "entry read: higher prints above where we started, buyers in control"
                elif w["kind"] == "wait_pullback":
                    if w["low"] < w["high"] * (1 - self.cfg["max_dip_pct"] / 100):
                        self.waitlist.pop(m, None)  # R2: a 40%+ dip is a falling knife, not a pullback
                        continue
                    pulled = w["low"] <= w["high"] * (1 - self.cfg["pullback_pct"] / 100)
                    bounced = px >= w["low"] * (1 + self.cfg["bounce_pct"] / 100) and w["up_ticks"] >= self.cfg["confirm_ticks"]
                    ok = pulled and bounced and buyers
                    if not ok and buyers and px <= w["high"] * 0.95:
                        # candle confirmation (1m): pullback + higher low + (reds then two greens, or a VWAP reclaim),
                        # closing above the 9-EMA. Catches lows the 45s ticks miss; fetched only once a setup is near.
                        cf = self.candles_for(tok)
                        if cf:
                            w["candles"] = cf
                            ok = (cf["higher_low"] and (cf["red_green"] or cf["reclaim"]) and cf["above_ema"]
                                  and cf["dist_high"] <= -self.cfg["pullback_pct"] / 100 * 0.5
                                  and cf["last_body"] < self.cfg["ext_candle_pct"] / 100)
                            if ok:
                                w["confirm_how"] = "1m candles: higher low + " + ("reds then two greens" if cf["red_green"] else "VWAP reclaim")
                else:
                    ok = px >= w["ref"] * (1 + self.cfg["confirm_up_pct"] / 100) and px > prev and buyers
                    if ok:
                        cf = self.candles_for(tok)
                        if cf:   # with candles, also require it to be above VWAP and the 9-EMA (not a dead-cat tick)
                            w["candles"] = cf
                            ok = cf["above_vwap"] and cf["above_ema"]
                if ok and not w.get("confirm_how"):
                    w["confirm_how"] = "price: " + ("dip, then two higher prints" if w["kind"] == "wait_pullback" else "higher print")
                if ok:
                    self.waitlist.pop(m, None)
                    fired.append((tok, w))
        return fired

    def waiting(self, mint):
        return mint in self.waitlist

    # ------------------------------------------------------------------ learning
    def training_rows(self, trades):
        X, y = [], []
        c = self.cfg
        for t in trades:
            if t.get("pnl_pct") is None:
                continue
            x = features(trade_inputs(t))
            X.append([x[k] for k in FEATURES])
            y.append(_clip(float(t["pnl_pct"]), c["clip_lo"], c["clip_hi"]))
        return X, y

    def shadow_rows(self, shadows):
        """Counterfactual rows: skipped/waited setups with their replayed playbook result (half weight in the fit)."""
        X, y = [], []
        for r in shadows or []:
            f = r.get("inputs")
            if not isinstance(f, dict) or r.get("sim_pnl") is None:
                continue
            x = features(f)
            X.append([x[k] for k in FEATURES])
            y.append(_clip(float(r["sim_pnl"]), self.cfg["clip_lo"], self.cfg["clip_hi"]))
        return X, y

    def fit_candidate(self, trades, holdout_frac=0.3, shadows=None):
        """Fit on older trades (+ half-weight shadow rows), test on the newest real trades only.
        Returns (new_weights_all_data, report) or (None, report)."""
        prior = [PRIOR[k] for k in FEATURES]
        cur = [self.state["weights"].get(k, PRIOR[k]) for k in FEATURES]
        X, y = self.training_rows(trades)
        n = len(y)
        rep = {"n": n}
        if n < 40:
            rep["note"] = "need >= 40 closed trades"
            return None, rep
        h = max(12, int(n * holdout_frac))
        Xtr, ytr, Xte, yte = X[:-h], y[:-h], X[-h:], y[-h:]
        Xs, ys = self.shadow_rows(shadows)
        sw = self.cfg.get("shadow_weight", 0.5)
        w_tr = ridge_fit(Xtr + Xs, ytr + ys, prior, self.cfg["ridge_lambda"], [1.0] * len(ytr) + [sw] * len(ys))
        rep["shadow_rows"] = len(ys)

        def mse(w):
            return sum((sum(a * b for a, b in zip(w, r)) - yy) ** 2 for r, yy in zip(Xte, yte)) / len(yte)

        def spread(w):   # holdout: avg return of the better-scored half minus the worse half
            sc = sorted(zip([sum(a * b for a, b in zip(w, r)) for r in Xte], yte))
            k = len(sc) // 2
            return sum(v for _, v in sc[k:]) / max(1, len(sc) - k) - sum(v for _, v in sc[:k]) / max(1, k)
        rep.update(holdout_n=h, mse_new=round(mse(w_tr), 1), mse_current=round(mse(cur), 1),
                   spread_new=round(spread(w_tr), 2), spread_current=round(spread(cur), 2))
        if rep["mse_new"] <= rep["mse_current"] and rep["spread_new"] >= rep["spread_current"] - 0.5 and rep["spread_new"] > 0:
            w_all = ridge_fit(X + Xs, y + ys, prior, self.cfg["ridge_lambda"], [1.0] * len(y) + [sw] * len(ys))
            return dict(zip(FEATURES, [round(v, 3) for v in w_all])), rep
        rep["note"] = "new model did not beat the current one on held-out recent trades"
        return None, rep
