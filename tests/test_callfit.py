import time

from desk import callfit


def _row(m, t, px, verdict="candidate", stage="bonding_curve", age=3.0):
    return {"mint": m, "ts": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t)), "stage": stage, "verdict": verdict,
            "price": px, "mcap": 8000, "liq": 4000, "vol_5m": 3000, "vol_1h": 9000, "chg_5m": 5, "chg_1h": 10,
            "buys_5m": 40, "sells_5m": 20, "pair_age_min": age, "flow_buy_sol": 8, "flow_sell_sol": 1, "flow_buyers": 60}


def test_runner_and_rug_outcomes():
    t0 = 1_700_000_000
    rows = [_row("A", t0, 1.0), _row("A", t0 + 60, 1.3), _row("A", t0 + 120, 2.2),
            _row("B", t0, 1.0), _row("B", t0 + 60, 0.15)]
    out = {(mo.mint, mo.kind): o for mo, o in callfit.collect(iter(rows))}
    a, b = out[("A", "cand")], out[("B", "cand")]
    assert a["r50"] and a["r100"] and not a["rug"] and a["c50"] and a["c20"]
    assert not out[("B", "cand")]["c50"]
    assert round(a["usd"], 2) == round(20 * (1.2 * 0.95 - 1), 2)   # +20% take, 5% cost
    assert b["rug"] and not b["r50"] and b["usd"] < -15            # gapped stop filled at the price seen
    assert ("A", "first") in out


def test_candidate_gap_and_old_first_sight():
    t0 = 1_700_000_000
    rows = [_row("C", t0, 1.0, age=500), _row("C", t0 + 300, 1.0, age=505), _row("C", t0 + 1300, 1.0, age=522)]
    kinds = sorted(mo.kind for mo, _ in callfit.collect(iter(rows)))
    assert kinds == ["cand", "cand"]   # 20-min gap between call moments; a 500-min-old coin is no first sight


def test_score_v3_parts_and_grade():
    from desk import callscore
    base = {"stage": "bonding_curve", "pair_age_min": 20, "chg_1h": 5, "mcap": 2000, "flow_buy_sol": 20, "flow_sell_sol": 2,
            "flow_buyers": 60}
    _, p = callscore.score(base)
    assert p["tiny"] == -15 and p["flat"] == -10 and p["strong_money"] == 10
    _, g = callscore.score({"stage": "graduated", "pair_age_min": 30, "mcap": 100000, "vol_5m": 100})
    assert g["young_pool"] == 10 and g["asleep"] == -15
    assert callscore.grade(75, "bonding_curve")[0] == "A"
    assert callscore.grade(10, "graduated")[0] == "C"
    assert callscore.grade(50, "other") is None
