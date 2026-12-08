"""Volume brain (Dec 8): volume features, boosted trees + model choice, importances, scan recording, any-coin approval."""
import math, random

from conftest import tok, MINT
from desk import convrun as CR, gbt
from test_convrun import _synthetic_market, _fake_model


def test_gbt_learns_an_interaction_logit_cannot():
    random.seed(4)
    X, y = [], []
    for _ in range(3000):
        a, b = random.random(), random.random()
        X.append([a, b, random.random()])
        y.append(1 if ((a > 0.5) != (b > 0.5) and random.random() < 0.6) or random.random() < 0.05 else 0)   # XOR
    m = gbt.fit(X[:2000], y[:2000], n_trees=60, min_leaf=40)
    p = [gbt.predict(m, x) for x in X[2000:]]
    ml = CR.fit_logit(X[:2000], y[:2000], 1.0)
    pl = [CR.predict(ml, x) for x in X[2000:]]
    assert CR.auc(p, y[2000:]) > 0.78 and CR.auc(p, y[2000:]) > CR.auc(pl, y[2000:])
    imp = gbt.importance(m, ["a", "b", "noise"])
    assert imp["a"] > imp["noise"] and imp["b"] > imp["noise"] and abs(sum(imp.values()) - 1) < 1e-3


def test_volume_features_from_history():
    t0 = 1_800_000_000
    hist = [(t0 - 900 + i * 45, 1.0 + 0.001 * i, 10, 10, 500.0, None, None) for i in range(20)]
    r = {"price": 1.2, "mcap": 50000, "liq": 20000, "vol_5m": 8000.0, "vol_1h": 12000.0, "chg_5m": 20.0, "buys_5m": 120,
         "sells_5m": 40, "buys_1h": 200, "sells_1h": 100}
    h = CR.ctx_from(hist, t0, 1.2)
    v = dict(zip(CR.VOL_FEATS, CR.vol_features(r, h)))
    assert h["has3"] and v["vtrend3"] > 2          # 5m volume jumped vs 3 min ago
    assert v["bacc"] > 1.5 and v["brk"] > 0.1       # buys well above the hourly rate, price above its 30-min base
    assert v["rng30"] < 0.05 and v["nflow"] > 0      # tight base, net buying
    assert len(CR.feature_vec(r, h)) == len(CR.ALL_FEATS)


def test_retrain_v3_picks_a_kind_and_reports_importances(desk):
    cr = desk.convrun
    cr.cfg["min_rows"] = 200
    cr.cfg["gbt"] = {**cr.cfg["gbt"], "n_trees": 30, "min_leaf": 20}
    rep = cr.retrain(_synthetic_market())
    assert rep["adopted"] and rep["kind"] in ("logit", "trees", "ensemble")
    comp = rep["model_comparison"]
    assert {"logit", "trees", "ensemble", "chosen"} <= set(comp) and comp["logit"]["auc"] > 0.8
    m = cr.model
    assert m["feats"] == CR.FEATS_V3 and m["importance"]["top"] and m["kind"] == rep["kind"]
    s = cr.summary()["brain"]
    assert s["importance"]["top"] and "flow_bs" in s["pending_features"]
    assert "top drivers" in cr.text()


def test_top_tier_approves_any_coin_even_when_the_playbook_brain_waits(desk):
    cr = desk.convrun
    _fake_model(cr, 3.0)
    cr.cfg["top_min_bsp5"] = 0.0
    d = cr.annotate(tok(), {"pre_gate": "wait_confirm", "action": "wait_confirm", "size_mult": 0.0, "plan": {}, "reasons": []})
    a = cr.approve(d)
    assert a["action"] == "enter" and a["size_mult"] == 1.0 and a["brain_action"] == "wait_confirm"
    _fake_model(cr, -3.0)
    d2 = cr.annotate(tok(), {"action": "wait_confirm", "size_mult": 0.0})
    assert cr.approve(d2)["action"] == "wait_confirm"


def test_scout_proposes_top_tier_coin_without_a_momentum_signal(desk):
    cr = desk.convrun
    _fake_model(cr, 3.0)
    cr.cfg["top_min_bsp5"] = 0.0
    t = tok(c1h=-5.0)                                # no momentum signal (1h down)
    cr.on_scan({MINT: t})
    assert t["conv_tier_scan"] == "top" and t["p_runner_scan"] > 0.9
    cands, rows = desk.scout.scan([t], set(), set())
    assert cands and cands[0].signal["source"] == "conviction"
    assert cr.qualifying_rate()["last_hour"] == 1


def test_scan_rows_record_flow_and_model_columns(desk):
    _fake_model(desk.convrun, 3.0)
    desk.md.toks[MINT] = tok(sm_n=2, flow_buy_sol=3.0, flow_sell_sol=1.0, flow_n=12, flow_buyers=7)
    desk.scan_cycle()
    r = desk.db.one("SELECT sm_n, flow_buy_sol, flow_buyers, p_runner FROM snapshots ORDER BY id DESC LIMIT 1")
    assert r["flow_buyers"] == 7 and r["sm_n"] == 2 and r["p_runner"] is not None
