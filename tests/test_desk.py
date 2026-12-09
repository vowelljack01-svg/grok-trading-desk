import dataclasses
import pytest
from conftest import MINT, advance, tok
from desk import clock, config, strategy
from desk.agents import Candidate, Executor, Risk, Ticket
from desk.db import DB
from desk.live import LiveBroker, LiveTradingDisabled


def open_trade(desk, price=0.01):
    desk.md.toks[MINT] = tok(price)
    r = desk.scan_cycle()
    assert len(r["opened"]) == 1, r
    return r["opened"][0]


# ---------------------------------------------------------------- config / paper-only
def test_config_values(cfg):
    assert cfg["starting_balance_usd"] == 100
    s, r = cfg["strategy"], cfg["risk"]
    assert (s["stop_pct"], s["activation_pct"], s["trail_pct"], s["time_stop_minutes"]) == (12, 30, 10, 45)
    assert (r["per_coin_cap_pct"], r["max_total_exposure_pct"], r["max_risk_per_trade_pct"], r["daily_loss_limit_pct"]) == (40, 50, 10, 30)
    assert s["trade_stages"] == ["graduated"] and r["loss_streak"]["pause_enabled"] is False
    assert cfg["scout"]["max_candidates_per_cycle"] == 2 and cfg["scout"]["cooldown_minutes"] == 15


def test_env_override():
    c = config.load(env={"DESK__strategy__stop_pct": "8", "DESK__risk__per_coin_cap_pct": "30"})
    assert c["strategy"]["stop_pct"] == 8 and c["risk"]["per_coin_cap_pct"] == 30


def test_live_refused():
    with pytest.raises(SystemExit):
        config.load(env={"DESK__live_trading_enabled": "true"})
    with pytest.raises(SystemExit):
        config.load(env={"DESK__strategy__leverage": "3"})
    with pytest.raises(LiveTradingDisabled):
        LiveBroker()


# ---------------------------------------------------------------- filters
def test_filters(cfg):
    assert strategy.filters(tok(), cfg) == []
    assert any("bonding-curve" in f for f in strategy.filters(tok(stage="bonding_curve"), cfg))
    assert any("liquidity" in f for f in strategy.filters(tok(liq=20000), cfg))
    assert any("chasing" in f for f in strategy.filters(tok(c5=25), cfg))
    assert any("too new" in f for f in strategy.filters(tok(pair_age_min=5), cfg))
    # liquidity must be >= 100x size
    assert any("100x size" in f for f in strategy.filters(tok(liq=30000), cfg, size_usd=400))
    assert strategy.signal(tok(c1h=5), cfg)[0] is None


def test_curve_watched_not_traded(desk):
    desk.md.toks[MINT] = tok(stage="bonding_curve", liq=None)
    r = desk.scan_cycle()
    assert r["opened"] == [] and r["candidates"] == 0
    snap = desk.db.one("SELECT verdict FROM snapshots WHERE mint=?", (MINT,))
    assert snap["verdict"] == "watch only"


# ---------------------------------------------------------------- pipeline / risk
def test_full_pipeline_sizes_at_per_coin_cap(desk):
    t = open_trade(desk)
    assert t["size_usd"] == pytest.approx(40, abs=0.01)
    assert t["ticket"]["binding"] == "per_coin_cap"
    assert t["ticket"]["risk_at_stop_usd"] <= 10
    assert t["fill_price"] == pytest.approx(0.01 * 1.02)
    assert t["stop"] == pytest.approx(0.01 * 0.88)
    assert desk.book.cash == pytest.approx(100 - 40 - 0.2 - t["fixed_fee_usd"])   # + flat Solana tx cost (desk/costs.py)
    assert t["fixed_fee_usd"] == pytest.approx(0.15)
    assert desk.alerts.events[-1][0] == "trade_open"
    agents = [r["agent"] for r in desk.db.query("SELECT agent FROM signals ORDER BY id")]
    assert agents == ["SCOUT", "ANALYST", "SKEPTIC", "RISK", "EXECUTOR"]
    ok, _ = desk.audit.verify()
    assert ok


def test_max_exposure_shrinks_second_trade(desk):
    desk.cfg["risk"]["per_coin_cap_pct"] = 30
    open_trade(desk)
    m2 = "SECONDmint11111111111111111111111111111pump"
    desk.md.toks[m2] = tok(mint=m2, symbol="TWO")
    eq_before = desk.book.equity()
    r = desk.scan_cycle()
    assert len(r["opened"]) == 1
    t2 = r["opened"][0]
    assert t2["ticket"]["binding"] == "total_exposure"
    assert desk.book.exposure() <= eq_before * 0.5 + 0.01   # cap is set on equity at decision time
    # with $40 already out, the remaining room ($9.x) is under the $10 minimum -> rejected, not upsized
    desk.cfg["risk"]["per_coin_cap_pct"] = 40


