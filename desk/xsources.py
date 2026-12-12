"""X SOURCE BOARD (Jack Dec 11 8:13 PM CT: "Just research X really hard, it's gonna take a lot of research").

Grades every X account we have read on a called coin by what the coin did after the call (call_book rows carry x_src
from desk/xread.SEEN via desk/callfollow.py). An account is "early" on a coin when its first post came no later than
5 minutes after the call. Per account, over the early coins:
  n        coins it was early on
  run2x    share that peaked +100% or more within 2 h of the call
  run5x    share that peaked +400% or more
  rug      share that ended or bottomed at -80% or worse
  lift     run2x share / the base run2x share of all calls with any X read
The board is split in halves by call time: an account counts as PROVEN only with n >= min_n early coins in EACH half and
lift > 1 in both. Info only: nothing here changes a buy until a both-halves grade backs it (docs/BRAIN.md).
Seed accounts from Grok's X research (desk/x_sources_seed.json) are listed with their seed note so we can see if they hold.
"""
import json
import logging
import os
import statistics
import time

log = logging.getLogger("desk.xsources")

EARLY_MIN = 5.0
SEED_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "x_sources_seed.json")


def _seed():
    try:
        with open(SEED_PATH) as f:
            return {str(r.get("handle", "")).lstrip("@").lower(): r for r in json.load(f) if r.get("handle")}
    except Exception:
        return {}


def _rows(db, since_iso):
    out = []
    for r in db.query("SELECT ts, data FROM call_book WHERE ts >= ? ORDER BY id ASC", (since_iso,)):
        r = dict(r)
        try:
            d = json.loads(r.get("data") or "{}")
        except Exception:
            continue
        if d.get("x_src") and d.get("verdict") != "unseen":
            d["_ts"] = r.get("ts")
            out.append(d)
    return out


def _outcome(d):
    peak = float(d.get("peak_pct") or 0.0)
    low = float(d.get("low_pct") or 0.0)
    end = d.get("end_pct")
    rug = low <= -80 or (end is not None and float(end) <= -80) or (d.get("pnl_pct") is not None and float(d["pnl_pct"]) <= -90)
    return peak, rug


def _stats(items, base2):
    n = len(items)
    if not n:
        return {"n": 0}
    r2 = sum(1 for p, _ in items if p >= 100) / n
    return {"n": n, "run2x": round(r2, 3), "run5x": round(sum(1 for p, _ in items if p >= 400) / n, 3),
            "rug": round(sum(1 for _, g in items if g) / n, 3), "med_peak": round(statistics.median(p for p, _ in items), 1),
            "lift": round(r2 / base2, 2) if base2 else None}


def board(db, days=7, min_n=3, now=None, top=40):
    now = time.time() if now is None else now
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - days * 86400))
    rows = _rows(db, since)
    if not rows:
        return {"calls": 0, "authors": [], "note": "no call_book rows with X authors yet"}
    tsl = sorted(d["_ts"] for d in rows)
    mid = tsl[len(tsl) // 2]
    base = {"all": [], "h1": [], "h2": []}
    per = {}
    for d in rows:
        o = _outcome(d)
        h = "h1" if d["_ts"] < mid else "h2"
        base["all"].append(o)
        base[h].append(o)
        for a, mins, fol, tpl in d["x_src"]:
            if mins is None or float(mins) > EARLY_MIN:
                continue
            e = per.setdefault(str(a), {"all": [], "h1": [], "h2": [], "fol": None, "tpl": 0, "mcap": [], "lead": []})
            e["all"].append(o)
            e[h].append(o)
            e["fol"] = fol if fol is not None else e["fol"]
            e["tpl"] += 1 if tpl else 0
            e["lead"].append(-float(mins))
            if d.get("mcap0"):
                e["mcap"].append(float(d["mcap0"]))
    b = {k: _stats(v, None) for k, v in base.items()}
    seed = _seed()
    out = []
    for a, e in per.items():
        s_all = _stats(e["all"], b["all"].get("run2x"))
        s1, s2 = _stats(e["h1"], b["h1"].get("run2x")), _stats(e["h2"], b["h2"].get("run2x"))
        proven = (s1.get("n", 0) >= min_n and s2.get("n", 0) >= min_n and (s1.get("lift") or 0) > 1 and (s2.get("lift") or 0) > 1)
        row = dict(s_all, handle=a, h1=s1, h2=s2, proven=proven, followers=e["fol"],
                   template_share=round(e["tpl"] / max(1, len(e["all"])), 2),
                   med_lead_min=round(statistics.median(e["lead"]), 1) if e["lead"] else None,
                   med_mcap_call=round(statistics.median(e["mcap"])) if e["mcap"] else None)
        if a.lower() in seed:
            row["seed"] = seed[a.lower()].get("note") or True
        out.append(row)
    ranked = sorted((r for r in out if r["n"] >= min_n), key=lambda r: (r["proven"], r.get("lift") or 0, r["n"]), reverse=True)
    worst = sorted((r for r in out if r["n"] >= min_n), key=lambda r: (r["rug"], -(r.get("lift") or 0)), reverse=True)
    seeds_seen = [r for r in out if r.get("seed")]
    return {"calls": len(rows), "since": since, "split": mid, "base": b, "authors_seen": len(out), "min_n": min_n,
            "proven": [r["handle"] for r in ranked if r["proven"]], "top": ranked[:top], "worst": worst[:15],
            "seeds": sorted(seeds_seen, key=lambda r: -r["n"])[:40]}


def log_board(db, now=None):
    bd = board(db, now=now, top=15)
    slim = {"calls": bd.get("calls"), "base": bd.get("base"), "authors_seen": bd.get("authors_seen"), "proven": bd.get("proven"),
            "top": [{k: r.get(k) for k in ("handle", "n", "run2x", "run5x", "rug", "lift", "proven", "template_share", "med_mcap_call")}
                    for r in bd.get("top") or []]}
    log.info("XSRC_BOARD %s", json.dumps(slim, default=str))
    return bd
