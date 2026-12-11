"""Smart-money tracker (public on-chain events only) + 3%-of-market-cap sizing cap."""
import base64, hashlib, struct, time, types

import pytest

from desk import clock
from desk.agents import Candidate
from desk.conviction import Conviction, conviction_features
from desk.smartmoney import DEFAULTS, Ledger, SmartMoney, b58, parse_logs
from tests.conftest import tok

MINT_B = bytes(range(32))
USER_B = bytes(range(32, 64))


def _trade_event(buy=True, sol=1.0, tokens=1_000_000.0, ts=1_800_000_000):
    d = hashlib.sha256(b"event:TradeEvent").digest()[:8]
    raw = d + MINT_B + struct.pack("<QQ", int(sol * 1e9), int(tokens * 1e6)) + bytes([1 if buy else 0]) + USER_B
    raw += struct.pack("<qQQQQ", ts, int(30e9), int(1e15), int(5e9), int(8e14)) + bytes(64)
    return "Program data: " + base64.b64encode(raw).decode()


def test_parse_pump_trade_event_from_logs():
    evs = parse_logs(["Program log: Instruction: Buy", _trade_event(sol=0.5, tokens=2_000_000), "Program data: AAAA"])
    assert len(evs) == 1
    e = evs[0]
    assert e["mint"] == b58(MINT_B) and e["user"] == b58(USER_B) and e["buy"] is True
    assert e["sol"] == pytest.approx(0.5) and e["tok"] == pytest.approx(2_000_000) and e["liq_sol"] == pytest.approx(5.0)
    assert e["px"] == pytest.approx(30 / 1e9)


def _ev(w, m, buy, sol, tok_, ts, px):
    return {"user": w, "mint": m, "buy": buy, "sol": sol, "tok": tok_, "ts": ts, "px": px}


def test_ledger_scores_profitable_early_wallet_and_filters_dev_bots():
    cfg = dict(DEFAULTS)
    led = Ledger(cfg)
    t = 1_000_000.0
    for i in range(4):                 # smart wallet: buys 4 coins early, sells at 2x
        m = f"coin{i}"
        led.on_create({"mint": m, "user": "DEV"}, t)
        led.on_trade(_ev("DEV", m, True, 1.0, 1000, t, 0.001))            # dev's own buy -> flagged
        led.on_trade(_ev("SMART", m, True, 1.0, 1000, t + 60, 0.001))
        led.on_trade(_ev("LOSER", m, True, 1.0, 500, t + 90, 0.002))
        led.on_trade(_ev("SMART", m, False, 2.0, 1000, t + 600, 0.002))
        for k in range(16):            # spam bot
            led.on_trade(_ev("BOT", m, k % 2 == 0, 0.2, 100, t + 100 + k, 0.002))
        led.on_trade(_ev("X", m, True, 0.01, 10, t + 700, 0.0005))       # price falls; dust buy ignored
        t += 1000
    led.finalize(t + 4000)
    tracked = led.rescore(t + 4000)
    assert "SMART" in tracked and "LOSER" not in tracked and "DEV" not in tracked and "BOT" not in tracked
    assert led.flagged(led.wallets["DEV"]) and led.flagged(led.wallets["BOT"])
    assert "X" not in led.wallets


