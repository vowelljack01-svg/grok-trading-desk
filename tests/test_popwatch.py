from desk.popwatch import PopWatch, chart_read, DEFAULTS

BASE = {"mint": "POP1", "symbol": "POP", "stage": "graduated", "price_usd": 0.001, "liq_usd": 40000, "mcap": 300000,
        "chg_24h": -55, "chg_1h": 4, "chg_5m": 6, "vol_5m": 9000, "vol_1h": 36000, "buys_5m": 70, "sells_5m": 40,
        "pair_age_min": 2000}


def test_chart_read_low_basing_waking():
    assert chart_read(BASE, DEFAULTS)
    assert chart_read({**BASE, "chg_5m": 40}, DEFAULTS) is None          # spiking, not basing
    assert chart_read({**BASE, "chg_24h": 80, "pair_age_min": 100}, DEFAULTS) is None   # not low
    assert chart_read({**BASE, "vol_5m": 2500}, DEFAULTS) is None         # not waking (pace < 1.5)
    assert chart_read({**BASE, "buys_5m": 30, "sells_5m": 40}, DEFAULTS) is None   # sellers lead
    assert chart_read({**BASE, "liq_usd": 5000}, DEFAULTS) is None        # thin pool


def test_x_building_fires_flat_x_does_not():
    pw = PopWatch({}, x_read=lambda m, since: {"last5": 3, "peak5": 4, "new_10m": 3})
    out = pw.scan({"POP1": BASE}, now=1000.0)
    assert len(out) == 1 and out[0][1]["source"] == "about_to_pop" and "X building" in out[0][1]["text"]
    assert pw.scan({"POP1": BASE}, now=1100.0) == []                      # no re-fire within 60 min
    flat = PopWatch({}, x_read=lambda m, since: {"last5": 0, "peak5": 6, "new_10m": 0})
    assert flat.scan({"POP1": BASE}, now=1000.0) == []


def test_x_budget_used_needs_stronger_chart():
    pw = PopWatch({"pop": {"x_daily_reads": 0}}, x_read=lambda m, since: None)
    meh = {**BASE, "buys_5m": 58, "sells_5m": 42}                         # buys 58%: fine with X, not without
    assert pw.scan({"POP1": meh}, now=1000.0) == []
    strong = {**BASE, "buys_5m": 80, "sells_5m": 30}
    pw2 = PopWatch({"pop": {"x_daily_reads": 0}}, x_read=lambda m, since: None)
    out = pw2.scan({"POP1": strong}, now=1000.0)
    assert len(out) == 1 and out[0][1]["pop"]["x"] == "x_unread"
