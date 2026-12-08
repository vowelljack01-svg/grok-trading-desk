from desk import ops


def test_close_old_once(desk):
    from conftest import MINT, tok
    desk.md.toks[MINT] = tok(0.01)
    desk.scan_cycle()
    assert desk.book.open
    assert ops.close_old_once(desk, before="2999-01-01T00:00:00+00:00", flag="t1") == 1
    assert not desk.book.open
    assert ops.close_old_once(desk, before="2999-01-01T00:00:00+00:00", flag="t1") == 0   # runs once
