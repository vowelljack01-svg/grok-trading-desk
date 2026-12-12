"""CALL CUT (Jack Dec 11 8:53 PM CT: "because y'all's calls suck").

Jack's own band: $5-20k coins 5 min to 3 h old. Which call slices pick the coins that go 2x WITHOUT first dropping 40%?

Entries come from the desk's scan history (`snapshots`, every scanned coin ~every 45 s with stream flow, holders and the
ledger tells on each row). A coin is eligible at a read while mcap is $5-20k and age 5-180 min. A SLICE is a rule on what
was visible at that read; its entry for a coin = the coin's first eligible read that passes the rule (one per coin, no
hindsight, filled at that read). Per entry:
  hit   = +100% came before -40% within 3 h (Jack's "2x without dropping 40% first")
  r2x   = +100% within 3 h at all
  rug   = -80% or worse within 3 h, or the coin left the scan and never came back
  jack$ = desk.profilefit.sim with Jack's own exits (half at entry, half at -30%, -40% floor from the average,
          sell half at +30%, trail 40% on the rest, 2 h max) at 0.75% of supply with size-based impact + fees
Features: scan pair (age, mcap, liq, vol, change, buy/sell counts), stream flow (net SOL, buy share, buyers), holders,
ledger rug tells (#402), the call score, and from call_book (only once the call happened): the AI meme read (#384), how
many X accounts posted within 5 min of the call, and how many of those were above-base on the X board built from H1 only.
Cuts are picked on H1 (first 40% of base entries by time) and applied unchanged to H2 (next 40%) and HO (newest 20%).
Logs CALLCUT_START / CALLCUT_BASE / CALLCUT_SINGLE / CALLCUT_PAIR / CALLCUT_DONE. Study only, no live change.
"""
import json
import logging
import threading
import time

from . import callfit, profilefit

log = logging.getLogger("desk.callcut")

FLAG = "callcut_dec12_v2"   # v2: since Dec 12 00Z so rug tells, meme read and X board have first-half coverage
SINCE = "2026-12-12T00:00:00Z"
BAND = (5000.0, 20000.0)
AGE = (5.0, 180.0)
HORIZON_S = 3 * 3600.0
STEP_S = 40.0         # path resolution (snapshots are ~45 s apart)
ENTRY_STEP_S = 90.0   # eligible reads per coin at most every 90 s
MAX_ENTRY_READS = 120
JACK = dict(profilefit.JACK)
NUM = ("age", "mcap", "liq", "v5", "chg5", "chg1h", "liq_mcap", "v5_mcap", "pace", "bs5", "trades5", "per_trade",
       "net_sol", "sol_share", "buy_sol", "flow_buyers", "flow_n", "top10", "top1", "holders", "sm_n", "p_runner",
       "score", "dev_launches", "pace_sol", "early10_hold", "early20_hold", "micro_share", "dup_share", "dev_sold_frac",
       "meme", "x_n", "x_good", "called", "curve")
QS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
MIN_N = 25


def _call_info(db, since):
    """mint -> {t0, meme, x: [(author, mins)]} from call_book (first call per mint)."""
    out = {}
    try:
        rows = db.query("SELECT data FROM call_book WHERE ts >= ? ORDER BY id ASC", (since,))
    except Exception:
        return out
    for r in rows:
        try:
            d = json.loads(dict(r).get("data") or "{}")
        except Exception:
            continue
        m, t0 = d.get("mint"), callfit._f(d.get("t0"))
        if not m or t0 is None or m in out:
            continue
        xs = [(str(a), callfit._f(mins)) for a, mins, *_ in (d.get("x_src") or []) if a]
        pk, lo, end = callfit._f(d.get("peak_pct")) or 0.0, callfit._f(d.get("low_pct")) or 0.0, callfit._f(d.get("end_pct"))
        out[m] = {"t0": t0, "meme": callfit._f(d.get("meme_first")), "x": xs, "peak": pk,
                  "rug": lo <= -80 or (end is not None and end <= -80)}
    return out


def x_board(calls, t_cut):
    """Authors whose early-posted coins (call before t_cut) ran 2x more often than the base. {author: lift}."""
    base, per = [], {}
    for c in calls.values():
        if c["t0"] >= t_cut or not c["x"]:
            continue
        hit = c["peak"] >= 100
        base.append(hit)
        for a, mins in c["x"]:
            if mins is not None and mins <= 5:
                per.setdefault(a, []).append(hit)
    b = sum(base) / len(base) if base else 0
    return {a: (sum(v) / len(v)) / b for a, v in per.items() if len(v) >= 3 and b > 0 and sum(v) / len(v) > b}


