"""Learned conviction = P(runner): dataset labels, model + held-out gate, tiers -> plan, live loop, revert, shadow lab."""
import math, random
import pytest

from conftest import tok, MINT, advance
from desk import convrun as CR, exits
from desk.shadowlab import VARIANTS
from test_desk import open_trade


def _rows(mint, prices, t0=1_800_000_000, step=40, **kw):
    out = []
    for i, p in enumerate(prices):
        out.append({"t": t0 + i * step, "ts": "x", "mint": mint, "symbol": kw.get("symbol", "X"), "stage": "graduated", "price": p,
                    "mcap": 50000.0, "liq": 10000.0, "vol_5m": kw.get("vol_5m", 2000.0), "vol_1h": kw.get("vol_1h", 20000.0),
                    "chg_5m": 1.0, "chg_1h": 5.0, "buys_5m": 30, "sells_5m": 20, "buys_1h": 300, "sells_1h": 200,
                    "pair_age_min": 600.0})
    return out


def test_labels_runner_vs_stop_and_glitch_filter():
    cfg = dict(CR.DEFAULTS)
    up = _rows("A", [1.0] * 5 + [1.1, 1.2, 1.35] + [1.3] * 20, t0=1_800_000_000)
    down = _rows("B", [1.0] * 5 + [0.95, 0.85, 1.5] + [1.4] * 20, t0=1_800_000_001)   # stop (-15%) before the later pump
    glitch = _rows("C", [1.0] * 5 + [50.0] + [1.0] * 20, t0=1_800_000_002)
    d = CR.build_dataset(up + down + glitch, cfg)
    lab, c_ts = {}, []
    for t, x, y, mfe, *_ in d:
        k = {0: "A", 1: "B", 2: "C"}[int(t - 1_800_000_000) % 40]
        lab.setdefault(k, y)
        if k == "C":
            c_ts.append(t)
    assert lab["A"] == 1 and lab["B"] == 0
    assert c_ts and min(c_ts) >= 1_800_000_002 + 5 * 40  # entries whose next hour holds the 50x print are dropped
    assert len(d[0][1]) == len(CR.ALL_FEATS)


def test_logit_auc_and_calibration():
    random.seed(1)
    X, y = [], []
    for i in range(1500):
        a = random.gauss(0, 1)
        X.append([a, random.gauss(0, 1)])
        y.append(1 if random.random() < 1 / (1 + math.exp(-(2 * a - 2))) else 0)
    m = CR.fit_logit(X, y, l2=1.0)
    p = [CR.predict(m, x) for x in X]
    assert CR.auc(p, y) > 0.8 and m["w"][1] > 1.0 and abs(m["w"][2]) < 0.3
    dec = CR.deciles(p, y)
    assert dec[-1]["actual"] > 3 * dec[0]["actual"] and abs(dec[-1]["pred"] - dec[-1]["actual"]) < 0.12


def _synthetic_market(n_coins=160, signal=True, seed=2):
    random.seed(seed)
    rows = []
    for c in range(n_coins):
        hot = c % 4 == 0
        px, prices = 1.0, []
        for i in range(150):
            drift = (0.012 if hot else -0.002) if signal else random.choice([0.012, -0.002])
            px *= 1 + drift + random.gauss(0, 0.01)
            prices.append(px)
        rows += _rows(f"M{c}", prices, t0=1_800_000_000 + c * 7, vol_1h=200000.0 if hot else 5000.0)
    return rows


def test_retrain_adopts_only_when_heldout_is_good(desk):
    cr = desk.convrun
    cr.cfg["min_rows"] = 200
    rep = cr.retrain(_synthetic_market())
    assert rep["adopted"] and rep["heldout_auc"] > 0.8 and rep["top_decile_runner_rate"] >= 2 * rep["heldout_runner_rate"]
    v = cr.model["version"]
    assert cr.model["top_thr"] >= cr.model["skip_thr"]
    rep2 = cr.retrain(_synthetic_market(signal=False, seed=3))   # no signal -> held-out check fails, old model stays
    assert not rep2["adopted"] and cr.model["version"] == v
    assert desk.db.get_meta("convrun_state")["model"]["version"] == v


