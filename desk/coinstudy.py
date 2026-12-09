"""COIN STUDY (Jack, Dec 9 4:51 AM CT): "do a deep dive ... get coin scores from studying past coins and why they ran, even if
they only run a few hours one day". One-time background job over the desk's own scan history (`snapshots`: every scanned coin
every ~40 s, traded AND skipped, since Dec 7).

For every coin: the features at FIRST SIGHT (what we could have known when we first saw it) and what happened in the next
6 hours from that price (peak, when, the dip before it, rug). Optional: early X authors (twitterapi.io, when the key is set)
for every runner plus an equal sample of non-runners. Results are bucketed per feature for two halves (H1 = first sights
before the median time, H2 = after) so a score can be picked on one half and checked on the other.
Logs COIN_STUDY_START / COIN_STUDY_BUCKETS / COIN_STUDY_X / COIN_STUDY_DONE; rows kept in meta coin_study.
"""
import json
import logging
import random
import threading
import time
from datetime import datetime

log = logging.getLogger("desk.coinstudy")

FLAG = "coin_study_dec9_v1"
COLS = ["mint", "symbol", "ts", "stage", "price", "mcap", "liq", "vol_5m", "vol_1h", "chg_5m", "chg_1h",
        "buys_5m", "sells_5m", "pair_age_min"]


def _ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _stream(desk, since):
    """Yield snapshot rows (dicts) oldest first, on a separate connection for Postgres so the live desk never waits."""
    db = desk.db
    q = f"SELECT {', '.join(COLS)} FROM snapshots WHERE ts >= ? ORDER BY id ASC"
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
                        yield dict(zip(COLS, r))
        finally:
            try:
                conn.close()
            except Exception:
                pass
    else:
        for r in db.query(q, (since,)):
            yield r


def build(rows_iter, horizon_h=6.0, max_pts=900, min_mcap=15000.0, min_liq=5000.0):
    """{mint: {'first': features, 'path': [(t, price)]}} for coins first seen with mcap/liq above the floors."""
    coins = {}
    skip = set()
    for r in rows_iter:
        m = r.get("mint")
        if not m or m in skip:
            continue
        t = _ts(r.get("ts"))
        px = r.get("price")
        if t is None or not px:
            continue
        c = coins.get(m)
        if c is None:
            if (r.get("mcap") or 0) < min_mcap or (r.get("liq") or 0) < min_liq:
                skip.add(m)
                continue
            coins[m] = c = {"first": dict(r, t=t), "path": []}
        if t - c["first"]["t"] > horizon_h * 3600 or len(c["path"]) >= max_pts:
            continue
        c["path"].append((t, float(px)))
    return coins


def features(f):
    mc = float(f.get("mcap") or 0) or None
    b, s = f.get("buys_5m"), f.get("sells_5m")
    return {"age_min": f.get("pair_age_min"), "mcap": f.get("mcap"), "liq": f.get("liq"),
            "liq_mcap": round(f["liq"] / mc, 3) if mc and f.get("liq") else None,
            "v5_mcap": round((f.get("vol_5m") or 0) / mc, 3) if mc else None,
            "v1h_mcap": round((f.get("vol_1h") or 0) / mc, 3) if mc else None,
            "bs5": round((b + 1) / (s + 1), 2) if b is not None and s is not None else None,
            "trades5": (b or 0) + (s or 0) if b is not None else None,
            "chg5": f.get("chg_5m"), "chg1h": f.get("chg_1h"), "stage": f.get("stage")}


def outcome(path):
    if not path:
        return None
    t0, p0 = path[0]
    peak, peak_t, lo_before = p0, t0, p0
    for t, p in path:
        if p > peak:
            peak, peak_t = p, t
    for t, p in path:
        if t > peak_t:
            break
        lo_before = min(lo_before, p)
    low_all = min(p for _, p in path)
    last_t, last_p = path[-1]
    # minutes the price stayed >= +50% (sum of intervals where both ends are >= +50%)
    held50 = 0.0
    for (ta, pa), (tb, pb) in zip(path, path[1:]):
        if pa >= p0 * 1.5 and pb >= p0 * 1.5:
            held50 += (tb - ta) / 60
    return {"peak_pct": round((peak / p0 - 1) * 100, 1), "peak_min": round((peak_t - t0) / 60, 1),
            "dip_before_peak_pct": round((lo_before / p0 - 1) * 100, 1), "low_pct": round((low_all / p0 - 1) * 100, 1),
            "last_pct": round((last_p / p0 - 1) * 100, 1), "seen_min": round((last_t - t0) / 60, 1),
            "held50_min": round(held50, 1), "ran": peak >= p0 * 2.0, "ran50": peak >= p0 * 1.5,
            "rug": low_all <= p0 * 0.1}


