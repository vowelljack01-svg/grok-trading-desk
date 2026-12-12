import random

from desk import callfollow as cf
from desk import tradebrain as tb
from desk.db import DB


def _tok(**kw):
    return dict({"mint": "M1pump", "symbol": "M1", "price_usd": 1.0, "mcap": 12000, "liq_usd": 6000, "vol_5m": 3000,
                 "vol_1h": 20000, "chg_5m": 4.0, "chg_1h": 30.0, "buys_5m": 40, "sells_5m": 20, "pair_age_min": 12,
                 "stage": "bonding_curve", "_src": {"call_score": 60, "entry_flags": ["sellers_30s"], "two_sided": True}}, **kw)


def _snap():
    return {"live_tape": {"live": True, "30s": {"buyers": 6, "sellers": 2, "sol_bought": 3.0, "sol_sold": 1.0},
                          "5m": {"buyers": 30, "sellers": 12, "sol_bought": 20.0, "sol_sold": 9.0},
                          "new_buyers_10m": 25, "new_buyers_prev_10m": 10, "dev": {"bought_sol": 1.0}},
            "story": {"x": {"heat": 2, "authors": 3, "posts": 5, "news_domains": ["a.com"]}}}


def test_features_are_decision_time_and_missing_stays_none():
    f = tb.features(_tok(), _snap(), now=1797000000)
    assert set(tb.PRE) <= set(f) and not (set(tb.AI) & set(f))
    assert f["curve"] == 1.0 and f["eflags"] == 1.0 and f["two_sided"] == 1.0 and f["t30_buyers"] == 6
    assert f["x_authors"] == 3 and f["x_news"] == 1.0 and f["top10"] is None
    g = tb.features(_tok(), _snap(), {"action": "BUY", "value": 60, "p_take": 35, "reasons": {"a": True, "b": False}})
    assert g["ai_buy"] == 1.0 and g["ai_p_take"] == 35 and g["ai_reasons"] == 1.0
    e = tb.features({}, None)   # nothing known never crashes
    assert e["mcap"] is None and e["live"] is None
    assert tb.vec(e, ["mcap"]) == [tb.MISSING]


def test_resolved_look_goes_to_brain_rows_and_meta_deque_stays_small(tmp_path):
    db = DB(sqlite_path=str(tmp_path / "d.sqlite3"))
    f = cf.CallFollow(db=db)
    f.called(_tok(), {"signal": "scan"}, now=0)
    bf = tb.features(_tok(), _snap())
    f.anchor("M1pump", 1.0, kind="BUY", p_take=30, feats={"age": 1, "bf": bf, "tb_pre": {"p_take": 0.3, "ev_pct": 1.0}}, now=10)
    f._label_tick("M1pump", f.recs["M1pump"], 1.25, 60)
    lab = list(f.labels)[-1]
    assert lab["label"] == "take" and "bf" not in lab["feats"] and lab["tb"]["tb_pre"]["p_take"] == 0.3
    rows = tb.load_rows(db, 3650, 100)
    # t=10 is 1970: load_rows filters by ts, so read the table directly too
    raw = db.query("SELECT label, data FROM brain_rows")
    assert len(raw) == 1 and raw[0]["label"] == "take"
    assert rows == [] or rows[0]["bf"]["mcap"] == bf["mcap"]


def _synth(n, seed=3):
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        f = tb.features(_tok(chg_5m=rnd.uniform(-20, 40), buys_5m=rnd.randint(1, 80), sells_5m=rnd.randint(1, 80)), _snap())
        good = (f["bs5"] or 0) + rnd.gauss(0, 0.6)
        lab = "take" if good > 0.5 else "floor" if good < -0.7 else "neither"
        ai = rnd.uniform(10, 60)   # the AI's own odds: noise here, so the brain should read better
        f.update({"ai_buy": 1.0 if ai > 40 else 0.0, "ai_p_take": ai})
        rows.append({"t": 1797000000 + i * 60, "label": lab, "end_pct": rnd.uniform(-10, 10), "bf": f, "ai_p_take": ai,
                     "ai_buy": ai > 40})
    return rows


def test_fit_learns_a_real_signal_and_climbs_status_on_evidence():
    rows = _synth(900)
    m = tb.fit_all(rows, {"n_trees": 40})
    h = m["eval"]["pre"]["halves"]
    assert h["H1"]["auc_take"] > 0.7 and h["H2"]["auc_take"] > 0.7
    assert h["H1"]["top20_ev"] > h["H1"]["all_ev"]
    assert m["status"] in ("advise", "live")
    va = m["eval"]["post"]["vs_ai"]
    assert va["brier_brain"] < va["brier_ai"]
    tb.STATE["m"] = m
    try:
        r = tb.read(rows[-1]["bf"], "pre")
        assert 0 <= r["p_take"] <= 1 and r["rank"] in ("top10", "top20", "upper", "lower", "bottom30")
        assert "OUR LEARNED BRAIN" in tb.note(r)
        assert tb.size_mult(dict(r, status="shadow")) == 1.0
        assert tb.size_mult(dict(r, status="live", rank="top10")) == 1.5
        assert tb.size_mult(dict(r, status="live", rank="bottom30")) == 0.6
        s = tb.summary()
        assert s["status"] == m["status"] and s["top_feats"]["pre"]
    finally:
        tb.STATE["m"] = None


def test_noise_stays_in_shadow():
    rnd = random.Random(9)
    rows = _synth(900)
    for r in rows:
        r["label"] = rnd.choice(["take", "floor", "neither", "neither"])
    m = tb.fit_all(rows, {"n_trees": 40})
    assert m["status"] == "shadow"


def test_daily_grades_live_reads_against_the_ai():
    rows = _synth(200)
    for r in rows:
        r["tb_pre"] = {"p_take": 0.6 if r["label"] == "take" else 0.2, "ev_pct": 5.0 if r["label"] == "take" else -5.0}
    d = tb.daily(rows)
    rec = list(d.values())[-1]
    assert rec["tb_pre"]["brier"] < rec["ai"]["brier"] and rec["tb_pre"]["auc"] > 0.9


def test_isolated_fit_runs_in_a_child_process():
    m = tb.fit_isolated(_synth(400), {"n_trees": 10})
    assert m["n"] == 400 and set(m["models"]) == {"pre", "post"}
