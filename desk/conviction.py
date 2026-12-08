"""Conviction "brain" (paper only).

1. CONVICTION per candidate = learned entry score (brain, predicted net %/trade) + crowd/safety signals the desk can
   measure without extra API calls: buy/sell pressure and its acceleration since the last sighting, buyer-count growth,
   holder count, volume acceleration, 1m-candle structure (higher lows, VWAP), DexScreener socials/website/boosts,
   RugCheck concentration. Weights start from research priors and are refit by the learner (ridge toward the prior,
   adopted only if better on held-out recent rows, auto-revert) using traded outcomes AND shadow outcomes of skipped coins.
2. BRAIN TABLE (`brain_obs`): every candidate's conviction features at decision time + its outcome (trade pnl or shadow
   simulated pnl), plus a structured post-trade cause for closed trades ("buyers faded", "stop gap", ...).
3. SIZE by conviction level (low / medium / high) as a fraction of round equity, capped at 20% and by RISK's caps.
   High only scales above ~10% once its bucket has proved itself in the data.
4. SCALP vs HOLD at entry from the conviction profile; exits follow (scalp: current tight playbook exits; hold: wider
   trail, third out at 2x, longer time stop). The learner may promote/demote profiles by what they did after +15%."""
import json
import logging
import math

from .brain import FEATURES as BRAIN_FEATURES, _clip, _num, features as brain_features, ridge_fit, solve

log = logging.getLogger("desk.conviction")

CF = ["bias", "entry_score", "bsp", "bsp_accel", "buy_growth", "holders", "volacc", "c_hl", "c_above_vwap",
      "social", "boost", "top10_low", "creator_low", "curve", "smart_in", "smart_out", "flow"]
C_PRIOR = {"bias": -12.0, "entry_score": 0.3, "bsp": 2.0, "bsp_accel": 2.0, "buy_growth": 1.5, "holders": 1.5,
           "volacc": 1.0, "c_hl": 3.0, "c_above_vwap": 2.0, "social": 1.0, "boost": 1.0, "top10_low": 1.0,
           "creator_low": 1.0, "curve": -2.0,
           # smart money (desk/smartmoney.py): modest priors; the learner refits them from traded + shadow outcomes
           "smart_in": 2.0, "smart_out": -2.0, "flow": 1.0}
C_TEXT = {"bsp": "buyers in control", "bsp_accel": "buyers accelerating", "buy_growth": "more buyers than earlier",
          "holders": "holder base", "volacc": "volume accelerating", "c_hl": "higher lows holding",
          "c_above_vwap": "above VWAP", "social": "socials/website listed", "boost": "DexScreener boosted",
          "top10_low": "spread-out holders", "creator_low": "dev holds little", "curve": "bonding-curve coin",
          "entry_score": "learned entry score", "smart_in": "smart wallets buying", "smart_out": "smart wallets selling",
          "flow": "live buy flow (last 3m)"}

DEFAULTS = {"sizing": False, "enabled": True, "ridge_lambda": 30.0, "level_high": 0.0, "level_med": -8.0,
            "high_frac": 0.10, "high_frac_proven": 0.15, "med_frac": 0.05, "low_frac": 0.02, "max_frac": 0.20,
            "proven_min_n": 30}


