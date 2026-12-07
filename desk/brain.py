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
import logging, math, random, threading, time

from . import clock

log = logging.getLogger("desk.brain")

FEATURES = ["bias", "curve", "m5", "chase", "h1", "pullback", "dist_high", "bs", "bs_x_pull", "volacc", "lmcap",
            "lliq", "young", "flags", "confirmed", "few_holders", "fresh_grad"]

# Prior weights (net % per trade per unit of feature), from the first 125 closed trades (Dec 7):
#  - curve coins bought +30..120% in 5m ("chase"): n=40, -25.7%/trade (t=-7.5), held in both halves of the sample
#  - curve mcap < 5k: -20.8%/trade vs -9.3% for the rest (n=41)
#  - age < 3 min: -17.8% vs -11.6%
# Other weights start small; the learner moves them with data.
PRIOR = {"bias": -6.0, "curve": -3.0, "m5": 0.0, "chase": -14.0, "h1": 1.0, "pullback": 4.0, "dist_high": 6.0,
         "bs": 1.0, "bs_x_pull": 4.0, "volacc": 0.5, "lmcap": 4.0, "lliq": 2.0, "young": -4.0, "flags": -2.0,
         "confirmed": 3.0, "few_holders": -6.0, "fresh_grad": -8.0}

FEATURE_TEXT = {"curve": "bonding-curve coin", "m5": "5m momentum", "chase": "already pumping hard (top of move)",
                "h1": "1h momentum", "pullback": "pulling back after a big 1h pump", "dist_high": "distance below recent high",
                "bs": "buy/sell pressure", "bs_x_pull": "buyers stepping in on the pullback", "volacc": "volume accelerating",
                "lmcap": "market cap", "lliq": "liquidity", "young": "very new coin (<3m)", "flags": "RugCheck warnings",
                "confirmed": "confirmed after waiting", "few_holders": "fewer than 50 holders",
                "fresh_grad": "migrated under 10 minutes ago"}

# Exit plans per playbook. vol_fade_frac: exit (before the trail arms, after 5 min) when the rolling 5m volume falls under
# that fraction of the entry-time 5m volume -- "sell when volume dries up" (research pass, Dec 7).
# Exit plans per playbook. Curve plans add a 3-minute no-follow-through exit and a half take-profit at +25%:
# replay on 31 recorded curve paths: -20.0%/trade vs -24.7% baseline (older 60%: -17.9 vs -23.1; newest 40%: -22.9 vs -27.0).
PLAYBOOKS = {
    "fresh_launch":    {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 15, "no_green_minutes": 3,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 2.5, "vol_fade_frac": 0.3},
    "curve_momentum":  {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 30, "no_green_minutes": 3,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 2.5, "vol_fade_frac": 0.3},
    "curve_dip":       {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 30, "no_green_minutes": 5,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 2.5, "vol_fade_frac": 0.3},
    "post_migration":  {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 45, "no_green_minutes": None,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 3.0, "vol_fade_frac": 0.3},
    "graduated_trend": {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 45, "no_green_minutes": None,
                        "partial_tp_pct": 25, "partial_frac": 0.5, "sell_spike_ratio": 3.0, "vol_fade_frac": 0.3},
}

DEFAULTS = {"enabled": True, "explore_pct": 0.15, "ridge_lambda": 40.0, "clip_lo": -50.0, "clip_hi": 80.0,
            "q_full": 0.65, "q_small": 0.25, "skip_ev_pct": -35.0, "pullback_pct": 12.0, "bounce_pct": 3.0,
            "confirm_up_pct": 3.0, "wait_minutes": 15, "recent_high_minutes": 15, "min_bs_confirm": 1.0,
            "ext_5m_pct": 30.0, "near_high_pct": 5.0, "max_dip_pct": 40.0, "confirm_ticks": 2, "fresh_grad_minutes": 10}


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
            "fresh_grad": 1.0 if not curve and _num(f.get("age_min"), 1e9) < 10 else 0.0}


def extended_green(f, cfg):
    """R1: an extended green move sitting near its local high."""
    return _num(f.get("chg_5m")) >= cfg["ext_5m_pct"] and _num(f.get("dist_high")) >= -cfg["near_high_pct"] / 100


