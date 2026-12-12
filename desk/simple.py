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


def day_start(desk, now=None):
    """Start of the scoreboard day (Jack, Dec 10 8:01 AM CT: "reset it every day at 8 a.m."): 8 AM CT, or yesterday's 8 AM
    before 8. config dashboard.day_start_hour. Display only: trades and wallets are untouched."""
    z = ZoneInfo(desk.cfg.get("timezone", "America/Chicago"))
    hr = int(((desk.cfg.get("dashboard") or {}).get("day_start_hour", 8)))
    loc = (now or clock.now()).astimezone(z)
    st = loc.replace(hour=hr, minute=0, second=0, microsecond=0)
    if loc < st:
        st -= datetime.timedelta(days=1)
    return st


def _since(rows, start, key="closed_at"):
    out = []
    for r in rows:
        try:
            if r.get(key) and clock.parse(r[key]) >= start:
                out.append(r)
        except Exception:
            pass
    return out


def _day_label(st):
    h = st.hour % 12 or 12
    return f"since {h} {'AM' if st.hour < 12 else 'PM'} {st.strftime('%a %b %d')}"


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


def board(desk, open_rows=None):
    """TWO SCOREBOARDS (Jack, Dec 9 10:53 AM CT: "refresh the dashboard and the Telegram bot so it's not confusing"):
    the AI trader and the rules bot side by side, each with today's money, trades, win rate, open and last trades."""
    s = build(desk)
    T = s["today"]
    tod_rows = []
    st = day_start(desk)
    try:
        rows = desk.db.trades("status='closed'", order="closed_at DESC", limit=200)
        tod_rows = _since(rows, st)
    except Exception:
        pass
    T = {**T, **_stats(tod_rows)}
    try:
        total = desk.rounds.all_time_pnl()
    except Exception:
        total = None
    if open_rows is None:
        try:
            open_rows = desk.summary().get("open") or []
        except Exception:
            open_rows = []
    calls_only = not (desk.cfg.get("call_bot") or {}).get("trade", True)
    rules = {"name": "Call bot" if calls_only else "Rules bot", "calls_only": calls_only, "today_pnl_usd": T["pnl_usd"], "today_trades": T["trades"], "today_win_rate": T["win_rate"],
             "total_pnl_usd": round(total, 2) if total is not None else None,
             "open": [{"symbol": o.get("symbol"), "url": o.get("url"), "pnl_pct": o.get("pnl_pct"), "pnl_usd": o.get("pnl_usd"),
                       "size_usd": o.get("size_usd"), "links": _links(o.get("mint"), o.get("url"))} for o in open_rows],
             "recent": [{"symbol": t.get("symbol"), "url": t.get("url"), "pnl_pct": t.get("pnl_pct"), "pnl_usd": t.get("pnl_usd"),
                         "why": short_reason(t.get("exit_reason")), "links": _links(t.get("mint"), t.get("url"))} for t in tod_rows[:6]]}
    ai = None
    tz = desk.cfg.get("timezone", "America/Chicago")
    A = s.get("ai")
    if A:
        ai_rows = [r for r in _since(list(((getattr(getattr(desk, "aitrader", None), "state", None) or {}).get("closed")) or []), st)
                   if not r.get("voided")]   # voided (price-check quarantined) rows are not trades
        AT = _stats(ai_rows)
        n = AT["trades"]
        ai = {"name": "AI trader", "today_pnl_usd": AT["pnl_usd"], "today_trades": n,
              "today_win_rate": AT["win_rate"], "total_pnl_usd": A.get("pnl_usd"),
              "open": [_ai_open_row(o, tz) for o in A.get("open") or []],
              "recent": [_ai_closed_row(r, tz) for r in (A.get("recent") or [])[:8]],
              "playbook": A.get("playbook") or {}, "curve": A.get("curve") or [], **_ai_momentum(desk, tz), "watch": A.get("watch") or [], "hourly": _hourly(ai_rows, tz),
              "note": ("AI budget used up for today" if A.get("capped") else ("waiting for the API key" if A.get("ready") is False else ""))}
    if calls_only:
        C = (A or {}).get("calls") or {}
        rules["calls"] = {"offered": C.get("offered", 0), "bought": C.get("bought", 0),
                          "by_src": sorted(([k, v.get("offered", 0), v.get("bought", 0)] for k, v in (C.get("by_src") or {}).items()),
                                           key=lambda x: -x[1])[:6],
                          "results": call_results(desk),
                          "graded": sorted(([k, v.get("n", 0), round(v.get("sum_pct", 0) / v["n"], 1) if v.get("n") else None,
                                             v.get("up", 0), v.get("rugs", 0)] for k, v in (C.get("graded") or {}).items()),
                                           key=lambda x: -x[1]),
                          # hit +15% before -15% within 30 min of the call, by score bucket and by source
                          "score_hits": [[k, v.get("n", 0), v.get("win", 0), v.get("loss", 0)] for k, v in
                                         sorted((C.get("score_hits") or {}).items())],
                          "hits": sorted(([k, v.get("n", 0), v.get("win", 0), v.get("loss", 0)] for k, v in (C.get("hits") or {}).items()),
                                         key=lambda x: -x[1])}
    perps = perps_board(st, desk)
    # ONE TOTAL ON TOP (Jack Dec 10 10:18 PM CT "Can we add the totals together at the top?"): today's AI meme wallet +
    # Coinbase perps (+ rules bot when it trades). Today only; all-time stays a small footer (Jack: all-time is a vibe killer).
    parts = [("AI", (ai or {}).get("today_pnl_usd"), (ai or {}).get("today_trades")),
             ("Perps", (perps or {}).get("today_pnl_usd"), (perps or {}).get("today_trades"))]
    if not calls_only:
        parts.append(("Rules", rules.get("today_pnl_usd"), rules.get("today_trades")))
    parts = [p for p in parts if p[1] is not None]
    total = {"today_pnl_usd": round(sum(float(p[1]) for p in parts), 2), "today_trades": sum(int(p[2] or 0) for p in parts),
             "parts": [{"name": n, "pnl_usd": round(float(v), 2), "trades": t} for n, v, t in parts]}
    return {"label": _day_label(st), "day_start": st.isoformat(), "ai": ai, "rules": rules, "perps": perps, "total": total}


