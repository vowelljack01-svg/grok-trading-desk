"""Round-6 fix (Dec 8): profit locks, proof ladder, size governor, real-time exit promotion, tiers, trend, shadow-lab costs."""
import pytest

from conftest import tok, MINT
from desk import exits, sizing, strategy
from desk.rounds import RoundComparison
from test_convrun import _fake_model
from test_desk import open_trade


def test_profit_lock_ratchets_stop_live(desk):
    _fake_model(desk.convrun, 3.0)
    t = open_trade(desk, 0.01)
    assert t["conv_tier"] == "top" and t["profit_locks"] == [[20.0, 2.0], [35.0, 15.0]]
    assert t["exit_variant"] == "conviction_runner_v2"
    desk.md.toks[MINT] = tok(0.0125)        # +25%: partial taken, stop ratchets to +2%
    desk.mark_cycle()
    desk.mark_cycle()                       # high confirmed by the next mark
    assert t["id"] in desk.book.open and t["stop"] == pytest.approx(0.0102)
    desk.md.toks[MINT] = tok(0.0138)        # +38%: stop to +15%
    desk.mark_cycle()
    desk.mark_cycle()
    assert t["stop"] == pytest.approx(0.0115)
    desk.md.toks[MINT] = tok(0.0112)        # falls back: out at the lock, not at -15%
    desk.mark_cycle()
    assert t["id"] not in desk.book.open and t["exit_reason"].startswith("profit lock") and t["pnl_pct"] > 0


def test_profit_lock_in_replay_and_never_lowers():
    pos = {"entry_ref": 1.0, "stop": 0.85, "high_water": 1.25, "profit_locks": "[[20, 2], [35, 15]]"}
    assert strategy.apply_locks(pos) and pos["stop"] == pytest.approx(1.02)
    pos["high_water"] = 1.1
    assert not strategy.apply_locks(pos) and pos["stop"] == pytest.approx(1.02)
    tr = {"entry_ref": 1.0, "fill_price": 1.02, "slippage_pct": 2.0, "fee_pct": 0.5}
    path = [{"t_min": 1, "mid": 1.16}, {"t_min": 3, "mid": 1.4}, {"t_min": 5, "mid": 1.1}]
    plan = {"stop_pct": 15, "activation_pct": 50, "trail_pct": 25, "time_stop_minutes": 120, "partial_tp_pct": 15,
            "partial_frac": 0.33, "runner_tp_pct": 75}
    assert exits.replay(tr, path, plan)["reason"] == "actual"                         # v1: rides it back down
    r = exits.replay(tr, path, {**plan, "profit_locks": [[20, 2], [35, 15]]})
    assert r["reason"] == "stop" and r["pnl_pct"] > 0                                 # v2: locked +15%


def test_tiers_only_the_proven_slice(desk):
    from desk.convrun import DEFAULTS
    cr = desk.convrun
    _fake_model(cr, 0.0, skip=0.3, top=0.2)
    cr.cfg.update(top_min_bsp5=DEFAULTS["top_min_bsp5"], mid_enabled=DEFAULTS["mid_enabled"])
    assert cr.tier_of(0.45, "graduated", 0.6) == "top"
    assert cr.tier_of(0.45, "bonding_curve", 0.6) == "top"    # the slice held up on curve coins too (train +7.8, test +4.9)
    assert cr.tier_of(0.45, "graduated", 0.3) == "skip"        # buyers not far enough ahead
    assert cr.tier_of(0.35, "graduated", 0.9) == "top"         # legacy floor lowered 0.40 -> 0.35 (Dec 8: 0.40 opened no trades)
    assert cr.tier_of(0.33, "graduated", 0.9) == "skip"        # under the legacy floor; no scalp tier any more
    d = cr.annotate(tok(buys_5m=60, sells_5m=20), {"pre_gate": "enter"})
    assert d["p_runner"] == 0.5 and d["conv_tier"] == "top"
    d = cr.annotate(tok(), {"pre_gate": "enter"})             # 40 buys / 30 sells: log-ratio 0.28
    assert d["conv_tier"] == "skip" and "proven slice" in cr.entry_block(d)


