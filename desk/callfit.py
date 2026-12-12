"""CALL FIT (Jack Dec 11 2:31 PM CT: "Improve the call bot, dial it in, deep dive on it now").

The call score (desk/callscore.py) decides which coins reach the AI. CALL_FOLLOW showed the old score did not rank
(runners ~20% at every score). This one-time job re-reads the desk's own scan history (`snapshots`, every scanned coin
every ~45 s with the on-chain stream flow and holders recorded on each row) and asks, for every CALL MOMENT (a scan row
the call bot would have sent: verdict 'candidate', one per coin per `gap_min` minutes; plus each coin's first sighting):
what happened in the next 60 minutes from that price?
  r50 / r100  peak +50% / +100% within 60 min
  rug         fell 80%+ within 60 min
  sim         $ on a $20 buy: +20% take or -20% stop (filled at the price seen, so gaps count), else out at 30 min,
              5% round-trip cost (the bot's measured cost). Dollars, not hit rates, decide.
Every feature is bucketed with cut points picked on H1 (first half by time) and applied unchanged to H2, so a split that
only holds in one half is visible. The current call score is graded the same way, and a simple additive score is fit on
one half and tested on the other (both directions). Logs CALLFIT_START / CALLFIT_FEAT / CALLFIT_SCORE / CALLFIT_MODEL /
CALLFIT_DONE. Runs once per FLAG on a background thread with its own DB connection (the live desk never waits).
"""
import json
import logging
import math
import threading
import time

from .coinstudy import _ts

log = logging.getLogger("desk.callfit")

FLAG = "callfit_dec11_v2"   # v2: clean20/clean50 (+20/+50 before -20) + candidate score variants
COLS = ["mint", "symbol", "ts", "stage", "verdict", "price", "mcap", "liq", "vol_5m", "vol_1h", "chg_5m", "chg_1h",
        "buys_5m", "sells_5m", "buys_1h", "sells_1h", "pair_age_min", "signal_strength", "sm_n", "sm_q", "sm_out",
        "flow_buy_sol", "flow_sell_sol", "flow_n", "flow_buyers", "top1_pct", "top10_pct", "holders", "p_runner",
        "dev_launches", "pace_sol", "early10_hold", "early20_hold", "micro_share", "dup_share", "dev_sold_frac"]
TELLS = ("dev_launches", "pace_sol", "early10_hold", "early20_hold", "micro_share", "dup_share", "dev_sold_frac")
HORIZON_S = 3600.0
SIM_S = 1800.0
COST = 0.05


def _stream(desk, since, cols=COLS):
    db = desk.db
    q = f"SELECT {', '.join(cols)} FROM snapshots WHERE ts >= ? ORDER BY id ASC"
    if getattr(db, "kind", "") == "postgres":
        conn = db._pg.connect(db.url, autocommit=True, prepare_threshold=None)
        try:
            with conn.cursor() as cur:
                cur.execute(db._sql(q), (since,))
                while True:
                    rows = cur.fetchmany(5000)
                    if not rows:
                        break
                    for r in rows:
                        yield dict(zip(cols, r))
        finally:
            try:
                conn.close()
            except Exception:
                pass
    else:
        for r in db.query(q, (since,)):
            yield dict(r)


