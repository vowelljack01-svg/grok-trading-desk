import datetime
import time

import pytest

from conftest import GOOD_HOLDERS, advance
from desk import data, revival, strategy


def old_tok(mint="OLDmint11111111111111111111111111111111111", **kw):
    t = {"mint": mint, "symbol": "OLD", "name": "Old runner", "stage": "graduated", "dex": "raydium", "pair": "P2",
         "url": "https://dexscreener.com/solana/P2", "origin": ["non-pump (revival universe)"], "price_usd": 0.01,
         "mcap": 3_000_000.0, "liq_usd": 200_000.0,
         "vol_5m": 20_000.0, "vol_1h": 150_000.0, "vol_24h": 480_000.0,   # hourly avg 20k -> 5m 12x, 1h 7.5x
         "chg_5m": 2.0, "chg_1h": 12.0, "chg_24h": 5.0,
         "buys_5m": 60, "sells_5m": 30, "buys_1h": 700, "sells_1h": 400, "pair_age_min": 60 * 24 * 30,
         "token_age_days": 30.0, "buys_6h": 2000, "sells_6h": 1500, "buys_24h": 5000, "sells_24h": 4500,
         "links": ["twitter", "website"], "boost": 100, "sources": ["gecko:trending_pools"], "trending": True}
    t.update(kw)
    return t


RCFG = revival.cfg_of({})


def test_universe_rules():
    assert revival.universe_fails(old_tok(), RCFG) == []
    assert any("too young" in f for f in revival.universe_fails(old_tok(token_age_days=1.0), RCFG))
    assert any("liquidity" in f for f in revival.universe_fails(old_tok(liq_usd=20_000), RCFG))
    assert any("mcap" in f for f in revival.universe_fails(old_tok(mcap=200_000), RCFG))
    assert any("mcap" in f for f in revival.universe_fails(old_tok(mcap=200_000_000), RCFG))
    assert any("major" in f for f in revival.universe_fails(old_tok(symbol="USDC"), RCFG))
    assert any("bonding" in f for f in revival.universe_fails(old_tok(stage="bonding_curve"), RCFG))


def test_signal_and_social_score():
    sig, why = revival.signal(old_tok(), RCFG)
    assert sig and sig["strategy"] == "revival" and sig["vol_spike_1h"] == pytest.approx(7.5)
    assert sig["social_score"] > 50
    assert revival.signal(old_tok(vol_5m=100, vol_1h=20_000), RCFG)[0] is None          # no volume spike
    assert revival.signal(old_tok(chg_1h=-2), RCFG)[0] is None                            # not breaking out
    assert revival.signal(old_tok(chg_1h=120), RCFG)[0] is None                           # already ran
    assert revival.signal(old_tok(chg_5m=-1), RCFG)[0] is None                            # 5m negative
    assert revival.signal(old_tok(buys_1h=300, sells_1h=600), RCFG)[0] is None            # sell-heavy
    assert revival.signal(old_tok(buys_24h=40000, sells_24h=40000), RCFG)[0] is None      # txns not rising
    low, _ = revival.social_score({"boost": 0, "links": [], "sources": []})
    assert low == 0


def test_x_sentiment_hook_disabled_without_token(monkeypatch):
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)
    x = revival.x_sentiment("m")
    assert x["enabled"] is False and x["score"] is None
    monkeypatch.setenv("X_BEARER_TOKEN", "x")
    assert revival.x_sentiment("m")["enabled"] is True and revival.x_sentiment("m")["score"] is None


def test_non_pump_token_only_with_opt_in():
    mint = "NoPumpMint111111111111111111111111111111111"
    pairs = [{"chainId": "solana", "dexId": "raydium", "pairAddress": "PA", "baseToken": {"address": mint, "symbol": "NP"},
              "priceUsd": "0.5", "liquidity": {"usd": 90000}, "marketCap": 2e6, "pairCreatedAt": (time.time() - 86400 * 40) * 1000}]
    assert data.build_token(mint, pairs) is None
    data.allow_any_origin(mint)
    t = data.build_token(mint, pairs)
    assert t and t["stage"] == "graduated" and t["price_usd"] == 0.5
    data.ANY_ORIGIN_MINTS.discard(mint)


def test_enrich_age_from_oldest_pool():
    now = time.time() * 1000
    pairs = [{"pairAddress": "new", "pairCreatedAt": now - 86400e3}, {"pairAddress": "P2", "pairCreatedAt": now - 10 * 86400e3,
              "txns": {"h24": {"buys": 100, "sells": 50}}, "info": {"socials": [{"type": "twitter", "url": "https://x.com/a"}]}}]
    t = revival.enrich({"pair": "P2"}, pairs, {"boost": 50})
    assert t["token_age_days"] == pytest.approx(10, abs=0.01)
    assert t["buys_24h"] == 100 and "twitter" in t["links"] and t["boost"] == 50


@pytest.fixture
def rdesk(learning_cfg, tmp_path):
    learning_cfg["revival"]["enabled"] = True   # the strategy is off in config.json (Dec 9 cleanup); its code is still tested
    from desk.service import Desk
    from desk.db import DB
    from conftest import FakeMD, Recorder
    from desk import clock
    clock.set_now(datetime.datetime(2026, 12, 7, 21, 0, tzinfo=clock.UTC))
    md = FakeMD()
    md.toks = {old_tok()["mint"]: old_tok()}
    md.holders = dict(GOOD_HOLDERS, launchpad=None)
    d = Desk(learning_cfg, db=DB(url="", sqlite_path=str(tmp_path / "r.sqlite3")), md=md, alerts=Recorder())
    revival.install(d)
    yield d
    clock.set_now(None)


