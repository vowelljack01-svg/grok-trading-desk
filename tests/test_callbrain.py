import random

from desk import callbrain, callscore


def _rows(n, seed):
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        net = rnd.uniform(-10, 20)
        f = {"net_sol": net, "mcap": rnd.uniform(1000, 20000), "sol_share": rnd.random(), "flow_buyers": rnd.randint(0, 90),
             "chg5": rnd.uniform(-30, 80), "age": rnd.uniform(1, 60), "score": rnd.randint(0, 100)}
        y = rnd.random() < (0.45 if net > 8 else 0.08)
        out.append((f, {"c50": y, "c20": y, "rug": False, "usd": 0.0}))
    return out


def test_brain_learns_and_beats_random_score():
    tr, te = _rows(3000, 1), _rows(3000, 2)
    m = callbrain.fit([(f, o["c50"]) for f, o in tr])
    assert callbrain.read(m, {"net_sol": 15}) > callbrain.read(m, {"net_sol": -5})
    e = callbrain.evaluate(tr, te)
    assert e["combo"]["c50"] > e["live"]["c50"] + 5


def test_score_uses_brain_only_when_active():
    tok = {"stage": "bonding_curve", "flow_buy_sol": 20, "flow_sell_sol": 1, "flow_buyers": 60, "mcap": 8000}
    m = callbrain.fit([(f, o["c50"]) for f, o in _rows(3000, 3)])
    old = callbrain.STATE["model"]
    try:
        callbrain.STATE["model"] = {"stages": {"bonding_curve": m}, "active": {"bonding_curve": False}}
        assert "brain" not in callscore.score(tok)[1]
        callbrain.STATE["model"]["active"]["bonding_curve"] = True
        assert callscore.score(tok)[1].get("brain", 0) > 0
        assert "brain" not in callscore.score(tok, brain=False)[1]
    finally:
        callbrain.STATE["model"] = old


def test_ledger_tells():
    from desk.smartmoney import Ledger, DEFAULTS
    led = Ledger(dict(DEFAULTS))
    led.on_create({"mint": "M", "user": "DEV"}, 0)
    led.on_create({"mint": "M2", "user": "DEV"}, 1)
    for i in range(12):
        led.on_trade({"mint": "M", "user": f"w{i}", "buy": True, "sol": 0.5, "tok": 1e7, "ts": 2 + i})
    led.on_trade({"mint": "M", "user": "w0", "buy": False, "sol": 0.5, "tok": 1e7, "ts": 20})
    t = led.tells("M")
    assert t["dev_launches"] == 1 and led.tells("M2")["dev_launches"] == 2
    assert t["early10_hold"] == 9.0   # 10 early buyers x 1% each, one sold out
    assert t["pace_sol"] == 0.5 and t["dup_share"] > 0.9


def test_two_headed_brain_pushes_rugs_down():
    rows = []
    rnd = random.Random(5)
    for _ in range(3000):
        a, r = rnd.random(), rnd.random()
        rows.append(({"net_sol": a * 20, "top10": r * 60},
                     {"c50": rnd.random() < 0.1 + 0.5 * a, "c20": False, "rug": rnd.random() < 0.6 * r, "usd": 0.0}))
    m = callbrain.fit2(rows, {"target": "c50", "rug_k": 2.0, "shrink": 60.0, "pairs": False})
    assert callbrain.read2(m, {"net_sol": 18, "top10": 5}) > callbrain.read2(m, {"net_sol": 18, "top10": 55})
    assert len(callbrain.scenarios()) == 36


def test_safer_mode_passes_on_fewer_rugs_and_more_dollars():
    c = dict(callbrain.DEFAULTS)
    e = {"live": {"c50": 10, "rug": 10, "usd": -1.4}, "combo": {"c50": 6, "rug": 3, "usd": -1.2}}
    assert callbrain._passes(e, e, c) == "safer"
    e2 = {"live": {"c50": 10, "rug": 10, "usd": -1.4}, "combo": {"c50": 13, "rug": 10, "usd": -1.5}}
    assert callbrain._passes(e2, e2, c) == "runners"
    assert callbrain._passes(e, e2, c) is None
