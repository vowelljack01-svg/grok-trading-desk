"""Simple dashboard (Dec 8): trend data is dollar-weighted net and grouped by CT day / hour."""
from desk import simple


def test_simple_build_empty_and_with_trades(desk):
    s = simple.build(desk)
    assert s["today"]["trades"] == 0 and s["rolling"] == [] and s["trend"] is None
    from conftest import MINT, tok, advance
    desk.md.toks[MINT] = tok(0.01)
    desk.scan_cycle()
    desk.md.toks[MINT] = tok(0.0135)
    desk.mark_cycle()
    desk.mark_cycle()   # a high counts once the next mark confirms it
    advance(5)
    desk.md.toks[MINT] = tok(0.0110)
    desk.mark_cycle()
    s = simple.build(desk)
    assert s["today"]["trades"] >= 1 and s["days"] and s["hours"] and s["rolling"]


def test_board_has_ai_and_rules_sides(desk):
    from desk import simple
    b = simple.board(desk, open_rows=[{"symbol": "OPN", "pnl_pct": 4.0, "pnl_usd": 0.4, "size_usd": 10}])
    assert b["rules"]["name"] == "Rules bot" and b["rules"]["open"][0]["symbol"] == "OPN"
    assert "today_pnl_usd" in b["rules"] and "today_win_rate" in b["rules"]
    card = simple.board_card(desk, open_rows=[])
    assert "RULES BOT" in card and "since 8 AM" in card


def test_board_page_served(desk):
    from desk import web
    assert "/api/board" in web.BOARD and "AI" not in web.BOARD.split("<script>")[0].split("<body>")[0]


def test_call_bot_mode_does_not_trade_and_board_shows_calls(desk):
    from conftest import MINT, tok
    desk.cfg["call_bot"] = {"trade": False}
    desk.md.toks[MINT] = tok(0.01)
    desk.scan_cycle()
    assert not desk.book.open                     # the rules bot only calls now
    b = simple.board(desk, open_rows=[])
    assert b["rules"]["name"] == "Call bot" and b["rules"]["calls_only"] and "calls" in b["rules"]
    from desk import web
    assert "function calls(" in web.BOARD and "function line(" in web.BOARD


def test_ai_curve_is_a_running_total(desk, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    from desk.aitrader import AITrader
    ai = AITrader(desk, {})
    rows = [{"closed_at": "2026-12-09T17:00:00+00:00", "pnl_usd": -2.0},
            {"closed_at": "2026-12-09T16:00:00+00:00", "pnl_usd": 1.0},
            {"closed_at": "2026-12-09T18:00:00+00:00", "pnl_usd": 3.5}]
    assert [p[1] for p in ai.curve(rows)] == [1.0, -1.0, 2.5]
    ai._count_call("offered", "scan")
    ai._count_call("bought", "scan")
    assert ai.state["calls"]["offered"] == 1 and ai.state["calls"]["by_src"]["scan"]["bought"] == 1


def test_board_shows_coinbase_perps(desk, monkeypatch):
    # Jack Dec 10 10:14 PM CT: cb_breakout perp trades were on Telegram but not on the dashboard
    import threading
    import time as _t
    from desk import simple
    from trader import api

    class Eng:
        lock = threading.RLock()
        state = {"closed": [{"chain": "cb", "symbol": "ETH", "side": "short", "lev": 9.0, "net_usd": 26.87, "pct": 9.14,
                             "closed_at": _t.time(), "why": "time +1.11%", "source": "brain:cb_breakout"},
                            {"chain": "sol", "symbol": "X", "net_usd": -1.0, "closed_at": _t.time()}]}

        def snapshot(self):
            return {"perps": [{"coin": "BTC", "side": "short", "lev": 9.0, "entry": 46605, "mark": 46500, "liq": 49194.2,
                               "upnl_usd": 1.05, "roe_pct": 2.0}]}
    monkeypatch.setattr(api, "_engine", Eng())
    b = simple.board(desk)
    P = b["perps"]
    assert P["open"][0]["coin"] == "BTC" and P["today_trades"] == 1 and P["today_pnl_usd"] == 26.87
    assert P["recent"][0]["coin"] == "ETH"


def test_board_total_adds_ai_and_perps(desk, monkeypatch):
    # Jack Dec 10 10:18 PM CT: "Can we add the totals together at the top?"
    from desk import simple
    monkeypatch.setattr(simple, "perps_board", lambda st, desk=None: {"today_pnl_usd": 27.95, "today_trades": 1})
    b = simple.board(desk)
    ai_today = (b["ai"] or {}).get("today_pnl_usd") or 0
    assert b["total"]["today_pnl_usd"] == round(ai_today + 27.95 + (0 if b["rules"].get("calls_only") else (b["rules"]["today_pnl_usd"] or 0)), 2)
    assert any(p["name"] == "Perps" for p in b["total"]["parts"])
