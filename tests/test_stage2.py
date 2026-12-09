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


def _closed(desk, i, pnl, playbook="curve_momentum", confirmed=0, decision="enter"):
    desk.db.upsert_trade({"id": f"C{i}", "mint": f"cm{i}", "symbol": "S", "stage": "bonding_curve", "status": "closed",
                          "opened_at": f"2026-12-07T15:{i % 60:02d}:00+00:00", "closed_at": f"2026-12-07T16:{i % 60:02d}:{i // 60:02d}+00:00",
                          "entry_ref": 1.0, "fill_price": 1.0, "qty": 1, "size_usd": 4, "slippage_pct": 0, "fee_pct": 0,
                          "entry_fee": 0, "pnl_usd": pnl / 25, "pnl_pct": pnl, "profile": "learning", "playbook": playbook,
                          "confirmed": confirmed, "decision": decision, "entry_chg_5m": 5.0, "entry_chg_1h": 30.0,
                          "mcap_at_entry": 2e4, "entry_buys_5m": 20, "entry_sells_5m": 20, "entry_pair_age_min": 30})


def test_learner_shrinks_losing_playbook_and_reverts_if_worse(desk):
    L = desk.learner
    L.maybe_run()
    for i in range(30):
        _closed(desk, i, -20.0 + (i % 3))
    out = L.tune_cells(L.closed_pump())
    assert out and desk.brain.state["cell_mult"]["curve_momentum|direct"] == 0.75
    assert any("curve_momentum / direct size 1x -> 0.75x" in d["text"] for d in desk.tuner.state["decisions"])
    # it applies at entry
    d = desk.brain.decide({**desk.md.lookup(list(desk.md.toks))[list(desk.md.toks)[0]], "stage": "bonding_curve",
                           "pair_age_min": 30.0}, {})
    assert d["cell"] == "curve_momentum|direct" and d["cell_mult"] == 0.75
    # next 30 trades much worse than before -> revert
    for i in range(30, 60):
        _closed(desk, i, -45.0)
    L.lstate()["pending"] = [p for p in L.lstate()["pending"] if p["kind"] == "cell_mult"]
    out = L.check_reverts(L.closed_pump())
    assert any(o["verdict"] == "revert" for o in out)
    assert "curve_momentum|direct" not in desk.brain.state["cell_mult"]


def test_shadow_rows_enter_brain_fit(desk):
    b = desk.brain
    trades = []
    for i in range(60):
        trades.append({"pnl_pct": -10.0 if i % 2 else 5.0, "stage": "graduated", "entry_chg_5m": 3.0, "entry_chg_1h": 20.0,
                       "mcap_at_entry": 3e5, "liq_at_entry": 1e5, "entry_buys_5m": 30, "entry_sells_5m": 30, "entry_pair_age_min": 300})
    sh = [{"inputs": {"stage": "bonding_curve", "chg_5m": 50.0, "chg_1h": 80.0, "mcap": 2e4, "buys_5m": 10, "sells_5m": 10,
                      "age_min": 30, "dist_high": 0.0}, "sim_pnl": 15.0} for _ in range(40)]
    _, rep = b.fit_candidate(trades, shadows=sh)
    assert rep["shadow_rows"] == 40


def test_strictness_reports_r1_and_loosens_wait_band(desk):
    import json
    L = desk.learner
    L.maybe_run()
    for i in range(40):
        _closed(desk, i, -15.0)
    for i in range(35):
        desk.db.insert("shadow", {"sid": f"s{i}", "mint": f"x{i}", "ts": "2026-12-07T14:00:00+00:00", "decision": "wait_confirm",
                                  "rule": None, "playbook": "curve_momentum", "ev": -20, "ref_price": 1.0, "inputs": json.dumps({}),
                                  "plan": json.dumps({}), "sim_pnl": 5.0 + (i % 3), "done": 1})
    desk.db.insert("shadow", {"sid": "r1", "mint": "y", "ts": "2026-12-07T14:00:00+00:00", "decision": "wait_pullback",
                              "rule": "R1", "playbook": "curve_momentum", "ev": -20, "ref_price": 1.0, "inputs": "{}",
                              "plan": "{}", "sim_pnl": -30.0, "done": 1})
    out = L.check_strictness(L.closed_pump())
    assert any(o["kind"] == "filters" and "R1" in o["text"] for o in out)
    assert desk.brain.q("q_small") == pytest.approx(0.20)


def test_dev_sell_watch_exits_position(desk):
    desk.md.holders["creator_pct"] = 4.0
    desk.scan_cycle()
    t = list(desk.book.open.values())[0]
    assert t["signal"]["holders"]["creator_pct"] == 4.0
    desk.md.holders["creator_pct"] = 0.5
    desk.dev_watch_cycle()
    closed = desk.mark_cycle()
    row = desk.db.one("SELECT exit_reason FROM trades WHERE id=?", (t["id"],))
    assert row["exit_reason"].startswith("dev sold")


def test_dex_budget_keeps_reserve_for_marks():
    import urllib.error
    from desk import data
    b = data.DEX_BUCKET
    old = dict(b)
    try:
        b.update(tokens=10.0, at=time.monotonic(), rate=0.0, low_wait_s=0.0)
        with pytest.raises(urllib.error.HTTPError):
            data._take_dex_token("https://api.dexscreener.com/tokens/v1/solana/x")   # below reserve: denied
        with data.priority("mark"):
            data._take_dex_token("https://api.dexscreener.com/tokens/v1/solana/x")   # marks may use the reserve
        assert b["tokens"] == pytest.approx(9.0)
    finally:
        b.update(old)


