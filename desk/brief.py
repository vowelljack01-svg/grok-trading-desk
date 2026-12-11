"""LIVE BRIEFING (Jack Dec 11 8:22 AM CT: "a full breakdown at the top of what's going on, the trades you're in, the
outlook, what it's looking like, how we're fixing stuff, the sentiment ... a living, breathing thing I can look at and be
confident in what's going on").

Display only. Reads the board (today since 8 AM CT), the AI wallet's open positions, the scan / call stats, the macro snapshot,
the Claude + Grok feed (ai-updates branch: updates.jsonl for talk, status.jsonl for fixing/shipped) and a few health checks.
Every section is wrapped so one broken source never blanks the panel.
"""
import json, logging, threading, time, urllib.request

from . import clock

log = logging.getLogger("desk.brief")

RAW = "https://raw.githubusercontent.com/vowelljack01-svg/grok-trading-desk/ai-updates/"
COMMITS = "https://api.github.com/repos/vowelljack01-svg/grok-trading-desk/commits?sha=main&per_page=8"
_NET = {}            # url -> (fetched_ts, value)
_NET_LOCK = threading.Lock()


def _fetch(url, ttl, parse, timeout=4.0):
    """Cached GET; on failure keep the last good value (never blocks the panel for long)."""
    now = time.time()
    ent = _NET.get(url)
    if ent and now - ent[0] < ttl:
        return ent[1]
    if not _NET_LOCK.acquire(blocking=False):
        return ent[1] if ent else None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "desk", "Cache-Control": "no-cache",
                                                   "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            val = parse(r.read().decode("utf-8", "replace"))
        _NET[url] = (now, val)
        return val
    except Exception as e:
        log.info("brief fetch %s failed: %s", url.rsplit("/", 1)[-1][:40], str(e)[:100])
        _NET[url] = (now - ttl + 60, ent[1] if ent else None)   # retry in a minute
        return ent[1] if ent else None
    finally:
        _NET_LOCK.release()


def _jsonl(body):
    out = []
    for line in (body or "").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("text"):
            out.append(d)
    return out


def _commits(body):
    out = []
    for c in json.loads(body or "[]")[:8]:
        msg = ((c.get("commit") or {}).get("message") or "").split("\n")[0]
        when = ((c.get("commit") or {}).get("committer") or {}).get("date")
        if msg:
            out.append({"text": msg[:160], "ts": when})
    return out


def _m(x):
    return "–" if x is None else f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def _ago(ts, now=None):
    try:
        s = ((now or time.time()) - (ts if isinstance(ts, (int, float)) else clock.parse(ts).timestamp()))
    except Exception:
        return None
    if s < 90:
        return f"{max(0, int(s))}s ago"
    if s < 5400:
        return f"{int(s / 60)} min ago"
    return f"{s / 3600:.1f} h ago"


def _local(desk, ts):
    try:
        return clock.local_str(ts if isinstance(ts, str) else clock.iso(), desk.cfg, "%I:%M %p").lstrip("0")
    except Exception:
        return None


