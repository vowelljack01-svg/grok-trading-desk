from desk import coinstudy


def _rows():
    base = "2026-12-08T00:%02d:00+00:00"
    out = []
    # runner: 1.0 -> 2.5, small first-sight volume
    for i, p in enumerate([1.0, 1.2, 0.9, 1.8, 2.5, 2.0]):
        out.append({"mint": "R", "symbol": "RUN", "ts": base % i, "stage": "graduated", "price": p, "mcap": 50000, "liq": 15000,
                    "vol_5m": 30000, "vol_1h": 90000, "chg_5m": 5, "chg_1h": 40, "buys_5m": 300, "sells_5m": 200, "pair_age_min": 20})
    # rug
    for i, p in enumerate([1.0, 0.5, 0.05]):
        out.append({"mint": "X", "symbol": "RUG", "ts": base % i, "stage": "graduated", "price": p, "mcap": 40000, "liq": 9000,
                    "vol_5m": 2000, "vol_1h": 9000, "chg_5m": 1, "chg_1h": 5, "buys_5m": 50, "sells_5m": 60, "pair_age_min": 300})
    # too small: skipped
    out.append({"mint": "S", "symbol": "SM", "ts": base % 0, "price": 1, "mcap": 5000, "liq": 1000})
    return out


def test_build_outcome_tables():
    coins = coinstudy.build(iter(_rows()))
    assert set(coins) == {"R", "X"}
    o = coinstudy.outcome(coins["R"]["path"])
    assert o["ran"] and o["peak_pct"] == 150.0 and o["dip_before_peak_pct"] == -10.0
    assert coinstudy.outcome(coins["X"]["path"])["rug"]
    f = coinstudy.features(coins["R"]["first"])
    assert f["v5_mcap"] == 0.6 and f["bs5"] == round(301 / 201, 2)
    rows = [{"mint": m, "symbol": "", "t0": c["first"]["t"], "f": coinstudy.features(c["first"]), "o": coinstudy.outcome(c["path"])}
            for m, c in coins.items()]
    tabs = coinstudy.tables(rows, split_t=rows[0]["t0"] + 1)
    assert ">=0.6" in tabs["v5_mcap"]


def test_combos_split_by_x():
    rows = [{"t0": 1, "f": {"age_min": 5, "bs5": 1.5, "v5_mcap": 0.2, "liq_mcap": 0.2, "x_authors": 9},
             "o": {"ran": True, "ran50": True, "rug": False}},
            {"t0": 3, "f": {"age_min": 5, "bs5": 1.5, "v5_mcap": 0.2, "liq_mcap": 0.2, "x_authors": 1},
             "o": {"ran": False, "ran50": False, "rug": True}}]
    c = coinstudy.combos(rows, split_t=2)
    assert c["early_read&x>=5"]["H1"] == {"n": 1, "ran2x": 1, "ran50": 1, "rug": 0}
    assert c["early_read&x<5"]["H2"]["rug"] == 1
