"""Pullback entry shadow (Grok #8, Dec 8 night): logs the price a dip-and-higher-low entry would have paid."""
from test_r5 import open_trade


def _flow(now, n=31, buy=0.5):
    return [(now - 5, True, buy, f"w{i}") for i in range(n)]


def test_pullback_records_higher_low_after_dip(desk):
    t = open_trade(desk, 0.01)
    r5, now = desk.r5, 1000.0
    r5._pullback_shadow(t, 0.0110, _flow(now), 0.2, now)          # post-signal high
    r5._pullback_shadow(t, 0.0103, _flow(now), 0.5, now + 10)     # -6.4% dip from the high
    r5._pullback_shadow(t, 0.0105, _flow(now + 20), 0.6, now + 20)   # higher low, only 10 s: wait
    assert not t["pullback"].get("px")
    r5._pullback_shadow(t, 0.0106, _flow(now + 30), 0.8, now + 30)   # held 20 s, flow ok
    pb = t["pullback"]
    assert pb["px"] == 0.0106 and pb["how"] == "pullback" and abs(pb["vs_fill_pct"] - (0.0106 / t["fill_price"] - 1) * 100) < 0.01


def test_pullback_runner_or_miss_at_window(desk):
    t = open_trade(desk, 0.01)
    desk.r5._pullback_shadow(t, 0.0120, _flow(1000.0), 3.1, 1000.0)   # no dip, flow holds at 3 min: runner
    assert t["pullback"]["how"] == "runner"
    t2 = dict(t, id="x2", pullback=None)
    desk.r5._pullback_shadow(t2, 0.0120, _flow(1000.0, n=5), 3.1, 1000.0)   # thin flow: miss
    assert t2["pullback"].get("miss") and not t2["pullback"].get("px")
