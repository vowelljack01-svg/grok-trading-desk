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
