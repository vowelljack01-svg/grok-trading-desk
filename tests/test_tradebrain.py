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
    assert set(tb.PRE) <= set(f) and not (set(tb.AI) & set(f)) and "hr_cos" in f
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


def test_force_live_brain_buy_and_board(tmp_path):
    m = tb.fit_all(_synth(600), {"n_trees": 20})
    tb.STATE["m"] = m
    try:
        r = tb.read(_synth(1)[0]["bf"], "pre")
        assert r["status"] == "live" and r["earned"] == m["status"]   # force_live acts now, evidence still reported
        assert tb.brain_buy(dict(r, rank="top10", ev_pct=2.0)) == 6
        assert tb.brain_buy(dict(r, rank="top20", ev_pct=1.0)) == 4
        assert tb.brain_buy(dict(r, rank="top10", ev_pct=-1.0, edge_pct=-2.0)) is None
        assert tb.brain_buy(dict(r, rank="top10", ev_pct=-9.0, edge_pct=8.0, p_take=0.25, p_floor=0.03)) is None  # needs EV > 0
        assert tb.brain_buy(dict(r, rank="top10", ev_pct=-9.0, edge_pct=8.0, p_take=0.25, p_floor=0.03),
                            {"bb_need_pos_ev": False}) == 6   # the old edge fallback, behind its switch
        assert tb.brain_buy(dict(r, rank="top10", ev_pct=0.5, edge_pct=8.0)) == 6
        assert tb.brain_buy(dict(r, rank="top10", ev_pct=-9.0, edge_pct=8.0, p_take=0.1, p_floor=0.3)) is None
        assert tb.brain_buy(dict(r, rank="upper", ev_pct=3.0)) is None
        assert tb.brain_buy(dict(r, status="shadow", rank="top10", ev_pct=3.0)) is None
    finally:
        tb.STATE["m"] = None
    closed = [{"closed_at": "2026-12-12T15:00:00Z", "pnl_usd": 3.0, "src": {"brain_buy": "top10"}},
              {"closed_at": "2026-12-12T15:00:00Z", "pnl_usd": 1.0, "rug": True, "pnl_usd_rug99": -9.0,
               "src": {"tbrain": {"pre": {}}, "tbrain_size": [8, 12]}},
              {"closed_at": "2026-12-12T15:00:00Z", "pnl_usd": 1.0, "src": {}}]
    b = tb.board(closed)["2026-12-12"]
    assert b["brain_buy"] == {"n": 1, "wins": 1, "net_usd": 3.0, "per_trade": 3.0}
    assert b["sized_up"]["net_usd"] == -9.0 and "read_only" not in b


def test_boot_rows_from_call_book(tmp_path):
    import json, time
    db = DB(sqlite_path=str(tmp_path / "b.sqlite3"))
    now = time.time()
    for i, (hi, lo) in enumerate([(30, -10), (5, -50), (10, -5), (40, -60)]):
        db.insert("call_book", {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600 + i)), "mint": f"m{i}",
                                "symbol": "S", "verdict": "x", "data": json.dumps({
                                    "t0": now - 3600 + i, "peak_pct": hi, "low_pct": lo, "end_pct": 2.0, "bought": i == 0,
                                    "ai": {"action": "watch", "value": 40},
                                    "feat": {"mcap": 9000, "liq_usd": 5000, "vol_5m": 900, "stage": "bonding_curve", "call_score": 55}})})
    rows = tb.boot_rows(db, 2)
    assert [r["label"] for r in rows] == ["take", "floor", "neither"]   # both-hit left out
    assert rows[0]["boot"] and rows[0]["bf"]["call_score"] == 55 and rows[0]["ai_buy"]
    # call-time facts only: the call book's later AI answer / bought flag never become inputs (ChatGPT #8 7645499217)
    assert "ai_watch" not in rows[0]["bf"] and "ai_value" not in rows[0]["bf"]
    db.insert("call_book", {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3500)), "mint": "m0", "symbol": "S",
                            "verdict": "x", "data": json.dumps({"t0": now - 3600, "peak_pct": 30, "low_pct": -10,
                                                                "feat": {"mcap": 9000}})})
    assert len(tb.boot_rows(db, 2)) == 3   # a deploy re-write of the same call counts once
    assert rows[0]["bf"]["h2"] == 1.0 and rows[0]["horizon"] == "2h" and rows[0]["t_label"] == rows[0]["t"] + 7200