def test_exposure_room_below_min_rejects(desk):
    open_trade(desk)
    m2 = "SECONDmint11111111111111111111111111111pump"
    desk.md.toks[m2] = tok(mint=m2, symbol="TWO")
    assert desk.scan_cycle()["opened"] == []
    assert desk.db.one("SELECT verdict FROM signals WHERE mint=? AND agent='RISK'", (m2,))["verdict"] == "REJECTED"


def test_risk_only_shrinks_and_scout_cannot_execute(desk):
    with pytest.raises(PermissionError):
        desk.executor.execute(Ticket("x", None, None, tok(), 40, 0.009, {}, "x", 1, 2, 0.5, clock.iso()))
    open_trade(desk)
    # scout output carries no size / approval
    fields = {f.name for f in dataclasses.fields(Candidate)}
    assert not fields & {"size_usd", "approved", "stop"}
    assert not hasattr(desk.scout, "execute") and not hasattr(desk.scout, "book")


def test_risk_shrink_rule(desk):
    m = "SHRINKmint11111111111111111111111111111pump"
    desk.md.toks = {m: tok(mint=m)}
    c = Candidate(m, "S", "graduated", desk.md.toks[m], {"strength": 1, "text": "x"}, clock.iso())
    a = desk.analyst.review(c)
    sk = desk.skeptic.review(a)
    t = desk.risk.review(a, sk)
    assert Risk.shrink(t, 20).size_usd == 20
    with pytest.raises(ValueError):
        Risk.shrink(t, 60)


def test_skeptic_rejects_rugcheck(desk):
    for bad in ({"mint_authority": "X"}, {"freeze_authority": "X"}, {"top10_pct": 70.0}, {"creator_tokens": 50},
                {"available": False, "error": "down"}):
        desk.md.holders = {**desk.md.holders, **bad}
        m = f"M{len(str(bad))}xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxpump"
        desk.md.toks = {m: tok(mint=m)}
        c = Candidate(m, "S", "graduated", desk.md.toks[m], {"strength": 1, "text": "x"}, clock.iso())
        assert desk.skeptic.review(desk.analyst.review(c)).verdict == "REJECTED", bad
        from conftest import GOOD_HOLDERS
        desk.md.holders = dict(GOOD_HOLDERS)


def test_cooldown(desk):
    t = open_trade(desk)
    desk.md.toks[MINT] = tok(0.01 * 0.80)
    desk.mark_cycle()
    assert not desk.book.open
    desk.md.toks[MINT] = tok(0.01)
    assert desk.scan_cycle()["candidates"] == 0
    advance(16)
    assert desk.scan_cycle()["candidates"] == 1


# ---------------------------------------------------------------- exits
def test_trail_arms_and_exits(desk):
    t = open_trade(desk)
    desk.md.toks[MINT] = tok(0.0105)
    desk.mark_cycle()
    assert not desk.book.open[t["id"]]["trail_armed"]
    desk.md.toks[MINT] = tok(0.0135)          # +35% >= activation
    desk.mark_cycle()
    assert not desk.book.open[t["id"]]["trail_armed"]   # one mark is not a confirmed high
    desk.mark_cycle()
    p = desk.book.open[t["id"]]
    assert p["trail_armed"] and p["trail_stop"] == pytest.approx(0.0135 * 0.9)
    advance(60)                                # time stop no longer applies once armed
    desk.md.toks[MINT] = tok(0.0140)
    desk.mark_cycle()
    desk.mark_cycle()
    assert t["id"] in desk.book.open
    desk.md.toks[MINT] = tok(0.0128)           # 0.0140*0.9 = 0.0126 -> not yet
    desk.mark_cycle()
    assert t["id"] in desk.book.open
    desk.md.toks[MINT] = tok(0.0125)
    closed = desk.mark_cycle()
    assert closed and "trailing" in closed[0]["exit_reason"]
    c = closed[0]
    assert c["exit_price"] == pytest.approx(0.0125 * 0.98)     # gapped below the trail -> market, minus slippage
    assert c["mfe_pct"] == pytest.approx(40.0) and c["pnl_usd"] > 0


def test_gap_through_stop_fills_at_market(desk):
    t = open_trade(desk)
    desk.md.toks[MINT] = tok(0.006)            # stop 0.0088, gapped to 0.006
    c = desk.mark_cycle()[0]
    assert "gapped" in c["exit_reason"]
    assert c["exit_price"] == pytest.approx(0.006 * 0.98)
    assert c["mae_pct"] == pytest.approx(40.0)


def test_candle_wick_fills_at_stop(desk):
    t = open_trade(desk)
    desk.candle_lows[t["id"]] = (0.0085, __import__("time").time())
    desk.md.toks[MINT] = tok(0.0095)
    c = desk.mark_cycle()[0]
    assert c["exit_price"] == pytest.approx(0.0088 * 0.98) and "gapped" not in c["exit_reason"]


