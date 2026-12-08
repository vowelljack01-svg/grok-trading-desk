from desk.agents import runner_hold_plan

RUN = {"stage": "graduated", "chg_1h": 161.0, "vol_1h": 290042.0, "liq_usd": 33430.0, "pair_age_min": 172.0}


def test_shitcoin_shape_gets_runner_hold():
    p = runner_hold_plan(RUN, {})
    assert p and p["stop_pct"] == 25.0 and p["trail_pct"] == 20.0 and p["partial_frac"] < 0.5


def test_not_a_runner_keeps_normal_plan():
    assert runner_hold_plan({**RUN, "chg_1h": 56.0}, {}) is None          # not up enough in the hour
    assert runner_hold_plan({**RUN, "liq_usd": 13900.0}, {}) is None      # thin pool
    assert runner_hold_plan({**RUN, "stage": "bonding_curve"}, {}) is None
    assert runner_hold_plan(RUN, {"runner_hold": {"enabled": False}}) is None


def test_runner_flow_exit_waits_for_deeper_drop(desk):
    import time
    t = {"entry_ref": 1.0, "trail_armed": False, "trade_style": "runner_hold"}
    now = time.time()
    flow = [(now - 2, False, 20.0, "s"), (now - 3, True, 2.0, "b")]
    assert desk.r5._flow_rule(t, flow, 0.92, now) is None          # -8% dip on a runner: hold
    assert desk.r5._flow_rule(t, flow, 0.84, now)                  # -16% with heavy selling: out
    assert desk.r5._flow_rule({**t, "trade_style": None}, flow, 0.92, now)   # normal trade still exits at -8%
