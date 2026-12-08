from desk import ops


def test_close_old_once(desk):
    from conftest import MINT, tok
    desk.md.toks[MINT] = tok(0.01)
    desk.scan_cycle()
    assert desk.book.open
    assert ops.close_old_once(desk, before="2999-01-01T00:00:00+00:00", flag="t1") == 1
    assert not desk.book.open
    assert ops.close_old_once(desk, before="2999-01-01T00:00:00+00:00", flag="t1") == 0   # runs once


def test_reset_scoreboard_once(desk):
    from desk import simple
    from conftest import MINT, tok, advance
    desk.md.toks[MINT] = tok(0.01)
    desk.scan_cycle()
    ops.close_old_once(desk, before="2999-01-01T00:00:00+00:00", flag="t2")
    assert simple.build(desk)["today"]["trades"] == 1
    advance(1)
    assert ops.reset_scoreboard_once(desk, flag="r1")
    assert simple.build(desk)["today"]["trades"] == 0
    assert desk.rounds.all_time_pnl() == 0
    assert ops.reset_scoreboard_once(desk, flag="r1") is None   # once