def test_later_ai_answer_cannot_change_boot_inputs(tmp_path):
    import json, time
    now = time.time()
    outs = []
    for ai in ({"action": "skip", "value": 10}, {"action": "buy", "value": 90}):
        db = DB(sqlite_path=str(tmp_path / f"b{ai['value']}.sqlite3"))
        db.insert("call_book", {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600)), "mint": "m",
                                "symbol": "S", "verdict": "x", "data": json.dumps({
                                    "t0": now - 3600, "peak_pct": 30, "low_pct": -5, "end_pct": 2.0, "bought": ai["value"] > 50,
                                    "ai": ai, "feat": {"mcap": 9000, "liq_usd": 5000, "call_score": 55}})})
        outs.append(tb.boot_rows(db, 2)[0]["bf"])
    assert tb.vec(outs[0], tb.PRE) == tb.vec(outs[1], tb.PRE)


def test_fold_purge_drops_rows_labelled_after_the_test_start():
    rows = [{"t": 0, "t_label": 7200}, {"t": 100, "t_label": 1900}, {"t": 200, "t_label": 2000}, {"t": 3000, "t_label": 4800}]
    assert tb._purged(rows, 3) == [1, 2]          # row 0's 2 h outcome was still running at t=3000
    assert tb._purged(rows, 4) == [0, 1, 2, 3]


def test_own_rows_carry_the_30_min_horizon(tmp_path):
    import json, time
    db = DB(sqlite_path=str(tmp_path / "r.sqlite3"))
    now = time.time()
    db.insert("brain_rows", {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 100)), "mint": "m", "label": "neither",
                             "data": json.dumps({"t": now - 4000, "label": "neither", "feats": {"bf": {"mcap": 1.0}}})})
    r = tb.load_rows(db, 2, 100)[0]
    assert r["horizon"] == "30m" and r["t_label"] == r["t"] + 1800 and r["bf"]["h2"] == 0.0


def test_features_survive_string_notes_in_live_data():
    """Live 03:41Z Dec 12: 'str' object has no attribute 'get' (a note string where a dict was expected)."""
    snap = {"live_tape": {"live": True, "30s": "no trades", "5m": {"buyers": 3}, "dev": "dev unknown"},
            "story": {"x": "no X read"}, "note": "re-offer"}
    tok = _tok(_src={"brain": "n/a", "entry_flags": "x"})
    f = tb.features(tok, snap)
    assert f["t5_buyers"] == 3 and f["t30_buyers"] is None and f["x_authors"] is None and f["reoffer"] == 1.0
    assert tb.features("junk", "junk")["mcap"] is None


def test_brain_buy_rug_tells():
    """SESAME 04:11Z Dec 12: dev net seller, 59% flagged buyers, 5.8 SOL curve pool -> no brain buy."""
    tok = {"stage": "bonding_curve", "_src": {"tells": {"flagged_share": 0.59}}}
    snap = {"live_tape": {"pool_sol": 5.8, "dev": {"bought_sol": 9.84, "sold_sol": 16.61}}}
    assert tb.rug_tells(tok, snap) == ["flagged_buyers", "tiny_pool"]   # dev selling is weighed, not a tell (Jack 10:59 PM CT)
    f = tb.features(dict(tok, mcap=2000), dict(snap, live_tape=dict(snap["live_tape"], dev={
        "bought_sol": 9.84, "sold_sol": 16.61, "sold_tok_frac": 1.0, "after": {"sol_bought": 3.0, "sol_sold": 1.0}})))
    assert f["dev_sold"] == 16.61 and f["dev_net"] < 0 and f["dev_out"] == 1.0 and f["dev_absorb"] > 0
    assert tb.rug_tells({"stage": "graduated"}, {"live_tape": {"pool_sol": 3, "dev": "no dev buy seen"}}) == []
    assert tb.rug_tells("x", None) == []

    # Starknet 11:13Z Dec 12: dust buyers, 91% bot trades in 30 s, 2 entry flags, rug dump 32 s after the brain bought
    sk = {"stage": "graduated", "_src": {"dust_buyers": True, "brain": {"bot_share_30s": 91},
                                         "entry_flags": ["ran_1h", "thin_pool"], "tells": {"flagged_share": 0.07}}}
    assert tb.rug_tells(sk, {"live_tape": {"pool_sol": 60}}) == ["dust_buyers", "bot_crowd", "entry_flags_2"]
    ok = {"stage": "bonding_curve", "_src": {"brain": {"bot_share_30s": 38}, "entry_flags": ["one_sided_30s"]}}
    assert tb.rug_tells(ok, {"live_tape": {"pool_sol": 30}}) == []   # Sunwind (+$5.41) still buys