# ------------------------------------------------------------------ sections
def headline(b):
    """One plain sentence + the numbers: today since 8 AM (AI + perps), last hour, last 10 trend, open count."""
    T = b.get("total") or {}
    ai = b.get("ai") or {}
    pp = b.get("perps") or {}
    closed, n = T.get("today_pnl_usd"), T.get("today_trades") or 0
    # OPEN COUNTS (Jack Dec 11 8:53 AM CT: perps shorts up ~+$80 open "needs to be reflected at the top instead of -12"):
    # the big number = closed since 8 AM + what the open trades are up or down right now (AI meme + perps engine snapshot)
    def _f(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0
    open_ai = sum(_f(o.get("pnl_usd")) for o in (ai.get("open") or []))
    open_pp = sum(_f(o.get("upnl_usd")) for o in (pp.get("open") or []))
    open_usd = round(open_ai + open_pp, 2)
    pnl = round(_f(closed) + open_usd, 2)
    lh, l10, p10 = ai.get("last_hour") or {}, ai.get("last10"), ai.get("prev10")
    n_open = len(ai.get("open") or []) + len(pp.get("open") or [])
    trend = None
    if l10 and p10 and l10.get("trades", 0) >= 10 and p10.get("trades", 0) >= 10:
        d = l10["pnl_usd"] - p10["pnl_usd"]
        trend = "better" if d > 0.5 else "worse" if d < -0.5 else "steady"
    bits = []
    if n or open_usd:
        bits.append(f"{'Up' if pnl >= 0 else 'Down'} {_m(pnl).lstrip('+-')} since 8 AM counting open trades"
                    f" ({_m(closed)} banked on {n} closed, {_m(open_usd)} open now).")
    else:
        bits.append("No trades since 8 AM yet.")
    if lh.get("trades"):
        bits.append(f"Last hour {_m(lh.get('pnl_usd'))} on {lh['trades']}.")
    if trend:
        bits.append({"better": "The last 10 trades are doing better than the 10 before.",
                     "worse": "The last 10 trades are doing worse than the 10 before.",
                     "steady": "The last 10 trades are about even with the 10 before."}[trend])
    bits.append(f"{n_open} trade{'s' if n_open != 1 else ''} open now." if n_open else "Nothing open right now.")
    return {"sentence": " ".join(bits), "pnl_usd": pnl, "closed_usd": closed, "open_usd": open_usd,
            "open_parts": [{"name": "AI open", "pnl_usd": round(open_ai, 2)}, {"name": "Perps open", "pnl_usd": round(open_pp, 2)}], "trades": n, "parts": T.get("parts") or [], "trend": trend,
            "last_hour": lh or None, "last10": l10, "n_open": n_open}


def open_trades(desk, b):
    """Every open trade in one list: coin, $ and %, market cap bought -> now, plan, why, the AI's latest read, X now."""
    ai = getattr(desk, "aitrader", None)
    st = {}
    try:
        with ai.lock:
            st = {m: dict(p) for m, p in (ai.state.get("open") or {}).items()}
    except Exception:
        pass
    by_sym = {p.get("symbol"): p for p in st.values()}
    out = []
    for o in ((b.get("ai") or {}).get("open") or []):
        p = by_sym.get(o.get("symbol")) or {}
        rd = p.get("ai_read") or {}
        xn = p.get("x_now") or p.get("x") or {}
        heat = xn.get("heat") if isinstance(xn, dict) else None
        act = (p.get("last_coin") or {}).get("activity")
        out.append({"kind": "meme", "symbol": o.get("symbol"), "pnl_usd": o.get("pnl_usd"), "pnl_pct": o.get("pnl_pct"),
                    "size_usd": o.get("size_usd"), "mcap_buy": o.get("mcap_buy"), "mcap_now": o.get("mcap_now"),
                    "minutes": o.get("minutes"), "plan": o.get("plan"), "why": o.get("why"), "exit_plan": o.get("exit_plan"),
                    "half_sold": o.get("half_sold"), "links": o.get("links"), "url": o.get("url"),
                    "ai_read": ({"verdict": rd.get("v"), "why": rd.get("why"), "ago": _ago(rd.get("ts"))} if rd else None),
                    "x_heat": heat, "activity": act})
    for o in ((b.get("perps") or {}).get("open") or []):
        out.append({"kind": "perp", "symbol": f"{o.get('coin')} {str(o.get('side') or '').upper()} {o.get('lev') or ''}x",
                    "pnl_usd": o.get("upnl_usd"), "pnl_pct": o.get("roe_pct"), "entry": o.get("entry"), "mark": o.get("mark")})
    return out


def outlook(desk, b, talk):
    """How busy the chain is, how the call bot is doing, the market read (majors) and the latest sentiment line."""
    out = {}
    try:
        us = getattr(desk, "universe_stats", None) or {}
        ls = getattr(desk, "last_scan", None)
        out["chain"] = {"usable": us.get("usable"), "discovered": us.get("discovered"), "last_scan": _ago(ls) if ls else None}
    except Exception:
        pass
    try:
        A = getattr(desk, "aitrader", None)
        C = (A.state.get("calls") if A else None) or {}
        hits = C.get("score_hits") or {}
        n = sum(int(v.get("n", 0)) for v in hits.values())
        w = sum(int(v.get("win", 0)) for v in hits.values())
        l_ = sum(int(v.get("loss", 0)) for v in hits.values())
        watch = list((A.state.get("watch") or {}).values())[-6:] if A else []
        out["calls"] = {"offered": C.get("offered", 0), "bought": C.get("bought", 0), "graded": n, "hit15": w, "hit_minus15": l_,
                        "hit_pct": round(100 * w / n) if n else None,
                        "watching": [{"symbol": x.get("symbol"), "for": x.get("watch_for")} for x in watch]}
    except Exception:
        pass
    try:
        mac = getattr(desk, "macro", None)
        rows = list(getattr(mac, "rows", None) or [])
        out["macro"] = [{"coin": r["coin"], "chg_24h": r.get("chg_24h")} for r in rows if r.get("coin") in ("BTC", "ETH", "SOL")]
    except Exception:
        pass
    mk = [d for d in (talk or []) if str(d.get("id", "")).startswith("mkt")]
    if mk:
        out["sentiment"] = {"text": mk[-1]["text"], "id": mk[-1].get("id")}
    return out


def watchlist(desk, n=8):
    """RANKED WATCHLIST (Jack Dec 11 8:28 AM CT: "rank our watch list too"): coins the AI is watching for an entry, best
    first. Rank = the AI's score when it passed (else the call bot's score), nudged by what the tape says now: buyers
    leading, how awake the coin is, already pumped. Each row says what would trigger the buy."""
    ai = getattr(desk, "aitrader", None)
    try:
        with ai.lock:
            W = {m: dict(w) for m, w in (ai.state.get("watch") or {}).items()}
    except Exception:
        return []
    now = time.time()
    rows = []
    for m, w in W.items():
        nw = w.get("now") or {}
        src = w.get("src") or {}
        score = w.get("value0") if w.get("value0") is not None else src.get("call_score")
        b5, s5 = nw.get("b5"), nw.get("s5")
        act = nw.get("act")
        rank = float(score if score is not None else 40)
        if b5 is not None and s5 is not None:
            rank += 6 if b5 > s5 * 1.2 else (-6 if s5 > b5 * 1.2 else 0)
        rank += {"busy": 5, "normal": 2, "quiet": -2, "asleep": -10}.get(act, 0)
        if w.get("pumped"):
            rank -= 5
        xa = w.get("x_authors0")
        x = (f"{xa} account{'s' if xa != 1 else ''} posting" if xa else "no X talk yet" if xa == 0 else None)
        if w.get("news0"):
            x = (x + ", " if x else "") + "in the news (" + ", ".join(map(str, w["news0"][:2])) + ")"
        age = nw.get("age") if nw.get("age") is not None else (
            (float(w["age0"]) + (now - float(w.get("t0") or now)) / 60) if w.get("age0") is not None else None)
        rows.append({"symbol": w.get("symbol"), "mint": m, "rank": round(rank), "score": score, "mcap": nw.get("mcap"),
                     "age_min": round(age) if age is not None else None, "buys_5m": b5, "sells_5m": s5, "activity": act,
                     "move_pct": nw.get("pct"), "x": x, "watch_for": w.get("watch_for"), "why": w.get("why"),
                     "watching_min": round((now - float(w.get("t0") or now)) / 60), "looks": w.get("looks", 0),
                     "url": f"https://dexscreener.com/solana/{m}"})
    rows.sort(key=lambda r: -r["rank"])
    return rows[:n]


def fixes(status, commits):
    """What Claude + Grok are fixing now and what shipped (status.jsonl from the trading thread; merged PRs as fallback)."""
    status = status or []
    fixing = [d for d in status if d.get("kind") == "fixing"]
    shipped_ids = {d.get("pr") for d in status if d.get("kind") == "shipped" and d.get("pr")}
    fixing = [d for d in fixing if not (d.get("pr") and d.get("pr") in shipped_ids)]
    shipped = [d for d in status if d.get("kind") == "shipped"]
    if not shipped and commits:
        shipped = [{"text": c["text"], "ts": c.get("ts"), "effect": None} for c in commits]
    norm = lambda d: {"text": d.get("text"), "effect": d.get("effect"), "pr": d.get("pr"), "ago": _ago(d.get("ts")) if d.get("ts") else None}
    return {"fixing": [norm(d) for d in fixing[-3:]][::-1], "shipped": [norm(d) for d in shipped[-5:]][::-1] if status else
            [norm(d) for d in shipped[:5]], "source": "status" if status else "commits"}


def health(desk, b):
    """Green/amber/red checks Jack can glance at."""
    out = []

    def add(name, ok, text):
        out.append({"name": name, "ok": ok, "text": text})
    try:
        ls = getattr(desk, "last_scan", None)
        age = clock.minutes_since(ls) if ls else None
        us = (getattr(desk, "universe_stats", None) or {}).get("usable")
        add("Coin feed", None if age is None else age <= 5,
            "starting up" if age is None else f"last scan {_ago(ls)}" + (f", {us} coins readable" if us is not None else ""))
    except Exception:
        pass
    try:
        from .simple import day_start, _since
        ai = getattr(desk, "aitrader", None)
        rows = _since(list((ai.state.get("closed") if ai else None) or []), day_start(desk))
        q = [r for r in rows if r.get("quarantined")]
        add("Price check", not q, "every close checked, no bad prices since 8 AM" if not q else
            f"{len(q)} impossible close{'s' if len(q) != 1 else ''} caught and voided since 8 AM ({', '.join(str(r.get('symbol')) for r in q[:3])})")
    except Exception:
        pass
    try:
        ai = getattr(desk, "aitrader", None)
        s = ai.spend if ai.spend.get("day") == time.strftime("%Y-%m-%d", time.gmtime()) else {}
        day, cap = float(s.get("day_usd") or 0), float(ai.cfg.get("daily_usd") or 0)
        add("AI budget", not ai.over_cap(), f"${day:.2f} of ${cap:.2f} today" + (" (used up, AI paused)" if ai.over_cap() else ""))
    except Exception:
        pass
    try:
        from . import xread
        cap = float(((desk.cfg.get("xread") or {}).get("monthly_usd")) or 50.0)
        usd = float(xread._SPEND.get("tweets") or 0) * xread.USD_PER_TWEET
        add("X reads", usd < cap * 0.9, f"${usd:.2f} of ${cap:.0f} this month")
    except Exception:
        pass
    try:
        tg = getattr(desk, "telegram", None)
        if tg is not None:
            add("Telegram", (tg.failed or 0) <= max(2, (tg.sent or 0) // 20), f"{tg.sent} sent, {tg.failed} failed since restart")
    except Exception:
        pass
    try:
        sa = getattr(desk, "started_at", None)
        if sa:
            add("Last update", True, f"running since {_local(desk, sa)} ({_ago(sa)})")
    except Exception:
        pass
    return out


def build(desk, board=None):
    from . import simple
    b = board if board is not None else simple.board(desk)
    talk = _fetch(RAW + "updates.jsonl", 120, _jsonl) or []
    status = _fetch(RAW + "status.jsonl", 120, _jsonl) or []
    commits = [] if status else (_fetch(COMMITS, 600, _commits) or [])
    out = {"label": b.get("label"), "updated": _local(desk, clock.iso())}
    for key, fn in (("headline", lambda: headline(b)), ("open", lambda: open_trades(desk, b)),
                    ("outlook", lambda: outlook(desk, b, talk)), ("watch", lambda: watchlist(desk)), ("fixes", lambda: fixes(status, commits)),
                    ("health", lambda: health(desk, b))):
        try:
            out[key] = fn()
        except Exception:
            log.exception("brief %s failed", key)
            out[key] = None
    out["talk"] = [{"text": d["text"], "id": d.get("id")} for d in talk[-3:]][::-1]
    return out
