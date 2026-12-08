"""Desk calls: ape calls on the ai-updates branch become paper buys via the manual-buy path (backlog never replayed)."""
import json

from desk.calls import Calls, parse

MINT = "GRApsAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAGS"


class DB:
    def __init__(self):
        self.m = {}

    def get_meta(self, k, default=None):
        return self.m.get(k, default)

    def set_meta(self, k, v):
        self.m[k] = v


class Desk:
    def __init__(self):
        self.db, self.q = DB(), []
        self.book = type("B", (), {"open": {}})()

    def queue_manual_buy(self, mint, note=None):
        self.q.append((mint, note))
        return len(self.q)


def line(i, mint=MINT, **kw):
    return json.dumps({"id": i, "mint": mint, "symbol": "SMOOTH", "conviction": 6, "why": "leader, pool holding", **kw})


def test_parse_skips_bad_lines_and_evm():
    txt = "\n".join([line("a"), "not json", line("b", mint="0x2ad233FDc949125Ce0BEA2Bc0275aE208Df0763f"), ""])
    assert [d["id"] for d in parse(txt)] == ["a"]


def test_first_run_marks_backlog_then_buys_new_calls():
    d = Desk()
    c = Calls(d, {})
    c.clock = lambda: 2e9
    c.fetch = lambda: line("old")
    assert c.poll() == [] and d.q == []                 # after a deploy: backlog is never bought
    c.fetch = lambda: line("old") + "\n" + line("new")
    got = c.poll()
    assert [x["id"] for x in got] == ["new"]
    assert d.q == [(MINT, "SMOOTH conv 6/10 - leader, pool holding")]
    assert c.poll() == []                                # no double buy


def test_call_stays_armed_until_filled_then_expires():
    d = Desk()
    c = Calls(d, {})
    t = [2e9]
    c.clock = lambda: t[0]
    d.db.m["desk_calls_seen"] = "[]"
    c.fetch = lambda: line("a")
    c.poll()                                              # queued once
    t[0] += 120
    c.poll()                                              # tape blocked last scan -> retried
    assert [m for m, _ in d.q] == [MINT, MINT]
    d.book.open = {"x": {"mint": MINT}}                   # filled
    t[0] += 120
    c.poll()
    assert len(d.q) == 2 and not c.armed
    d.book.open = {}
    c.fetch = lambda: line("a") + "\n" + line("b", mint="So11111111111111111111111111111111111111112")
    c.poll()
    t[0] += 61 * 60
    c.poll()
    assert not c.armed                                    # expired after 60 min


def test_first_run_keeps_calls_made_during_redeploy():
    from desk.calls import call_ts, new_calls
    now = call_ts("20261208T1934Z-x") + 300
    items = [{"id": "20261208T1934Z-x", "mint": MINT}, {"id": "20261208T1000Z-old", "mint": MINT}]
    assert [d["id"] for d in new_calls(items, set(), True, now=now)] == ["20261208T1934Z-x"]


def test_restart_rearms_calls_inside_window_but_not_filled_ones():
    from desk.calls import call_ts
    T = call_ts("20261208T1934Z-x")
    for filled, expect in ((False, 1), (True, 0)):
        d = Desk()
        d.db.m["desk_calls_seen"] = json.dumps(["20261208T1934Z-x"])
        d.db.query = lambda sql, args: [1] if filled else []      # a trade opened after the call
        c = Calls(d, {})
        c.clock = lambda: T + 30 * 60
        c.fetch = lambda: line("20261208T1934Z-x")
        c.poll()
        assert len(d.q) == expect
        if expect:
            assert 29 <= (c.armed[MINT]["until"] - c.clock()) / 60 <= 31


def test_hard_gate_disarms_call():
    d = Desk()
    c = Calls(d, {})
    c.clock = lambda: 2e9
    d.db.m["desk_calls_seen"] = "[]"
    c.fetch = lambda: line("a")
    c.poll()
    assert c.disarm(MINT, "hard:rug: one wallet holds 90.0% of supply") and not c.armed
    c.poll()
    assert len(d.q) == 1                                  # no retries after the hard gate


def test_disarmed_or_withdrawn_calls_stay_dead_after_restart():
    from desk.calls import call_ts
    T = call_ts("20261208T1934Z-x")
    d = Desk()
    d.db.m["desk_calls_seen"] = "[]"
    c = Calls(d, {})
    c.clock = lambda: T + 60
    c.fetch = lambda: line("20261208T1934Z-x")
    c.poll()
    assert c.disarm(MINT, "hard:rug")                         # T+5 hard gate
    c2 = Calls(d, {})                                         # restart at T+10
    c2.clock = lambda: T + 600
    c2.fetch = lambda: line("20261208T1934Z-x")
    c2.poll()
    assert not c2.armed and len(d.q) == 1
    # withdraw line kills an armed call
    d3 = Desk()
    d3.db.m["desk_calls_seen"] = "[]"
    c3 = Calls(d3, {})
    c3.clock = lambda: T + 60
    c3.fetch = lambda: line("20261208T1934Z-y")
    c3.poll()
    c3.fetch = lambda: line("20261208T1934Z-y") + "\n" + line("20261208T1936Z-w", withdraw="20261208T1934Z-y")
    c3.poll()
    assert not c3.armed and len(d3.q) == 1


def test_call_and_withdraw_in_same_fetch_never_bought():
    d = Desk()
    d.db.m["desk_calls_seen"] = "[]"
    c = Calls(d, {})
    c.clock = lambda: 2e9
    c.fetch = lambda: line("A") + "\n" + line("W", withdraw="A")
    c.poll()
    assert d.q == [] and not c.armed
