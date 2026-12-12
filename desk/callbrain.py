"""CALL BRAIN (Jack Dec 11 6:35 PM CT: "Make both bots' brain 10 times bigger and smarter").

A self-learning layer on top of the hand-built call score (desk/callscore.py). Every `refit_h` hours it re-reads the
last 40 h of scan moments (desk/callfit.py: every call moment, what happened in the next 60 min) and learns, per stage
(pump.fun curve / graduated pool), how each reading moves the odds that a call goes +50% BEFORE it falls 20%:
  - one table per feature (stream flow, buy share, buyers, pair volume/txns/$ per trade, age, mcap, pool depth, candle,
    hour move, holders), quintile cut points,
  - plus combos the hand score can't express (net buying x size, buy share x buyers, candle x net buying, age x size,
    volume/mcap x buy/sell count), tertile cut points.
Each bucket is a shrunk log-odds lift (small buckets count for little), the sum is the brain's read.

It only gets a vote after it proves itself: fit on the first half, graded on the second, and the other way round. The
live score + brain points must put more calls that went +50% first into the top 20% of calls than the live score alone
does, in BOTH halves, without more rugs. Otherwise it stays in shadow (logged, no points). Then it refits on everything.
The learned part shows up as score part "brain" (-20..+20). Logs CALLBRAIN_FIT. State in meta call_brain.
"""
import json
import logging
import math
import threading
import time

log = logging.getLogger("desk.callbrain")

FEATS = ("age", "mcap", "liq", "v5", "chg5", "chg1h", "liq_mcap", "v5_mcap", "pace", "bs5", "trades5", "per_trade",
         "net_sol", "sol_share", "buy_sol", "flow_buyers", "flow_n", "top10", "top1", "holders",
         # research tells (Dec 12): learned only where recorded; missing = 'na' bucket
         "dev_launches", "pace_sol", "early10_hold", "early20_hold", "micro_share", "dup_share", "dev_sold_frac")
PAIRS = (("net_sol", "mcap"), ("sol_share", "flow_buyers"), ("chg5", "net_sol"), ("age", "mcap"), ("v5_mcap", "bs5"))
DEFAULTS = {"on": True, "refit_h": 6.0, "hours": 40.0, "shrink": 60.0, "points_per_logit": 8.0, "max_points": 20,
            "top_frac": 0.2, "min_gain_pts": 2.0, "max_rug_gain_pts": 2.0, "min_moments": 600}
STATE = {"model": None}   # {"stages": {stage: {...}}, "active": {stage: bool}, "fit_at": ts, "eval": {...}}
_LOCK = threading.Lock()


def _cuts(vals, k):
    v = sorted(x for x in vals if x is not None)
    if len(v) < k * 20:
        return []
    out = []
    for i in range(1, k):
        c = v[int(len(v) * i / k)]
        if not out or c > out[-1]:
            out.append(c)
    return out


def _b(x, cuts):
    if x is None:
        return "na"
    for i, c in enumerate(cuts):
        if x < c:
            return str(i)
    return str(len(cuts))


def _logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def fit(rows, shrink=60.0):
    """rows = [(features dict, y bool)] -> model {base, feats: {f: [cuts, {bucket: lift}]}, pairs: {...}}."""
    n = len(rows)
    p0 = sum(y for _, y in rows) / max(n, 1)
    base = _logit(p0)
    m = {"base": round(base, 4), "p0": round(p0, 4), "n": n, "feats": {}, "pairs": {}}

    def table(keyf):
        g = {}
        for f, y in rows:
            k = keyf(f)
            a = g.setdefault(k, [0, 0])
            a[0] += 1
            a[1] += 1 if y else 0
        out = {}
        for k, (nn, kk) in g.items():
            pk = (kk + 2 * p0) / (nn + 2)                     # +2 pseudo-calls at the base rate
            out[k] = round((_logit(pk) - base) * nn / (nn + shrink), 4)
        return out

    for ft in FEATS:
        cuts = _cuts([f.get(ft) for f, _ in rows], 5)
        if cuts:
            m["feats"][ft] = [cuts, table(lambda f, ft=ft, cuts=cuts: _b(f.get(ft), cuts))]
    for a, b in PAIRS:
        ca, cb = _cuts([f.get(a) for f, _ in rows], 3), _cuts([f.get(b) for f, _ in rows], 3)
        if ca and cb:
            m["pairs"][f"{a}|{b}"] = [ca, cb, table(lambda f, a=a, b=b, ca=ca, cb=cb: _b(f.get(a), ca) + ":" + _b(f.get(b), cb))]
    return m


def read(m, f):
    """Brain log-odds lift for one call's features (0 = no view)."""
    if not m:
        return 0.0
    s = 0.0
    for ft, (cuts, tab) in m["feats"].items():
        s += tab.get(_b(f.get(ft), cuts), 0.0)
    for key, (ca, cb, tab) in m["pairs"].items():
        a, b = key.split("|")
        s += 0.5 * tab.get(_b(f.get(a), ca) + ":" + _b(f.get(b), cb), 0.0)   # half weight: overlaps the single tables
    return s


def points(lift, cfg=None):
    c = {**DEFAULTS, **(cfg or {})}
    return int(max(-c["max_points"], min(c["max_points"], round(lift * c["points_per_logit"]))))