def _setup_of(c):
    """setup=<name> from a cb_breakout tag (#350: break1h / break15m / pullback1h), so each setup shows on the board."""
    for part in str(c.get("tag") or "").split(";"):
        if part.startswith("setup="):
            return part[6:]
    return "break1h" if "cb_breakout" in str(c.get("tag") or "") else None


def perps_board(st, desk=None):
    """COINBASE PERPS (Jack Dec 10 10:14 PM CT: "I don't see this on the dashboard", the cb_breakout ETH short close
    +$27.95 and a BTC short open were on Telegram only). The trader engine's leveraged paper trades: open positions
    and today's closes, kept apart from the AI meme wallet."""
    try:
        from trader import api
        eng = api.engine()
        if eng is None:
            return None
        snap = eng.snapshot()
        with eng.lock:
            closed = list(eng.state.get("closed") or [])
    except Exception:
        return None
    t0 = st.timestamp() if hasattr(st, "timestamp") else 0
    perp_closed = [c for c in closed if c.get("lev") or c.get("side") in ("long", "short")]
    tod = [c for c in perp_closed if float(c.get("closed_at") or 0) >= t0]
    wallet = None
    try:
        cbb = getattr(desk, "cbbreakout", None)
        if cbb is not None:
            wallet = cbb.wallet(eng)
    except Exception:
        wallet = None
    return {"name": "Coinbase perps (paper)", "wallet": wallet,
            "open": [{"coin": p.get("coin"), "side": p.get("side"), "lev": p.get("lev"), "entry": p.get("entry"),
                      "mark": p.get("mark"), "liq": p.get("liq"), "upnl_usd": p.get("upnl_usd"), "roe_pct": p.get("roe_pct")}
                     for p in (snap.get("perps") or [])],
            "today_pnl_usd": round(sum(float(c.get("net_usd") or 0) for c in tod), 2), "today_trades": len(tod),
            "total_pnl_usd": round(sum(float(c.get("net_usd") or 0) for c in perp_closed), 2),
            "recent": [{"coin": c.get("symbol") or c.get("token"), "side": c.get("side"), "lev": c.get("lev"),
                        "net_usd": round(float(c.get("net_usd") or 0), 2), "pct": c.get("pct"),
                        "why": (f"{_setup_of(c)}: " if _setup_of(c) else "") + str(c.get("why") or ""), "setup": _setup_of(c),
                        "source": c.get("source")} for c in perp_closed[-6:][::-1]]}


