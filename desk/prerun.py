"""PRE-RUN STUDY (Jack Dec 10 6:05 AM CT: "Yall have to catch these coins before this good 300% pumps that's the key").

The coin study (coinstudy.py) reads each coin at FIRST SIGHT. This one reads every coin at EVERY moment we scanned it
(downsampled to one read per `step_s`) and asks: from this read, did the price reach +300% (and +100%) within the next
`fwd_min` minutes, or fall 80% (rug)? Then it buckets those reads by what we could see at that moment (age, mcap, pool,
volume pace, buy/sell, candle, 1h move, volume acceleration, a flat base) so the call bot can score "about to run" rather
than "already ran". Reads already +100% in 1h are counted separately: they are the chase we stopped in #218.

Two halves by time (H1/H2) so a rule picked on one half is checked on the other. One read per coin per `gap_min` minutes
in the tables, so one long-lived coin can't fill a bucket. Logs PRERUN_START / PRERUN_BUCKETS / PRERUN_COMBO /
PRERUN_RUNNER / PRERUN_DONE. One-time job (meta flag); runs on the live desk's database in a background thread.
"""
import json
import logging
import threading
import time

from .coinstudy import _stream, _ts, bucket

log = logging.getLogger("desk.prerun")

FLAG = "prerun_study_dec10_v6"   # v2: + $ EV per bucket from a simulated trade at each read; v6: exit plans compared (PRERUN_EXITS)
COLS = ["mint", "symbol", "ts", "stage", "price", "mcap", "liq", "vol_5m", "vol_1h", "chg_5m", "chg_1h",
        "buys_5m", "sells_5m", "pair_age_min"]

BUCKETS = {"age_min": [15, 45, 120, 360, 1440], "mcap": [20e3, 40e3, 80e3, 160e3, 400e3],
           "liq_mcap": [0.1, 0.2, 0.3, 0.5], "v5_mcap": [0.02, 0.05, 0.15, 0.3], "accel": [0.5, 1, 2, 4],
           "v5_trend": [0.7, 1, 1.5, 3], "bs5": [0.8, 1, 1.3, 1.8], "trades5": [20, 60, 150, 400],
           "chg5": [-10, -3, 3, 10, 25], "chg1h": [-30, -10, 10, 50, 100], "dd_hi": [-50, -30, -15, -5]}


K = ("t", "px", "mcap", "liq", "vol_5m", "vol_1h", "chg_5m", "chg_1h", "buys_5m", "sells_5m", "pair_age_min", "stage", "ts")


class R(tuple):
    """One compact read (a tuple, to keep memory low over millions of snapshots); r["px"] style access."""
    __slots__ = ()

    def __getitem__(self, k):
        return tuple.__getitem__(self, K.index(k)) if isinstance(k, str) else tuple.__getitem__(self, k)

    def get(self, k, d=None):
        v = self[k]
        return d if v is None else v


def reads(rows_iter, step_s=120.0, min_mcap=8000.0, max_pts=720):
    """({mint: [R, ...]}, {mint: symbol}) downsampled to one read per step_s."""
    coins, last, sym = {}, {}, {}
    for r in rows_iter:
        m, px = r.get("mint"), r.get("price")
        if not m or not px:
            continue
        t = _ts(r.get("ts"))
        if t is None or t - last.get(m, -1e18) < step_s:
            continue
        L = coins.get(m)
        if L is None:
            if (r.get("mcap") or 0) < min_mcap:
                last[m] = t
                continue
            L = coins[m] = []
            sym[m] = r.get("symbol")
        if len(L) >= max_pts:
            continue
        last[m] = t
        L.append(R((t, float(px), r.get("mcap"), r.get("liq"), r.get("vol_5m"), r.get("vol_1h"), r.get("chg_5m"),
                    r.get("chg_1h"), r.get("buys_5m"), r.get("sells_5m"), r.get("pair_age_min"), r.get("stage"),
                    str(r.get("ts")))))
    return coins, sym


