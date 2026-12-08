import os, tempfile

import pytest

N = 100  # rounds.trades_per_round

from desk.db import DB
from desk.service import Desk


@pytest.fixture
def ldesk():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    d = Desk(db=DB(url="", sqlite_path=path))
    d.rounds.mode = "trades"   # these tests cover the 100-trade round mechanics (daily mode: test_daily_rounds)
    d.msgs = []
    d.tuner_notify = d.msgs.append
    yield d


def _closed(d, i, stage="bonding_curve", pct=-25, size=8.0, rnd=None):
    t = {"id": f"T{i}", "mint": f"m{i}", "symbol": f"S{i}", "stage": stage, "status": "closed",
         "opened_at": "2026-12-07T15:00:00+00:00", "closed_at": f"2026-12-07T15:{i % 60:02d}:00+00:00",
         "entry_ref": 1.0, "fill_price": 1.0, "qty": size, "size_usd": size, "slippage_pct": 1, "fee_pct": 1,
         "entry_fee": 0, "pnl_usd": size * pct / 100, "pnl_pct": pct, "profile": "learning",
         "mcap_at_entry": 6000, "liq_at_entry": 3000, "entry_chg_5m": 40}
    if rnd:
        t["round"] = rnd
    d.db.upsert_trade(t)
    return t


def test_seed_curve_half_size(ldesk):
    # the 0.5x bonding-curve size is the config first tune (risk.stage_size_mult); the tuner itself starts neutral
    assert ldesk.cfg["risk"]["stage_size_mult"]["bonding_curve"] == 0.5
    m, skip, info = ldesk.tuner.entry_adjust({"stage": "bonding_curve", "mcap": 6000}, base=0.5)
    assert m == 1.0 and skip is None
    m, skip, _ = ldesk.tuner.entry_adjust({"stage": "graduated", "mcap": 60000, "liq_usd": 30000})
    assert m == 1.0 and skip is None


def test_round_ends_at_30_and_resets_balance(ldesk):
    ldesk.book.cash = 70.0
    ldesk.book.save_cash()
    for i in range(N - 1):
        ldesk.rounds.on_close(_closed(ldesk, i))
    assert ldesk.rounds.current() == 1
    ldesk.rounds.on_close(_closed(ldesk, N - 1))
    assert ldesk.rounds.current() == 2
    assert round(ldesk.book.equity(), 6) == ldesk.cfg["starting_balance_usd"] == 500
    hist = ldesk.rounds.summary()["history"]
    assert hist[-1]["closed"] == N
    assert any("Round 1 complete" in m for m in ldesk.msgs)


def test_tuner_cuts_negative_stage_bounded(ldesk):
    rows = []
    for i in range(N):
        stage = "bonding_curve" if i < 20 else "graduated"
        rows.append(_closed(ldesk, i, stage=stage, pct=-25 if stage == "bonding_curve" else 5, rnd=1))
    ch = ldesk.tuner.run_round(1, rows)
    segs = {c["segment"]: c for c in ch}
    assert segs["stage:bonding_curve"]["to"] == 0.75   # tuner 1.0 - 0.25 step (x config 0.5 = 0.375x effective)
    assert ldesk.tuner.state["mult"].get("stage:graduated", 1.0) == 1.0  # n=10 < min_n 15


def test_disable_then_explore(ldesk):
    ldesk.tuner.cfg["explore_pct"] = 0.15   # the exploration mechanic itself (live config explores 100%)
    ldesk.tuner.state["mult"]["stage:bonding_curve"] = 0.25
    rows = [_closed(ldesk, i, pct=-30) for i in range(20)] + [_closed(ldesk, 100 + i, stage="graduated", pct=4) for i in range(10)]
    ldesk.tuner.run_round(1, rows)
    assert "stage:bonding_curve" in ldesk.tuner.state["disabled"]
    ldesk.tuner.rng.seed(1)
    outcomes = [ldesk.tuner.entry_adjust({"stage": "bonding_curve"})[1] for _ in range(400)]
    explored = sum(1 for o in outcomes if o is None)
    assert 0.08 < explored / 400 < 0.24


def test_carried_open_position_rebased(ldesk):
    pos = {"id": "O1", "mint": "mo", "symbol": "OPEN", "stage": "graduated", "status": "open",
           "opened_at": "2026-12-07T15:00:00+00:00", "entry_ref": 1.0, "fill_price": 1.0, "qty": 10, "size_usd": 10,
           "slippage_pct": 0, "fee_pct": 0, "entry_fee": 0, "last_mark": 0.5, "high_water": 1.0, "low_water": 0.5,
           "round": 1}
    ldesk.book._open(pos)
    for i in range(N):
        ldesk.rounds.on_close(_closed(ldesk, i))
    assert ldesk.rounds.current() == 2
    assert round(ldesk.book.equity(), 6) == ldesk.cfg["starting_balance_usd"] == 500
    assert "O1" in ldesk.book.open   # carried over, not closed


def test_capital_switch_closes_partial_round_and_restarts_at_500(ldesk):
    r = ldesk.rounds
    # simulate the $100 era: round 5 in progress on a $100 start with 3 closed trades
    r.state.update(current=5, start_balance=100.0, history=[{"round": 4, "closed": 100, "pnl_usd": -20.0, "pnl_pct_on_start": -20.0,
                                                            "win_rate_pct": 30.0, "avg_usd_per_trade": -0.2, "avg_pct_per_trade": -6.0,
                                                            "equity_before_reset": 80.0, "reset_to": 100.0, "carried_open": [],
                                                            "tuner_changes": [], "started_at": None, "ended_at": None}])
    ldesk.book.cash = 92.0
    for i in range(3):
        _closed(ldesk, i, pct=-10, size=8.0, rnd=5)
    rec = r.check()
    assert rec["partial"] and rec["round"] == 5 and rec["start_balance"] == 100.0 and rec["closed"] == 3
    assert rec["pnl_pct_on_start"] == pytest.approx(-2.4) and rec["reset_to"] == 500
    assert r.current() == 6 and r.start_balance == 500 and round(ldesk.book.equity(), 6) == 500
    assert r.check() is None                                   # one switch only
    h = r.headline()
    assert h["start_balance"] == 500 and h["pnl_usd"] == 0
    from desk.rounds import RoundComparison, comparison_text
    comp = RoundComparison(r).build()
    r5 = [x for x in comp["rounds"] if x["round"] == 5][0]
    assert r5["partial"] and r5["start_balance"] == 100.0 and r5["avg_pct_per_trade"] == -10
    assert comp["rounds"][-1]["start_balance"] == 500
    txt = comparison_text(comp)
    assert "P&L%" in txt and "partial" in txt
    assert any("Wallet now $500" in m for m in ldesk.msgs)
