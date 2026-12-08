from desk.agents import runner_hold_plan

RUN = {"stage": "graduated", "chg_1h": 161.0, "vol_1h": 290042.0, "liq_usd": 33430.0, "pair_age_min": 172.0}


def test_shitcoin_shape_gets_runner_hold():
    p = runner_hold_plan(RUN, {})
    assert p and p["stop_pct"] == 12.0 and p["trail_pct"] == 20.0 and p["partial_frac"] < 0.5


def test_not_a_runner_keeps_normal_plan():
    assert runner_hold_plan({**RUN, "chg_1h": 56.0}, {}) is None          # not up enough in the hour
    assert runner_hold_plan({**RUN, "liq_usd": 13900.0}, {}) is None      # thin pool
    assert runner_hold_plan({**RUN, "stage": "bonding_curve"}, {}) is None
    assert runner_hold_plan(RUN, {"runner_hold": {"enabled": False}}) is None
