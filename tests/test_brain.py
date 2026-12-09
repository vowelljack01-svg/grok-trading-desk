import tempfile

import pytest

from conftest import FakeMD, Recorder, tok, advance
from desk import brain, clock
from desk.db import DB


class _D:
    def __init__(self):
        self.db = DB(url="", sqlite_path=tempfile.mktemp(suffix=".db"))


def mkbrain(**cfg):
    b = brain.Brain(_D(), {"brain": cfg})
    b.rng.random = lambda: 0.99   # no exploration unless a test asks for it
    return b


def curve_tok(c5, **kw):
    return tok(stage="bonding_curve", c5=c5, c1h=kw.pop("c1h", 60.0), mcap=kw.pop("mcap", 20000.0), pair_age_min=30.0, **kw)


def test_r1_never_buys_extended_green_near_high():
    b = mkbrain()
    d = b.decide(curve_tok(55.0))
    assert d["action"] == "wait_pullback" and d["rule"] == "R1" and d["size_mult"] == 0
    assert "never buy" in d["reasons"][0]
    assert b.waiting(d["inputs"] and tok()["mint"])


def test_r1_is_not_explored():
    b = mkbrain()
    b.rng.random = lambda: 0.0     # would always explore
    d = b.decide(curve_tok(55.0))
    assert d["action"] == "wait_pullback" and d["size_mult"] == 0


def test_calm_setup_enters_with_playbook_and_reasons():
    b = mkbrain()
    d = b.decide(tok(c5=3.0, c1h=20.0))
    assert d["action"] in ("enter", "enter_small") and d["size_mult"] > 0
    assert d["playbook"] == "graduated_trend" and d["plan"]["partial_tp_pct"] == 10 and d["plan"]["partial_frac"] == 0.5
    assert len(d["reasons"]) >= 2


def test_r3_waits_after_fresh_migration():
    b = mkbrain()
    d = b.decide(tok(c5=3.0, pair_age_min=4.0))
    assert d["rule"] == "R3" and d["action"] == "wait_confirm"


def test_r2_pullback_needs_two_higher_prints_and_buyers():
    b = mkbrain()
    t = curve_tok(55.0, price=1.0)
    b.decide(t)
    m = t["mint"]
    seq = [1.05, 0.90, 0.93, 0.95]       # high 1.05, low 0.90 (-14%), then two higher prints
    fired = []
    for px in seq:
        fired = b.check_waitlist({m: {**t, "price_usd": px, "buys_5m": 40, "sells_5m": 30}})
    assert fired and fired[0][1]["kind"] == "wait_pullback"


def test_r2_one_bounce_is_not_enough_and_knife_is_dropped():
    b = mkbrain()
    t = curve_tok(55.0, price=1.0)
    b.decide(t)
    m = t["mint"]
    for px in (0.88, 0.92):
        assert not b.check_waitlist({m: {**t, "price_usd": px}})
    b.check_waitlist({m: {**t, "price_usd": 0.55}})   # 45% dip: falling knife
    assert not b.waiting(m)


def test_ridge_fit_learns_a_clear_pattern():
    b = mkbrain()
    trades = []
    for i in range(80):
        bad = i % 2 == 0
        trades.append({"pnl_pct": -30.0 if bad else 10.0, "stage": "graduated", "entry_chg_5m": 3.0,
                       "entry_chg_1h": 20.0, "mcap_at_entry": 3e5, "liq_at_entry": 1e5,
                       "entry_buys_5m": 10 if bad else 60, "entry_sells_5m": 60 if bad else 10, "entry_pair_age_min": 300})
    w, rep = b.fit_candidate(trades)
    assert w is not None and w["bs"] > b.state["weights"]["bs"]


def test_desk_paper_partial_take_profit_and_pnl(desk):
    t = None
    desk.scan_cycle()
    assert desk.book.open
    t = list(desk.book.open.values())[0]
    assert t["playbook"] and t["decision"] and t["decision_reasons"]
    cash0 = desk.book.cash
    desk.md.toks[t["mint"]]["price_usd"] = t["entry_ref"] * 1.26
    desk.mark_cycle()
    desk.mark_cycle()   # a take-profit on the scan path needs the price on two marks in a row (phantom-print guard)
    t = desk.book.open[t["id"]]
    assert t["partial_taken"] and t["realized_usd"] > 0 and desk.book.cash > cash0
    desk.md.toks[t["mint"]]["price_usd"] = t["entry_ref"] * 0.5
    closed = desk.mark_cycle()
    row = desk.db.one("SELECT * FROM trades WHERE id=?", (t["id"],))
    assert row["status"] == "closed"
    # half sold at +26%, half at -50%: loss far smaller than holding all of it
    assert -0.30 * row["size_usd"] < row["pnl_usd"] < 0


def test_waitlist_reinjects_confirmed_setup(desk):
    m = list(desk.md.toks)[0]
    t0 = desk.md.toks[m]
    desk.brain._add_wait(dict(t0), "wait_confirm", "graduated_trend", -10.0, [])
    desk.md.toks[m]["price_usd"] = t0["price_usd"] * 1.05
    desk.scan_cycle()
    assert desk.book.open
    t = list(desk.book.open.values())[0]
    assert t["confirmed"] and "confirmed after waiting" in t["decision_reasons"][0]
    assert not desk.brain.waiting(m)


def test_learner_runs_every_30_and_logs_decisions(desk):
    from desk.learner import Learner
    L = desk.learner
    L.maybe_run()     # first boot runs once on what exists
    assert L.maybe_run() is None   # then waits for 30 more closed trades
    for i in range(45):
        desk.db.upsert_trade({"id": f"L{i}", "mint": f"m{i}", "symbol": "S", "stage": "graduated", "status": "closed",
                              "opened_at": "2026-12-07T15:00:00+00:00", "closed_at": f"2026-12-07T16:{i:02d}:00+00:00",
                              "entry_ref": 1.0, "fill_price": 1.0, "qty": 1, "size_usd": 8, "slippage_pct": 0, "fee_pct": 0,
                              "entry_fee": 0, "pnl_usd": -1, "pnl_pct": -10.0 if i % 2 else 5.0, "profile": "learning",
                              "entry_chg_5m": 3.0, "entry_chg_1h": 20.0, "mcap_at_entry": 3e5, "liq_at_entry": 1e5,
                              "entry_buys_5m": 60 if i % 2 == 0 else 10, "entry_sells_5m": 10 if i % 2 == 0 else 60,
                              "entry_pair_age_min": 300})
    out = L.maybe_run()
    assert out and desk.tuner.state["decisions"]
    assert any(r["event"] == "LEARNER_DECISION" for r in desk.db.query("SELECT event FROM audit_log"))
    assert desk.tuner.summary()["learner"]["next_after_n"] >= 45