def _run(d, monkeypatch):
    rv = d.revival
    monkeypatch.setattr(rv, "load_universe", lambda: ([dict(t) for t in d.md.toks.values()], {"discovered": 1, "usable": 1, "by_source": {}}, []))
    monkeypatch.setattr(revival, "token_pairs", lambda mints, ttl=45: {m: [] for m in mints})
    monkeypatch.setattr(revival, "enrich", lambda tok, pairs, hints=None, now_ms=None: tok)
    rv.cycle()
    return rv


def test_revival_pipeline_opens_tagged_trade_with_revival_exits(rdesk, monkeypatch):
    rv = _run(rdesk, monkeypatch)
    opens = list(rdesk.book.open.values())
    assert len(opens) == 1, rv.last
    t = opens[0]
    assert t["strategy"] == "revival"
    px = t["entry_ref"]
    assert t["stop"] == pytest.approx(px * 0.92)
    assert t["activation_price"] == pytest.approx(px * 1.15)
    assert t["trail_pct"] == 7 and t["time_stop_minutes"] == 90 and t["exit_variant"] == "revival"
    row = rdesk.db.trades("id=?", (t["id"],))[0]
    assert row["strategy"] == "revival" and row["time_stop_minutes"] == 90
    assert t["size_usd"] <= rdesk.book.equity() * 0.10 + t["size_usd"] * 0.1   # ~10% per trade
    assert rv.last["candidates"] == 1


def test_revival_exits_time_stop_90_and_stop_8(rdesk, monkeypatch):
    _run(rdesk, monkeypatch)
    t = next(iter(rdesk.book.open.values()))
    advance(60)
    assert strategy.check_exit(t, t["entry_ref"], 60, rdesk.cfg)[0] is None      # pump's 45m time stop doesn't apply
    reason, _ = strategy.check_exit(t, t["entry_ref"], 91, rdesk.cfg)
    assert reason and reason.startswith("time stop (90m")
    reason, _ = strategy.check_exit(t, t["entry_ref"] * 0.91, 5, rdesk.cfg)
    assert reason and reason.startswith("stop loss (-8%)")


def test_pump_trades_tagged_pump_and_progress_by_strategy(rdesk):
    from desk.progress import build_progress
    rdesk.book._open({"id": "P1", "mint": "x", "symbol": "P", "stage": "graduated", "status": "open", "opened_at": "2026-12-07T20:00:00Z",
                      "size_usd": 5, "entry_fee": 0, "qty": 1, "entry_ref": 1})
    assert rdesk.book.open["P1"]["strategy"] == "pump"
    p = build_progress(rdesk)
    assert {g["group"] for g in p["by_strategy"]} == {"pump", "revival"}


def test_revival_budget_cap(rdesk, monkeypatch):
    rv = rdesk.revival
    eq = rdesk.book.equity()
    rdesk.book.open["Z"] = {"id": "Z", "mint": "z", "size_usd": eq * 0.30, "strategy": "revival", "entry_ref": 1, "qty": 0, "slippage_pct": 0, "fee_pct": 0}
    assert rv.risk.revival_exposure() == pytest.approx(eq * 0.30)


def test_pump_cash_reserves_revival_budget(rdesk):
    eq = rdesk.book.equity()
    share = revival.cfg_of(rdesk.cfg)["budget"]["max_share_pct_of_equity"] / 100
    assert revival.reserved_for_revival(rdesk) == pytest.approx(eq * share)
    assert rdesk.risk.pump_cash() == pytest.approx(rdesk.book.cash - eq * share)
    rdesk.book.open["RV"] = {"id": "RV", "mint": "rv", "size_usd": eq * share, "strategy": "revival", "entry_ref": 1, "qty": 0, "slippage_pct": 0, "fee_pct": 0}
    assert revival.reserved_for_revival(rdesk) == pytest.approx(0, abs=1e-9)   # revival used its share


def test_pump_max_new_entries_per_cycle(learning_cfg, tmp_path, monkeypatch):
    from desk.service import Desk
    from desk.db import DB
    from conftest import FakeMD, Recorder
    from desk.agents import Candidate
    from desk import clock
    assert learning_cfg["scout"]["max_new_entries_per_cycle"] == 4
    md = FakeMD()
    md.toks = {}
    for i in range(5):
        m = f"Mint{i}pump"
        md.toks[m] = dict(__import__("conftest").tok(), mint=m, symbol=f"T{i}")
    d = Desk(learning_cfg, db=DB(url="", sqlite_path=str(tmp_path / "b.sqlite3")), md=md, alerts=Recorder())
    orig = d.scout.scan

    def scan(tokens, held, recent):
        cands, rows = orig(tokens, held, recent)
        if not cands:   # force candidates so the cap is exercised regardless of signal thresholds
            cands = [Candidate(t["mint"], t["symbol"], t["stage"], t, {"strength": 1, "text": "t"}, clock.iso()) for t in tokens]
        return cands, rows
    monkeypatch.setattr(d.scout, "scan", scan)
    res = d.scan_cycle()
    assert len(res["opened"]) <= 4
