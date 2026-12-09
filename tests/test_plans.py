from desk import plans
from desk.r5 import spike_half
from tests.test_spike_half import Desk

CFG = {"plans": {"enabled": True}}
GOOD = {"mcap": 100000, "liq_usd": 25000, "vol_5m": 30000, "vol_1h": 300000, "buys_5m": 400, "sells_5m": 200,
        "pair_age_min": 50, "chg_1h": 120, "stage": "graduated"}


def test_score_parts_from_study():
    s = plans.score(GOOD, {"buy_sol": 30, "sell_sol": 5}, {"authors": 10, "new_10m": 12})
    assert s["score"] >= 80 and s["parts"]["x_growth"] == 10 and s["parts"]["runner"] == 10
    thin = dict(GOOD, liq_usd=5000, buys_5m=100, sells_5m=150)   # pool/mcap < 0.1 and sellers in control
    assert plans.level(plans.score(thin)["score"], plans.conf(CFG)) == "fade"
    dump = plans.score(GOOD, {"buy_sol": 1, "sell_sol": 40})
    assert dump["parts"]["tape"] == -20


def test_plan_capped_by_hold_state():
    c = plans.conf(CFG)
    t = {"hold_state": "risk", "stage": "graduated"}
    p, info = plans.at_open(t, GOOD, {"buy_sol": 30}, {"authors": 10, "new_10m": 12}, CFG)
    assert info["raw"] == "long" and p == "scalp"
    t = {"hold_state": "safe", "stage": "graduated"}
    p, _ = plans.at_open(t, GOOD, {"buy_sol": 30}, {"authors": 10, "new_10m": 12}, CFG)
    assert p == "long"
    t = {"hold_state": "safe", "stage": "bonding_curve"}
    p, _ = plans.at_open(t, GOOD, {"buy_sol": 30}, {"authors": 10, "new_10m": 12}, CFG)
    assert p == "day"
    assert c["day_at"] < c["long_at"]


def test_apply_day_sets_hold_exits_and_scalp_keeps_stop():
    c = plans.conf(CFG)
    t = {"entry_ref": 1.0, "stop": 0.88}
    plans.apply(t, "day", c)
    assert t["deep_hold"] == 1 and abs(t["stop"] - 0.70) < 1e-9 and t["spike_pct"] == 20
    s = {"entry_ref": 1.0, "stop": 0.88}
    plans.apply(s, "scalp", c)
    assert s["stop"] == 0.88 and not s.get("deep_hold") and s["profit_locks"]


def test_rescore_up_when_green_and_down_when_score_falls():
    t = {"entry_ref": 1.0, "stop": 0.88, "stage": "graduated", "hold_state": "risk"}
    plans.stamp(t, "scalp", {"score": 50, "parts": {}, "raw": "scalp"})
    plans.apply(t, "scalp", plans.conf(CFG))
    assert plans.rescore(t, GOOD, 1.02, 5, CFG, now=1000) is None          # not green enough yet
    assert plans.rescore(t, GOOD, 1.15, 6, CFG, now=1030) is None          # rescore waits ~60 s
    assert plans.rescore(t, GOOD, 1.15, 6, CFG, now=1100) == "day"
    assert t["deep_hold"] == 1 and t["stop"] >= 0.88 and len(t["plan_path"]) == 2
    bad = dict(GOOD, buys_5m=100, sells_5m=300, vol_5m=1000)
    assert plans.rescore(t, bad, 1.05, 9, CFG, now=1200) == "scalp"
    assert not t["deep_hold"] and t["stop"] >= 0.88


def test_long_plan_spike_override():
    t = {"id": "a", "entry_ref": 1.0}
    plans.apply(t, "long", plans.conf(CFG))
    d = Desk(t, {"spike_half": {"pct": 20, "frac": 0.5}})
    assert not spike_half(d, t, 1.3)          # long hold sells its third at +50, not +20
    assert spike_half(d, t, 1.55) and d.executor.calls == [(1.55, 0.33)]


def test_off_by_default():
    assert plans.conf({})["enabled"] is False
    t = {"plan": "scalp", "entry_ref": 1.0}
    assert plans.rescore(t, GOOD, 2.0, 10, {}, now=5000) is None


def test_old_and_quiet_is_fade():
    # BITCAT (Dec 9 12:10Z): 818-min pair, 5m volume < 5% of mcap, buyers ahead -> scored 25, bought, -17% in 35 s
    bitcat = dict(GOOD, pair_age_min=818, vol_5m=2000, vol_1h=20000, chg_1h=5)
    p, info = plans.at_open({"hold_state": "safe", "stage": "graduated"}, bitcat, None, None, CFG)
    assert p == "fade" and "old and quiet" in info["why"]
    busy_old = dict(bitcat, vol_5m=30000)   # old but trading hard: not faded by this rule
    p, _ = plans.at_open({"hold_state": "safe", "stage": "graduated"}, busy_old, None, None, CFG)
    assert p != "fade"
    p, _ = plans.at_open({"hold_state": "safe", "stage": "graduated"}, bitcat, None, None,
                         {"plans": {"enabled": True, "fade_old_quiet": False}})
    assert p != "fade"


def test_scalp_room_then_normal_stop():
    # Jack, Dec 9 8:36 AM CT: scalps need 20-30 min of room; only rugs end them early (QC -18% in 5 s, BURNOUT -17% in 31 s)
    c = plans.conf(CFG)
    t = {"entry_ref": 1.0, "stop": 0.88, "plan": "scalp", "sell_spike_ratio": 2.0, "vol_fade_frac": 0.3}
    plans.give_room(t, c)
    assert t["room"] == 1 and t["deep_hold"] == 1 and abs(t["stop"] - 0.60) < 1e-9
    assert t["sell_spike_ratio"] is None and t["vol_fade_frac"] is None
    assert not plans.end_room(t, 19.9, CFG) and t["deep_hold"] == 1
    assert plans.end_room(t, 20.0, CFG)
    assert t["room"] == 2 and t["deep_hold"] == 0 and abs(t["stop"] - 0.88) < 1e-9
    assert not plans.end_room(t, 25.0, CFG)
    # day/long plans keep their own hold exits; room is only for scalps; and it can be turned off
    d = {"entry_ref": 1.0, "stop": 0.70, "plan": "day"}
    plans.give_room(d, c)
    assert "room" not in d
    off = plans.conf({"plans": {"enabled": True, "scalp": {"room": False}}})
    s = {"entry_ref": 1.0, "stop": 0.88, "plan": "scalp"}
    plans.give_room(s, off)
    assert "room" not in s and s["stop"] == 0.88