def _top(rows, key, frac):
    rs = sorted(rows, key=key, reverse=True)
    top = rs[:max(1, int(len(rs) * frac))]
    n = len(top)
    return {"n": n, "c50": round(100 * sum(o["c50"] for _, o in top) / n, 1),
            "c20": round(100 * sum(o["c20"] for _, o in top) / n, 1),
            "rug": round(100 * sum(o["rug"] for _, o in top) / n, 1),
            "usd": round(sum(o["usd"] for _, o in top) / n, 2)}


def _y(o):
    """Target: a CLEAN runner, +50% before -20% and no -80% rug inside the hour (Jack: never buy rugs). First fit on
    plain +50%-first (Dec 12 00:42Z) lifted graduated top calls +7-9 pts but rugs 10-11% -> 18-23%."""
    return bool(o["c50"]) and not o["rug"]


def evaluate(train, test, cfg=None):
    """Fit on train; on test compare the top calls by live score vs live score + brain points."""
    c = {**DEFAULTS, **(cfg or {})}
    m = fit([(f, _y(o)) for f, o in train], c["shrink"])
    live = _top(test, lambda r: (r[0].get("score") or 0), c["top_frac"])
    combo = _top(test, lambda r: (r[0].get("score") or 0) + points(read(m, r[0]), c), c["top_frac"])
    brain = _top(test, lambda r: read(m, r[0]), c["top_frac"])
    return {"live": live, "combo": combo, "brain_only": brain}


def refit(desk, cfg=None, now=None):
    """One refit over the scan history. Returns the stored model."""
    from . import callfit
    c = {**DEFAULTS, **(cfg or {})}
    now = now or time.time()
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - c["hours"] * 3600))
    pairs = callfit.collect(callfit._stream(desk, since))
    pairs = [(mo, o) for mo, o in pairs if mo.t0 <= now - callfit.HORIZON_S and mo.kind == "cand"]
    model = {"fit_at": now, "stages": {}, "active": {}, "eval": {}}
    for stage in ("bonding_curve", "graduated"):
        P = [(mo.f, o, mo.t0) for mo, o in pairs if mo.stage == stage]
        if len(P) < c["min_moments"]:
            continue
        ts = sorted(t for _, _, t in P)
        split = ts[len(ts) // 2]
        H1 = [(f, o) for f, o, t in P if t < split]
        H2 = [(f, o) for f, o, t in P if t >= split]
        e12, e21 = evaluate(H1, H2, c), evaluate(H2, H1, c)
        ok = all(e["combo"]["c50"] - e["live"]["c50"] >= c["min_gain_pts"] and
                 e["combo"]["rug"] - e["live"]["rug"] <= c["max_rug_gain_pts"] for e in (e12, e21))
        model["stages"][stage] = fit([(f, _y(o)) for f, o, _ in P], c["shrink"])
        model["active"][stage] = bool(ok)
        model["eval"][stage] = {"n": len(P), "fit_H1_test_H2": e12, "fit_H2_test_H1": e21}
        log.info("CALLBRAIN_FIT %s", json.dumps({"stage": stage, "n": len(P), "active": ok, "H1->H2": e12, "H2->H1": e21}))
    with _LOCK:
        STATE["model"] = model
    try:
        desk.db.set_meta("call_brain", model)
    except Exception:
        log.exception("call brain save failed")
    return model


def lift_for(tok, holders=None):
    """(points, active) for a live call from the stored model; (0, False) when no model for the stage."""
    with _LOCK:
        model = STATE.get("model")
    if not model:
        return 0, False
    stage = str((tok or {}).get("stage") or "")
    m = (model.get("stages") or {}).get(stage)
    if not m:
        return 0, False
    from .callfit import features
    h = holders or {}
    row = {"pair_age_min": tok.get("pair_age_min"), "mcap": tok.get("mcap"), "liq": tok.get("liq_usd"),
           "vol_5m": tok.get("vol_5m"), "vol_1h": tok.get("vol_1h"), "chg_5m": tok.get("chg_5m"), "chg_1h": tok.get("chg_1h"),
           "buys_5m": tok.get("buys_5m"), "sells_5m": tok.get("sells_5m"), "flow_buy_sol": tok.get("flow_buy_sol"),
           "flow_sell_sol": tok.get("flow_sell_sol"), "flow_buyers": tok.get("flow_buyers"), "flow_n": tok.get("flow_n"),
           "top10_pct": h.get("top10_pct", tok.get("top10_pct")), "top1_pct": h.get("top1_pct", tok.get("top1_pct")),
           "holders": h.get("total_holders", tok.get("holders")), "stage": stage,
           **{k: tok.get(k) for k in ("dev_launches", "pace_sol", "early10_hold", "early20_hold", "micro_share", "dup_share",
                                      "dev_sold_frac")}}
    f = features(row, with_score=False)
    return points(read(m, f)), bool((model.get("active") or {}).get(stage))


def load(desk):
    try:
        m = desk.db.get_meta("call_brain")
        if m:
            with _LOCK:
                STATE["model"] = m
    except Exception:
        pass


def start(desk, cfg=None, delay_s=180.0):
    c = {**DEFAULTS, **(cfg or {})}
    if not c["on"]:
        return None
    load(desk)

    def loop():
        time.sleep(delay_s)
        while True:
            try:
                refit(desk, c)
            except Exception as e:
                log.warning("call brain refit failed: %s", e)
            time.sleep(c["refit_h"] * 3600)

    th = threading.Thread(target=loop, name="callbrain", daemon=True)
    th.start()
    return th
