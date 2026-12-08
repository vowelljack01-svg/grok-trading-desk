"""Consistency upgrades: market regime, rug hard skips, rolling-edge sizing, shadow lab."""
import math

from conftest import tok, GOOD_HOLDERS
from desk import regime as R
from desk.agents import Skeptic
from desk.edge import kelly_mult, DEFAULTS as EDGE
from desk.shadowlab import VARIANTS, variant_enters, variant_plan


def _toks(n, chg1h, chg5):
    return [tok(mint=f"M{i:03d}", c1h=chg1h, c5=chg5) for i in range(n)]


def test_heat_hot_vs_cold_and_bands():
    cfg = dict(R.DEFAULTS)
    hot, _ = R.heat_of({**R.components(_toks(30, 50.0, 4.0), cfg, [1000.0] * 5), "sol_1h": 1.5}, cfg)
    cold, _ = R.heat_of({**R.components(_toks(30, 2.0, -3.0), cfg, [10 ** 7] * 5), "sol_1h": -1.5}, cfg)
    assert hot > cfg["hot"] and cold < cfg["cold"]


def test_regime_pause_only_on_crash_or_dead(desk):
    rg = R.Regime(desk, desk.cfg, fetch=lambda: (-5.0, -2.0))
    st = rg.update({t["mint"]: t for t in _toks(30, 40.0, 3.0)})
    assert st["paused"] and "SOL crashing" in st["paused"]
    rg2 = R.Regime(desk, desk.cfg, fetch=lambda: (0.5, 2.0))
    st2 = rg2.update({t["mint"]: t for t in _toks(30, 40.0, 3.0)})
    assert st2["paused"] is None and st2["mult"] >= 1.0
    rows = desk.db.query("SELECT heat FROM regime_obs")
    assert len(rows) >= 2


def test_regime_pause_blocks_new_entries(desk):
    desk.regime.fetch = lambda: (-6.0, 0.0)
    desk.regime.sol["at"] = 0
    desk.regime.update(desk.md.toks)
    assert "SOL crashing" in (desk.regime.state.get("paused") or "")   # still recorded
    assert desk.regime.entry()[1] is None                              # paper (owner, Dec 8): entries are never paused


def test_edge_mult_bounded_fractional_kelly():
    c = dict(EDGE)
    assert kelly_mult([0.1] * 5, c)[0] == 1.0                       # too few trades: neutral
    lo, _ = kelly_mult([-0.3, 0.1] * 15, c)
    hi, _ = kelly_mult([0.3, 0.05] * 15, c)
    assert c["lo"] <= lo < 1.0 < hi <= c["hi"]
    assert kelly_mult([-0.9] * 30, c)[0] == c["lo"] and kelly_mult([0.9, 0.8] * 15, c)[0] == c["hi"]


def test_rug_hard_skips_single_holder_only():
    sk = {}
    assert Skeptic.rug_hard({**GOOD_HOLDERS, "danger_risks": ["Single holder ownership"], "top1_pct": 57.0}, sk)
    assert Skeptic.rug_hard({**GOOD_HOLDERS, "top1_pct": 35.0}, sk)
    assert Skeptic.rug_hard({**GOOD_HOLDERS, "rugged": True}, sk)
    assert not Skeptic.rug_hard({**GOOD_HOLDERS, "top10_pct": 65.0, "danger_risks": ["Large Amount of LP Unlocked"]}, sk)


def test_rug_hard_rejects_in_desk(desk):
    desk.md.holders = {**GOOD_HOLDERS, "danger_risks": ["Single holder ownership"], "top1_pct": 61.0}
    assert desk.scan_cycle()["opened"] == []


def test_variant_gates_and_plans():
    gates = {"skip_curve_confirmed": True, "min_bsp_5m": 0.1}
    d = {"pre_gate": "enter", "bsp": 0.05, "confirmed": False, "inputs": {"stage": "graduated"},
         "plan": {"partial_tp_pct": 10, "partial_frac": 1.0}}
    assert not variant_enters(VARIANTS["current"], d, gates)
    assert variant_enters(VARIANTS["r6_buyers_1.0x"], d, gates)
    assert not variant_enters(VARIANTS["r6_buyers_1.2x"], {**d, "bsp": 0.15}, gates)
    assert variant_plan(VARIANTS["scalp_tp_15"], d["plan"])["partial_tp_pct"] == 15
    assert variant_plan(VARIANTS["scalp_tp_15"], {"partial_tp_pct": 25, "partial_frac": 0.5})["partial_tp_pct"] == 25
    assert not variant_enters(VARIANTS["r6_buyers_1.0x"], {**d, "pre_gate": "wait_confirm"}, gates)


def lab_slip(desk, t):
    from desk import costs
    lab = desk.lab
    slip = ((lab.root_cfg.get("filters") or {}).get(t.get("stage", "graduated")) or {}).get("slippage_pct", 3.0)
    return slip + costs.impact_pct({"stage": t.get("stage", "graduated"), "liq_usd": t.get("liq_usd"),
                                                          "mcap": t.get("mcap")}, lab.cfg["ref_usd"], desk, lab.root_cfg)


