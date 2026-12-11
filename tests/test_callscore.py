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


def test_call_hit15_tracking_and_open_pct():
    from desk.aitrader import AITrader
    t = AITrader.__new__(AITrader)
    t.cfg = {"call_hit_pct": 15.0, "call_miss_pct": -15.0}
    c = {"px": 1.0, "t": 0}
    t._track(c, 1.08, 60)
    assert c.get("hit") is None and c["hi"] == 8.0
    t._track(c, 0.9, 120)
    assert c.get("hit") is None and c["lo"] == -10.0
    t._track(c, 1.2, 300)
    assert c["hit"] == "win" and c["hit_min"] == 5.0
    t._track(c, 0.5, 400)   # first line touched wins
    assert c["hit"] == "win"
    d = {"px": 1.0, "t": 0}
    t._track(d, 0.8, 60)
    assert d["hit"] == "loss"
    assert AITrader.score_bucket(None) == "no score" and AITrader.score_bucket(50) == "50-64"
    # half sold at +20% for $60 of a $100 buy, other half now at -40% price: whole trade = (60 + 0.5*0.6*100)/100 - 1 = -10%
    p = {"size_usd": 100.0, "realized_usd": 60.0, "qty": 50.0, "entry_px": 1.0, "last_px": 0.6}
    assert AITrader.open_pct(p) == -10.0


def test_dec9_winner_traits_add_points_not_gates():
    # Grok #8 Dec 10 04:48Z: crowd arriving, buying the floor, live buyers leading
    base = {"buys_5m": 300, "sells_5m": 150, "vol_5m": 20000, "vol_1h": 120000, "liq_usd": 60000, "mcap": 400000}
    floor = cs.score(dict(base, chg_5m=-8.9))[1]["candle"]
    chase = cs.score(dict(base, chg_5m=12))[1]["candle"]
    assert floor == 5 and chase == 0
    tape = {"live": True, "new_buyers_10m": 56, "30s": {"buyers": 22, "sellers": 12}}
    p = cs.score(dict(base, chg_5m=-8.9), tape=tape)[1]
    assert p["crowd"] == 10 and p["live_lead"] == 5
    assert "crowd" not in cs.score(dict(base, chg_5m=1), tape={"live": False})[1]


def test_live_flow_ranks_curve_runners_above_duds():
    # Grok #8 15:57Z: net SOL in, buyer SOL share and unique buyers rank curve runners (49/53% vs 12/13% both halves)
    base = {"stage": "bonding_curve", "mcap": 5000, "pair_age_min": 3, "buys_5m": 40, "sells_5m": 20, "vol_5m": 3000,
            "chg_5m": 40}
    hot, p_hot = cs.score(dict(base, flow_buy_sol=10.0, flow_sell_sol=3.0, flow_buyers=60))
    dud, p_dud = cs.score(dict(base, flow_buy_sol=2.0, flow_sell_sol=3.0, flow_buyers=20))
    assert hot - dud >= 40 and p_hot["crowd_in"] == 5 and p_dud["net_flow"] == -15
    _, p_spike = cs.score(dict(base, chg_5m=200, flow_buy_sol=1.0, flow_sell_sol=2.0, flow_buyers=30))
    assert p_spike["spike_sold"] == -15
    _, p_grad = cs.score(dict(base, stage="graduated", flow_buy_sol=10.0, flow_sell_sol=0.0, flow_buyers=60))
    assert "net_flow" not in p_grad                                   # tested on curve coins only