BUCKETS = {"age_min": [15, 45, 120, 360], "mcap": [30e3, 60e3, 120e3, 300e3], "liq": [10e3, 20e3, 40e3, 80e3],
           "liq_mcap": [0.1, 0.2, 0.3, 0.5], "v5_mcap": [0.05, 0.15, 0.3, 0.6], "v1h_mcap": [0.3, 1.0, 2.0, 4.0],
           "bs5": [0.9, 1.1, 1.3, 1.6], "trades5": [50, 150, 400, 1000], "chg5": [-5, 0, 10, 30], "chg1h": [0, 25, 75, 200],
           "x_authors": [1, 3, 5, 10], "x_new10": [1, 3, 5, 10]}


def bucket(v, edges):
    if v is None:
        return "na"
    for i, e in enumerate(edges):
        if v < e:
            return f"<{e:g}" if i == 0 else f"{edges[i - 1]:g}-{e:g}"
    return f">={edges[-1]:g}"


def tables(rows, split_t):
    out = {}
    for k, edges in BUCKETS.items():
        tab = {}
        for r in rows:
            b = bucket(r["f"].get(k), edges)
            h = "H1" if r["t0"] < split_t else "H2"
            s = tab.setdefault(b, {"H1": [0, 0, 0, 0], "H2": [0, 0, 0, 0]})[h]
            s[0] += 1
            s[1] += 1 if r["o"]["ran"] else 0
            s[2] += 1 if r["o"]["ran50"] else 0
            s[3] += 1 if r["o"]["rug"] else 0
        out[k] = {b: {h: {"n": v[0], "ran2x": v[1], "ran50": v[2], "rug": v[3]} for h, v in hv.items()} for b, hv in tab.items()}
    return out


