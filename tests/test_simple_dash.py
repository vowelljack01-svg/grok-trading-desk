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