def _hourly(rows, tz):
    """Closes per CT hour since the day start, in time order (8a first)."""
    z = ZoneInfo(tz)
    hrs = {}
    for r in sorted(rows, key=lambda r: r.get("closed_at") or ""):
        h = clock.parse(r["closed_at"]).astimezone(z).hour
        x = hrs.setdefault(h, {"hour": h, "trades": 0, "wins": 0, "pnl_usd": 0.0})
        x["trades"] += 1
        x["wins"] += 1 if (r.get("pnl_usd") or 0) > 0 else 0
        x["pnl_usd"] = round(x["pnl_usd"] + float(r.get("pnl_usd") or 0), 2)
    return list(hrs.values())


def _ai_momentum(desk, tz):
    """Jack Dec 10 7:40 AM CT: the all-time total is a vibe killer and takes days to climb back. Show today's own line
    (starts at $0 at midnight CT), the last hour and the last 10 trades vs the 10 before, so a good run shows as it builds."""
    ai = getattr(desk, "aitrader", None)
    rows = sorted([r for r in (((getattr(ai, "state", None) or {}).get("closed")) or []) if not r.get("voided")],
                  key=lambda r: r.get("closed_at") or "")
    out = {"today_curve": [], "last_hour": None, "last10": None, "prev10": None}
    if not rows:
        return out
    try:
        now = clock.now()
        st = day_start(desk, now)
        run = 0.0
        for r in rows:
            if clock.parse(r["closed_at"]) >= st:
                run += float(r.get("pnl_usd") or 0)
                out["today_curve"].append([r["closed_at"], round(run, 2)])

        def agg(rs):
            n = len(rs)
            return {"trades": n, "wins": sum(1 for r in rs if (r.get("pnl_usd") or 0) > 0),
                    "pnl_usd": round(sum(float(r.get("pnl_usd") or 0) for r in rs), 2)} if n else None
        hr = [r for r in rows if (now - clock.parse(r["closed_at"])).total_seconds() <= 3600]
        out["last_hour"] = agg(hr) or {"trades": 0, "wins": 0, "pnl_usd": 0.0}
        out["last10"] = agg(rows[-10:])
        out["prev10"] = agg(rows[-20:-10])
    except Exception:
        pass
    return out


def _links(mint, url=None):
    from .telegram import chart_urls
    return [{"name": n.replace("📈 ", ""), "url": u} for n, u in chart_urls(mint, url)]


def _mc(mcap0, entry_px, px):
    from .telegram import _mcap_at
    m = _mcap_at(mcap0, entry_px, px)
    return round(m) if m else None


def _ai_open_row(o, tz):
    """AI open trade for the dashboard (Jack Dec 10): coin, $ and %, market cap at the buy and now, chart links."""
    mins = None
    try:
        mins = round((clock.now() - clock.parse(o["opened_at"])).total_seconds() / 60)
    except Exception:
        pass
    return {"symbol": o.get("symbol"), "pnl_pct": o.get("pnl_pct"), "pnl_usd": o.get("pnl_usd"), "size_usd": o.get("size_usd"),
            "half_sold": o.get("half_sold"), "plan": o.get("plan"), "why": short_reason(o.get("why")), "minutes": mins,
            "value": o.get("value"), "exit_plan": o.get("exit_plan"),
            "mcap_buy": round(o["mcap0"]) if o.get("mcap0") else None, "mcap_now": _mc(o.get("mcap0"), o.get("entry_px"), o.get("last_px")),
            "url": _links(o.get("mint"), o.get("url"))[0]["url"] if o.get("mint") or o.get("url") else None,
            "links": _links(o.get("mint"), o.get("url"))}