def test_signal_features_scout_and_exit_hint(tmp_path):
    from desk.db import DB
    d = types.SimpleNamespace(db=DB(url="", sqlite_path=str(tmp_path / "s.sqlite3")))
    sm = SmartMoney(d, {})
    sm.led.tracked = {"W1": 80.0, "W2": 60.0}
    for w in sm.led.tracked:
        sm.led.wallets[w] = {"n": 5.0, "hits": 4.0, "ret": 3.0, "early": 2.0, "big": 1.0, "exits": 3.0, "bot": 0, "dev": 0,
                             "bundle": 0, "wash": 0, "t": time.time(), "last": time.time(), "coins": 5}
    sm.liq_usd["M"] = 40000
    now = time.time()
    sm.handle([{"ev": "trade", "venue": "curve", "mint": "M", "user": "W1", "buy": True, "sol": 1.0, "tok": 100.0, "px": 0.01, "liq_sol": 20}], now)
    sm.handle([{"ev": "trade", "venue": "curve", "mint": "M", "user": "W2", "buy": True, "sol": 1.0, "tok": 100.0, "px": 0.01, "liq_sol": 20}], now)
    for i in range(5):
        sm.handle([{"ev": "trade", "venue": "curve", "mint": "M", "user": f"u{i}", "buy": True, "sol": 0.5, "tok": 50.0, "px": 0.01}], now)
    f = sm.features({"mint": "M", "liq_usd": 40000}, now + 1)
    assert f["sm_n"] == 2 and f["sm_q"] == pytest.approx(1.4) and f["sm_out"] == 0 and f["flow_n"] == 7
    assert sm.recent_mints(now + 1) == ["M"]
    cf = conviction_features({**f, "stage": "graduated"}, 0.0)
    assert cf["smart_in"] == pytest.approx(1.4) and cf["flow"] > 1.0 and cf["smart_out"] == 0
    assert sm.pending[0]["liq_usd"] == 40000          # liquidity recorded with every smart-money signal
    sm._flush_signals()
    assert d.db.one("SELECT COUNT(*) AS n FROM sm_signals")["n"] == 2
    since = now + 2
    for w in ("W1", "W2"):
        sm.handle([{"ev": "trade", "venue": "curve", "mint": "M", "user": w, "buy": False, "sol": 1.5, "tok": 100.0, "px": 0.015}], now + 5)
    assert sm.sellers_since("M", since) == 2
    f2 = sm.features({"mint": "M"}, now + 6)
    assert f2["sm_n"] == 0 and f2["sm_out"] == 2 and sm.recent_mints(now + 6) == []
    sm._persist(now + 6)
    assert {r["wallet"] for r in d.db.query("SELECT wallet FROM sm_wallets WHERE tracked=1")} == {"W1", "W2"}


def test_smart_features_are_learnable_conviction_terms(desk):
    c = desk.conviction
    for k in ("smart_in", "smart_out", "flow"):
        assert k in c.state["weights"]
    base = conviction_features({"stage": "graduated"}, 0.0)
    more = conviction_features({"stage": "graduated", "sm_q": 1.5}, 0.0)
    assert c.score(more) > c.score(base)
    assert c.score(conviction_features({"stage": "graduated", "sm_out": 2}, 0.0)) < c.score(base)


def _review(desk, mcap):
    desk.cfg["filters"]["graduated"]["min_mcap_usd"] = 0   # isolate the sizing cap from the SKEPTIC's market-cap floor
    m = "MCAPmint1111111111111111111111111111111pump"
    desk.md.toks = {m: tok(mint=m, mcap=mcap)}
    c = Candidate(m, "MC", "graduated", desk.md.toks[m], {"strength": 1, "text": "x"}, clock.iso())
    a = desk.analyst.review(c)
    sk = desk.skeptic.review(a)
    return desk.risk.review(a, sk), m


def test_size_capped_at_3pct_of_market_cap(desk):
    t, m = _review(desk, 1000.0)        # 3% of $1,000 = $30 < the $40 per-coin cap
    assert t is not None and t.binding == "mcap_cap" and t.caps["mcap_cap"] == pytest.approx(30.0)
    assert t.size_usd <= 30.0 + 1e-9    # brain/conviction can only shrink below the cap
    row = desk.db.one("SELECT reasons FROM signals WHERE mint=? AND agent='RISK' ORDER BY id DESC", (m,))
    assert "3% of market cap" in row["reasons"]
    t2, m2 = _review(desk, 200.0)       # 3% of $200 = $6 < $10 minimum -> skipped, never upsized
    assert t2 is None
    t3, _ = _review(desk, 300000.0)
    assert t3.binding == "per_coin_cap" and t3.caps["mcap_cap"] == pytest.approx(9000.0)


