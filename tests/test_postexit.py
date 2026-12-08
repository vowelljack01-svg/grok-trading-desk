"""After-exit watch (Dec 8): how far a coin ran after we sold."""
from conftest import advance, tok
from desk import clock


def test_post_exit_records_run_after_sell(desk):
    pe = desk.postexit
    pe.since = "2000-01-01T00:00:00+00:00"
    t = tok(mint="PEmint" + "x" * 38, price=1.0)
    desk.db.upsert_trade({"id": "pe1", "mint": t["mint"], "symbol": "PE", "stage": "graduated", "status": "closed",
                          "opened_at": clock.iso(), "closed_at": clock.iso(), "entry_ref": 0.9, "fill_price": 0.92,
                          "exit_price": 1.0, "exit_reason": "profit lock (stop raised to +12% after the run)",
                          "pnl_pct": 8.2, "size_usd": 5.0, "qty": 5.0})
    pe.update({t["mint"]: t}, allow_lookup=False)
    assert "pe1" in pe.active
    advance(6)
    pe.update({t["mint"]: {**t, "price_usd": 1.69}}, allow_lookup=False)
    advance(25)
    pe.update({t["mint"]: {**t, "price_usd": 1.3}}, allow_lookup=False)
    assert "pe1" not in pe.active
    row = pe.done[-1]
    assert row["max_after_pct"] == 69.0 and row["sold_early"] and row["after_5m"] == 69.0 and row["after_30m"] == 30.0
    s = pe.summary()
    assert s["profit lock"]["n"] == 1 and s["profit lock"]["sold_early"] == 1
    pe.update({}, allow_lookup=False)        # an already-watched trade is not picked up twice
    assert "pe1" not in pe.active


def test_post_exit_hold_flag(desk):
    pe = desk.postexit
    pe.since = "2000-01-01T00:00:00+00:00"
    t = tok(mint="PEhold" + "x" * 38, price=1.0, liq_usd=20000.0, vol_5m=30000.0)
    desk.db.upsert_trade({"id": "pe2", "mint": t["mint"], "symbol": "PH", "stage": "graduated", "status": "closed",
                          "opened_at": clock.iso(), "closed_at": clock.iso(), "entry_ref": 0.9, "fill_price": 0.92,
                          "exit_price": 1.0, "exit_reason": "trailing stop", "pnl_pct": 5.0, "size_usd": 5.0, "qty": 5.0,
                          "entry_vol_5m": 25000.0})
    pe.update({t["mint"]: t}, allow_lookup=False)
    advance(31)
    pe.update({t["mint"]: t}, allow_lookup=False)
    assert pe.done[-1]["hold_ok"] is True