def conviction_features(inp, ev, tok=None, hc=None, prev=None):
    """inp: brain inputs (stage, buys_5m, sells_5m, vol_accel, candles, holders ...); tok: current token dict;
    hc: RugCheck holder facts; prev: previous sighting of this mint {buys_5m, sells_5m} (for acceleration)."""
    tok = tok or {}
    hc = hc or {}
    b, s = _num(inp.get("buys_5m")), _num(inp.get("sells_5m"))
    bsp = _clip(math.log((b + 1) / (s + 1)), -1.5, 1.5)
    accel = 0.0
    if prev:
        pb, ps = _num(prev.get("buys_5m")), _num(prev.get("sells_5m"))
        accel = _clip(bsp - _clip(math.log((pb + 1) / (ps + 1)), -1.5, 1.5), -1.5, 1.5)
    growth = 0.0
    if prev and _num(prev.get("buys_5m")) > 0:
        growth = _clip(math.log((b + 1) / (_num(prev.get("buys_5m")) + 1)), -1.5, 1.5)
    holders = inp.get("holders")
    c = inp.get("candles") or {}
    top10, creator = hc.get("top10_pct"), hc.get("creator_pct")
    return {
        "bias": 1.0,
        "entry_score": _clip(ev / 10.0, -4.0, 4.0),
        "bsp": bsp,
        "bsp_accel": accel,
        "buy_growth": growth,
        "holders": _clip(math.log10(max(_num(holders, 1.0), 1.0)) - 2.0, -2.0, 2.0) if holders is not None else 0.0,
        "volacc": _clip(_num(inp.get("vol_accel"), 1.0), 0, 6) / 3.0,
        "c_hl": 1.0 if c.get("higher_low") else 0.0,
        "c_above_vwap": 1.0 if c.get("above_vwap") else 0.0,
        "social": 1.0 if (tok.get("socials") or tok.get("website")) else 0.0,
        "boost": 1.0 if tok.get("boosts") else 0.0,
        "top10_low": 1.0 if top10 is not None and top10 < 30 else 0.0,
        "creator_low": 1.0 if creator is not None and creator < 3 else 0.0,
        "curve": 1.0 if inp.get("stage") == "bonding_curve" else 0.0,
        # smart money: quality-weighted count of tracked wallets holding (sum of score/100), tracked wallets selling,
        # and trade-by-trade buy vs sell SOL over the last 3 minutes (0 when the coin has < 5 trades in the window)
        "smart_in": _clip(_num(inp.get("sm_q")), 0.0, 3.0),
        "smart_out": _clip(_num(inp.get("sm_out")), 0.0, 3.0),
        "flow": _clip(math.log((_num(inp.get("flow_buy_sol")) + 0.2) / (_num(inp.get("flow_sell_sol")) + 0.2)), -1.5, 1.5)
        if _num(inp.get("flow_n")) >= 5 else 0.0,
    }