def test_proof_ladder_steps_on_live_holds(desk):
    cr = desk.convrun
    _fake_model(cr, 3.0)
    cr.state.update(v2_since="2026-01-01T00:00:00+00:00", rung_since="2026-01-01T00:00:00+00:00", top_rung=0)
    assert cr.top_pct() == 2.5
    rows = [{"pnl_pct": 6.0, "closed_at": f"2026-12-08T10:{i:02d}:00+00:00", "exit_variant": "conviction_runner_v2"} for i in range(20)]
    cr.holds_since_rung = lambda: rows
    assert "2.5% -> 5%" in cr.ladder_step() and cr.top_pct() == 5.0
    rows[:] = [{"pnl_pct": -4.0, "closed_at": "x", "exit_variant": "conviction_runner_v2"}] * 10
    assert "5% -> 2.5%" in cr.ladder_step() and cr.rung() == 0
    assert cr.ladder_step() is None                     # already at the bottom rung


def test_migrate_v2_relives_reverted_plan_once(desk):
    cr = desk.convrun
    _fake_model(cr, 3.0)
    cr.state.pop("v2_since", None)
    cr.state["live_override"] = False
    assert not cr.live
    assert cr.migrate_v2() and cr.live and cr.rung() == 0
    assert not cr.migrate_v2()


def test_governor_depth_cap_and_drawdown_brake():
    g = {"stage": "graduated", "liq_usd": 12000, "mcap": 40000}
    s, note, skip = sizing.govern(g, 50.0, 5.0, cfg={}, dd_pct=0)
    assert skip is None and s == pytest.approx(15.0)    # $12k pool: x0.3 depth (cap $30)
    s, _, _ = sizing.govern({"stage": "graduated", "liq_usd": 200000, "mcap": 900000}, 100.0, 5.0, cfg={}, dd_pct=0)
    assert s == 100.0                                    # deep pool, no drawdown: untouched
    s, _, _ = sizing.govern({"stage": "graduated", "liq_usd": 200000, "mcap": 900000}, 100.0, 5.0, cfg={}, dd_pct=25)
    assert s == 50.0                                     # round down 25%: x0.5
    s, _, _ = sizing.govern({"stage": "graduated", "liq_usd": 200000, "mcap": 900000}, 100.0, 5.0, cfg={}, dd_pct=50)
    assert s == 35.0                                     # past -35%: x0.35
    s, _, _ = sizing.govern(g, 6.0, 5.0, cfg={}, dd_pct=50)
    assert s == 5.0                                      # never below the minimum
    s, _, skip = sizing.govern({"stage": "graduated", "liq_usd": 1500, "mcap": 9000}, 10.0, 5.0, cfg={}, dd_pct=0)
    assert s is None and "too thin" in skip              # cap $3.75 < $5 minimum -> skip


def test_trend_ignores_partial_rounds():
    def r(label, pct, partial=False):
        return {"label": label, "pnl_usd": 0, "win_rate": 20, "avg_usd_per_trade": 0, "pnl_pct": 0, "avg_pct_per_trade": pct,
                "partial": partial}
    tr = RoundComparison.trend([r("R1", -10), r("R2", -8), r("R3", -2, partial=True)])
    assert tr["latest_round"] == "R2" and tr["excluded_partial"] == ["R3"]
    tr = RoundComparison.trend([r("R1", -10), r("R2", -8, partial=True)])
    assert tr["verdict"] == "not enough rounds yet"


