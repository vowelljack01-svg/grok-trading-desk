import datetime

from desk import rounds as R


def _closed(desk, i, pnl, rnd, strategy="pump", reason="stop loss (-12%)"):
    t = {"id": f"T{rnd}-{i}", "mint": f"m{rnd}{i}", "symbol": f"S{i}", "stage": "graduated", "status": "closed",
         "opened_at": "2026-12-07T20:00:00+00:00", "closed_at": f"2026-12-07T2{rnd}:{(i % 60):02d}:00+00:00",
         "size_usd": 10, "entry_fee": 0, "qty": 1, "entry_ref": 1, "pnl_usd": pnl, "pnl_pct": pnl * 10,
         "exit_reason": reason, "round": rnd, "strategy": strategy}
    desk.db.upsert_trade(t)


def test_headline_is_current_round_vs_100(desk):
    desk.rounds.state.update(current=2, history=[{"round": 1, "equity_before_reset": 40.0, "pnl_usd": -60.0,
                                                  "tuner_changes": ["Tuner: cut x"]}])
    desk.book.cash = 85.0
    h = desk.rounds.headline()
    assert h["round"] == 2 and h["pnl_usd"] == -15.0 and h["pnl_pct"] == -15.0 and h["start_balance"] == 100


def test_round_comparison_rows_and_trend(desk):
    for i in range(10):
        _closed(desk, i, -1.0 if i % 5 else 2.0, 1)
    for i in range(10):
        _closed(desk, i, 1.0 if i % 2 else -0.5, 2, strategy="revival" if i % 3 == 0 else "pump",
                reason="trailing stop (10% off high)" if i % 2 else "stop loss (-12%)")
    desk.rounds.state.update(current=3, history=[
        {"round": 1, "equity_before_reset": 40.0, "tuner_changes": []},
        {"round": 2, "equity_before_reset": 110.0, "tuner_changes": ["Tuner: cut bonding curve"]}])
    c = R.comparison(desk)
    rows = c["rounds"]
    assert [r["label"] for r in rows] == ["R1", "R2", "R3"]
    assert rows[0]["pnl_usd"] == -60.0 and rows[1]["pnl_usd"] == 10.0      # balance at round end vs $100
    assert rows[2]["in_progress"] and not rows[2]["finished"]
    assert rows[1]["tuner_changes"] == ["Tuner: cut bonding curve"]
    assert rows[1]["stop_loss_trades"] == 5
    assert set(rows[1]["by_strategy"]) == {"pump", "revival"}
    tr = c["trend"]
    assert tr["verdict"] == "improving" and tr["latest_round"] == "R2" and tr["vs_previous"]["round"] == "R1"
    txt = R.comparison_text(c)
    assert "Improving" in txt and "R2 vs R1" in txt and "Round 1 began before round tracking" in txt


def test_trend_not_enough_rounds(desk):
    desk.rounds.state.update(current=1, history=[])
    c = R.comparison(desk)
    assert c["trend"]["verdict"] == "not enough rounds yet"