def test_shadow_lab_tracks_and_writes_rows(desk):
    lab = desk.lab
    t = tok(mint="LABmint" + "x" * 33, buys_5m=50, sells_5m=10)
    d = {"pre_gate": "enter", "bsp": math.log(51 / 11), "confirmed": False, "inputs": {"stage": "graduated"},
         "playbook": "post_migration", "plan": {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 45,
                                                "partial_tp_pct": 10, "partial_frac": 1.0}}
    oid = lab.observe(t, d)
    assert oid
    o = lab.active[oid]
    o["t0"] -= 10 * 60
    lab.update({t["mint"]: {**t, "price_usd": t["price_usd"] * 1.12 * (1 + lab_slip(desk, t) / 100)}})   # +12% over the fill (levels key off the fill)
    o["t0"] -= 36 * 60
    lab.update({t["mint"]: {**t, "price_usd": t["price_usd"] * 0.80}})
    rows = [dict(r) for r in desk.db.query("SELECT variant, entered, sim_pct FROM shadow_lab")]
    plain = {k for k, v in VARIANTS.items() if not v.get("only_tagged")}   # second_wave rows only for its own observations
    assert {r["variant"] for r in rows} == plain and all(r["entered"] for r in rows)
    by = {r["variant"]: r["sim_pct"] for r in rows}
    assert by["current"] > 0 and by["scalp_tp_15"] < by["current"]   # +12% hits the +10% target, not the +15% one


def test_shadow_lab_promotion_and_learner_adopts(desk):
    rows = []
    for i in range(40):
        oid = f"o{i:03d}"
        ts = f"2026-12-07T18:{i:02d}:00+00:00"
        rows.append({"oid": oid, "ts": ts, "variant": "current", "entered": 1, "sim_pct": -5.0, "sim_usd": -0.25})
        rows.append({"oid": oid, "ts": ts, "variant": "r6_buyers_1.2x", "entered": 1, "sim_pct": 4.0, "sim_usd": 0.2})
        rows.append({"oid": oid, "ts": ts, "variant": "r6_buyers_1.0x", "entered": 1, "sim_pct": -6.0, "sim_usd": -0.3})
        rows.append({"oid": oid, "ts": ts, "variant": "scalp_tp_15", "entered": 1, "sim_pct": -5.0, "sim_usd": -0.25})
    desk.db.insert_many("shadow_lab", rows)
    rep = desk.lab.report()
    assert rep["promotable"] == ["r6_buyers_1.2x"]
    out = desk.learner.check_shadow_lab()
    assert out and out[0]["verdict"] == "adopt"
    assert abs(desk.brain.gates()["min_bsp_5m"] - math.log(1.2)) < 1e-3
    assert desk.brain.state.get("shadow_lab_since")


def test_summary_has_consistency_block(desk):
    desk.scan_cycle()
    c = desk.summary()["consistency"]
    assert {"regime", "edge", "shadow_lab"} <= set(c)


def test_learner_tunes_regime_bands(desk):
    trades = [{"pnl_pct": -20.0, "regime_heat": 20.0} for _ in range(25)] + [{"pnl_pct": 0.0, "regime_heat": 45.0} for _ in range(40)]
    out = desk.learner.check_regime(trades)
    assert out and desk.regime.cfg["mult_cold"] == 0.8
    assert (desk.db.get_meta("regime_overrides") or {}).get("mult_cold") == 0.8


def test_shadow_lab_inflight_survives_restart(desk):
    """In-flight shadow observations are saved (SIGTERM / every 5 min) and restored by the next leader, so redeploys
    closer together than the 45-minute horizon no longer wipe the shadow lab."""
    from desk.shadowlab import ShadowLab, VARIANTS
    lab = desk.lab
    t = tok(mint="PERSISTmint" + "x" * 30, buys_5m=50, sells_5m=10)
    d = {"pre_gate": "enter", "bsp": math.log(51 / 11), "confirmed": False, "inputs": {"stage": "graduated"},
         "playbook": "post_migration", "plan": {"stop_pct": 12, "activation_pct": 25, "trail_pct": 10, "time_stop_minutes": 45,
                                                "partial_tp_pct": 10, "partial_frac": 1.0}}
    oid = lab.observe(t, d)
    assert oid and len(lab.active) == 1
    lab.update({t["mint"]: {**t, "price_usd": t["price_usd"] * 1.05}})
    lab.save_state()
    lab2 = ShadowLab(desk, desk.cfg)          # the next instance after a redeploy
    assert not lab2.active
    assert lab2.load_state() == 1
    assert oid in lab2.active and len(lab2.active[oid]["path"]) == 2
    assert t["mint"] in lab2.last_by_mint      # dedupe survives too
    lab2.active[oid]["t0"] -= 46 * 60          # horizon reached -> row written
    lab2.update({t["mint"]: {**t, "price_usd": t["price_usd"] * 1.05}})
    rows = [dict(r) for r in desk.db.query("SELECT oid, variant FROM shadow_lab WHERE oid=?", (oid,))]
    assert rows and {r["variant"] for r in rows} <= set(VARIANTS)