def test_inflight_positions_survive_restart(tmp_path):
    from desk.db import DB
    db = DB(url="", sqlite_path=str(tmp_path / "r.sqlite3"))
    d = types.SimpleNamespace(db=db)
    sm = SmartMoney(d, {})
    now = time.time()
    sm.handle([{"ev": "create", "mint": "M", "user": "DEV"}], now - 120)
    sm.handle([{"ev": "trade", "venue": "curve", "mint": "M", "user": "A", "buy": True, "sol": 1.0, "tok": 100.0, "px": 0.01}], now - 60)
    sm.save_state()
    sm2 = SmartMoney(d, {})
    sm2.load_state()
    assert ("A", "M") in sm2.led.pos and sm2.led.mints["M"]["dev"] == "DEV" and sm2.led.mints["M"]["px"] == 0.01


def test_non_sol_quoted_pool_gets_no_stream_price_or_flow(tmp_path):
    # 'call' Dec 10 19:26Z (Grok #8): PumpSwap pair quoted in PUMP, decoder read it as SOL -> price ~24x too high
    from desk.db import DB
    d = types.SimpleNamespace(db=DB(url="", sqlite_path=str(tmp_path / "s.sqlite3")))
    sm = SmartMoney(d, {})
    now = time.time()
    sm.handle([{"ev": "trade", "venue": "curve", "mint": "CALL", "user": "u1", "buy": True, "sol": 1.0, "tok": 100.0, "px": 0.01}], now)
    assert "CALL" in sm.led.mints
    sm.on_scan({"CALL": {"pair": "POOLc", "stage": "graduated", "quote_mint": "pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn",
                         "price_usd": 2.5e-5},
                "SOLC": {"pair": "POOLs", "stage": "graduated", "quote_mint": "So11111111111111111111111111111111111111112"}})
    assert "CALL" not in sm.led.mints and "POOLc" not in sm.pool_mint and sm.pool_mint.get("POOLs") == "SOLC"
    sm.handle([{"ev": "trade", "venue": "curve", "mint": "CALL", "user": "u2", "buy": True, "sol": 300.0, "tok": 100.0, "px": 3.0}], now)
    sm.handle([{"ev": "trade", "venue": "amm", "pool": "POOLc", "user": "u3", "buy": True, "sol": 300.0, "tok": 100.0, "px": 3.0}], now)
    assert "CALL" not in sm.led.mints


def test_hot_mints_ranks_busiest_real_size_coins(tmp_path):
    # Jack Dec 10 2:39 PM CT "Look at the volume": busiest stream coins join the scan; dust bots and non-SOL pairs don't
    from desk.db import DB
    d = types.SimpleNamespace(db=DB(url="", sqlite_path=str(tmp_path / "s.sqlite3")))
    sm = SmartMoney(d, {})
    now = time.time()
    ev = lambda m, w, sol: {"ev": "trade", "venue": "curve", "mint": m, "user": w, "buy": True, "sol": sol, "tok": 100.0, "px": 0.01}
    sm.handle([ev("BIG", f"w{i}", 2.0) for i in range(10)], now)            # 20 SOL, 10 wallets
    sm.handle([ev("MID", f"w{i}", 1.2) for i in range(10)], now)            # 12 SOL
    sm.handle([ev("DUST", f"d{i}", 0.05) for i in range(300)], now)         # 15 SOL of dust
    sm.handle([ev("FEW", "x", 20.0)], now)                                  # one wallet
    assert sm.hot_mints(now + 1) == ["BIG", "MID"]


def test_one_pool_per_mint_old_pair_stops_feeding_price(tmp_path):
    # ABTC Dec 10 23:24Z: two PumpSwap pools mapped to one mint fed alternating stream prices (fill 1.3x quote, then a
    # fake -44% catastrophe floor 11 s later with the pool unchanged)
    from desk.db import DB
    d = types.SimpleNamespace(db=DB(url="", sqlite_path=str(tmp_path / "p.sqlite3")))
    sm = SmartMoney(d, {})
    sm.on_scan({"M": {"pair": "POOL_A", "stage": "graduated", "price_usd": 1.0}})
    sm.on_scan({"M": {"pair": "POOL_B", "stage": "graduated", "price_usd": 1.0}})
    assert sm.pool_mint.get("POOL_B") == "M" and "POOL_A" not in sm.pool_mint
    sm.handle([{"ev": "trade", "venue": "amm", "pool": "POOL_A", "user": "W", "buy": True, "sol": 0.01, "tok": 1.0, "px": 9.0}])
    assert (sm.led.mints.get("M") or {}).get("px") is None
    sm.handle([{"ev": "trade", "venue": "amm", "pool": "POOL_B", "user": "W", "buy": True, "sol": 0.01, "tok": 1.0, "px": 0.007}])
    assert sm.led.mints["M"]["px"] == 0.007


