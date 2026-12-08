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
    c.fetch = lambda: line("old")
    assert c.poll() == [] and d.q == []                 # after a deploy: backlog is never bought
    c.fetch = lambda: line("old") + "\n" + line("new")
    got = c.poll()
    assert [x["id"] for x in got] == ["new"]
    assert d.q == [(MINT, "SMOOTH conv 6/10 - leader, pool holding")]
    assert c.poll() == []                                # no double buy