def trade_inputs(t):
    """Feature inputs for a stored trade row (for training)."""
    sig = t.get("signal") if isinstance(t.get("signal"), dict) else {}
    flags = t.get("rugcheck_flags")
    nflags = len(flags) if isinstance(flags, list) else 0
    return {"stage": t.get("stage"), "chg_5m": t.get("entry_chg_5m"), "chg_1h": t.get("entry_chg_1h"),
            "mcap": t.get("mcap_at_entry"), "liq": t.get("liq_at_entry"), "buys_5m": t.get("entry_buys_5m"),
            "sells_5m": t.get("entry_sells_5m"), "age_min": t.get("entry_pair_age_min"), "vol_accel": (sig or {}).get("accel"),
            "flags": nflags, "dist_high": t.get("entry_dist_high"), "confirmed": bool(t.get("confirmed")),
            "holders": ((sig or {}).get("holders") or {}).get("total_holders")}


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


def ridge_fit(X, y, prior, lam):
    """argmin ||Xw - y||^2 + lam * ||w - prior||^2 (bias shrunk 10x less)."""
    k = len(prior)
    A = [[sum(r[i] * r[j] for r in X) for j in range(k)] for i in range(k)]
    bvec = [sum(r[i] * yy for r, yy in zip(X, y)) for i in range(k)]
    for i in range(k):
        li = lam * (0.1 if i == 0 else 1.0)
        A[i][i] += li
        bvec[i] += li * prior[i]
    return solve(A, bvec)


