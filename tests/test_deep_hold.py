"""DEEP HOLD (Jack, Dec 8 6:48 PM CT): conviction trades ride 40-70% drawdowns and close only on a broken thesis."""
import time

from desk import strategy
from desk.agents import deep_hold_plan, DEEP_HOLD
from test_r5 import open_trade, FakeSmart, MINT


def test_plan_only_for_conviction_styles():
    assert deep_hold_plan({"trade_style": "core_hold"}, {}) is not None
    assert deep_hold_plan({"trade_style": "runner_hold"}, {}) is not None
    assert deep_hold_plan({"trade_style": None}, {}) is None
    assert deep_hold_plan({"trade_style": "core_hold"}, {"deep_hold": {"enabled": False}}) is None


def _deep(t):
    dh = DEEP_HOLD
    e = t["entry_ref"]
    t.update(stop=e * (1 - dh["floor_pct"] / 100), stop0=e * (1 - dh["floor_pct"] / 100), trail_pct=dh["trail_pct"],
             activation_price=e * 1.5, time_stop_minutes=dh["time_stop_minutes"], profit_locks=dh["profit_locks"],
             partial_tp_pct=None, partial_frac=None, sell_spike_ratio=None, vol_fade_frac=None, deep_hold=1,
             trade_style="core_hold")
    return t


def test_rides_a_45pct_drawdown_and_stops_at_floor():
    t = _deep({"id": "d", "entry_ref": 1.0, "fill_price": 1.0, "high_water": 1.0, "trail_armed": False})
    assert strategy.check_exit(dict(t), 0.55, 30.0, {"strategy": {"stop_pct": 12, "time_stop_minutes": 45}})[0] is None
    r, _ = strategy.check_exit(dict(t), 0.29, 30.0, {"strategy": {"stop_pct": 12, "time_stop_minutes": 45}})
    assert r.startswith("stop loss (-70%)")


def test_no_sell_flow_exit_but_rug_dump_closes(desk):
    t = _deep(open_trade(desk, 0.01))
    desk.r5.cfg["flow_grace_min"] = 0
    sm = desk.smart = FakeSmart()
    desk.r5.set_flag("rt_flow", True)
    t["liq_at_entry"] = t["last_liq"] = 20000.0
    now = time.time()
    sm.set(MINT, 0.0062, flow=[(now - 5, False, 8.0, "w1"), (now - 3, True, 0.3, "w2")])   # -40%, 0.4 SOL per $1k
    desk.r5.tick(now)
    assert t["id"] in desk.book.open
    sm.set(MINT, 0.0058, flow=[(now - 5, False, 30.0, "w1")])                               # 1.5 SOL per $1k: rug
    desk.r5.tick(now)
    assert t["id"] not in desk.book.open and "rug dump" in t["exit_reason"]


def test_dead_coin_breaks_thesis(desk):
    t = {"id": "d", "entry_ref": 1.0, "trade_style": "core_hold", "deep_hold": 1, "liq_at_entry": 20000.0,
         "mint": "M", "entry_vol_5m": 10000.0}
    tok = {"buys_5m": 5, "sells_5m": 5, "vol_5m": 3000.0, "liq_usd": 16000.0}
    assert desk._playbook_actions(dict(t), tok, 0.6, 30.0) == (None, None)            # -40%, still trading: hold
    r, _ = desk._playbook_actions(dict(t), dict(tok, vol_5m=500.0), 0.6, 30.0)
    assert r.startswith("thesis broke: coin went dead")
    assert desk._playbook_actions(dict(t), dict(tok, vol_5m=500.0), 0.6, 10.0) == (None, None)   # too early to call


