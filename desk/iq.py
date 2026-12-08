"""BRAIN IQ (Jack, Dec 8 12:04 PM CT: "a brain IQ thing ... where I can track progress on how smart the bot's getting, to give
me comfort in when we could go live").

Honest, measurable parts, per CT day, from closed paper trades (net after costs). No part can be raised by trading less:
  edge      dollar-weighted net % per trade          -10% -> 0 pts, +5% -> 100 pts   (weight 3: it is the money)
  entries   share of trades that never went +2%       70% -> 0,       20% -> 100    (weight 2)
  capture   on trades that ran +10%: net % / MFE %    0 -> 0,         60% -> 100    (weight 1)
  holds     held dips that ended better than the stop 0 -> 0,         100% -> 100   (weight 1, needs 3+ holds)
  knowledge PROVEN principles in docs/BRAIN.md        x10, max 100                  (weight 1)
IQ = 70 + 0.8 x weighted score (70 = knows nothing, 150 = every part maxed). Go-live readiness is separate and strict."""
import collections
import os
import re
from zoneinfo import ZoneInfo

from . import clock

WEIGHTS = {"edge": 3, "entries": 2, "capture": 1, "holds": 1, "knowledge": 1}


def _lin(x, lo, hi):
    if x is None:
        return None
    return max(0.0, min(100.0, (x - lo) / (hi - lo) * 100.0))


def proven_count(path=None):
    path = path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "BRAIN.md")
    try:
        with open(path, encoding="utf-8") as f:
            return len(re.findall(r"^\s*-\s*PROVEN", f.read(), flags=re.M))
    except OSError:
        return 0


def _hold(t):
    h = t.get("hold_reason")
    if isinstance(h, str):
        try:
            import json
            h = json.loads(h)
        except ValueError:
            h = None
    return h if isinstance(h, dict) else None


def day_parts(trades, proven):
    n = len(trades)
    size = sum(t.get("size_usd") or 0 for t in trades)
    pnl = sum(t.get("pnl_usd") or 0 for t in trades)
    edge = pnl / size * 100 if size else None
    ng = sum(1 for t in trades if (t.get("mfe_pct") or 0) < 2) / n * 100 if n else None
    ran = [t for t in trades if (t.get("mfe_pct") or 0) >= 10]
    cap = (sum(t.get("pnl_pct") or 0 for t in ran) / sum(t["mfe_pct"] for t in ran) * 100) if ran else None
    held = [(t, _hold(t)) for t in trades]
    held = [(t, h) for t, h in held if h and h.get("held") and h.get("first_hit_pct") is not None]
    good = sum(1 for t, h in held if (t.get("pnl_pct") or -999) > h["first_hit_pct"]) / len(held) * 100 if len(held) >= 3 else None
    raw = {"edge_pct": edge, "never_green_pct": ng, "capture_pct": cap, "good_hold_pct": good, "proven": proven}
    pts = {"edge": _lin(edge, -10, 5), "entries": _lin(-ng if ng is not None else None, -70, -20),
           "capture": _lin(cap, 0, 60), "holds": good, "knowledge": min(100.0, proven * 10.0)}
    w = {k: WEIGHTS[k] for k, v in pts.items() if v is not None}
    score = sum(pts[k] * w[k] for k in w) / sum(w.values()) if w else None
    return {"n": n, "pnl_usd": round(pnl, 2), "size_usd": round(size, 2), "raw": {k: (round(v, 1) if isinstance(v, float) else v) for k, v in raw.items()},
            "points": {k: (round(v) if v is not None else None) for k, v in pts.items()},
            "iq": round(70 + 0.8 * score) if score is not None else None}


def build(desk, days=14):
    z = ZoneInfo(desk.cfg.get("timezone", "America/Chicago"))
    rows = desk.db.trades("status='closed'", order="closed_at ASC", limit=50000)
    by = collections.OrderedDict()
    for t in rows:
        by.setdefault(clock.parse(t["closed_at"]).astimezone(z).date(), []).append(t)
    proven = proven_count()
    hist = [{"day": d.isoformat(), "label": d.strftime("%a %b %d"), **day_parts(v, proven)} for d, v in list(by.items())[-days:]]
    last3 = hist[-3:]
    n3 = sum(h["n"] for h in last3)
    size3 = sum(h["size_usd"] for h in last3)
    pnl3 = sum(h["pnl_usd"] for h in last3)
    ready = [
        {"check": "3 green days in a row (net $ after costs)", "ok": len(last3) == 3 and all(h["pnl_usd"] > 0 for h in last3)},
        {"check": "Edge above zero over the last 3 days with 150+ trades", "ok": n3 >= 150 and pnl3 > 0},
        {"check": "Never-green entries under 40% on the latest day",
         "ok": bool(hist) and (hist[-1]["raw"]["never_green_pct"] or 100) < 40},
        {"check": "5+ PROVEN principles in the brain", "ok": proven >= 5},
    ]
    return {"today": hist[-1] if hist else None, "history": hist, "ready": ready, "ready_n": sum(r["ok"] for r in ready),
            "weights": WEIGHTS, "proven": proven, "edge_3d_pct": round(pnl3 / size3 * 100, 2) if size3 else None}