def test_promote_now_switches_on_directionally_better_rt_rules(desk):
    r5 = desk.r5
    desk.db.set_meta("r5_promote_now", None)
    for i in range(10):
        desk.db.insert("r5_rt", {"ts": f"2026-12-08T0{i}:00:00+00:00", "trade_id": f"a{i}", "symbol": "X", "stage": "graduated",
                                 "rule": "rt_flow", "reason": "sell flow", "at_min": 1.0, "rt_pct": -10.0, "actual_pct": -13.0,
                                 "actual_reason": "stop"})
        desk.db.insert("r5_rt", {"ts": f"2026-12-08T0{i}:00:00+00:00", "trade_id": f"b{i}", "symbol": "X", "stage": "graduated",
                                 "rule": "rt_exits", "reason": "stop", "at_min": 1.0, "rt_pct": -14.0, "actual_pct": -13.0,
                                 "actual_reason": "stop"})
    r5.flags.update(rt_exits=False, rt_flow=False)
    on = r5.promote_now()
    assert on == ["rt_flow"] and r5.flags["rt_flow"] and not r5.flags["rt_exits"]   # rt_exits worse here -> stays shadow
    assert any(p["kind"] == "r5_flag" and p["key"] == "rt_flow" for p in desk.learner.lstate()["pending"])
    assert r5.promote_now() == []                                                    # once


def test_shadow_lab_charges_fixed_fees(desk):
    lab = desk.lab
    o = {"oid": "x1", "mint": MINT, "symbol": "T", "stage": "graduated", "playbook": "post_migration", "ts": "2026-12-08T00:00:00+00:00",
         "t0": 0, "ref": 1.0, "liq": 20000, "mcap": 60000, "vol5": 1000, "entries": {"current": {"stop_pct": 12, "activation_pct": 30,
         "trail_pct": 10, "time_stop_minutes": 45}}, "only": None,
         "path": [{"t_min": 0.0, "mid": 1.0, "low": None, "event": "open", "bs": None}, {"t_min": 50, "mid": 1.0}]}
    lab.active["x1"] = o
    lab._finish("x1", o)
    row = [dict(r) for r in desk.db.query("SELECT sim_pct FROM shadow_lab WHERE oid='x1' AND variant='current'")][0]
    slip = desk.cfg["filters"]["graduated"]["slippage_pct"]
    assert row["sim_pct"] < -(2 * slip) - 1.0          # flat price: stage costs + impact + 2 fixed tx fees


def test_round_guard_state_machine():
    from desk import roundguard as RG
    c = {**RG.DEFAULTS, "paper_allow_pause": True}   # the pause path is kept for a future live mode only
    st = {}
    assert RG.step(st, c, 500, 480, 50, now=0)["mode"] == "normal"          # -4%
    assert RG.step(st, c, 500, 445, 50, now=10)["mode"] == "defensive"      # -11%
    s = RG.step(st, c, 500, 420, 50, now=20)                                 # -16%: pause 60 min
    assert s["mode"] == "paused" and s["pause_until"] == 20 + 3600
    assert RG.step(st, c, 500, 420, 50, now=1000)["mode"] == "paused"       # cooldown
    assert RG.step(st, c, 500, 420, 20, now=4000)["mode"] == "paused"       # cooldown over but the market is cold
    assert RG.step(st, c, 500, 420, 50, now=4100)["mode"] == "defensive"    # heat back: resume at minimum size
    assert RG.step(st, c, 500, 410, 50, now=4200)["mode"] == "defensive"    # -18%: no re-pause until -21%
    assert RG.step(st, c, 500, 390, 50, now=4300)["mode"] == "paused"
    st = {}
    RG.step(st, c, 500, 560, 50, now=0)                                      # +12% peak -> floor $530
    s = RG.step(st, c, 500, 540, 50, now=1)
    assert s["floor"] == 530 and s["mode"] == "normal"
    assert RG.step(st, c, 500, 529, 50, now=2)["mode"] == "defensive"       # hit the profit floor
    assert RG.step(st, c, 500, 561, 50, now=3)["mode"] == "normal"          # new peak above the floor
    assert RG.risk_cap_usd(c, 500) == pytest.approx(50.0) and RG.risk_cap_usd(c, 1000) == pytest.approx(100.0)