def run(desk, since="2026-12-07T19:00:00+00:00", x_sample=150):
    t_start = time.time()
    coins = build(_stream(desk, since))
    rows = []
    for m, c in coins.items():
        if len(c["path"]) < 3:
            continue
        o = outcome(c["path"])
        if o is None:
            continue
        rows.append({"mint": m, "symbol": c["first"].get("symbol"), "t0": c["first"]["t"], "f": features(c["first"]), "o": o})
    rows.sort(key=lambda r: r["t0"])
    split_t = rows[len(rows) // 2]["t0"] if rows else 0
    n_ran = sum(1 for r in rows if r["o"]["ran"])
    log.info("COIN_STUDY_START %s", json.dumps({"coins": len(rows), "ran2x": n_ran, "ran50": sum(1 for r in rows if r["o"]["ran50"]),
                                               "rug": sum(1 for r in rows if r["o"]["rug"]), "split": split_t,
                                               "build_s": round(time.time() - t_start, 1)}))
    # early X authors (twitterapi.io) on every runner + a same-size random sample of the rest
    try:
        from . import xread
        if xread.enabled():
            ran = [r for r in rows if r["o"]["ran50"]][:x_sample]
            rest = [r for r in rows if not r["o"]["ran50"]]
            random.Random(9).shuffle(rest)
            for r in ran + rest[:len(ran)]:
                age = float(r["f"].get("age_min") or 0)
                xr = xread.early_authors(r["mint"], r["t0"] - (age + 120) * 60, desk.cfg, until_ts=r["t0"])
                r["f"]["x_authors"] = xr["authors"] if xr else None
                time.sleep(1.0)
            log.info("COIN_STUDY_X %s", json.dumps({"checked": len(ran) + len(rest[:len(ran)])}))
    except Exception as e:
        log.warning("coin study X part failed: %s", e)
    tabs = tables(rows, split_t)
    for k, v in tabs.items():
        log.info("COIN_STUDY_BUCKETS %s", json.dumps({"feature": k, "buckets": v}))
    top = sorted(rows, key=lambda r: -r["o"]["peak_pct"])[:40]
    for r in top:
        log.info("COIN_STUDY_RUNNER %s", json.dumps({"symbol": r["symbol"], "mint": r["mint"], "f": r["f"], "o": r["o"]}))
    try:
        desk.db.set_meta("coin_study", {"split": split_t, "tables": tabs,
                                        "rows": [{"m": r["mint"], "s": r["symbol"], "t0": r["t0"], "f": r["f"], "o": r["o"]} for r in rows][-3000:]})
        desk.db.set_meta(FLAG, {"at": time.time(), "n": len(rows)})
    except Exception as e:
        log.warning("coin study save failed: %s", e)
    log.info("COIN_STUDY_DONE %s", json.dumps({"coins": len(rows), "secs": round(time.time() - t_start, 1)}))
    return tabs


def start_once(desk, delay_s=120.0):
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
            log.warning("coin study failed: %s", e)

    th = threading.Thread(target=go, name="coinstudy", daemon=True)
    th.start()
    return th


FLAG_X = "coin_study_x_dec9_v1"


def combos(rows, split_t):
    """Early-read combos (first-sight only) x early X authors -> ran2x / ran50 / rug by half."""
    def early(f):
        return (f.get("age_min") or 1e9) < 15 and (f.get("bs5") or 0) >= 1.3 and (f.get("v5_mcap") or 0) >= 0.05 \
            and (f.get("liq_mcap") or 0) >= 0.1
    groups = {
        "all": lambda f: True,
        "young<15": lambda f: (f.get("age_min") or 1e9) < 15,
        "early_read": early,
        "xgrow>=10": lambda f: (f.get("x_new10") or 0) >= 10,
        "xgrow<10": lambda f: f.get("x_new10") is not None and f["x_new10"] < 10,
        "x>=5": lambda f: (f.get("x_authors") or 0) >= 5,
        "x<5": lambda f: f.get("x_authors") is not None and f["x_authors"] < 5,
        "young&x>=5": lambda f: (f.get("age_min") or 1e9) < 15 and (f.get("x_authors") or 0) >= 5,
        "young&x<5": lambda f: (f.get("age_min") or 1e9) < 15 and f.get("x_authors") is not None and f["x_authors"] < 5,
        "early_read&x>=5": lambda f: early(f) and (f.get("x_authors") or 0) >= 5,
        "early_read&x<5": lambda f: early(f) and f.get("x_authors") is not None and f["x_authors"] < 5,
    }
    out = {}
    for name, fn in groups.items():
        g = {"H1": [0, 0, 0, 0], "H2": [0, 0, 0, 0]}
        for r in rows:
            if not fn(r["f"]):
                continue
            s = g["H1" if r["t0"] < split_t else "H2"]
            s[0] += 1
            s[1] += 1 if r["o"]["ran"] else 0
            s[2] += 1 if r["o"]["ran50"] else 0
            s[3] += 1 if r["o"]["rug"] else 0
        out[name] = {h: {"n": v[0], "ran2x": v[1], "ran50": v[2], "rug": v[3]} for h, v in g.items()}
    return out


def run_x(desk, sleep_s=1.0):
    """Add early X authors (CA posts from ~2 h before the pool to first sight) to every coin in the study, then log combos."""
    from . import xread
    st = desk.db.get_meta("coin_study") or {}
    rows = [{"mint": r["m"], "symbol": r.get("s"), "t0": r["t0"], "f": r["f"], "o": r["o"]} for r in st.get("rows") or []]
    split_t = st.get("split") or 0
    if not rows or not xread.enabled():
        log.info("COIN_STUDY_X skipped %s", json.dumps({"rows": len(rows), "x": xread.enabled()}))
        return None
    done = 0
    for r in rows:
        if r["f"].get("x_authors") is not None:
            continue
        age = float(r["f"].get("age_min") or 0)
        xr = xread.early_authors(r["mint"], r["t0"] - (age + 120) * 60, desk.cfg, until_ts=r["t0"])
        if xr is not None:
            r["f"]["x_authors"] = xr["authors"]
            r["f"]["x_posts"] = xr["posts"]
            r["f"]["x_new10"] = xr.get("new_10m") if xr.get("growth_ok", True) else None
            r["f"]["x_more"] = bool(xr.get("more"))
            done += 1
            if done % 20 == 0:   # save as it goes: a deploy restarts the run, and it skips coins already read
                try:
                    desk.db.set_meta("coin_study", {**st, "rows": [{"m": q["mint"], "s": q["symbol"], "t0": q["t0"], "f": q["f"],
                                                                    "o": q["o"]} for q in rows]})
                except Exception:
                    pass
        time.sleep(sleep_s)
    cmb = combos(rows, split_t)
    log.info("COIN_STUDY_X %s", json.dumps({"checked": done, "rows": len(rows)}))
    log.info("COIN_STUDY_COMBOS %s", json.dumps(cmb))
    tab = tables(rows, split_t)
    log.info("COIN_STUDY_BUCKETS %s", json.dumps({"feature": "x_authors", "buckets": tab["x_authors"]}))
    log.info("COIN_STUDY_BUCKETS %s", json.dumps({"feature": "x_new10", "buckets": tab.get("x_new10")}))
    try:
        desk.db.set_meta("coin_study", {**st, "rows": [{"m": r["mint"], "s": r["symbol"], "t0": r["t0"], "f": r["f"], "o": r["o"]} for r in rows],
                                        "combos": cmb})
        desk.db.set_meta(FLAG_X, {"at": time.time(), "n": done})
    except Exception as e:
        log.warning("coin study X save failed: %s", e)
    return cmb


def start_x_once(desk, delay_s=150.0):
    try:
        if desk.db.get_meta(FLAG_X):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        for _ in range(40):   # wait for the main study's rows
            if (desk.db.get_meta("coin_study") or {}).get("rows"):
                break
            time.sleep(30)
        try:
            run_x(desk)
        except Exception as e:
            log.warning("coin study X failed: %s", e)

    th = threading.Thread(target=go, name="coinstudy-x", daemon=True)
    th.start()
    return th
