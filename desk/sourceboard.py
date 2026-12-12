"""SOURCE BOARD (Jack Dec 11 9:19 PM CT: "the call bot needs to be looking everywhere and anywhere").

Grades every place a call came from (call_book feat.found_by: DexScreener lists, Gecko lists, our pump.fun stream,
other-pad launches, comeback watch...) by what the coin did in the 2 h after the call, split in halves by call time:
  n, run2x (peak +100%), run50 (peak +50%), rug (low or end -80% or worse), share of all calls.
A source earns more feed only if its run2x beats the all-call base in BOTH halves. Logs SOURCE_BOARD every 3 h. Info only.
"""
import json
import logging
import time

log = logging.getLogger("desk.sourceboard")


def _norm(src):
    s = str(src or "none")
    return s[:-7] if s.endswith("-cached") else s


def _rows(db, since):
    out = []
    for r in db.query("SELECT ts, data FROM call_book WHERE ts >= ? ORDER BY id ASC", (since,)):
        r = dict(r)
        try:
            d = json.loads(r.get("data") or "{}")
        except Exception:
            continue
        if d.get("verdict") == "unseen":
            continue
        feat = d.get("feat") or {}
        pk, lo, end = float(d.get("peak_pct") or 0), float(d.get("low_pct") or 0), d.get("end_pct")
        out.append({"ts": r.get("ts"), "src": _norm(feat.get("found_by")), "lane": str(feat.get("lane") or "-"),
                    "stage": d.get("stage"), "peak": pk,
                    "rug": lo <= -80 or (end is not None and float(end) <= -80)})
    return out


def _st(items):
    n = len(items)
    if not n:
        return {"n": 0}
    return {"n": n, "run2x": round(100 * sum(i["peak"] >= 100 for i in items) / n, 1),
            "run50": round(100 * sum(i["peak"] >= 50 for i in items) / n, 1),
            "rug": round(100 * sum(i["rug"] for i in items) / n, 1)}


def board(db, days=3, now=None, min_n=10):
    now = time.time() if now is None else now
    rows = _rows(db, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - days * 86400)))
    if not rows:
        return {"calls": 0}
    mid = sorted(r["ts"] for r in rows)[len(rows) // 2]
    h1 = [r for r in rows if r["ts"] < mid]
    h2 = [r for r in rows if r["ts"] >= mid]
    base = {"all": _st(rows), "h1": _st(h1), "h2": _st(h2)}
    out = []
    for key in ("src", "lane"):
        for v in sorted({r[key] for r in rows}):
            a = [r for r in rows if r[key] == v]
            if len(a) < min_n:
                continue
            s1, s2 = _st([r for r in a if r["ts"] < mid]), _st([r for r in a if r["ts"] >= mid])
            beats = (s1.get("n", 0) >= 5 and s2.get("n", 0) >= 5
                     and s1["run2x"] > base["h1"].get("run2x", 0) and s2["run2x"] > base["h2"].get("run2x", 0))
            out.append(dict(_st(a), by=key, name=v, share=round(100 * len(a) / len(rows), 1), h1=s1, h2=s2, beats_base=beats))
    out.sort(key=lambda r: (r["beats_base"], r.get("run2x", 0)), reverse=True)
    return {"calls": len(rows), "split": mid, "base": base, "rows": out}


def log_board(db, now=None):
    b = board(db, now=now)
    log.info("SOURCE_BOARD %s", json.dumps(b, default=str))
    return b