def test_time_stop_only_unarmed(desk):
    t = open_trade(desk)
    advance(46)
    desk.md.toks[MINT] = tok(0.0105)
    c = desk.mark_cycle()[0]
    assert "time stop" in c["exit_reason"]


# ---------------------------------------------------------------- daily lock + recovery
def test_daily_lock_until_next_chicago_day(desk):
    desk.cfg["risk"]["daily_loss_lock_enabled"] = True
    desk.cfg["risk"]["allow_entry_pauses"] = True     # lock path kept for a future live mode only
    open_trade(desk)
    desk.md.toks[MINT] = tok(0.0001)          # -99% gap: lose ~$40 > $30 limit
    desk.mark_cycle()
    locked, why = desk.book.lock_state()
    assert locked and "daily loss" in why
    assert any(e == "desk_lock" for e, _ in desk.alerts.events)
    m2 = "LOCKmint1111111111111111111111111111111pump"
    desk.md.toks = {m2: tok(mint=m2)}
    assert desk.scan_cycle()["opened"] == []
    advance(5 * 60)                            # 5pm Chicago same day: still locked
    assert desk.book.lock_state()[0]
    advance(7 * 60 + 5)                        # past midnight Chicago -> new day unlocks
    assert not desk.book.lock_state()[0]
    assert len(desk.scan_cycle()["opened"]) == 1


def test_loss_streak_pause_off_by_default(desk, cfg):
    assert desk.book.loss_streak()["enabled"] is False


def test_state_recovered_after_restart(desk, cfg, tmp_path):
    from desk.service import Desk
    t = open_trade(desk)
    d2 = Desk(cfg, db=DB(url="", sqlite_path=str(tmp_path / "t.sqlite3")), md=desk.md, alerts=desk.alerts)
    assert t["id"] in d2.book.open and d2.book.cash == pytest.approx(desk.book.cash)
    assert d2.audit.verify()[0]


def test_audit_tamper_detected(desk):
    open_trade(desk)
    desk.db.execute("UPDATE audit_log SET detail='{}' WHERE seq=2")
    assert desk.audit.verify()[0] is False


def test_summary_shape(desk):
    open_trade(desk)
    s = desk.summary()
    for k in ("status", "balance", "today_pnl", "win_rate", "trades_today", "open", "recent", "watch", "equity_history", "lock_reason"):
        assert k in s
    assert s["open"][0]["exit_rule"].startswith("stop")


def test_daily_loss_lock_off_by_default_keeps_trading(desk):
    assert desk.cfg["risk"]["daily_loss_lock_enabled"] is False
    open_trade(desk)
    desk.md.toks[MINT] = tok(0.0001)          # lose ~$40 > $30 budget
    desk.mark_cycle()
    assert not desk.book.lock_state()[0]
    b = desk.book.daily_loss_budget()
    assert b["breached"] and b["used_usd"] > b["limit_usd"] and b["lock_enabled"] is False
    s = desk.summary()
    assert s["status"] != "LOCKED" and s["daily_loss_budget"]["breached"]
    assert not any(e == "desk_lock" for e, _ in desk.alerts.events)
    ev = [r["event"] for r in desk.db.query("SELECT event FROM audit_log")]
    assert ev.count("DAILY_LOSS_BREACH") == 1
    m2 = "LOCKmint1111111111111111111111111111111pump"
    desk.md.toks = {m2: tok(mint=m2)}
    assert len(desk.scan_cycle()["opened"]) == 1   # keeps trading past the budget


def test_disabled_lock_ignores_old_lock_record(desk):
    desk.db.set_meta("lock", {"day": clock.local_day(desk.cfg), "reason": "old lock", "at": clock.iso()})
    assert not desk.book.lock_state()[0]
    desk.cfg["risk"]["daily_loss_lock_enabled"] = True
    desk.cfg["risk"]["allow_entry_pauses"] = True     # lock path kept for a future live mode only
    assert desk.book.lock_state()[0]


def test_sqlite_leader_lock_and_scan_meta(desk):
    assert desk.db.try_leader_lock() is True
    desk.scan_cycle()
    assert desk.db.get_meta("last_scan") == desk.last_scan
    assert desk.summary()["scan"]["leader"] is False or desk.summary()["scan"]["leader"] is True


def test_pool_cap_limits_size(desk):
    desk.cfg["risk"]["max_pct_of_liq"] = 0.03       # $120k pool -> $36 cap, under the $40 per-coin cap
    t = open_trade(desk)
    assert t["ticket"]["binding"] == "pool_cap"
    assert t["size_usd"] == pytest.approx(36, abs=0.01)