class Brain:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("brain") or {})}
        self.lock = threading.RLock()
        self.rng = random.Random()
        st = self.db.get_meta("brain_state")
        if not st or "weights" not in st:
            st = {"version": 1, "weights": dict(PRIOR), "n_trained": 0, "exit_overrides": {}, "fits": []}
            self.db.set_meta("brain_state", st)
        for k, v in PRIOR.items():
            st["weights"].setdefault(k, v)
        self.state = st
        self.waitlist = {}           # mint -> dict (in memory; a restart simply drops pending waits)
        self.recent_scores = []      # rolling candidate EVs for relative thresholds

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

    def inputs_from_tok(self, tok, flags=0, confirmed=False, holders=None):
        return {"stage": tok.get("stage"), "chg_5m": tok.get("chg_5m"), "chg_1h": tok.get("chg_1h"), "mcap": tok.get("mcap"),
                "liq": tok.get("liq_usd"), "buys_5m": tok.get("buys_5m"), "sells_5m": tok.get("sells_5m"),
                "age_min": tok.get("pair_age_min"),
                "vol_accel": ((tok.get("vol_5m") or 0) / ((tok.get("vol_1h") or 0) / 12)) if tok.get("vol_1h") else 1.0,
                "vol_5m": tok.get("vol_5m"),
                "flags": flags, "dist_high": self.recent_high(tok["mint"], tok["price_usd"]), "confirmed": confirmed,
                "holders": holders}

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
            f = self.inputs_from_tok(tok, flags, confirmed, holders)
            x = features(f)
            ev = self.predict(x)
            pb = playbook_for(f, x)
            plan = {**PLAYBOOKS[pb], **(self.state.get("exit_overrides") or {}).get(pb, {})}
            contrib = self.contributions(x)
            top = [f"{FEATURE_TEXT.get(k, k)} {v:+.0f}" for k, v in contrib[:3]]
            if not confirmed:
                self.recent_scores = (self.recent_scores + [ev])[-300:]
            qf, qs = self._quantile(self.cfg["q_full"]), self._quantile(self.cfg["q_small"])
            if qf is None:   # not enough history yet: absolute bands
                qf, qs = -5.0, -18.0
            rule = None
            if confirmed:
                action, mult = ("enter", 1.0) if ev >= qs else ("enter_small", 0.5)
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
            explore = False
            if rule is None and action in ("skip", "wait_pullback", "wait_confirm") and self.rng.random() < self.cfg["explore_pct"]:
                explore, mult = True, 0.25
                if action != "skip":
                    self._add_wait(tok, action, pb, ev, top)   # still watch it: a later confirmation is a separate trade
                action = "explore"
            elif action in ("wait_pullback", "wait_confirm"):
                self._add_wait(tok, action, pb, ev, top)
            why = {"enter": "score in the top band", "enter_small": "middling score: small size",
                   "wait_pullback": "at the top of a pump: waiting for a pullback + bounce",
                   "wait_confirm": "weak score: waiting for a higher print with buyers in control",
                   "skip": "clear disaster profile", "explore": "exploration trade at minimum size"}[action]
            if rule == "R1":
                why = (f"rule R1: extended green ({_num(f.get('chg_5m')):+.0f}% in 5m) and {abs(_num(f.get('dist_high'))) * 100:.0f}% "
                       f"from the 15m high - never buy that; waiting for a pullback + higher low")
            elif rule == "R3":
                why = f"rule R3: migrated {_num(f.get('age_min')):.0f}m ago (post-migration dump window) - waiting for a higher print"
            if confirmed:
                why = f"confirmed after waiting ({(signal or {}).get('wait_kind', 'wait')})"
            return {"action": action, "size_mult": mult, "playbook": pb, "plan": plan, "ev": round(ev, 2),
                    "reasons": [why] + top, "explore": explore, "inputs": f, "version": self.state["version"],
                    "dist_high": f["dist_high"], "confirmed": confirmed, "rule": rule}

    def _add_wait(self, tok, kind, pb, ev, top):
        m = tok["mint"]
        if m in self.waitlist:
            return
        px = tok["price_usd"]
        self.waitlist[m] = {"mint": m, "symbol": tok.get("symbol"), "kind": kind, "playbook": pb, "since": time.time(),
                            "ref": px, "high": px, "low": px, "last": px, "ev": ev, "why": top, "up_ticks": 0}

    def check_waitlist(self, toks):
        """Update waiting setups with fresh prices; return the tokens whose confirmation fired (and drop expired ones)."""
        fired = []
        with self.lock:
            for m, w in list(self.waitlist.items()):
                if time.time() - w["since"] > self.cfg["wait_minutes"] * 60:
                    self.waitlist.pop(m, None)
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
                if w["kind"] == "wait_pullback":
                    if w["low"] < w["high"] * (1 - self.cfg["max_dip_pct"] / 100):
                        self.waitlist.pop(m, None)  # R2: a 40%+ dip is a falling knife, not a pullback
                        continue
                    pulled = w["low"] <= w["high"] * (1 - self.cfg["pullback_pct"] / 100)
                    bounced = px >= w["low"] * (1 + self.cfg["bounce_pct"] / 100) and w["up_ticks"] >= self.cfg["confirm_ticks"]
                    ok = pulled and bounced and buyers
                else:
                    ok = px >= w["ref"] * (1 + self.cfg["confirm_up_pct"] / 100) and px > prev and buyers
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

    def fit_candidate(self, trades, holdout_frac=0.3):
        """Fit on older trades, test on the newest; returns (new_weights_all_data, report) or (None, report)."""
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
        w_tr = ridge_fit(Xtr, ytr, prior, self.cfg["ridge_lambda"])

        def mse(w):
            return sum((sum(a * b for a, b in zip(w, r)) - yy) ** 2 for r, yy in zip(Xte, yte)) / len(yte)

        def spread(w):   # holdout: avg return of the better-scored half minus the worse half
            sc = sorted(zip([sum(a * b for a, b in zip(w, r)) for r in Xte], yte))
            k = len(sc) // 2
            return sum(v for _, v in sc[k:]) / max(1, len(sc) - k) - sum(v for _, v in sc[:k]) / max(1, k)
        rep.update(holdout_n=h, mse_new=round(mse(w_tr), 1), mse_current=round(mse(cur), 1),
                   spread_new=round(spread(w_tr), 2), spread_current=round(spread(cur), 2))
        if rep["mse_new"] <= rep["mse_current"] and rep["spread_new"] >= rep["spread_current"] - 0.5 and rep["spread_new"] > 0:
            w_all = ridge_fit(X, y, prior, self.cfg["ridge_lambda"])
            return dict(zip(FEATURES, [round(v, 3) for v in w_all])), rep
        rep["note"] = "new model did not beat the current one on held-out recent trades"
        return None, rep
