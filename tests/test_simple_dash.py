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
    assert "RULES BOT" in card and "today" in card


def test_board_page_served(desk):
    from desk import web
    assert "/api/board" in web.BOARD and "AI" not in web.BOARD.split("<script>")[0].split("<body>")[0]
