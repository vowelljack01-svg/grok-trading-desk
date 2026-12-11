from desk import wakes


def _reset():
    wakes._events.clear(); wakes._seen.clear()
    wakes._state.update(last_post=0.0, posted_ts=0.0)


def test_losing_close_and_big_miss_wake_once_and_batch():
    _reset()
    row = {"id": "AI-X-1", "symbol": "X", "mint": "m1", "pnl_usd": -3.2, "pnl_pct": -16.0, "held_min": 2.1,
           "mfe_pct": 4.0, "value": 42, "setup": "floor", "mcap0": 25000, "pair_age_min": 85, "stage": "bonding_curve",
           "chg1h_0": 120, "src": {"watch40": True}, "exit_reason": "AI sell"}
    assert wakes.on_close(row) and not wakes.on_close(row)          # deduped by id
    assert not wakes.on_close(dict(row, id="AI-X-2", pnl_usd=1.0))   # wins don't wake
    assert wakes.on_close(dict(row, id="AI-X-3", quarantined=["impossible sell"], fake_pnl_usd=99))
    assert not wakes.on_miss({"mint": "r", "run_pct": 60, "min_to_peak": 9})
    assert wakes.on_miss({"mint": "r2", "run_pct": 300, "min_to_peak": 9})
    sent = []
    assert wakes.flush(now=1e12, post=sent.append) == 3
    assert "1 impossible, 1 loss, 1 miss" in sent[0] and "wake-cursor=" in sent[0] and "watch40" in sent[0]
    assert wakes.flush(now=1e12 + 10, post=sent.append) == 0          # one comment per window
    assert wakes.api(0)["events"] and wakes.api(1e12)["events"] == []
