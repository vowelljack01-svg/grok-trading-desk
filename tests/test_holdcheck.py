from desk import holdcheck


def _t(**k):
    t = {"id": "x", "symbol": "X", "mint": "m", "fill_price": 1.0, "size_usd": 5, "fees_usd": 0.0, "pnl_pct": -15.0,
         "pnl_usd": -0.75, "opened_at": "2026-12-09T00:00:00+00:00", "closed_at": "2026-12-09T00:03:00+00:00",
         "exit_reason": "sell flow"}
    t.update(k)
    return t


T0 = 1796774400.0   # 2026-12-09T00:00:00Z


def test_red_exit_then_green():
    cs = [(T0 + i * 300, 1, 1, 1, 1) for i in range(1)]
    cs += [(T0 + 300, .85, .9, .7, .8), (T0 + 600, .8, 1.3, .8, 1.25), (T0 + 3600 * 2, 1.2, 1.2, 1.1, 1.1)]
    r = holdcheck.grade(_t(), cs, now=T0 + 90000)
    assert r["green_after"] and r["plus10_after"]
    assert r["dip_before_green_pct"] == -30.0
    assert r["peak_after_pct"] == 30.0
    assert r["plan_be_pct"] == 5.0 and r["plan_deep_pct"] == 20.0
    assert r["hold24_usd"] > r["pnl_usd"]


def test_rug_counts_minus_100():
    cs = [(T0, 1, 1, 1, 1), (T0 + 300, .8, .85, .5, .5), (T0 + 600, .5, .5, .01, .01)]
    r = holdcheck.grade(_t(), cs, now=T0 + 90000)
    assert not r["green_after"] and r["dead_now"]
    assert r["at_24h"] == -100.0 and r["plan_deep_pct"] == -100.0
    s = holdcheck.summarize([r])
    assert s["n"] == 1 and s["hold24_usd"] == -5.0 and s["red_then_green"] == 0


def test_no_candles():
    assert holdcheck.grade(_t(), [], now=T0) is None
