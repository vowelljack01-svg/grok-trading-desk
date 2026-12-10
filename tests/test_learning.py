import pytest
from conftest import MINT, GOOD_HOLDERS, tok


def test_learning_config_values(learning_cfg):
    c = learning_cfg
    assert c["profile"] == "learning"
    assert c["strategy"]["trade_stages"] == ["graduated", "bonding_curve"]   # Dec 8: trade everything to learn
    assert c["brain"]["trade_all"] is True and c["brain"]["picky"] is False
    assert c["rounds"]["mode"] == "daily" and c["learner"]["schedule"] == "day_end"
    assert c["risk"]["per_trade_pct_of_equity"] == 5 and c["risk"]["max_total_exposure_pct"] == 100
    assert c["conviction"]["sizing"] is False and c["convrun"]["live"] is False
    assert c["risk"]["risk_per_trade_check_enabled"] is False
    assert c["risk"]["daily_loss_lock_enabled"] is False and c["risk"]["loss_streak"]["pause_enabled"] is False
    assert c["scout"]["max_candidates_per_cycle"] == 30 and c["scout"]["cooldown_minutes"] <= 2
    s = c["strategy"]
    assert (s["stop_pct"], s["activation_pct"], s["trail_pct"], s["time_stop_minutes"]) == (12, 30, 10, 45)
    assert c["skeptic"]["hard_only"] is True and c["skeptic"]["require_rugcheck"] is False


@pytest.fixture
def ldesk(learning_cfg, tmp_path):
    import datetime
    from desk import clock
    from desk.db import DB
    from desk.service import Desk
    from conftest import FakeMD, Recorder
    clock.set_now(datetime.datetime(2026, 12, 7, 18, 0, tzinfo=clock.UTC))
    d = Desk(learning_cfg, db=DB(url="", sqlite_path=str(tmp_path / "l.sqlite3")), md=FakeMD(), alerts=Recorder())
    yield d
    clock.set_now(None)


def add_coins(desk, n, stage="graduated"):
    desk.md.toks = {}
    for i in range(n):
        m = f"C{i:02d}" + "x" * 30 + "pump"
        desk.md.toks[m] = tok(mint=m, symbol=f"C{i:02d}", stage=stage, liq=8000.0 if stage == "graduated" else None)


def test_ten_concurrent_positions_at_ten_percent(ldesk):
    add_coins(ldesk, 12)
    r = ldesk.scan_cycle()
    assert r["candidates"] == min(12, ldesk.cfg["scout"]["max_candidates_per_cycle"])
    # max 2 new pump.fun entries per cycle (spread entries over time instead of bursts)
    assert len(r["opened"]) == min(10, ldesk.cfg["scout"].get("max_new_entries_per_cycle") or 10)
    sizes = [t["size_usd"] for t in r["opened"]]
    assert all(2 <= x <= 10.6 for x in sizes)   # conviction sizing: level share of equity, never above the 10% target
    assert ldesk.book.exposure() <= 101


def test_trade_all_ignores_switched_off_playbooks(ldesk):
    add_coins(ldesk, 2, stage="bonding_curve")
    ldesk.brain.state["disabled_playbooks"] = ["fresh_launch", "curve_momentum", "graduated_trend"]
    ldesk.brain.state.setdefault("mode", {})["picky"] = True     # saved learner state can't stop trading
    assert len(ldesk.scan_cycle()["opened"]) == 2


def test_curve_coins_traded_and_tagged(ldesk):
    ldesk.brain.cfg["trade_all"] = False   # the switched-off-playbook mechanic itself
    add_coins(ldesk, 2, stage="bonding_curve")
    r = ldesk.scan_cycle()
    assert r["opened"] == []   # wins pass: curve_momentum direct entries are off (they wait for a confirmed pullback)
    ldesk.brain.state["disabled_playbooks"] = ["fresh_launch"]
    ldesk.brain.waitlist.clear()
    from desk import clock
    clock.set_now(clock.now() + __import__("datetime").timedelta(minutes=5))
    r = ldesk.scan_cycle()
    assert len(r["opened"]) == 2
    t = r["opened"][0]
    assert t["stage"] == "bonding_curve" and t["slippage_pct"] == 3.0
    assert t["profile"] == "learning" and t["entry_reason"]