def test_walk_forward_replay_uses_only_earlier_days():
    rows = _synth(900)
    for i, r in enumerate(rows):
        r["t"] = 1796990400 + (i // 300) * 86400 + (i % 300) * 60   # three CT days of 300 calls
        r["pnl_pct"] = 5.0 if r["ai_buy"] else None
        r["symbol"] = f"S{i}"
    out = tb.replay(rows, {"n_trees": 20, "replay_min_train": 150})
    assert len(out["days"]) == 2   # first day only trains
    d = list(out["days"].values())
    assert d[0]["train_n"] == 300 and d[1]["train_n"] == 600
    assert out["total"]["brain"]["avg_pct"] > out["total"]["all"]["avg_pct"]   # a real signal is found out of sample
    assert out["total"]["ai_real"]["avg_pct"] == 5.0 and out["brain_vs_all_calls"]["diff"] > 0


def test_low_support_coin_types_never_get_a_brain_buy():
    m = tb.fit_all(_synth(600), {"n_trees": 10})
    tb.STATE["m"] = m
    try:
        r = tb.read(_synth(1)[0]["bf"], "pre")
        assert r["support"] and r["support"] >= 30   # synthetic coins are all the same size
        tiny = dict(_synth(1)[0]["bf"], mcap=7.5)   # ~$1.8k: never seen
        r2 = tb.read(tiny, "pre")
        assert r2["support"] == 0
        assert tb.brain_buy(dict(r2, rank="top10", ev_pct=3.0)) is None
        assert tb.brain_buy(dict(r, rank="top10", ev_pct=3.0)) == 6
        assert "LOW CONFIDENCE" in tb.note(r2)
    finally:
        tb.STATE["m"] = None


def test_replay_falls_back_to_time_blocks_inside_one_day():
    rows = _synth(500)
    for i, r in enumerate(rows):
        r["t"] = 1797000000 + i * 60   # all inside ~8 h
        r["symbol"] = f"S{i}"
    out = tb.replay(rows, {"n_trees": 10})
    assert len(out["days"]) == 4 and all(k.startswith("block") for k in out["days"])
    assert [v["train_n"] for v in out["days"].values()] == [100, 200, 300, 400]


def test_a_rise_after_minute_30_never_turns_neither_into_take():
    f = cf.CallFollow(db=None)
    f.called(_tok(), {"signal": "scan"}, now=0)
    f.anchor("M1pump", 1.0, kind="WATCH", now=0)
    for t in range(120, 1800, 120):
        f._label_tick("M1pump", f.recs["M1pump"], 1.02, t)
    f._label_tick("M1pump", f.recs["M1pump"], 1.50, 1900)   # +50% only after the 30-min window
    lab = list(f.labels)[-1]
    assert lab["label"] == "neither"


def test_h2_calibration_uses_only_h1_reads(monkeypatch):
    """No peeking: the calibration that grades H2 is fit on H1's unseen reads only (ChatGPT #8 7645499217)."""
    rows = _synth(600)
    seen = []
    real = tb._platt
    monkeypatch.setattr(tb, "_platt", lambda p, y: (seen.append(len(p)), real(p, y))[1])
    tb.fit_all(rows, {**tb.DEFAULTS, "n_trees": 10})
    n = len(rows)
    cuts = [int(n * 0.6), int(n * 0.8)]
    h1 = cuts[1] - cuts[0]
    assert seen[:2] == [h1, h1]            # per model: H1-only fits grade H2 ...
    assert max(seen) <= n - cuts[0]       # ... and the live fit uses unseen reads only


def test_boot_rows_use_ai_first_only_when_given_at_call_time(tmp_path):
    import json, time
    db = DB(sqlite_path=str(tmp_path / "f.sqlite3"))
    now = time.time()
    for i, s_ in enumerate((20, 900)):
        db.insert("call_book", {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600 + i)), "mint": f"m{i}",
                                "symbol": "S", "verdict": "x", "data": json.dumps({
                                    "t0": now - 3600 + i, "peak_pct": 30, "low_pct": -5, "end_pct": 2.0,
                                    "ai": {"action": "buy", "value": 95},
                                    "ai_first": {"action": "watch", "value": 40, "t": now - 3600 + i + s_, "since_call_s": s_},
                                    "feat": {"mcap": 9000, "call_score": 55}})})
    assert all("ai_watch" not in r["bf"] for r in tb.boot_rows(db, 2))   # default: an answer after t0 is never a t0 fact
    a, b = tb.boot_rows(db, 2, {"boot_ai_max_s": 60})
    assert a["bf"]["ai_watch"] == 1.0 and a["bf"]["ai_value"] == 40 and a["bf"]["ai_buy"] == 0.0   # first answer, not the later BUY
    assert "ai_watch" not in b["bf"]                                                              # 15 min late: not a call-time fact