def feats(L, i):
    r = L[i]
    mc = float(r.get("mcap") or 0) or None
    v5, v1 = float(r.get("vol_5m") or 0), float(r.get("vol_1h") or 0)
    b, s = r.get("buys_5m"), r.get("sells_5m")
    # 5m volume now vs ~10 min ago; drawdown from the highest read in the last hour
    prev = next((L[j] for j in range(i - 1, -1, -1) if r["t"] - L[j]["t"] >= 540), None)
    hi = max((L[j]["px"] for j in range(i, -1, -1) if r["t"] - L[j]["t"] <= 3600), default=r["px"])
    return {"age_min": r.get("pair_age_min"), "mcap": r.get("mcap"), "stage": r.get("stage"),
            "liq_mcap": round(float(r["liq"]) / mc, 3) if mc and r.get("liq") else None,
            "v5_mcap": round(v5 / mc, 3) if mc else None,
            "accel": round(v5 * 12 / v1, 2) if v1 > 0 else None,
            "v5_trend": round(v5 / float(prev.get("vol_5m") or 0), 2) if prev and prev.get("vol_5m") else None,
            "bs5": round((b + 1) / (s + 1), 2) if b is not None and s is not None else None,
            "trades5": (b or 0) + (s or 0) if b is not None else None,
            "chg5": r.get("chg_5m"), "chg1h": r.get("chg_1h"),
            "dd_hi": round((r["px"] / hi - 1) * 100, 1) if hi else None}


def label(L, i, fwd_min=120.0):
    t0, p0 = L[i]["t"], L[i]["px"]
    hi = lo = p0
    t_hi = t0
    for j in range(i + 1, len(L)):
        if L[j]["t"] - t0 > fwd_min * 60:
            break
        p = L[j]["px"]
        if p > hi:
            hi, t_hi = p, L[j]["t"]
        lo = min(lo, p)
    return {"x4": hi >= 4 * p0, "x2": hi >= 2 * p0, "rug": lo <= 0.2 * p0, "peak_pct": round((hi / p0 - 1) * 100, 1),
            "peak_min": round((t_hi - t0) / 60, 1)}


def sim(L, i, cut=-15.0, take=15.0, trail=15.0, max_min=120.0, cost=4.3, wide_after=None, wide_trail=30.0, end_t=None,
        take_frac=0.5):
    """Our exits, played in time order on the 2-min reads from read i (Grok #8 Dec 10 12:23Z: no hindsight exits).
    Cut at -15% before the take, filled at the read that crossed it (gaps count); half at +15%; the rest trails
    `trail`% off the high (floor at entry), or `wide_trail`% once the high is `wide_after`% up; out at max_min.
    A coin that stops being scanned before the horizon (and before the study's end) is booked -99% on what is held.
    Cost 4.3 pts = 2.81% average young-coin slippage + 0.5% fee each side + fixed fee (Grok)."""
    p0, t0 = L[i]["px"], L[i]["t"]
    hi, half = p0, False
    got = 0.0
    keep = 1.0 - take_frac
    last_r = 0.0
    for j in range(i + 1, len(L)):
        p, t = L[j]["px"], L[j]["t"]
        r = (p / p0 - 1) * 100
        if t - t0 > max_min * 60:
            return (got + (keep if half else 1.0) * last_r) - cost   # last read inside the horizon (Grok)
        last_r = r
        hi = max(hi, p)
        if not half:
            if r <= cut:
                return r - cost
            if r >= take:
                half, got = True, take_frac * min(r, take)   # the live bot sells half on the tick that crosses +15 (Grok)
                continue
        else:
            tr = wide_trail if (wide_after is not None and (hi / p0 - 1) * 100 >= wide_after) else trail
            stop = max(p0, hi * (1 - tr / 100))
            if p <= stop:
                return got + keep * r - cost
    last_t = L[-1]["t"]
    if end_t is not None and last_t - t0 < max_min * 60 and end_t - last_t > 900:
        return got + (keep if half else 1.0) * -99.0 - cost   # vanished from the scan: treat as a rug
    r = (L[-1]["px"] / p0 - 1) * 100
    return (got + (keep if half else 1.0) * r) - cost


# Exit plans to compare on the same entries (Dec 10: no entry bucket pays with base exits; is the exit the leak?).
EXITS = {
    "base": {},
    "cut10": {"cut": -10.0},
    "cut25": {"cut": -25.0},
    "take30_trail20": {"take": 30.0, "trail": 20.0},
    "take50_trail25": {"take": 50.0, "trail": 25.0},
    "freeride_100": {"cut": -30.0, "take": 100.0, "trail": 40.0},
    "scalp_all_15": {"take": 15.0, "take_frac": 1.0},
    "hold_2h": {"cut": -99.0, "take": 1e9},
}
EXIT_GROUPS = ("all", "young<15 curve", "young<45 curve", "young<15", "not_pumped (1h<100)", "pumped (1h>=100)")