def test_round_guard_blocks_and_sizes(desk):
    from desk.roundguard import RoundGuard, DEFAULTS
    desk.cfg["risk"]["round_guard"] = dict(DEFAULTS)
    g = desk.guard = RoundGuard(desk, desk.cfg)
    start = desk.rounds.start_balance
    assert g.check({"p_runner": 0.5}, 50) == (None, False)
    desk.book.cash = start * 0.88                                            # round down 12%
    blk, force = g.check({"p_runner": 0.42}, 50)
    assert blk is None and force        # paper: defensive only shrinks to the $5 minimum
    assert g.check({"p_runner": 0.5}, 50) == (None, True)
    desk.book.cash = start * 0.80
    blk, _ = g.check({"p_runner": 0.9}, 50)
    assert blk is None                     # paper: -20% never pauses; defensive = minimum size, keep trading
    assert "defensive" in desk.rounds.headline()["guard"]["text"]
    assert desk.consistency_summary()["round_guard"]["mode"] == "defensive"


def test_round_guard_view_reflects_drawdown_before_any_entry(desk):
    from desk.roundguard import RoundGuard, DEFAULTS
    desk.cfg["risk"]["round_guard"] = dict(DEFAULTS)
    g = desk.guard = RoundGuard(desk, desk.cfg)
    desk.book.cash = desk.rounds.start_balance * 0.5
    v = desk.rounds.headline()["guard"]
    assert v["mode"] == "defensive" and v["dd_pct"] == pytest.approx(50.0) and "round down 50.0%" in v["text"]
    assert g.state == {}                    # view is read-only


def test_paper_never_pauses(desk, monkeypatch):
    from desk.roundguard import RoundGuard, DEFAULTS, step
    st = {}
    assert step(st, dict(DEFAULTS), 500, 200, 5, now=0)["mode"] == "defensive"      # -60%: defensive, not paused
    desk.cfg["risk"]["round_guard"] = dict(DEFAULTS)
    g = desk.guard = RoundGuard(desk, desk.cfg)
    desk.book.cash = desk.rounds.start_balance * 0.4
    assert g.check({"p_runner": None}, 5)[0] is None                                 # revival / unscored setups keep trading
    monkeypatch.setenv("DESK_PAUSED", "1")
    assert desk.book.lock_state() == (False, None)                                   # operator pause ignored in paper
    desk.regime.fetch = lambda: (-6.0, 0.0)
    desk.regime.sol["at"] = 0
    desk.regime.update(desk.md.toks)
    assert desk.regime.entry()[1] is None                                            # SOL crash: no entry pause


def test_round_rollover_request_ends_partial_and_starts_next(desk):
    from desk.roundguard import RoundGuard, DEFAULTS
    desk.cfg["risk"]["round_guard"] = dict(DEFAULTS)
    desk.guard = RoundGuard(desk, desk.cfg)
    r = desk.rounds
    before = r.current()
    desk.convrun.state["top_rung"] = 3
    desk.guard.state = {"round": before, "peak": 500, "mode": "defensive"}
    desk.db.set_meta("round_rollover_request", {"to_balance": 500, "why": "owner: end early"})
    r.target_balance = 500.0
    rec = r.check()
    assert rec["round"] == before and rec["partial"] is True
    assert r.current() == before + 1 and r.start_balance == 500
    assert abs(desk.book.equity() - 500) < 0.01
    assert desk.guard.view()["mode"] == "normal" and desk.convrun.rung() == 0
    assert desk.db.get_meta("round_rollover_request")["done"] is True
    assert r.check() is None                                                         # one-off: never twice


def test_builtin_rollover_runs_once(desk, monkeypatch):
    from desk import rounds
    monkeypatch.setattr(rounds, "BUILTIN_ROLLOVERS", {6: {"from_round": 6, "to_balance": 500.0, "why": "owner"}})
    r = desk.rounds
    r.state.update(current=6, start_balance=500.0)
    r.target_balance = 500.0
    rec = r.check()
    assert rec["round"] == 6 and rec["partial"] is True and r.current() == 7 and r.start_balance == 500
    assert desk.db.get_meta("round_rollover_request")["done"] is True
    assert r.check() is None