def test_unavailable_h1_outcomes_cannot_change_h2_calibration():
    scores = []
    for change_unavailable in (False, True):
        rows = [{"t": 1000 + i * 60, "t_label": 1000 + i * 60 + 1800,
                 "label": "take" if change_unavailable and 60 <= i < 80 else "floor",
                 "end_pct": 0.0, "bf": {}, "ai_p_take": 20, "ai_buy": False}
                for i in range(100)]
        # H2 begins at t=5800. None of H1's outcomes are available until t>=6400.
        assert not any(r["t_label"] <= rows[80]["t"] for r in rows[60:80])
        model = tb.fit_all(rows, {"n_trees": 2, "depth": 1})
        scores.append(model["eval"]["pre"]["halves"]["H2"]["brier_take"])
    assert scores[0] == scores[1]


def test_h2_calibrator_receives_only_mature_h1_outcomes(monkeypatch):
    rows = _synth(100)
    for i, row in enumerate(rows):
        row.update(t=1000 + i * 60, t_label=1000 + i * 60 + 420)
    seen = []
    real = tb._platt
    monkeypatch.setattr(tb, "_platt", lambda p, y: (seen.append(len(p)), real(p, y))[1])
    tb.fit_all(rows, {"n_trees": 2, "depth": 1})
    # H1 indexes 60..73 have matured at H2's t=5800; indexes 74..79 have not.
    assert seen[:2] == [14, 14]


def test_held_out_neither_returns_cannot_change_earlier_ev_or_rank(monkeypatch):
    """ChatGPT #8 7646404870: the 'neither' value in H1/H2 EV comes from each fold's eligible history only, so changing
    held-out 'neither' returns must not move the predicted EV (and so the ranking) of any graded read."""
    real = tb._top
    preds = []
    for bump in (False, True):
        seen = []
        monkeypatch.setattr(tb, "_top", lambda e, r, *a, **k: (seen.append(list(e)), real(e, r, *a, **k))[1])
        rows = _synth(600)
        for i, r in enumerate(rows):
            r["t_label"] = r["t"]
            if bump and i >= int(600 * 0.6) and r["label"] == "neither":
                r["end_pct"] = 19.0
        tb.fit_all(rows, {**tb.DEFAULTS, "n_trees": 10})
        preds.append(seen[:2])   # pre model: H1 then H2 predicted EVs
    assert preds[0][0] == preds[1][0] and preds[0][0]    # H1 reads: fold 1 history ends before any bumped row
    assert preds[0][1] != preds[1][1]                     # H2 reads may use H1's (now past) outcomes, as they should


def test_top_half_uses_the_stored_median_when_a_fit_has_one():
    old = tb.STATE.get("m")
    tb.STATE["m"] = {"models": {"post": {"ev_cuts": [-9.0, -6.0, -3.0, 0.0], "ev_p50": -8.5}}}
    try:
        assert tb.top_half({"rank": "lower", "ev_raw": -8.0, "var": "post"}) is True    # above the stored median
        assert tb.top_half({"rank": "lower", "ev_raw": -8.8, "var": "post"}) is False
    finally:
        tb.STATE["m"] = old


def test_fit_stores_the_median_ev():
    m = tb.fit_all(_synth(600), {**tb.DEFAULTS, "n_trees": 10})
    mm = m["models"]["post"]
    assert mm["ev_cuts"][0] <= mm["ev_p50"] <= mm["ev_cuts"][1]