def study(coins, gap_min=10.0, fwd_min=120.0, sym=None):
    rows, runners = [], []
    end_t = max((L[-1]["t"] for L in coins.values() if L), default=None)
    for m, L in coins.items():
        if len(L) < 5:
            continue
        nxt = -1e18
        first_run = None
        for i, r in enumerate(L):
            if L[-1]["t"] - r["t"] < fwd_min * 60 * 0.5:
                break   # not enough future left to label
            lab = label(L, i, fwd_min)
            if lab["x4"] and first_run is None:
                first_run = i
            if r["t"] >= nxt:
                nxt = r["t"] + gap_min * 60
                lab = dict(lab, ev=round(sim(L, i, end_t=end_t), 2),
                           ev_wide=round(sim(L, i, wide_after=100.0, end_t=end_t), 2),
                           evx={k: round(sim(L, i, end_t=end_t, **kw), 2) for k, kw in EXITS.items()})
                rows.append({"t": r["t"], "m": m, "f": feats(L, i), "o": lab})
        if first_run is not None:
            i = first_run
            back = {}
            for mins in (10, 30):
                j = next((k for k in range(i, -1, -1) if L[i]["t"] - L[k]["t"] >= mins * 60), None)
                back[f"{mins}m_before"] = feats(L, j) if j is not None else None
            runners.append({"mint": m, "symbol": (sym or {}).get(m), "at": L[i].get("ts"), "f": feats(L, i),
                            "o": label(L, i, fwd_min), **back})
    return rows, runners


def tables(rows, split_t, key_fn=None):
    out = {}
    for k, edges in list(BUCKETS.items()) + [("stage", None)]:
        tab = {}
        for r in rows:
            v = r["f"].get(k)
            b = (v or "na") if edges is None else bucket(v, edges)
            h = "H1" if r["t"] < split_t else "H2"
            s = tab.setdefault(b, {"H1": [0, 0, 0, 0, 0.0], "H2": [0, 0, 0, 0, 0.0]})[h]
            s[0] += 1
            s[1] += r["o"]["x4"]
            s[2] += r["o"]["x2"]
            s[3] += r["o"]["rug"]
            s[4] += r["o"].get("ev", 0.0)
        out[k] = {b: {h: {"n": v[0], "x4": v[1], "x2": v[2], "rug": v[3], "ev_pct": round(v[4] / v[0], 2) if v[0] else None}
                      for h, v in hv.items()} for b, hv in tab.items()}
    return out


COMBOS = {
    "all": lambda f: True,
    "not_pumped (1h<100)": lambda f: (f.get("chg1h") or 0) < 100,
    "pumped (1h>=100)": lambda f: (f.get("chg1h") or 0) >= 100,
    "flat_base (1h -30..+30, 5m -5..+5)": lambda f: -30 <= (f.get("chg1h") or 0) <= 30 and -5 <= (f.get("chg5") or 0) <= 5,
    "waking (v5 trend>=1.5, 5m -3..+10)": lambda f: (f.get("v5_trend") or 0) >= 1.5 and -3 <= (f.get("chg5") or 0) <= 10,
    "base+waking+buyers": lambda f: -30 <= (f.get("chg1h") or 0) <= 50 and (f.get("v5_trend") or 0) >= 1.5
    and -3 <= (f.get("chg5") or 0) <= 10 and (f.get("bs5") or 0) >= 1.3,
    "young<45 not pumped": lambda f: (f.get("age_min") or 1e9) < 45 and (f.get("chg1h") or 0) < 100,
    "small mcap<80k not pumped": lambda f: (f.get("mcap") or 1e12) < 80e3 and (f.get("chg1h") or 0) < 100,
    "young<15": lambda f: (f.get("age_min") or 1e9) < 15,
    "young<15 curve": lambda f: (f.get("age_min") or 1e9) < 15 and f.get("stage") == "bonding_curve",
    "young<45 curve": lambda f: (f.get("age_min") or 1e9) < 45 and f.get("stage") == "bonding_curve",
    "young<45 curve v5/mcap>=0.15": lambda f: (f.get("age_min") or 1e9) < 45 and f.get("stage") == "bonding_curve"
    and (f.get("v5_mcap") or 0) >= 0.15,
    "young<45 curve trades5<400": lambda f: (f.get("age_min") or 1e9) < 45 and f.get("stage") == "bonding_curve"
    and (f.get("trades5") or 0) < 400,
    "curve any age": lambda f: f.get("stage") == "bonding_curve",
    "curve 1h<100": lambda f: f.get("stage") == "bonding_curve" and (f.get("chg1h") or 0) < 100,
    "v5/mcap>=0.3": lambda f: (f.get("v5_mcap") or 0) >= 0.3,
    "accel>=4": lambda f: (f.get("accel") or 0) >= 4,
    "5m>=25": lambda f: (f.get("chg5") or 0) >= 25,
    "pullback 30-50 off 1h high": lambda f: -50 <= (f.get("dd_hi") or 0) < -30,
    "age>=6h": lambda f: (f.get("age_min") or 0) >= 360,
}


