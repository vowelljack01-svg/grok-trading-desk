from desk import perpfit as pf


def _bars(n, step, t0=1_700_000_000 - 1_700_000_000 % 14400, p0=100.0):
    out, p = [], p0
    for k in range(n):
        o = p
        p = p * (1 + step) + (0.05 if k % 7 == 0 else -0.03) * p / 100
        out.append([t0 + 900 * k, o, max(o, p) * 1.0005, min(o, p) * 0.9995, p, 10.0 + (50 if k % 37 == 0 else 0)])
    return out


def test_agg_builds_complete_hours():
    b = _bars(10, 0.0)
    h = pf.agg(b, 3600)
    assert len(h) == 2 and h[0][1] == b[0][1] and h[0][4] == b[3][4] and h[0][5] == sum(x[5] for x in b[:4])


def test_steady_uptrend_breakouts_are_longs_and_green_before_costs():
    data = {"BTC": _bars(40 * 96, 0.0008)}
    res = pf.backtest(data, {"BTC": 0.0}, {"BTC": 0.0001}, entries=("donch24",), filters=("mtf",), exits=("t1",))
    tr = res["donch24|mtf|t1"]
    assert tr and all(x["side"] == 1 for x in tr)
    assert sum(x["net"] for x in tr) > 0


def test_stop_checked_before_take_inside_one_bar():
    m15 = [[0, 100, 100, 100, 100, 1], [900, 100, 110, 90, 100, 1]]
    px, t, why = pf.simulate(m15, {0: 0, 900: 1}, 900, 1, 100.0, 2.0, None, pf.EXITS["quick"], 4.0)
    assert why == "stop" and px == 98.0


def test_grade_halves():
    tr = [{"coin": "BTC", "t": 0, "side": 1, "net": 1.0, "h": 1}, {"coin": "SOL", "t": 100, "side": -1, "net": -3.0, "h": 2}]
    g = pf.grade(tr, 0, 101)
    assert g["h1"] == 1.0 and g["h2"] == -3.0 and g["maj"] == 1.0 and g["alt"] == -3.0 and g["dd"] == 3.0


def test_drawdown_is_counted_in_close_order():
    tr = [{"coin": "BTC", "t": 0, "t_exit": 100, "side": 1, "net": -100.0, "h": 1},
          {"coin": "BTC", "t": 1, "t_exit": 2, "side": 1, "net": 100.0, "h": 1},
          {"coin": "BTC", "t": 3, "t_exit": 4, "side": 1, "net": -100.0, "h": 1}]
    assert pf.grade(tr, 0, 101)["dd"] == 200.0