def _ai_closed_row(r, tz):
    when = None
    try:
        when = clock.parse(r["closed_at"]).astimezone(ZoneInfo(tz)).strftime("%I:%M %p").lstrip("0")
    except Exception:
        pass
    lk = _links(r.get("mint"), r.get("url"))
    return {"symbol": r.get("symbol"), "pnl_pct": r.get("pnl_pct"), "pnl_usd": r.get("pnl_usd"), "size_usd": r.get("size_usd"),
            "why": short_reason(r.get("exit_reason")), "held_min": r.get("held_min"), "closed_local": when,
            "mcap_buy": round(r["mcap0"]) if r.get("mcap0") else None, "mcap_sell": _mc(r.get("mcap0"), r.get("entry_px"), r.get("exit_px")),
            "url": lk[0]["url"] if lk else None, "links": lk}


def call_results(desk, tz="America/Chicago"):
    """How the AI did today on each kind of call (scan, smart_money, graduation, higher_low...): trades, wins, net $."""
    ai = getattr(desk, "aitrader", None)
    if ai is None:
        return []
    try:
        st = day_start(desk)
        g = {}
        for r in ai.state.get("closed") or []:
            if clock.parse(r["closed_at"]) < st:
                continue
            k = ((r.get("src") or {}).get("signal") or "scan")
            x = g.setdefault(k, [k, 0, 0, 0.0])
            x[1] += 1
            x[2] += 1 if (r.get("pnl_usd") or 0) > 0 else 0
            x[3] = round(x[3] + float(r.get("pnl_usd") or 0), 2)
        return sorted(g.values(), key=lambda x: -x[1])
    except Exception:
        return []


def short_reason(r):
    r = str(r or "")
    for p in ("AI sell: ", "AI trim: "):
        if r.startswith(p):
            r = r[len(p):]
    return r.split(" (")[0].split(" - ")[0][:90]


def _m(x):
    return "–" if x is None else f"{'+' if x >= 0 else '-'}${abs(x):.2f}"


def board_card(desk, title=None, open_rows=None):
    """Telegram version of the two scoreboards: two short blocks, nothing else."""
    b = board(desk, open_rows)
    out = [title or f"⏱ <b>{clock.local_str(clock.iso(), desk.cfg, '%I:%M %p').lstrip('0')}</b> · paper · day started {day_start(desk).strftime('%I %p').lstrip('0')} CT"]
    for icon, side in (("🤖", b["ai"]), ("📐", b["rules"])):
        if not side:
            continue
        if side.get("calls_only"):
            C = side.get("calls") or {}
            out.append(f"📣 <b>CALL BOT</b>: {C.get('offered', 0)} calls to the AI today · AI bought {C.get('bought', 0)}")
            continue
        wr = f" · {side['today_win_rate']}% won" if side["today_win_rate"] is not None else ""
        lh, l10, p10 = side.get("last_hour"), side.get("last10"), side.get("prev10")
        out.append(f"{icon} <b>{side['name'].upper()}</b>: <b>{_m(side['today_pnl_usd'])}</b> since {day_start(desk).strftime('%I %p').lstrip('0')} · {side['today_trades']} trades{wr}")
        if lh is not None or l10:
            bits = []
            if lh is not None:
                bits.append(f"last hour <b>{_m(lh['pnl_usd'])}</b> ({lh['trades']} trades)" if lh.get("trades") else "last hour: no trades")
            if l10:
                bits.append(f"last 10 <b>{_m(l10['pnl_usd'])}</b> ({l10['wins']} won)")
            out.append("   " + " · ".join(bits))
            if l10 and p10 and l10["trades"] >= 10 and p10["trades"] >= 10:
                d = l10["pnl_usd"] - p10["pnl_usd"]
                out.append("   " + ("📈 getting better" if d > 0.5 else "📉 slipping" if d < -0.5 else "➡️ steady")
                           + f" vs the 10 before ({_m(p10['pnl_usd'])})")
        elif side.get("total_pnl_usd") is not None:
            out.append(f"   total {_m(side['total_pnl_usd'])}")
        if side["open"]:
            out.append("   open: " + ", ".join(f"{o['symbol']} {o['pnl_pct']:+.0f}%" for o in side["open"][:6]
                                                if o.get("pnl_pct") is not None))
    ai = b.get("ai") or {}
    if ai.get("total_pnl_usd") is not None:
        out.append(f"<i>all-time AI wallet {_m(ai['total_pnl_usd'])}</i>")
    return "\n".join(out)