def robust(evs):
    """Outlier-proof views of the per-read sim results: a few bad price prints (1000x ticks) can swamp a mean."""
    if not evs:
        return {}
    e = sorted(evs)
    n = len(e)
    cap = [min(x, 300.0) for x in e]
    trim = e[int(n * 0.02): max(int(n * 0.98), int(n * 0.02) + 1)]
    return {"ev_cap300": round(sum(cap) / n, 2), "ev_trim2": round(sum(trim) / len(trim), 2), "ev_median": round(e[n // 2], 2),
            "win_pct": round(100 * sum(1 for x in e if x > 0) / n, 1), "top5_share": round(sum(e[-5:]) / (sum(x for x in e if x > 0) or 1), 2)}


def combos(rows, split_t):
    out = {}
    for name, fn in COMBOS.items():
        g = {"H1": [0, 0, 0, 0, 0.0, 0.0, []], "H2": [0, 0, 0, 0, 0.0, 0.0, []]}
        for r in rows:
            try:
                if not fn(r["f"]):
                    continue
            except Exception:
                continue
            s = g["H1" if r["t"] < split_t else "H2"]
            s[0] += 1
            s[1] += r["o"]["x4"]
            s[2] += r["o"]["x2"]
            s[3] += r["o"]["rug"]
            s[4] += r["o"].get("ev", 0.0)
            s[5] += r["o"].get("ev_wide", 0.0)
            s[6].append(r["o"].get("ev", 0.0))
        out[name] = {h: {"n": v[0], "x4": v[1], "x2": v[2], "rug": v[3], **robust(v[6]),
                         "x4_pct": round(100 * v[1] / v[0], 2) if v[0] else None,
                         "ev_pct": round(v[4] / v[0], 2) if v[0] else None,
                         "ev_wide_pct": round(v[5] / v[0], 2) if v[0] else None} for h, v in g.items()}
    return out


def exit_table(rows, split_t, groups=EXIT_GROUPS):
    """Robust EV per exit plan, per entry group, per half: the same reads under each exit plan."""
    out = {}
    for name in groups:
        fn = COMBOS[name]
        g = {}
        for r in rows:
            try:
                if not fn(r["f"]):
                    continue
            except Exception:
                continue
            h = "H1" if r["t"] < split_t else "H2"
            for k, v in (r["o"].get("evx") or {}).items():
                g.setdefault(k, {"H1": [], "H2": []})[h].append(v)
        out[name] = {k: {h: dict(n=len(v), **robust(v)) for h, v in hv.items()} for k, hv in g.items()}
    return out


def run(desk, since="2026-12-08T00:00:00+00:00"):
    t_start = time.time()
    coins, sym = reads(_stream(desk, since))
    rows, runners = study(coins, sym=sym)
    rows.sort(key=lambda r: r["t"])
    split_t = rows[len(rows) // 2]["t"] if rows else 0
    log.info("PRERUN_START %s", json.dumps({"coins": len(coins), "reads": len(rows), "x4": sum(r["o"]["x4"] for r in rows),
                                            "x2": sum(r["o"]["x2"] for r in rows), "runners": len(runners),
                                            "split": split_t, "build_s": round(time.time() - t_start, 1)}))
    tabs = tables(rows, split_t)
    for k, v in tabs.items():
        log.info("PRERUN_BUCKETS %s", json.dumps({"feature": k, "buckets": v}))
    cmb = combos(rows, split_t)
    log.info("PRERUN_COMBO %s", json.dumps(cmb))
    ext = exit_table(rows, split_t)
    for name, v in ext.items():
        log.info("PRERUN_EXITS %s", json.dumps({"group": name, "plans": v}))
    for r in sorted(runners, key=lambda r: -r["o"]["peak_pct"])[:60]:
        log.info("PRERUN_RUNNER %s", json.dumps(r, default=str))
    try:
        desk.db.set_meta("prerun_study", {"split": split_t, "tables": tabs, "combos": cmb, "exits": ext, "runners": runners[:300]})
        desk.db.set_meta(FLAG, {"at": time.time(), "n": len(rows)})
    except Exception as e:
        log.warning("prerun study save failed: %s", e)
    log.info("PRERUN_DONE %s", json.dumps({"reads": len(rows), "runners": len(runners), "secs": round(time.time() - t_start, 1)}))
    return tabs, cmb, runners


def start_once(desk, delay_s=90.0):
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
            log.warning("prerun study failed: %s", e)

    th = threading.Thread(target=go, name="prerun", daemon=True)
    th.start()
    return th


FLAG_X = "prerun_x_dec10_v1"


def x_bucket(a):
    return "na" if a is None else "0" if a == 0 else "1-2" if a <= 2 else "3-5" if a <= 5 else "6+"


def x_table(rows, split_t):
    out = {}
    for r in rows:
        b = x_bucket(r["f"].get("x_auth"))
        g = out.setdefault(b, {"H1": [0, 0, 0, 0, []], "H2": [0, 0, 0, 0, []]})["H1" if r["t"] < split_t else "H2"]
        g[0] += 1
        g[1] += r["o"]["x4"]
        g[2] += r["o"]["x2"]
        g[3] += r["o"]["rug"]
        g[4].append(r["o"].get("ev", 0.0))
    return {b: {h: {"n": v[0], "x4": v[1], "x2": v[2], "rug": v[3], **robust(v[4])} for h, v in hv.items()}
            for b, hv in out.items()}


def run_x(desk, since="2026-12-08T00:00:00+00:00", max_coins=250, age_max=45.0, fetch=None):
    """X SENTIMENT ON YOUNG COINS (Jack Dec 10 6:34 AM CT "keep running the numbers and add x sentiment into that"):
    for each young (<45 min) bonding-curve coin, its first young read; distinct X authors posting the CA from 30 min
    before launch up to that read (no look-ahead), then outcome and sim EV by author bucket, both halves.
    twitterapi.io spend is capped by xread's monthly budget."""
    from . import xread
    if fetch is None and not xread.enabled():
        log.info("PRERUN_X %s", json.dumps({"skipped": "no TWITTERAPI_KEY"}))
        return None
    coins, sym = reads(_stream(desk, since))
    rows, _ = study(coins, sym=sym)
    rows.sort(key=lambda r: r["t"])
    seen, pick = set(), []
    for r in rows:
        f = r["f"]
        if r["m"] in seen or f.get("stage") != "bonding_curve" or (f.get("age_min") is None) or f["age_min"] >= age_max:
            continue
        seen.add(r["m"])
        pick.append(r)
    pick = pick[-max_coins:]
    split_t = pick[len(pick) // 2]["t"] if pick else 0
    done = 0
    for r in pick:
        age = float(r["f"].get("age_min") or 0)
        try:
            xr = xread.early_authors(r["m"], r["t"] - (age + 30) * 60, desk.cfg, until_ts=r["t"], fetch=fetch)
        except Exception:
            xr = None
        r["f"]["x_auth"] = xr.get("authors") if xr else None
        done += 1
        if fetch is None:
            time.sleep(1.0)
    tab = x_table(pick, split_t)
    log.info("PRERUN_X %s", json.dumps({"coins": len(pick), "checked": done, "split": split_t, "by_authors": tab}))
    try:
        desk.db.set_meta("prerun_x", {"tab": tab, "n": len(pick)})
        desk.db.set_meta(FLAG_X, {"at": time.time(), "n": len(pick)})
    except Exception as e:
        log.warning("prerun x save failed: %s", e)
    return tab


def start_x_once(desk, delay_s=240.0):
    try:
        if desk.db.get_meta(FLAG_X):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        try:
            run_x(desk)
        except Exception as e:
            log.warning("prerun x study failed: %s", e)

    th = threading.Thread(target=go, name="prerun_x", daemon=True)
    th.start()
    return th