def _fake_model(cr, w_grad, skip=0.3, top=0.6):
    k = len(CR.FEATS)
    w = [0.0] * (k + 1)
    w[1] = w_grad   # feature 0 = graduated
    cr.cfg["top_min_bsp5"] = None   # buy/sell gate has its own test (test_r6fix)
    cr.cfg["mid_enabled"] = True
    cr.state["model"] = {"mu": [0.0] * k, "sd": [1.0] * k, "w": w, "skip_thr": skip, "top_thr": top, "version": 1,
                         "trained_at": "2026-12-07T18:00:00+00:00", "rows": 1, "heldout_auc": 0.8}


def test_tiers_gate_and_plan(desk):
    cr = desk.convrun
    _fake_model(cr, 3.0)                    # graduated coin -> p = 0.95 -> top
    d = cr.annotate(tok(), {"pre_gate": "enter", "plan": {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10,
                                                        "time_stop_minutes": 45, "partial_tp_pct": 10, "partial_frac": 1.0}})
    assert d["conv_tier"] == "top" and cr.entry_block(d) is None
    plan = cr.plan_for(d, d["plan"])
    assert plan["runner_tp_pct"] == 75 and plan["partial_frac"] == 0.33 and plan["no_green_minutes"] is None
    _fake_model(cr, -3.0)                   # p = 0.05 -> skip
    d2 = cr.annotate(tok(), {"pre_gate": "enter"})
    assert d2["conv_tier"] == "skip" and "conviction" in cr.entry_block(d2)
    cr.set_live(False)
    assert cr.entry_block(d2) is None       # shadow: never blocks
    assert VARIANTS["conviction_plan"]["require"](d2) is False and VARIANTS["conviction_plan"]["require"](d) is True


def test_top_tier_trade_holds_then_sells_rest_at_runner_target(desk):
    _fake_model(desk.convrun, 3.0)
    t = open_trade(desk, 0.01)
    assert t["conv_tier"] == "top" and t["runner_tp_pct"] == 75 and abs(t["stop"] - 0.0085) < 1e-9
    assert t["no_green_minutes"] is None and t["time_stop_minutes"] == 120
    desk.md.toks[MINT] = tok(0.0111)        # +11%: the scalp plan would have sold everything here
    desk.mark_cycle()
    assert t["id"] in desk.book.open and not t.get("partial_taken")
    desk.md.toks[MINT] = tok(0.0116)        # +16%: a third goes, the rest rides (confirmed on the next mark)
    desk.mark_cycle()
    desk.mark_cycle()
    assert t["id"] in desk.book.open and t["partial_taken"]
    desk.md.toks[MINT] = tok(0.0180)        # +80%: runner target (confirmed on the next mark)
    desk.mark_cycle()
    desk.mark_cycle()
    assert t["id"] not in desk.book.open and "runner target" in t["exit_reason"] and t["pnl_pct"] > 40


def test_skip_tier_blocks_entry_when_live(desk):
    _fake_model(desk.convrun, -3.0)
    desk.md.toks[MINT] = tok(0.01)
    assert desk.scan_cycle()["opened"] == []


def test_replay_supports_runner_target():
    tr = {"entry_ref": 1.0, "fill_price": 1.02, "slippage_pct": 2.0, "fee_pct": 0.5}
    path = [{"t_min": 1, "mid": 1.16}, {"t_min": 5, "mid": 1.4}, {"t_min": 9, "mid": 1.8}]
    plan = {"stop_pct": 15, "activation_pct": 500, "trail_pct": 25, "time_stop_minutes": 120, "partial_tp_pct": 15,
            "partial_frac": 0.33, "runner_tp_pct": 75}
    r = exits.replay(tr, path, plan)
    assert r["reason"] == "runner_tp" and r["pnl_pct"] > 50