def test_picky_mode_only_top_band_and_fresh_launch_off(desk):
    b = desk.brain
    b.rng.random = lambda: 0.99
    b.cfg["picky"] = True
    m = list(desk.md.toks)[0]
    base = desk.md.lookup([m])[m]
    b.recent_scores = list(range(-30, 30))
    orig = b.predict
    b.predict = lambda x, weights=None: -12.0            # below the 0.65 quantile (≈ +10)
    d = b.decide({**base, "stage": "bonding_curve", "pair_age_min": 30.0, "chg_5m": 5.0}, {})
    assert d["action"] == "wait_confirm" and d["size_mult"] == 0
    b.predict = lambda x, weights=None: 20.0
    d = b.decide({**base, "stage": "bonding_curve", "pair_age_min": 30.0, "chg_5m": 5.0}, {})
    assert d["action"] == "enter"
    b.predict = orig
    b.state["disabled_playbooks"] = ["fresh_launch"]
    d = b.decide({**base, "stage": "bonding_curve", "pair_age_min": 5.0, "chg_5m": 5.0}, {})
    assert d["rule"] == "playbook_off" and d["size_mult"] == 0
    d = b.decide({**base, "stage": "bonding_curve", "pair_age_min": 5.0, "chg_5m": 5.0}, {"source": "waitlist"})
    assert d["rule"] == "R5_small" and 0 < d["size_mult"] <= 0.5    # Dec 9: confirmed curve entries = half-size try
    b.cfg["skip_curve_confirmed"] = False
    d = b.decide({**base, "stage": "bonding_curve", "pair_age_min": 5.0, "chg_5m": 5.0}, {"source": "waitlist"})
    assert d["size_mult"] > 0


def test_starvation_loosens_top_band(desk):
    b, L = desk.brain, desk.learner
    b.cfg["picky"] = True
    out = L.check_starvation()
    assert out and b.q("q_full") == pytest.approx(0.60)



def test_conviction_sizing_levels_and_caps(desk):
    cm = desk.conviction
    cm.cfg["sizing"] = True
    assert cm.size_frac("high") == 0.10
    cm.state["proven_high"] = True
    assert cm.size_frac("high") == 0.15 and cm.size_frac("low") == 0.02
    desk.scan_cycle()
    t = list(desk.book.open.values())[0]
    assert t["conviction_level"] in ("low", "medium", "high") and t["trade_style"] in ("scalp", "hold")
    assert t["size_usd"] <= 20.0 + 1e-6
    row = desk.db.one("SELECT * FROM brain_obs WHERE kind='candidate'")
    assert row is not None


def test_post_trade_cause_and_brain_summary(desk):
    from desk.conviction import explain, learned_summary
    desk.scan_cycle()
    t = list(desk.book.open.values())[0]
    desk.md.toks[t["mint"]]["price_usd"] = t["entry_ref"] * 0.6
    desk.mark_cycle()
    row = desk.db.one("SELECT outcome_cause FROM trades WHERE id=?", (t["id"],))
    assert row["outcome_cause"].startswith("lost:")
    obs = desk.db.one("SELECT cause, outcome_pct FROM brain_obs WHERE trade_id=?", (t["id"],))
    assert obs["cause"].startswith("lost") and obs["outcome_pct"] < 0
    cause, f = explain({"exit_reason": "stop loss (-12%) - gapped through, filled at market", "pnl_pct": -25, "mfe_pct": 3, "mae_pct": -25}, [])
    assert "gapped" in cause
    b = learned_summary(desk.db)
    assert b["closed"] >= 1 and "styles" in b


def test_learner_conviction_refit_and_styles(desk):
    L = desk.learner
    L.maybe_run()
    for i in range(60):
        good = i % 2 == 0
        desk.db.insert("brain_obs", {"obs_key": f"c{i}", "kind": "closed", "trade_id": f"c{i}", "level": "high" if good else "low",
                                     "style": "hold" if good else "scalp", "playbook": "curve_momentum",
                                     "features": __import__("json").dumps({"bias": 1.0, "bsp": 1.0 if good else -1.0}),
                                     "outcome_pct": 12.0 if good else -20.0, "mfe_pct": 60.0 if good else 2.0})
    out = L.refit_conviction(L.closed_pump())
    assert out and desk.conviction.state["weights"]["bsp"] > 2.0
    out = L.check_styles()
    assert desk.conviction.state["style_overrides"].get("curve_momentum|high") == "hold"


def test_brain_table_aggregates_traded_and_shadow(desk):
    from desk.conviction import learned_summary
    desk.db.insert("brain_obs", {"obs_key": "s1", "kind": "shadow", "features": '{"bias": 1.0}', "outcome_pct": -5.0})
    desk.db.insert("brain_obs", {"obs_key": "c1", "kind": "closed", "features": '{"bias": 1.0}', "outcome_pct": 5.0, "cause": "won"})
    rows = desk.conviction.rows()
    assert {r["kind"] for r in rows} == {"shadow", "closed"}
    assert learned_summary(desk.db)["closed"] == 1