def _j(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except Exception:
            return None
    return v


class Conviction:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("conviction") or {})}
        st = self.db.get_meta("conviction_state")
        if not st or "weights" not in st:
            st = {"version": 1, "weights": dict(C_PRIOR), "proven_high": False, "style_overrides": {}, "fits": []}
            self.db.set_meta("conviction_state", st)
        for k, v in C_PRIOR.items():
            st["weights"].setdefault(k, v)
        self.state = st
        self.seen = {}     # mint -> last sighting features (in memory)
    def save(self):
        self.db.set_meta("conviction_state", self.state)

    # ------------------------------------------------------------------ scoring
    def score(self, cf, weights=None):
        w = weights or self.state["weights"]
        return sum(w.get(k, 0.0) * cf[k] for k in CF)

    def level(self, conv):
        return "high" if conv >= self.cfg["level_high"] else ("medium" if conv >= self.cfg["level_med"] else "low")

    def top_reasons(self, cf, n=3):
        w = self.state["weights"]
        out = [(k, w.get(k, 0.0) * cf[k]) for k in CF if k not in ("bias",) and cf[k]]
        out.sort(key=lambda kv: -abs(kv[1]))
        return [f"{C_TEXT.get(k, k)} {v:+.1f}" for k, v in out[:n]]

    def evaluate(self, decision, tok, hc=None):
        if not self.cfg["enabled"] or not decision:
            return None
        m = tok["mint"]
        cf = conviction_features(decision.get("inputs") or {}, decision.get("ev") or 0.0, tok, hc, self.seen.get(m))
        self.seen[m] = {"buys_5m": tok.get("buys_5m"), "sells_5m": tok.get("sells_5m")}
        if len(self.seen) > 3000:
            self.seen.clear()
        conv = self.score(cf)
        lvl = self.level(conv)
        style = self.style(lvl, cf, decision.get("playbook"))
        return {"conviction": round(conv, 2), "level": lvl, "style": style, "features": {k: round(v, 4) for k, v in cf.items()},
                "top": self.top_reasons(cf), "version": self.state["version"]}

    # ------------------------------------------------------------------ sizing
    def size_frac(self, level):
        if level == "high":
            return self.cfg["high_frac_proven"] if self.state.get("proven_high") else self.cfg["high_frac"]
        return self.cfg["med_frac"] if level == "medium" else self.cfg["low_frac"]

    # ------------------------------------------------------------------ scalp vs hold
    def style(self, level, cf, playbook):
        ov = (self.state.get("style_overrides") or {}).get(f"{playbook}|{level}")
        if ov in ("scalp", "hold"):
            return ov
        if level == "high" or (level == "medium" and (cf["c_hl"] or cf["bsp"] > 0.3)):
            return "hold"
        return "scalp"

    HOLD_PLAN = {"partial_tp_pct": 100, "partial_frac": 1 / 3, "trail_pct": 15, "activation_pct": 30, "time_stop_minutes": 60,
                 "no_green_minutes": 5}

    @classmethod
    def hold_exits(cls, plan, level):
        """Exit fields for a HOLD-style trade. Wins pass (Dec 7): on a scalp-take-profit playbook (plan sells everything at its
        target) a MEDIUM-conviction hold still sells all at that target -- replay of the 31 hold trades: 16% win rate / -6.9%
        per trade with the 2x plan vs 26% / -5.0% selling all at +10%. Only HIGH conviction keeps the runner plan."""
        out = {k: cls.HOLD_PLAN[k] for k in ("partial_tp_pct", "partial_frac", "trail_pct", "time_stop_minutes", "no_green_minutes")}
        # Dec 8 ride-winners: playbooks bank half at +10%; a non-high hold keeps that early bank (and the trail on the rest)
        if (plan.get("partial_tp_pct") or 100) <= 25 and level != "high":
            out.update(partial_tp_pct=plan["partial_tp_pct"], partial_frac=plan["partial_frac"])
        return out

    # ------------------------------------------------------------------ brain table
    def record_candidate(self, tok, decision, conv):
        try:
            key = f"{'trade' if decision.get('size_mult', 0) > 0 else 'shadow'}:{tok['mint']}:{int(__import__('time').time())}"
            self.db.insert("brain_obs", {"obs_key": key, "kind": "candidate", "mint": tok["mint"], "symbol": tok.get("symbol"),
                                         "ts": __import__("desk.clock", fromlist=["x"]).iso(), "playbook": decision.get("playbook"),
                                         "decision": decision.get("action"), "conviction": (conv or {}).get("conviction"),
                                         "level": (conv or {}).get("level"), "style": (conv or {}).get("style"),
                                         "features": json.dumps((conv or {}).get("features")),
                                         "entry_conviction_top": json.dumps((conv or {}).get("top")),
                                         "regime_heat": (getattr(getattr(self.desk, "regime", None), "state", None) or {}).get("heat"),
                                         "p_runner": decision.get("p_runner")})
            return key
        except Exception as e:
            log.warning("brain_obs insert failed: %s", e)

    def record_outcome(self, trade):
        """Closed trade: outcome + structured cause."""
        try:
            cause, factors = explain(trade, self.desk.paths.path(trade["id"]) if getattr(self.desk, "paths", None) else [])
            conv = _j(trade.get("conviction_features")) or {}
            self.db.insert("brain_obs", {"obs_key": f"closed:{trade['id']}", "kind": "closed", "trade_id": trade["id"],
                                         "mint": trade["mint"], "symbol": trade.get("symbol"), "ts": trade.get("closed_at"),
                                         "playbook": trade.get("playbook"), "decision": trade.get("decision"),
                                         "conviction": trade.get("conviction"), "level": trade.get("conviction_level"),
                                         "style": trade.get("trade_style"), "features": json.dumps(conv),
                                         "outcome_pct": trade.get("pnl_pct"), "win": 1 if (trade.get("pnl_pct") or 0) > 0 else 0,
                                         "mfe_pct": trade.get("mfe_pct"), "mae_pct": trade.get("mae_pct"), "cause": cause,
                                         "cause_factors": json.dumps(factors)})
            trade["outcome_cause"], trade["outcome_factors"] = cause, factors
        except Exception as e:
            log.warning("brain_obs outcome failed: %s", e)

    def record_shadow(self, row):
        try:
            f = row.get("inputs") if isinstance(row.get("inputs"), dict) else {}
            cf = conviction_features(f, row.get("ev") or 0.0)
            self.db.insert("brain_obs", {"obs_key": f"shadow:{row.get('sid')}", "kind": "shadow", "mint": row.get("mint"),
                                         "symbol": row.get("symbol"), "ts": row.get("ts"), "playbook": row.get("playbook"),
                                         "decision": row.get("decision"), "conviction": round(self.score(cf), 2),
                                         "level": self.level(self.score(cf)), "features": json.dumps(cf),
                                         "outcome_pct": row.get("sim_pnl")})
        except Exception as e:
            log.warning("brain_obs shadow failed: %s", e)

    # ------------------------------------------------------------------ learning
    def rows(self):
        rows = [dict(r) for r in self.db.query("SELECT kind, ts, features, outcome_pct FROM brain_obs WHERE outcome_pct IS NOT NULL "
                                               "AND kind IN ('closed','shadow') ORDER BY id")]
        return rows

    def fit_candidate(self, holdout_frac=0.3):
        prior = [C_PRIOR[k] for k in CF]
        cur = [self.state["weights"].get(k, C_PRIOR[k]) for k in CF]
        rows = self.rows()
        X, y, w = [], [], []
        for r in rows:
            f = _j(r["features"]) or {}
            X.append([_num(f.get(k), 1.0 if k == "bias" else 0.0) for k in CF])
            y.append(_clip(float(r["outcome_pct"]), -50, 80))
            w.append(0.5 if r["kind"] == "shadow" else 1.0)
        closed_idx = [i for i, r in enumerate(rows) if r["kind"] == "closed"]
        rep = {"n": len(y), "closed": len(closed_idx)}
        if len(closed_idx) < 40:
            rep["note"] = "need >= 40 closed trades"
            return None, rep
        h = max(12, int(len(closed_idx) * holdout_frac))
        test = set(closed_idx[-h:])
        tr = [i for i in range(len(y)) if i not in test]
        te = sorted(test)
        w_tr = ridge_fit([X[i] for i in tr], [y[i] for i in tr], prior, self.cfg["ridge_lambda"], [w[i] for i in tr])

        def mse(weights):
            return sum((sum(a * b for a, b in zip(weights, X[i])) - y[i]) ** 2 for i in te) / len(te)

        def spread(weights):
            sc = sorted((sum(a * b for a, b in zip(weights, X[i])), y[i]) for i in te)
            k = len(sc) // 2
            return sum(v for _, v in sc[k:]) / max(1, len(sc) - k) - sum(v for _, v in sc[:k]) / max(1, k)
        rep.update(holdout_n=len(te), mse_new=round(mse(w_tr), 1), mse_current=round(mse(cur), 1),
                   spread_new=round(spread(w_tr), 2), spread_current=round(spread(cur), 2))
        if rep["mse_new"] <= rep["mse_current"] and rep["spread_new"] >= rep["spread_current"] - 0.5 and rep["spread_new"] > 0:
            w_all = ridge_fit(X, y, prior, self.cfg["ridge_lambda"], w)
            return dict(zip(CF, [round(v, 3) for v in w_all])), rep
        rep["note"] = "new conviction model did not beat the current one on held-out recent trades"
        return None, rep