def test_pumpswap_pool_feeds_the_tape_when_best_pool_is_elsewhere(tmp_path):
    # Dec 11 audit: SHRINCS/POF/CallPool were "no live tape" (191 rug blocks in 40 min): the best pool was not on
    # PumpSwap, so the stream's PumpSwap swaps had no mint to land on
    from desk import data
    from desk.db import DB
    mint = "Shr1ncs111111111111111111111111111111pump"
    pairs = [{"chainId": "solana", "dexId": "meteora", "pairAddress": "MET_POOL", "baseToken": {"address": mint, "symbol": "S"},
              "quoteToken": {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL"},
              "liquidity": {"usd": 90000}, "priceUsd": "1.0"},
             {"chainId": "solana", "dexId": "pumpswap", "pairAddress": "PS_POOL", "baseToken": {"address": mint, "symbol": "S"},
              "quoteToken": {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL"},
              "liquidity": {"usd": 30000}, "priceUsd": "1.0"}]
    t = data.build_token(mint, pairs)
    assert t["pair"] == "MET_POOL" and t["pumpswap_pair"] == "PS_POOL"
    d = types.SimpleNamespace(db=DB(url="", sqlite_path=str(tmp_path / "p.sqlite3")))
    sm = SmartMoney(d, {})
    sm.on_scan({mint: t})
    sm.sol_usd = 150.0
    sm.handle([{"ev": "trade", "venue": "amm", "pool": "PS_POOL", "user": "W", "buy": True, "sol": 0.5, "tok": 1.0, "px": 0.007}])
    assert sm.led.mints[mint]["px"] == 0.007                                  # 1.05x the quote: priced
    # TAPPR/QGUY Dec 11: the second pool 0.6x off the quote gives flow, not the price
    sm.handle([{"ev": "trade", "venue": "amm", "pool": "PS_POOL", "user": "W2", "buy": False, "sol": 0.5, "tok": 1.0, "px": 0.004}])
    assert sm.led.mints[mint]["px"] == 0.007


def test_exchange_sol_usd_anchors_the_swap_estimate(tmp_path):
    # Dec 11 08:56-09:16Z: the swap estimate swung 59.7 -> 68.4, moving every live price 15% at once
    from desk.db import DB
    d = types.SimpleNamespace(db=DB(url="", sqlite_path=str(tmp_path / "s.sqlite3")))
    sm = SmartMoney(d, {})
    sm._sol_ext, sm._sol_ext_ts, sm.sol_usd = 60.0, time.time(), 60.0
    sm.on_scan({"M": {"pair": "P", "stage": "graduated", "price_usd": 1.0}})
    for i in range(10):    # swaps imply 100 USD/SOL
        sm.handle([{"ev": "trade", "venue": "amm", "pool": "P", "user": f"w{i}", "buy": True, "sol": 0.5, "tok": 1.0, "px": 0.01}])
    assert sm.sol_usd == 60.0                                      # fresh ticker wins
    sm._sol_ext_ts = time.time() - 600                             # ticker stale 10 min: estimate moves it only +-5%
    sm.handle([{"ev": "trade", "venue": "amm", "pool": "P", "user": "wx", "buy": True, "sol": 0.5, "tok": 1.0, "px": 0.01}])
    assert abs(sm.sol_usd - 63.0) < 1e-6
    sm._sol_ext_ts = time.time() - 7200                            # no ticker for 2 h: the estimate takes over
    sm.handle([{"ev": "trade", "venue": "amm", "pool": "P", "user": "wy", "buy": True, "sol": 0.5, "tok": 1.0, "px": 0.01}])
    assert abs(sm.sol_usd - 100.0) < 1e-6
