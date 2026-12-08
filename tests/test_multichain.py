from desk import multichain as mc


def p(chain, addr, px, liq, vol1h, sym="X"):
    return {"chainId": chain, "baseToken": {"address": addr, "symbol": sym, "name": sym}, "quoteToken": {"symbol": "USDG"},
            "dexId": "uniswap", "priceUsd": str(px), "marketCap": 300000, "liquidity": {"usd": liq},
            "volume": {"h1": vol1h, "h24": vol1h * 5}, "priceChange": {"h1": 50}, "txns": {"h1": {"buys": 10, "sells": 5}},
            "pairCreatedAt": 0}


def test_best_pair_and_rank():
    bp = mc.best_pair([p("base", "a", 1, 100, 5), p("base", "a", 1.1, 5000, 9)])
    assert bp["liquidity"]["usd"] == 5000
    rows = [mc.row_of(p("base", "a", 1, 5000, 100), 0), mc.row_of(p("robinhood", "b", 1, 9000, 900), 0),
            mc.row_of(p("base", "c", 1, 5000, 50), 0)]
    r = mc.rank(rows)
    assert [c["chain"] for c in r] == ["robinhood", "base"] and r[1]["tokens"] == 2 and r[1]["top"][0]["token"] == "a"


def test_follow_grades_after_window():
    cfg = dict(mc.DEFAULTS, follow_h=1.0)
    f = {}
    mc.update_follow(f, [mc.row_of(p("base", "a", 1.0, 5000, 100), 0)], 0, cfg)
    mc.update_follow(f, [mc.row_of(p("base", "a", 3.0, 5000, 100), 0)], 1800, cfg)
    done = mc.update_follow(f, [mc.row_of(p("base", "a", 0.05, 100, 1), 0)], 3600, cfg)
    assert done[0]["max_x"] == 3.0 and done[0]["rugged"] and not f