def load(rows_iter, calls, good=None):
    """(mint -> {'L': path [{t, px, mcap, liq, stage}], 'E': eligible reads [(idx, feats)]}, last read time)."""
    coins = {}
    end_t = 0.0
    for r in rows_iter:
        m = r.get("mint")
        t = callfit._ts(r.get("ts")) if not isinstance(r.get("ts"), (int, float)) else float(r["ts"])
        px, mc = callfit._f(r.get("price")), callfit._f(r.get("mcap"))
        if not m or t is None or not px or px <= 0 or not mc:
            continue
        end_t = max(end_t, t)
        c = coins.setdefault(m, {"L": [], "E": [], "last_e": -1e18})
        L = c["L"]
        if L and t - L[-1]["t"] < STEP_S:
            continue
        L.append({"t": t, "px": px, "mcap": mc, "liq": callfit._f(r.get("liq")), "stage": r.get("stage")})
        age = callfit._f(r.get("pair_age_min"))
        if (BAND[0] <= mc <= BAND[1] and age is not None and AGE[0] <= age <= AGE[1]
                and t - c["last_e"] >= ENTRY_STEP_S and len(c["E"]) < MAX_ENTRY_READS):
            f = callfit.features(r)
            f["curve"] = 1.0 if (r.get("stage") or "") == "bonding_curve" else 0.0
            ci = calls.get(m)
            if ci and t >= ci["t0"] - 60:
                f["called"] = 1.0
                f["meme"] = ci["meme"]
                early = [a for a, mins in ci["x"] if mins is not None and mins <= 5]
                f["x_n"] = float(len(early))
                f["x_good"] = float(sum(1 for a in early if good and a in good)) if good is not None else None
            else:
                f["called"] = 0.0
            c["E"].append((len(L) - 1, f))
            c["last_e"] = t
    return {m: c for m, c in coins.items() if c["E"]}, end_t


def outcome(L, i, end_t):
    p0, t0 = L[i]["px"], L[i]["t"]
    hit = None
    r2x = rug = False
    lo = 0.0
    for r in L[i + 1:]:
        if r["t"] - t0 > HORIZON_S:
            break
        pct = (r["px"] / p0 - 1) * 100
        lo = min(lo, pct)
        if pct >= 100:
            r2x = True
            if hit is None:
                hit = True
        if pct <= -40 and hit is None:
            hit = False
        if pct <= -80:
            rug = True
    if L[-1]["t"] - t0 < HORIZON_S and end_t - L[-1]["t"] > 900 and not r2x:
        rug = True   # left the scan for good inside the horizon
    return {"hit": bool(hit), "r2x": r2x, "rug": rug}


class Grader:
    def __init__(self, coins, end_t):
        self.coins, self.end_t, self.cache = coins, end_t, {}
        ts = sorted(c["L"][c["E"][0][0]]["t"] for c in coins.values())
        ts = [t for t in ts if t <= end_t - HORIZON_S]
        self.cut1 = ts[int(len(ts) * 0.4)] if ts else 0
        self.cut2 = ts[int(len(ts) * 0.8)] if ts else 0
        self.days = max((ts[-1] - ts[0]) / 86400, 0.5) if ts else 1.0

    def one(self, m, k):
        key = (m, k)
        if key not in self.cache:
            c = self.coins[m]
            i, f = c["E"][k]
            L = c["L"]
            o = outcome(L, i, self.end_t)
            try:
                o["usd"] = profilefit.sim(L, i, L[i]["mcap"] * profilefit.SUPPLY_FRAC, end_t=self.end_t, **JACK)[0]
            except Exception:
                o["usd"] = 0.0
            o["t"] = L[i]["t"]
            self.cache[key] = o
        return self.cache[key]

    def entries(self, rule):
        out = []
        for m, c in self.coins.items():
            for k, (_, f) in enumerate(c["E"]):
                if rule(f):
                    o = self.one(m, k)
                    if o["t"] <= self.end_t - HORIZON_S:
                        out.append(o)
                    break
        return out

    def stats(self, ents):
        res = {}
        for name, lo, hi in (("H1", -1e18, self.cut1), ("H2", self.cut1, self.cut2), ("HO", self.cut2, 1e18)):
            p = [o for o in ents if lo <= o["t"] < hi]
            n = len(p)
            res[name] = {"n": n} if not n else {
                "n": n, "hit": round(100 * sum(o["hit"] for o in p) / n, 1), "r2x": round(100 * sum(o["r2x"] for o in p) / n, 1),
                "rug": round(100 * sum(o["rug"] for o in p) / n, 1), "jack_usd": round(sum(o["usd"] for o in p) / n, 2)}
        res["per_day"] = round(len(ents) / self.days, 1)
        return res


