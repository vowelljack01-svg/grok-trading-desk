from desk import callscore as cs


def test_good_coin_scores_high_and_junk_low():
    good = {"buys_5m": 300, "sells_5m": 150, "vol_5m": 30000, "vol_1h": 150000, "liq_usd": 40000, "mcap": 300000,
            "chg_5m": 6, "chg_1h": 80, "pair_age_min": 90, "stage": "graduated"}
    sc, parts = cs.score(good, {"top10_pct": 20})
    assert sc >= 80, (sc, parts)
    chase = {**good, "chg_5m": 120, "chg_1h": 400}
    assert sum(cs.score(chase)[1].values()) <= sum(parts.values()) - 30
    asleep = {"buys_5m": 3, "sells_5m": 2, "vol_5m": 300, "vol_1h": 9000, "liq_usd": 2000, "mcap": 80000, "chg_5m": 1}
    assert cs.score(asleep)[0] < 35
    sellers = {**good, "buys_5m": 100, "sells_5m": 160}
    assert sum(cs.score(sellers)[1].values()) <= sum(parts.values()) - 30
    fresh_grad = {**good, "pair_age_min": 2}
    assert cs.score(fresh_grad)[1].get("fresh_grad") == -10


def test_swarm_keeps_leader_drops_copies():
    sw = cs.Swarm()
    lead = {"symbol": "HOLD", "mint": "A", "vol_1h": 90000}
    assert sw.copy_of(lead, now=1000) is None
    assert sw.copy_of({"symbol": "hold", "mint": "B", "vol_1h": 5000}, now=1060) == "A"   # smaller copy dropped
    assert sw.copy_of(lead, now=1120) is None                                           # leader re-called fine
    assert sw.copy_of({"symbol": "HOLD", "mint": "C", "vol_1h": 200000}, now=1180) is None  # bigger one takes over
    assert sw.copy_of({"symbol": "HOLD", "mint": "A", "vol_1h": 90000}, now=1240) == "C"
    assert sw.copy_of({"symbol": "HOLD", "mint": "B", "vol_1h": 5000}, now=1180 + 31 * 60) is None  # window over
