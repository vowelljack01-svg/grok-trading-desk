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


def test_entry_exit_dip_and_targets():
    t = _t(pnl_pct=-15.0, opened_at="2026-12-09T00:00:00+00:00")
    cs = [(T0, 1, 1, .9, .95), (T0 + 300, .95, .97, .91, .96), (T0 + 600, .96, 1.25, .95, 1.2), (T0 + 900, 1.2, 1.3, 1.1, 1.15)]
    r = holdcheck.entry_exit(t, cs)
    assert r["d0"]["t10"] == 10.0 and r["d0"]["h20"] is not None
    assert r["d5"] is not None and r["d5"]["t10"] == 10.0   # filled at .95, ran to 1.25
    assert r["d12"] is None                                  # never dipped 12%


def test_sim_exit_rug_and_floor():
    cs = [(T0 + 300, 1, 1, .5, .5)]
    assert holdcheck.sim_exit(cs, 1.0, T0, "t10") == -40.0
    cs = [(T0 + 300, 1, 1, .01, .01)]
    assert holdcheck.sim_exit(cs, 1.0, T0, "h20") == -100.0


def test_floor_and_higher_low_entries():
    # floor at .80 tested at +5 min and +20 min, second test bounces -> buy at its close
    cs = [(T0 - 600, 1, 1, .9, .95), (T0, .95, .96, .80, .85), (T0 + 300, .85, .9, .81, .88), (T0 + 600, .88, .9, .86, .87),
          (T0 + 900, .87, .88, .82, .86), (T0 + 1200, .86, .9, .805, .87), (T0 + 1500, .87, 1.0, .86, .99)]
    hit = holdcheck.floor_entry(cs, T0)
    assert hit and hit[1] in (T0 + 900, T0 + 1200)
    hl = holdcheck.higher_low_entry([(T0, 1, 1, .8, .9), (T0 + 300, .9, .95, .85, .9), (T0 + 600, .9, .92, .78, .8),
                                     (T0 + 900, .8, .9, .79, .85), (T0 + 1200, .85, .9, .83, .86), (T0 + 1500, .86, .87, .84, .85),
                                     (T0 + 1800, .85, 1.0, .85, .95)], T0)
    assert hl is None or hl[0] > 0
