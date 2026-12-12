import random

from desk import callcut


def _rows(n=400, seed=3):
    rnd = random.Random(seed)
    rows = []
    t0 = 1_800_000_000.0
    for c in range(n):
        m = f"M{c}"
        start = t0 + c * 600
        good = c % 3 == 0
        net = 9.0 if good else 1.0
        px = 1e-5
        for k in range(300):
            t = start + k * 45
            age = 6 + k * 0.75
            if k > 4:
                px *= (1.006 if good else 0.995) * (1 + rnd.uniform(-0.002, 0.002))
            mc = px * 1e9
            rows.append({"mint": m, "ts": t, "stage": "bonding_curve", "verdict": "candidate", "price": px, "mcap": mc,
                         "liq": mc * 0.2, "vol_5m": 2000, "vol_1h": 9000, "chg_5m": 5, "chg_1h": 20, "buys_5m": 40,
                         "sells_5m": 20, "pair_age_min": age, "flow_buy_sol": net + 2, "flow_sell_sol": 2.0,
                         "flow_buyers": 30, "flow_n": 50})
    return rows


def test_outcome_hit_before_drop():
    L = [{"t": i * 60.0, "px": p} for i, p in enumerate([1, 1.2, 0.7, 2.1, 0.5])]
    o = callcut.outcome(L, 0, 300)
    assert o["hit"] and o["r2x"] and not o["rug"]
    L = [{"t": i * 60.0, "px": p} for i, p in enumerate([1, 0.55, 2.5])]
    o = callcut.outcome(L, 0, 120)
    assert not o["hit"] and o["r2x"]


def test_search_finds_the_flow_cut():
    rows = sorted(_rows(), key=lambda r: r["ts"])
    for r in rows:
        r["mcap"] = min(r["mcap"], 19_000) if r["mcap"] < 20_000 else r["mcap"]
    rows = [dict(r, mcap=10_000 * (r["price"] / 1e-5)) for r in rows]
    coins, end_t = callcut.load(iter(rows), {}, {})
    assert coins
    g = callcut.Grader(coins, end_t)
    base, singles, pairs = callcut.search(g)
    flow = [r for r in singles if r["rule"][0] == "net_sol" and r["rule"][1] == ">="]
    assert flow and flow[0]["res"]["H1"]["hit"] == singles[0]["res"]["H1"]["hit"]
    assert flow[0]["res"]["H2"]["hit"] > base["H2"]["hit"]
