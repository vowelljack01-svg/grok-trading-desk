import time

import pytest

from desk import exits


def _wait_setup(desk):
    m = list(desk.md.toks)[0]
    desk.md.toks[m]["chg_5m"] = 45.0          # extended green near the high -> R1 wait
    desk.brain.rng.random = lambda: 0.99
    from desk.agents import Candidate
    from desk import clock
    tok = desk.md.lookup([m])[m]
    d = desk.brain.decide(tok, {"text": "x"})
    assert d["rule"] == "R1"
    return m, tok, d


def test_shadow_tracks_waited_setup_and_simulates_playbook(desk):
    m, tok, d = _wait_setup(desk)
    desk.shadow.add(tok, d)
    sid, st = next(iter(desk.shadow.active.items()))
    st["t0"] -= 16 * 60
    desk.md.toks[m]["price_usd"] = tok["price_usd"] * 1.4
    desk.shadow.update({})
    assert st.get("ret15") == pytest.approx(40, abs=0.1)
    st["t0"] -= 15 * 60
    desk.md.toks[m]["price_usd"] = tok["price_usd"] * 1.1
    desk.shadow.update({})
    row = desk.db.one("SELECT * FROM shadow WHERE sid=?", (sid,))
    assert row["done"] == 1 and row["hi_pct"] == pytest.approx(40, abs=0.1) and row["sim_pnl"] is not None
    v = desk.decisions_view()
    assert "R1" in v["shadow"]["would_have_made"]


def test_risk_wait_creates_shadow_and_shows_in_decisions_view(desk):
    m = list(desk.md.toks)[0]
    desk.brain.rng.random = lambda: 0.99
    desk.brain.recent_high = lambda mint, price: 0.0
    orig = desk.brain.decide

    def forced(tok, signal=None, flags=0):
        return orig({**tok, "chg_5m": 45.0}, signal, flags)
    desk.brain.decide = forced
    desk.scan_cycle()
    assert not desk.book.open
    v = desk.decisions_view()
    assert v["recent"] and v["recent"][0]["verdict"] == "WAITING" and v["waitlist"]
    assert desk.shadow.active


def test_volume_fade_exit_live_and_replay(desk):
    desk.scan_cycle()
    t = list(desk.book.open.values())[0]
    assert t["entry_vol_5m"] == 4000.0 and t["vol_fade_frac"] == 0.3
    from conftest import advance
    advance(6)
    desk.md.toks[t["mint"]]["vol_5m"] = 500.0
    closed = desk.mark_cycle()
    assert closed and "volume faded" in desk.db.one("SELECT exit_reason FROM trades WHERE id=?", (t["id"],))["exit_reason"]
    tr = {"entry_ref": 1.0, "fill_price": 1.0, "entry_vol_5m": 1000.0}
    path = [{"t_min": 0, "mid": 1.0, "event": "open", "v5": 1000.0}, {"t_min": 6, "mid": 0.98, "v5": 200.0},
            {"t_min": 9, "mid": 0.6, "v5": 100.0}]
    plan = {"stop_pct": 12, "activation_pct": 30, "trail_pct": 10, "time_stop_minutes": 30, "vol_fade_frac": 0.3}
    r = exits.replay(tr, path, plan)
    assert r["reason"] == "vol_fade" and r["pnl_pct"] == pytest.approx(-2)


def _rows(closes, opens=None, vols=None, t0=1_000_000):
    opens = opens or [closes[0]] + closes[:-1]
    vols = vols or [100.0] * len(closes)
    return [[t0 + 60 * i, o, max(o, c) * 1.01, min(o, c) * 0.99, c, v] for i, (o, c, v) in enumerate(zip(opens, closes, vols))]


def test_candle_features_structure():
    from desk.brain import candle_features
    # pump to 1.5, pull back with four reds to 1.2, higher low, two greens
    closes = [1.0, 1.2, 1.4, 1.5, 1.45, 1.38, 1.30, 1.22, 1.20, 1.25, 1.31]
    opens = [0.95, 1.0, 1.2, 1.4, 1.5, 1.45, 1.38, 1.30, 1.22, 1.20, 1.25]
    f = candle_features(_rows(closes, opens), 1.31)
    assert f["red_green"] and f["dist_high"] < -0.1 and f["above_ema"]
    run = candle_features(_rows([1.0, 1.0, 1.0, 1.0, 1.1, 1.3, 1.6]), 1.6)
    assert run["run3"] > 0.3 and run["dist_high"] > -0.05


def test_r1_catches_big_last_candle_even_when_5m_change_small(desk):
    desk.brain.rng.random = lambda: 0.99
    desk.md.candles = lambda pair, **kw: _rows([1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.25], t0=int(time.time()) - 420)
    m = list(desk.md.toks)[0]
    tok = {**desk.md.lookup([m])[m], "chg_5m": 10.0, "price_usd": 1.25}
    d = desk.brain.decide(tok, {})
    assert d["rule"] == "R1" and d["candles"]["last_body"] >= 0.15


def test_candle_confirmation_fires_pullback(desk):
    b = desk.brain
    b.rng.random = lambda: 0.99
    m = list(desk.md.toks)[0]
    tok = {**desk.md.lookup([m])[m], "price_usd": 1.5}
    b._add_wait(tok, "wait_pullback", "curve_momentum", -10, [])
    closes = [1.0, 1.2, 1.4, 1.5, 1.45, 1.38, 1.30, 1.22, 1.20, 1.25, 1.31]
    opens = [0.95, 1.0, 1.2, 1.4, 1.5, 1.45, 1.38, 1.30, 1.22, 1.20, 1.25]
    desk.md.candles = lambda pair, **kw: _rows(closes, opens, t0=int(time.time()) - 660)
    b.new_scan()
    fired = b.check_waitlist({m: {**tok, "price_usd": 1.31}})   # ticks never saw the 12% low; candles did
    assert fired and "1m candles" in fired[0][1]["confirm_how"]


def test_candle_budget_per_scan(desk):
    b = desk.brain
    calls = []
    desk.md.candles = lambda pair, **kw: calls.append(pair) or None
    m = list(desk.md.toks)[0]
    tok = desk.md.lookup([m])[m]
    b.new_scan()
    for _ in range(10):
        b.candles_for(tok)
    assert len(calls) == b.cfg["candle_calls_per_scan"]