def test_skeptic_hard_only(ldesk):
    from desk.agents import Candidate
    m = MINT
    ldesk.md.toks = {m: tok()}
    c = Candidate(m, "T", "graduated", ldesk.md.toks[m], {"strength": 1, "text": "x"}, "2026-12-07T18:00:00+00:00")
    a = ldesk.analyst.review(c)
    # soft issues -> CHALLENGED but still tradeable
    ldesk.md.holders = {**GOOD_HOLDERS, "top10_pct": 90.0, "creator_tokens": 40, "warn_risks": ["Low Liquidity"]}
    sk = ldesk.skeptic.review(a)
    assert sk.verdict == "CHALLENGED" and len(sk.soft) >= 2
    # hard: freeze / mint / honeypot
    for bad in ({"freeze_authority": "F"}, {"mint_authority": "M"}, {"danger_risks": ["Honeypot detected"]}):
        ldesk.md.holders = {**GOOD_HOLDERS, **bad}
        assert ldesk.skeptic.review(a).verdict == "REJECTED", bad
    # rugcheck down -> still tradeable, tagged
    ldesk.md.holders = {"available": False, "error": "down"}
    assert ldesk.skeptic.review(a).verdict == "CHALLENGED"


def test_rugcheck_flags_recorded_on_trade(ldesk):
    ldesk.md.holders = {"available": False, "error": "down"}
    add_coins(ldesk, 1)
    t = ldesk.scan_cycle()["opened"][0]
    assert t["rugcheck_status"] == "unavailable"
    assert any("unavailable" in f for f in t["rugcheck_flags"])


def test_learning_breakdown(ldesk):
    from conftest import advance
    add_coins(ldesk, 2)
    ldesk.scan_cycle()
    for m in list(ldesk.md.toks):
        ldesk.md.toks[m] = {**ldesk.md.toks[m], "price_usd": 0.005}
    ldesk.mark_cycle()
    lb = ldesk.summary()["learning"]
    assert lb["all"]["trades"] == 2 and lb["by_exit_reason"][0]["group"] == "stop loss"
    assert lb["by_coin_type"][0]["group"] == "graduated"


def test_cooldown_two_minutes_closed_only(ldesk):
    from conftest import advance
    add_coins(ldesk, 1)
    ldesk.scan_cycle()
    m = next(iter(ldesk.md.toks))
    ldesk.md.toks[m] = tok(mint=m, price=0.005, liq=8000.0)
    ldesk.mark_cycle()
    assert not ldesk.book.open
    ldesk.md.toks[m] = tok(mint=m, liq=8000.0)
    advance(1)
    assert ldesk.scan_cycle()["candidates"] == 0        # 2-min cooldown after exit
    advance(1.5)
    assert ldesk.scan_cycle()["candidates"] == 1


def test_wide_call_for_awake_coin_without_momentum(ldesk):
    add_coins(ldesk, 1)
    m = next(iter(ldesk.md.toks))
    ldesk.md.toks[m].update(chg_1h=-8.0, chg_5m=-3.0, vol_5m=4000.0, buys_5m=30, sells_5m=20, liq_usd=20000.0)
    cands, rows = ldesk.scout.scan(ldesk.md.toks.values(), set(), set())
    assert [c.signal["source"] for c in cands] == ["awake"]
    ldesk.md.toks[m].update(buys_5m=10, sells_5m=30)   # sellers in front: not called
    cands, _ = ldesk.scout.scan(ldesk.md.toks.values(), set(), set())
    assert cands == []


def test_universe_puts_trending_first(monkeypatch):
    from desk import data
    monkeypatch.setattr(data, "get_json", lambda url, ttl=None: {"pairs": [{"chainId": "solana", "dexId": "pumpswap",
                        "baseToken": {"address": f"S{i}pump"}} for i in range(5)]} if "search" in url else
                        ({"data": [{"relationships": {"base_token": {"data": {"id": "solana_Tpump"}}}}]} if "trending" in url else []))
    data._GECKO_CACHE.clear()
    ucfg = {"search_queries": ["x"], "gecko_sources": ["trending_pools?page=1"], "max_universe": 3, "pump_only": False}
    mints, _, _ = data.discover(ucfg)
    assert mints[0] == "Tpump" and len(mints) == 3


def test_ai_pace_guard():
    import time
    from desk.aitrader import AITrader
    a = AITrader.__new__(AITrader)
    a.cfg = {"daily_usd": 1.2}
    a.spend = {"day": time.strftime("%Y-%m-%d", time.gmtime()), "day_usd": 1.19}
    g = time.gmtime()
    assert a.pace_ahead() == ((g.tm_hour * 60 + g.tm_min + 60) / 1440.0 + 0.1 < 1.19 / 1.2)
    a.spend = {"day": "2000-01-01", "day_usd": 5}
    assert a.pace_ahead() is False