def _cmp(feat, op, cut):
    if op == ">=":
        return lambda f: f.get(feat) is not None and f[feat] >= cut
    return lambda f: f.get(feat) is not None and f[feat] <= cut


def search(g):
    base = g.stats(g.entries(lambda f: True))
    log.info("CALLCUT_BASE %s", json.dumps(base))
    vals = {k: [] for k in NUM}
    for c in g.coins.values():
        for i, f in c["E"]:
            if c["L"][i]["t"] < g.cut1:
                for k in NUM:
                    if f.get(k) is not None:
                        vals[k].append(f[k])
    singles = []
    for k in NUM:
        v = sorted(vals[k])
        if len(v) < 50:
            log.info("CALLCUT_COVER %s", json.dumps({"feat": k, "h1_reads": len(v)}))
            continue
        cuts = sorted({round(v[int(len(v) * q)], 4) for q in QS})
        for cut in cuts:
            for op in (">=", "<="):
                time.sleep(0.001)
                s = g.stats(g.entries(_cmp(k, op, cut)))
                if s["H1"].get("n", 0) < MIN_N:
                    continue
                singles.append({"rule": [k, op, cut], "res": s})
    singles.sort(key=lambda r: -r["res"]["H1"]["hit"])
    for r in singles[:25]:
        log.info("CALLCUT_SINGLE %s", json.dumps(r))
    top = [r for r in singles if r["res"]["H1"]["hit"] > base["H1"].get("hit", 0)][:14]
    pairs = []
    for a in range(len(top)):
        for b in range(a + 1, len(top)):
            ra, rb = top[a]["rule"], top[b]["rule"]
            if ra[0] == rb[0]:
                continue
            fa, fb = _cmp(*ra), _cmp(*rb)
            time.sleep(0.001)
            s = g.stats(g.entries(lambda f, fa=fa, fb=fb: fa(f) and fb(f)))
            if s["H1"].get("n", 0) < MIN_N:
                continue
            pairs.append({"rule": [ra, rb], "res": s})
    pairs.sort(key=lambda r: -r["res"]["H1"]["hit"])
    for r in pairs[:20]:
        log.info("CALLCUT_PAIR %s", json.dumps(r))
    both = sorted(singles + pairs, key=lambda r: -min(r["res"]["H1"]["hit"], r["res"]["H2"].get("hit", 0)))
    for r in both[:10]:
        log.info("CALLCUT_BOTH %s", json.dumps(r))
    return base, singles, pairs


def run(desk, since=None, rows_iter=None, calls=None):
    t_start = time.time()
    if since is None and SINCE:
        since = SINCE
    if since is None:
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 4 * 86400))
    if calls is None:
        calls = _call_info(desk.db, since)
    if rows_iter is None:
        keep = set()
        for r in callfit._stream(desk, since, cols=["mint", "mcap", "pair_age_min"]):
            mc, age = callfit._f(r.get("mcap")), callfit._f(r.get("pair_age_min"))
            if r.get("mint") and mc and BAND[0] <= mc <= BAND[1] and age is not None and AGE[0] <= age <= AGE[1]:
                keep.add(r["mint"])
        rows_iter = (r for r in callfit._stream(desk, since) if r.get("mint") in keep)
    first = sorted(c["t0"] for c in calls.values())
    t_cut = first[int(len(first) * 0.4)] if first else 0
    good = x_board(calls, t_cut)
    coins, end_t = load(rows_iter, calls, good)
    g = Grader(coins, end_t)
    log.info("CALLCUT_START %s", json.dumps({"flag": FLAG, "coins": len(coins), "calls": len(calls), "x_good": len(good),
                                             "days": round(g.days, 2), "build_s": round(time.time() - t_start, 1)}))
    base, singles, pairs = search(g)
    log.info("CALLCUT_DONE %s", json.dumps({"singles": len(singles), "pairs": len(pairs), "graded": len(g.cache),
                                            "secs": round(time.time() - t_start, 1)}))
    try:
        desk.db.set_meta(FLAG, {"at": time.time(), "singles": len(singles), "pairs": len(pairs)})
    except Exception:
        pass
    return base, singles, pairs


def start_once(desk, delay_s=150.0):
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
            log.warning("call cut failed: %s", e)

    th = threading.Thread(target=go, name="callcut", daemon=True)
    th.start()
    return th
