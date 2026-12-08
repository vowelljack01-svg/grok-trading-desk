"""Simple dashboard data (Jack, Dec 8 9:06 AM CT: "I just want to see that we're trending in the right direction ...
above the net zero line ... the trades we're in and out of ... a bar graph or a line graph of something that we're
improving"). Everything is net after costs and dollar-weighted (sum pnl / sum size), so a $5 and a $50 trade count by size."""
import collections, datetime
from zoneinfo import ZoneInfo
from . import clock


def _net(rows):
    s = sum((t.get("size_usd") or 0) for t in rows)
    return round(sum((t.get("pnl_usd") or 0) for t in rows) / s * 100, 2) if s else None


def _stats(rows):
    n = len(rows)
    return {"trades": n, "net_pct": _net(rows), "pnl_usd": round(sum((t.get("pnl_usd") or 0) for t in rows), 2),
            "win_rate": round(sum(1 for t in rows if (t.get("pnl_usd") or 0) > 0) / n * 100) if n else None,
            "ran_10": sum(1 for t in rows if (t.get("mfe_pct") or 0) >= 10)}


def build(desk, window=20, days=14):
    cfg = desk.cfg
    z = ZoneInfo(cfg.get("timezone", "America/Chicago"))
    rows = desk.db.trades("status='closed'", order="closed_at ASC", limit=20000)
    from .ops import scoreboard_since
    since = scoreboard_since(desk)
    if since:   # scoreboard reset (Jack, Dec 8): the dashboard counts from the reset on
        cut = clock.parse(since)
        rows = [t for t in rows if clock.parse(t["closed_at"]) >= cut]
    for t in rows:
        t["_lt"] = clock.parse(t["closed_at"]).astimezone(z)
    today = clock.now().astimezone(z).date()
    by_day = collections.OrderedDict()
    for t in rows:
        by_day.setdefault(t["_lt"].date(), []).append(t)
    day_list = [{"day": d.isoformat(), "label": d.strftime("%a %b %d"), **_stats(v)} for d, v in list(by_day.items())[-days:]]
    tod = by_day.get(today, [])
    hours = collections.OrderedDict()
    for t in tod:
        hours.setdefault(t["_lt"].hour, []).append(t)
    hour_list = [{"hour": h, "label": datetime.time(h).strftime("%-I %p"), **_stats(v)} for h, v in hours.items()]
    roll = []
    for i in range(len(tod)):
        w = tod[max(0, i - window + 1):i + 1]
        roll.append({"n": i + 1, "net_pct": _net(w)})
    last, prev = tod[-window:], tod[-2 * window:-window]
    trend = None
    if last and prev:
        a, b = _net(last), _net(prev)
        trend = {"last": a, "prev": b, "delta": round(a - b, 2), "verdict": "up" if a > b + 1 else ("down" if a < b - 1 else "flat")}
    return {"today": {"label": today.strftime("%a %b %d"), **_stats(tod)}, "trend": trend, "window": window,
            "days": day_list, "hours": hour_list, "rolling": roll[-200:]}