def _f(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def features(r, with_score=True):
    """What the call bot could see at the moment (scan pair + stream flow + holders) + the current call score."""
    mc, liq, v5, v1 = _f(r.get("mcap")), _f(r.get("liq")), _f(r.get("vol_5m")), _f(r.get("vol_1h"))
    b5, s5 = _f(r.get("buys_5m")), _f(r.get("sells_5m"))
    fb, fs, fn = _f(r.get("flow_buy_sol")), _f(r.get("flow_sell_sol")), _f(r.get("flow_buyers"))
    f = {"age": _f(r.get("pair_age_min")), "mcap": mc, "liq": liq, "v5": v5,
         "chg5": _f(r.get("chg_5m")), "chg1h": _f(r.get("chg_1h")),
         "liq_mcap": liq / mc if liq and mc else None, "v5_mcap": v5 / mc if v5 is not None and mc else None,
         "pace": v5 / (v1 / 12) if v5 is not None and v1 else None,
         "bs5": (b5 + 1) / (s5 + 1) if b5 is not None and s5 is not None else None,
         "trades5": b5 + s5 if b5 is not None and s5 is not None else None,
         "per_trade": v5 / (b5 + s5) if v5 is not None and b5 is not None and s5 is not None and b5 + s5 >= 5 else None,
         "net_sol": fb - fs if fb is not None and fs is not None else None,
         "sol_share": fb / (fb + fs) if fb is not None and fs is not None and fb + fs > 0 else None,
         "buy_sol": fb, "flow_buyers": fn, "flow_n": _f(r.get("flow_n")),
         "top10": _f(r.get("top10_pct")), "top1": _f(r.get("top1_pct")), "holders": _f(r.get("holders")),
         "sm_n": _f(r.get("sm_n")), "sm_q": _f(r.get("sm_q")), "p_runner": _f(r.get("p_runner")),
         "sig": _f(r.get("signal_strength")), **{k: _f(r.get(k)) for k in TELLS}}
    if not with_score:
        return f
    try:
        from . import callscore
        tok = {"buys_5m": r.get("buys_5m"), "sells_5m": r.get("sells_5m"), "vol_5m": r.get("vol_5m"), "vol_1h": r.get("vol_1h"),
               "liq_usd": r.get("liq"), "mcap": r.get("mcap"), "chg_5m": r.get("chg_5m"), "chg_1h": r.get("chg_1h"),
               "pair_age_min": r.get("pair_age_min"), "stage": r.get("stage"), "flow_buy_sol": r.get("flow_buy_sol"),
               "flow_sell_sol": r.get("flow_sell_sol"), "flow_buyers": r.get("flow_buyers")}
        f["score"], _ = callscore.score(tok, {"top10_pct": r.get("top10_pct")}, brain=False)
    except Exception:
        f["score"] = None
    if f["score"] is not None:
        f.update(variants(f, str(r.get("stage") or "")))
    return f


def variants(f, stage):
    """Candidate call-score changes graded next to the live score (same moments, same halves)."""
    s0 = f["score"]
    curve = stage == "bonding_curve"
    mc, c1, age, net = f.get("mcap"), f.get("chg1h"), f.get("age"), f.get("net_sol")
    dead = -15 if curve and mc is not None and mc < 2500 else 0                      # tiny curve coin: r50 6/5%
    flat = -10 if curve and c1 is not None and c1 < 10 and (age or 0) >= 10 else 0   # curve coin not moving
    strong = 10 if curve and net is not None and net >= 12 else 0
    g = 0
    if not curve:
        v5m = f.get("v5_mcap")
        g += 10 if age is not None and age < 75 else 0
        g += -15 if v5m is not None and v5m < 0.005 else 0
    cl = lambda x: max(0, min(100, x))
    return {"v3a": cl(s0 + dead + flat), "v3b": cl(s0 + dead + flat + strong), "v3g": cl(s0 + g)}


class Moment:
    __slots__ = ("mint", "t0", "p0", "kind", "stage", "f", "peak", "low", "last", "sim", "sim_open", "c50")

    def __init__(self, mint, t0, p0, kind, stage, f):
        self.mint, self.t0, self.p0, self.kind, self.stage, self.f = mint, t0, p0, kind, stage, f
        self.peak = self.low = self.last = 0.0
        self.sim, self.sim_open = None, True
        self.c50 = None   # True = +50% came before -20% (a runner you could have held), False = -20% first

    def see(self, t, px):
        pct = (px / self.p0 - 1) * 100
        self.peak, self.low, self.last = max(self.peak, pct), min(self.low, pct), pct
        if self.c50 is None:
            if pct >= 50:
                self.c50 = True
            elif pct <= -20:
                self.c50 = False
        if self.sim_open:
            if pct >= 20:
                self.sim, self.sim_open = 20.0, False
            elif pct <= -20:
                self.sim, self.sim_open = max(-99.0, pct), False
            elif t - self.t0 >= SIM_S:
                self.sim, self.sim_open = pct, False

    def out(self):
        sim = self.sim if self.sim is not None else self.last
        return {"r50": self.peak >= 50, "r100": self.peak >= 100, "rug": self.low <= -80, "c20": self.sim == 20.0,
                "c50": bool(self.c50),
                "usd": round(20 * ((1 + sim / 100) * (1 - COST) - 1), 3), "peak": self.peak}


def collect(rows_iter, gap_min=20.0, horizon_s=HORIZON_S):
    """[(Moment, outcome)] for every candidate moment (one per coin per gap_min) and every first sighting."""
    open_, done, last_cand, seen = {}, [], {}, set()
    for r in rows_iter:
        m, px = r.get("mint"), _f(r.get("price"))
        if not m or not px or px <= 0:
            continue
        t = _ts(r.get("ts"))
        if t is None:
            continue
        L = open_.get(m)
        if L:
            keep = []
            for mo in L:
                if t - mo.t0 > horizon_s:
                    done.append(mo)
                else:
                    mo.see(t, px)
                    keep.append(mo)
            open_[m] = L = keep
        new = []
        if m not in seen:
            seen.add(m)
            if (_f(r.get("pair_age_min")) or 1e9) <= 60:   # a true first sight (not a coin already old at the window start)
                new.append("first")
        if r.get("verdict") == "candidate" and t - last_cand.get(m, -1e18) >= gap_min * 60:
            last_cand[m] = t
            new.append("cand")
        if new:
            f = features(r)
            for k in new:
                open_.setdefault(m, []).append(Moment(m, t, px, k, str(r.get("stage") or ""), f))
    for L in open_.values():
        done.extend(L)
    return [(mo, mo.out()) for mo in done]


def _cuts(vals, k=5):
    v = sorted(x for x in vals if x is not None)
    if len(v) < k * 10:
        return []
    cuts = []
    for i in range(1, k):
        c = v[int(len(v) * i / k)]
        if not cuts or c > cuts[-1]:
            cuts.append(c)
    return cuts


def _b(x, cuts):
    if x is None:
        return "na"
    for i, c in enumerate(cuts):
        if x < c:
            return i
    return len(cuts)


def _agg(items):
    n = len(items)
    if not n:
        return None
    # compact: [n, r50 %, r100 %, rug %, $ per $20 trade, +20 before -20 %, +50 before -20 %]
    return [n, round(100 * sum(o["r50"] for o in items) / n), round(100 * sum(o["r100"] for o in items) / n),
            round(100 * sum(o["rug"] for o in items) / n), round(sum(o["usd"] for o in items) / n, 2),
            round(100 * sum(o.get("c20", False) for o in items) / n), round(100 * sum(o.get("c50", False) for o in items) / n)]


FEATS = ("score", "v3a", "age", "mcap", "liq", "v5", "chg5", "chg1h", "liq_mcap", "v5_mcap", "pace", "bs5", "trades5", "per_trade",
         "net_sol", "sol_share", "buy_sol", "flow_buyers", "flow_n", "top10", "top1", "holders", "sm_n", "sm_q", "p_runner",
         "sig")


def tables(pairs, split_t):
    """{feature: {bucket_label: {'H1': agg, 'H2': agg}}} with H1 quintile cuts."""
    h1 = [(mo, o) for mo, o in pairs if mo.t0 < split_t]
    res = {}
    for ft in FEATS:
        cuts = _cuts([mo.f.get(ft) for mo, _ in h1])
        if not cuts:
            continue
        g = {}
        for mo, o in pairs:
            bk = _b(mo.f.get(ft), cuts)
            g.setdefault(bk, {"H1": [], "H2": []})["H1" if mo.t0 < split_t else "H2"].append(o)
        lab = {}
        for bk in sorted(g, key=lambda x: (x == "na", x if x != "na" else 0)):
            if bk == "na":
                name = "na"
            else:
                lo = "-inf" if bk == 0 else f"{cuts[bk - 1]:.4g}"
                hi = "inf" if bk == len(cuts) else f"{cuts[bk]:.4g}"
                name = f"{lo}..{hi}"
            lab[name] = [_agg(g[bk]["H1"]), _agg(g[bk]["H2"])]
        res[ft] = {"b": lab}
    return res


def fit(train, test, shrink=40.0):
    """Additive $ score: per feature, the train bucket's mean $ minus the train mean (shrunk toward 0 by n/(n+shrink));
    sum over features -> quintiles on test. Returns test aggregates by score quintile + the weights."""
    if len(train) < 200 or len(test) < 100:
        return None
    base = sum(o["usd"] for _, o in train) / len(train)
    w = {}
    for ft in FEATS:
        if ft == "score":
            continue
        cuts = _cuts([mo.f.get(ft) for mo, _ in train])
        if not cuts:
            continue
        g = {}
        for mo, o in train:
            g.setdefault(_b(mo.f.get(ft), cuts), []).append(o["usd"])
        w[ft] = (cuts, {k: (sum(v) / len(v) - base) * len(v) / (len(v) + shrink) for k, v in g.items()})

    def s(mo):
        return sum(tab.get(_b(mo.f.get(ft), cuts), 0.0) for ft, (cuts, tab) in w.items())

    tr_s = sorted(s(mo) for mo, _ in train)
    qc = [tr_s[int(len(tr_s) * i / 5)] for i in range(1, 5)]
    g = {}
    for mo, o in test:
        g.setdefault(_b(s(mo), qc), []).append(o)
    top = {ft: round(max(tab.values()) - min(tab.values()), 3) for ft, (_, tab) in w.items() if tab}
    return {"by_quintile": {str(k): _agg(v) for k, v in sorted(g.items())},
            "feature_spread_usd": dict(sorted(top.items(), key=lambda kv: -kv[1])[:12])}


def run(desk, hours=40.0):
    t_start = time.time()
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - hours * 3600))
    log.info("CALLFIT_START %s", json.dumps({"since": since, "flag": FLAG}))
    pairs = collect(_stream(desk, since))
    # only moments with a full 60-min window behind them
    cutoff = time.time() - HORIZON_S
    pairs = [(mo, o) for mo, o in pairs if mo.t0 <= cutoff]
    for kind, stage in (("cand", "bonding_curve"), ("cand", "graduated"), ("first", "bonding_curve")):
            P = [(mo, o) for mo, o in pairs if mo.kind == kind and mo.stage == stage]
            if len(P) < 100:
                continue
            ts_ = sorted(mo.t0 for mo, _ in P)
            split = ts_[len(ts_) // 2]
            H1 = [(mo, o) for mo, o in P if mo.t0 < split]
            H2 = [(mo, o) for mo, o in P if mo.t0 >= split]
            head = {"kind": kind, "stage": stage, "n": len(P), "split": time.strftime("%H:%MZ", time.gmtime(split)),
                    "H1": _agg([o for _, o in H1]), "H2": _agg([o for _, o in H2])}
            log.info("CALLFIT_SCORE %s", json.dumps(dict(head, by_score=_score_rows(P, split))))
            for key in ("v3a", "v3b", "v3g"):
                log.info("CALLFIT_VARIANT %s", json.dumps({"kind": kind, "stage": stage, "variant": key,
                                                           "by_score": _score_rows(P, split, key)}))
            for ft, tab in tables(P, split).items():
                if ft not in ("score", "net_sol", "sol_share", "mcap", "age", "chg5", "chg1h", "flow_buyers", "v5_mcap"):
                    continue
                log.info("CALLFIT_FEAT %s", json.dumps({"kind": kind, "stage": stage, "feat": ft, **tab}))
                time.sleep(0.05)
    try:
        desk.db.set_meta(FLAG, {"done": time.time(), "n": len(pairs)})
    except Exception:
        pass
    log.info("CALLFIT_DONE %s", json.dumps({"moments": len(pairs), "secs": round(time.time() - t_start, 1)}))


def _score_rows(P, split, key="score"):
    out = {}
    for lo, hi in ((0, 25), (25, 35), (35, 50), (50, 70), (70, 101)):
        sel = [(mo, o) for mo, o in P if mo.f.get(key) is not None and lo <= mo.f[key] < hi]
        out[f"{lo}-{hi}"] = [_agg([o for mo, o in sel if mo.t0 < split]), _agg([o for mo, o in sel if mo.t0 >= split])]
    return out


def start_once(desk, delay_s=60.0):
    try:
        if desk.db.get_meta(FLAG):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        try:
            run(desk)
        except Exception as e:
            log.warning("call fit failed: %s", e)

    th = threading.Thread(target=go, name="callfit", daemon=True)
    th.start()
    return th