def test_rug_dump_ignores_selling_before_our_fill(desk):
    """#98 (Dec 8 evening): Whopper/Delfiance deep holds closed 1-2 s after entry on the dump that happened before the buy."""
    import datetime
    t = _deep(open_trade(desk, 0.01))
    desk.r5.cfg["flow_grace_min"] = 0
    sm = desk.smart = FakeSmart()
    desk.r5.set_flag("rt_flow", True)
    t["liq_at_entry"] = t["last_liq"] = 20000.0
    now = time.time()
    t["opened_at"] = datetime.datetime.fromtimestamp(now - 2, datetime.timezone.utc).isoformat()
    flow = [(now - 10, False, 30.0, "w1"), (now - 1, True, 0.5, "w2")]
    assert desk.r5._flow_rule(t, flow, 0.0098, now) is None
    assert desk.r5._flow_rule(t, flow + [(now - 0.5, False, 25.0, "w3")], 0.0098, now) is None   # -2%: not a rug (#Cupsey)
    assert "rug dump" in desk.r5._flow_rule(t, flow + [(now - 0.5, False, 25.0, "w3")], 0.0080, now)  # -20%: rug


def test_busy_coin_gross_selling_is_not_a_rug(desk):
    """Cupsey Dec 9 9:29 AM CT: 30.7 SOL sold in 20 s on a $26.5k pool (1.15/$1k) at -1% while buyers dominated."""
    import datetime
    t = _deep(open_trade(desk, 0.01))
    t["liq_at_entry"] = t["last_liq"] = 26542.0
    now = time.time()
    t["opened_at"] = datetime.datetime.fromtimestamp(now - 30, datetime.timezone.utc).isoformat()
    flow = [(now - 5, False, 30.7, "s1"), (now - 4, True, 20.0, "b1"), (now - 3, True, 12.0, "b2")]
    assert desk.r5._flow_rule(t, flow, 0.0099, now) is None                   # buyers absorb it, -1%
    flow2 = [(now - 5, False, 30.7, "s1"), (now - 4, True, 1.0, "b1")]
    assert desk.r5._flow_rule(t, flow2, 0.0099, now) is None                  # net selling but price holds, pool intact
    t["last_liq"] = 12000.0                                                   # pool drained far beyond a -1% move
    assert "pool drained" in desk.r5._flow_rule(t, flow2, 0.0099, now)


def test_no_deep_hold_right_after_a_rug_size_dump():
    t = {"trade_style": "core_hold", "liq_at_entry": 17000.0, "entry_tape": {"sell_sol": 32.5}}   # Whopper: 1.9 per $1k
    assert deep_hold_plan(t, {}) is None
    assert deep_hold_plan(dict(t, entry_tape={"sell_sol": 5.0}), {}) is not None


def test_hold_state_and_seasoned_plan():
    from desk import agents

    class DB:
        def __init__(self, rows):
            self.rows = rows

        def trades(self, *a, **k):
            return self.rows

    class D:
        def __init__(self, rows):
            self.db = DB(rows)

    t = {"mint": "m", "entry_pair_age_min": 80, "stage": "graduated", "liq_at_entry": 20000, "entry_tape": {"sell_sol": 2}}
    on = {"hold_state": {"enabled": True}, "seasoned_hold": {"enabled": True}}
    assert agents.hold_state(D([]), t, on)["state"] == "safe"
    assert agents.hold_state(D([{"id": "old"}]), t, {})["state"] == "risk"          # re-entry within 60 min
    assert agents.hold_state(D([]), {**t, "entry_pair_age_min": 20}, {})["state"] == "risk"   # new pair
    p = agents.seasoned_hold_plan(t, on)
    assert p and p["floor_pct"] == 40 and p["profit_locks"][0] == [10.0, 6.0]
    assert agents.seasoned_hold_plan({**t, "entry_tape": {"sell_sol": 30}}, on) is None      # just dumped
    assert agents.seasoned_hold_plan({**t, "stage": "bonding_curve"}, on) is None


def test_rebuy_wait_config_present():
    import json
    c = json.load(open("config.json"))
    assert c["rebuy_wait"]["minutes"] == 60


def test_two_sided_tape_is_not_a_dump():
    # LDR 10:41Z Dec 9: 46.7 SOL sold vs 49.8 bought on a $33.8k pool -> busy, not a dump: deep hold stays on
    t = {"trade_style": "core_hold", "liq_at_entry": 33797.0, "entry_tape": {"sell_sol": 46.73, "buy_sol": 49.8}}
    assert deep_hold_plan(t, {}) is not None
    assert deep_hold_plan(dict(t, entry_tape={"sell_sol": 46.73, "buy_sol": 5.0}), {}) is None