def test_live_watch_revert_and_repromote(desk):
    cr = desk.convrun
    _fake_model(cr, 3.0)
    cr.ensure_watch()
    pend = [p for p in desk.learner.lstate()["pending"] if p["kind"] == "convrun_live"]
    assert len(pend) == 1 and cr.live
    cr.ensure_watch()
    assert len([p for p in desk.learner.lstate()["pending"] if p["kind"] == "convrun_live"]) == 1   # once
    desk.learner._restore(pend[0])
    assert not cr.live
    rows = []
    for i in range(40):
        oid, ts = f"o{i:03d}", f"2026-12-07T18:{i:02d}:00+00:00"
        rows.append({"oid": oid, "ts": ts, "variant": "current", "entered": 1, "sim_pct": -5.0, "sim_usd": -0.25})
        rows.append({"oid": oid, "ts": ts, "variant": "conviction_plan", "entered": 1, "sim_pct": 4.0, "sim_usd": 0.2})
    desk.db.insert_many("shadow_lab", rows)
    cr.retrain_async = lambda: False
    out = cr.learn()
    assert cr.live and out and out[0][0] == "convrun_live"


def test_summary_and_live_calibration(desk):
    _fake_model(desk.convrun, 3.0)
    t = open_trade(desk, 0.01)
    desk.md.toks[MINT] = tok(0.008)
    desk.mark_cycle()
    s = desk.convrun.summary()
    assert s["live"] and s["live_calibration"]["top"]["n"] == 1
    assert "conviction" in desk.consistency_summary()


def test_tier_sizing_and_fixed_fees():
    from desk import costs
    from desk.convrun import ConvRun
    cr = ConvRun.__new__(ConvRun)
    from desk.convrun import DEFAULTS
    cr.cfg = dict(DEFAULTS)
    cr.state = {"model": {"w": []}}
    caps = {"per_trade_target": 50, "per_coin_cap": 50, "cash": 480, "total_exposure": 480, "mcap_cap": 3000}
    assert cr.tier_size({"conv_tier": "mid"}, 500, caps, 1.0, 0.8, 5.0)[0] == 5.0      # 1% of $500, brake floored at $5
    assert cr.tier_size({"conv_tier": "top"}, 500, caps, 1.0, 1.0, 5.0)[0] == 12.5     # proof ladder rung 0: 2.5% of equity
    assert cr.tier_size({"conv_tier": "top"}, 500, caps, 1.0, 1.0, 5.0, explore=True)[0] == 5.0   # tuner exploration: minimum
    cr.state["top_rung"] = 3
    assert cr.tier_size({"conv_tier": "top"}, 500, caps, 1.0, 0.8, 5.0)[0] == 60.0     # rung 3 = 15%, edge brake applies
    cr.state["top_rung"] = 4
    s, note, bind = cr.tier_size({"conv_tier": "top"}, 500, caps, 1.5, 1.5, 5.0)
    assert s == pytest.approx(100.0) and bind == "top_equity_cap"                       # top rung + hot: capped at 20%
    assert cr.tier_size({"conv_tier": "top"}, 500, {**caps, "mcap_cap": 36}, 1.0, 1.0, 5.0)[0] == 36   # 3% of a $1.2k mcap
    s, why, _ = cr.tier_size({"conv_tier": "mid"}, 500, {**caps, "mcap_cap": 3.6}, 1.0, 1.0, 5.0)
    assert s is None and "minimum" in why                                              # 3%-of-mcap cap below $5 -> skip
    assert cr.tier_size({"conv_tier": "skip"}, 500, caps) is None
    d = type("D", (), {"smart": type("S", (), {"sol_usd": 66.0})(), "cfg": {}})()
    assert costs.fixed_fee_usd(d) == pytest.approx(0.066)
    assert costs.table(d)["round_trip_fixed_pct_of_size"]["$5"] == pytest.approx(2.64)
    # price impact vs pool depth
    g = {"stage": "graduated", "liq_usd": 20000, "mcap": 60000}
    assert costs.impact_pct(g, 100, d) == pytest.approx(1.0)                           # $100 into a $10k quote side
    bc = {"stage": "bonding_curve", "liq_usd": 0, "mcap": 5000}
    assert 2.0 < costs.impact_pct(bc, 75, d) < 4.0                                     # pump.fun curve depth ~ $3.2k at $5k mcap
