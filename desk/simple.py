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
    run, cum = 0.0, []
    for t in rows:
        run += t.get("pnl_usd") or 0
        cum.append(round(run, 2))
    from .plans import LABEL, ORDER
    plan_rows = []   # conviction plans (desk/plans.py): today by the plan each trade STARTED in, and where it ended
    for k in ORDER[1:]:
        v = [t for t in tod if (t.get("plan_start") or t.get("plan")) == k]
        if v:
            plan_rows.append({"plan": k, "label": LABEL[k], "moved": sum(1 for t in v if t.get("plan") != k), **_stats(v)})
    return {"plans": plan_rows, "cum_usd": cum[-400:], "today": {"label": today.strftime("%a %b %d"), **_stats(tod)}, "trend": trend, "window": window,
            "days": day_list, "hours": hour_list, "rolling": roll[-200:], "ai": _ai(desk, cfg)}


def _ai(desk, cfg):
    ai = getattr(desk, "aitrader", None)
    if ai is None:
        return None
    try:
        return ai.summary(cfg.get("timezone", "America/Chicago"))
    except Exception:
        return None


def _bar(v, scale, width=8):
    if v is None:
        return ""
    n = max(1, min(width, round(abs(v) / scale * width))) if scale else 1
    return ("🟩" if v >= 0 else "🟥") * n


def card(desk, open_rows=None, title=None):
    """Telegram card (Jack, Dec 8 9:15 AM CT: "still busy, word jumble, number jumble"): money since the reset, the trend,
    an hour-by-hour bar chart, open trades. Nothing else."""
    s = build(desk)
    T, tr = s["today"], s["trend"]
    try:
        total = desk.rounds.all_time_pnl()
    except Exception:
        total = T["pnl_usd"]
    icon = "✅" if (total or 0) > 0 else ("🔻" if (total or 0) < 0 else "➖")
    lines = [title or f"⏱ <b>{clock.local_str(clock.iso(), desk.cfg, '%I:%M %p').lstrip('0')}</b>",
             f"{icon} Since reset: <b>{'+' if (total or 0) >= 0 else '-'}${abs(total or 0):.2f}</b>"
             + (f" · {T['trades']} trades · {T['win_rate']}% won" if T["trades"] else " · no trades yet")]
    if tr:
        arrow = {"up": "📈 improving", "down": "📉 slipping", "flat": "➡️ steady"}[tr["verdict"]]
        lines.append(f"{arrow}: last {s['window']} trades {tr['last']:+.1f}% each (before {tr['prev']:+.1f}%)")
    hrs = s["hours"][-8:]
    if hrs:
        sc = max(abs(h["net_pct"] or 0) for h in hrs) or 1
        lines.append("<b>Hour by hour</b> (net % per trade)")
        lines += [f"<code>{h['label']:>5}</code> {_bar(h['net_pct'], sc)} {h['net_pct']:+.1f}%" for h in hrs if h["net_pct"] is not None]
    if s.get("plans"):
        lines.append("<b>By plan today</b>: " + " · ".join(
            f"{p['label']} {p['trades']} {'+' if p['pnl_usd'] >= 0 else '-'}${abs(p['pnl_usd']):.2f}" for p in s["plans"]))
    if open_rows:
        from .plans import LABEL
        lines.append(f"<b>Open ({len(open_rows)})</b>: " + " · ".join(
            f"{o['symbol']} {o['pnl_pct']:+.0f}%" + (f" [{LABEL.get(o['plan'], o['plan'])}]" if o.get("plan") else "")
            for o in open_rows[:8]))
    return "\n".join(lines)
