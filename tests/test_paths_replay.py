import tempfile

import pytest

from desk.db import DB
from desk.exits import VARIANTS, net_pnl_pct, replay, variant_params
from desk.service import Desk


@pytest.fixture
def ldesk():
    fd, path = tempfile.mkstemp(suffix=".db")
    import os
    os.close(fd)
    d = Desk(db=DB(url="", sqlite_path=path))
    d.msgs = []
    d.tuner_notify = d.msgs.append
    return d


def trade(i=0, stage="bonding_curve", pnl_pct=-20):
    return {"id": f"R{i}", "mint": f"m{i}", "symbol": f"S{i}", "stage": stage, "status": "closed",
            "opened_at": "2026-12-07T15:00:00+00:00", "closed_at": "2026-12-07T15:10:00+00:00",
            "entry_ref": 1.0, "fill_price": 1.0, "qty": 8, "size_usd": 8, "slippage_pct": 0, "fee_pct": 0,
            "entry_fee": 0, "pnl_usd": 8 * pnl_pct / 100, "pnl_pct": pnl_pct, "profile": "learning", "hold_minutes": 10}


def path(points):
    return [{"t_min": t, "mid": m, "low": None, "event": ev} for t, m, ev in points]


def test_path_recording_and_excursion_timestamps(ldesk):
    t = trade()
    t["status"] = "open"
    rec = ldesk.paths
    rec.record(t, 1.0, event="open")
    t["opened_at"] = t["opened_at"]
    rec.record(t, 1.10)
    rec.record(t, 0.80)
    rec.finish(t)
    rows = rec.path(t["id"])
    assert len(rows) == 3
    assert t["first_green_min"] is not None and t["mfe_at_min"] is not None and t["mae_at_min"] is not None


def test_replay_tighter_stop_limits_loss():
    tr = trade(pnl_pct=-30)
    p = path([(0, 1.0, "open"), (0.5, 0.95, None), (1, 0.90, None), (1.5, 0.70, None), (10, 0.70, "close")])
    base = replay(tr, p, variant_params("baseline", {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 45}))
    tight = replay(tr, p, variant_params("stop8", {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 45}))
    assert tight["reason"] == "stop" and tight["pnl_pct"] == pytest.approx(-10)
    assert base["reason"] == "stop" and base["pnl_pct"] == pytest.approx(-30)   # gapped through 12% stop to 0.70


def test_replay_no_green_exit():
    tr = trade(pnl_pct=-25)
    p = path([(0, 1.0, "open"), (2, 0.97, None), (3.1, 0.96, None), (6, 0.75, None)])
    r = replay(tr, p, variant_params("nogreen3", {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 45}))
    assert r["reason"] == "no_green" and r["pnl_pct"] == pytest.approx(-4)


def test_replay_faster_trail_arm_locks_gain():
    tr = trade(pnl_pct=-15)
    p = path([(0, 1.0, "open"), (1, 1.22, None), (2, 1.05, None), (3, 0.85, None)])
    cfg = {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 45}
    fast = replay(tr, p, variant_params("arm20", cfg))
    base = replay(tr, p, variant_params("baseline", cfg))
    assert fast["reason"] == "trail" and fast["pnl_pct"] > 0
    assert base["pnl_pct"] < 0


def test_exit_tuner_switches_on_clear_improvement(ldesk):
    from desk.tuner import ExitTuner
    trades = []
    for i in range(40):
        t = trade(i, pnl_pct=-25)
        ldesk.db.upsert_trade(t)
        for tm, m, ev in [(0, 1.0, "open"), (2, 0.97, None), (3.1, 0.96, None), (6, 0.75, None), (7, 0.75, "close")]:
            ldesk.db.insert("price_path", {"trade_id": t["id"], "ts": t["opened_at"], "t_min": tm, "mid": m, "low": None, "event": ev})
        trades.append(t)
    rep = ExitTuner(ldesk.tuner).review(trades, apply=True, rnd=1)
    assert rep["changes"], rep
    assert ldesk.tuner.exit_variant("bonding_curve") != "baseline"
    assert any("exits" in m for m in ldesk.msgs)


def test_exit_tuner_needs_min_n(ldesk):
    from desk.tuner import ExitTuner
    trades = []
    for i in range(10):
        t = trade(i)
        for tm, m, ev in [(0, 1.0, "open"), (3.1, 0.96, None), (6, 0.75, None)]:
            ldesk.db.insert("price_path", {"trade_id": t["id"], "ts": t["opened_at"], "t_min": tm, "mid": m, "low": None, "event": ev})
        trades.append(t)
    rep = ExitTuner(ldesk.tuner).review(trades, apply=True)
    assert not rep["changes"] and "not enough" in rep["by_stage"]["bonding_curve"]["note"]