def explain(t, path):
    """Structured cause of a closed trade's result + top factors, from the recorded path and exit reason."""
    reason = (t.get("exit_reason") or "").lower()
    pnl = t.get("pnl_pct") or 0.0
    mfe, mae = t.get("mfe_pct") or 0.0, t.get("mae_pct") or 0.0
    won = pnl > 0
    e = t.get("entry_ref") or 1.0
    # buyers fading: buy/sell ratio at entry vs last path point
    bs = [p.get("bs") for p in path if p.get("bs") is not None and p.get("event") != "close"]
    bs_drop = None
    if len(bs) >= 2 and bs[0] > 0:
        bs_drop = bs[-1] / bs[0] - 1
    v5 = [p.get("v5") for p in path if p.get("v5") is not None]
    vol_drop = (v5[-1] / v5[0] - 1) if len(v5) >= 2 and v5[0] else None
    factors = []
    if mfe >= 15:
        factors.append(f"ran to +{mfe:.0f}% at best")
    if mae <= -10:
        factors.append(f"drew down {mae:.0f}%")
    if bs_drop is not None and bs_drop <= -0.4:
        factors.append("buyers faded after entry")
    elif bs_drop is not None and bs_drop >= 0.4:
        factors.append("buyers kept coming")
    if vol_drop is not None and vol_drop <= -0.6:
        factors.append("volume dried up")
    dev = "dev sold" in reason
    if dev:
        factors.append("dev sold")
    if "gapped" in reason:
        factors.append("stop gapped through on a sparse price update")
    # primary cause
    if won:
        if "trail" in reason:
            cause = "won: trailed out after a run"
        elif "smart money selling" in reason:
            cause = "won: exited with smart money"
        elif "scalp take-profit" in reason:
            cause = "won: scalp take-profit"
        elif t.get("partial_taken"):
            cause = "won: banked a partial, rest exited"
        else:
            cause = "won"
    else:
        if dev:
            cause = "lost: dev sold"
        elif "smart money selling" in reason:
            cause = "lost: smart money sold"
        elif "gapped" in reason:
            cause = "lost: stop gapped (price jumped past the stop)"
        elif "no follow-through" in reason:
            cause = "lost: no follow-through"
        elif "sell-pressure" in reason:
            cause = "lost: sell-pressure spike"
        elif "volume faded" in reason:
            cause = "lost: volume dried up"
        elif "time stop" in reason:
            cause = "lost: time stop, never took off"
        elif mfe >= 15:
            cause = "lost: gave back a +{:.0f}% run".format(mfe)
        elif bs_drop is not None and bs_drop <= -0.4:
            cause = "lost: buyers faded after entry"
        elif "liquidity collapsed" in reason:
            cause = "lost: liquidity collapsed"
        elif t.get("playbook") == "post_migration":
            cause = "lost: post-migration dump"
        else:
            cause = "lost: stop hit"
    return cause, factors[:3]


def learned_summary(db, n_recent=600):
    """'Winners usually have X; losers usually have Y' from the brain table."""
    rows = [dict(r) for r in db.query("SELECT kind, level, style, features, outcome_pct, win, cause, mfe_pct FROM brain_obs "
                                      "WHERE kind='closed' ORDER BY id DESC LIMIT ?", (n_recent,))]
    wins = [_j(r["features"]) or {} for r in rows if (r["outcome_pct"] or 0) > 0]
    losses = [_j(r["features"]) or {} for r in rows if (r["outcome_pct"] or 0) <= 0]

    def share(fs, k, thr=0.5):
        return (sum(1 for f in fs if _num(f.get(k)) >= thr) / len(fs)) if fs else 0.0
    traits = []
    for k in CF:
        if k in ("bias", "entry_score", "curve"):
            continue
        thr = 0.5 if k in ("c_hl", "c_above_vwap", "social", "boost", "top10_low", "creator_low", "smart_out") else 0.2
        pw, pl = share(wins, k, thr), share(losses, k, thr)
        traits.append((k, pw, pl, pw - pl))
    win_traits = [f"{C_TEXT.get(k, k)} ({pw:.0%} of winners vs {pl:.0%} of losers)" for k, pw, pl, d in
                  sorted(traits, key=lambda x: -x[3]) if d > 0.05][:3]
    loss_traits = [f"{C_TEXT.get(k, k)} ({pl:.0%} of losers vs {pw:.0%} of winners)" for k, pw, pl, d in
                   sorted(traits, key=lambda x: x[3]) if d < -0.05][:3]
    from collections import Counter
    causes = Counter(r["cause"] for r in rows if r.get("cause"))
    styles = {}
    for r in rows:
        s = r.get("style") or "unclassified"
        d = styles.setdefault(s, {"n": 0, "wins": 0, "sum": 0.0, "ran_50": 0, "faded_after_15": 0})
        d["n"] += 1
        d["wins"] += 1 if (r["outcome_pct"] or 0) > 0 else 0
        d["sum"] += r["outcome_pct"] or 0
        d["ran_50"] += 1 if (r.get("mfe_pct") or 0) >= 50 else 0
        d["faded_after_15"] += 1 if (r.get("mfe_pct") or 0) >= 15 and (r["outcome_pct"] or 0) < 0 else 0
    for s, d in styles.items():
        d["avg_pct"] = round(d.pop("sum") / d["n"], 1) if d["n"] else None
    levels = {}
    for r in rows:
        lv = r.get("level") or "unclassified"
        d = levels.setdefault(lv, {"n": 0, "wins": 0, "s": 0.0})
        d["n"] += 1
        d["wins"] += 1 if (r["outcome_pct"] or 0) > 0 else 0
        d["s"] += r["outcome_pct"] or 0
    for lv, d in levels.items():
        d["avg_pct"] = round(d.pop("s") / d["n"], 1) if d["n"] else None
    return {"closed": len(rows), "win_traits": win_traits, "loss_traits": loss_traits,
            "top_causes": causes.most_common(5), "styles": styles, "levels": levels}
