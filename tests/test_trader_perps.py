"""Paper perps on Hyperliquid through the trader engine: book-walk fills, fees, funding, liquidation, exits."""
import pytest

from trader import api, tg
from trader.engine import Engine
from trader.hl import Hyperliquid, walk
from trader.perps import liq_price


class Clock:
    t = 2_000_000.0

    def __call__(self):
        return self.t


class FakeHL:
    taker_fee = 0.00045

    def __init__(self):
        self.mark = {"BTC": 100_000.0, "xyz:TSLA": 400.0}
        self.funding = 0.0001
        self.meta = {}

    @staticmethod
    def dex_of(c):
        return c.split(":", 1)[0] if ":" in c else ""

    def markets(self, dex=""):
        return {c: {"mark": m, "funding": self.funding, "max_lev": 40 if c == "BTC" else 10, "vol_24h": 1e9, "oi_usd": 1e9, "dex": dex}
                for c, m in self.mark.items() if self.dex_of(c) == dex}

    def book(self, coin):
        m = self.mark[coin]
        return {"bids": [(m * 0.9999, 0.5 * 100_000 / m), (m * 0.999, 100.0 * 100_000 / m)],
                "asks": [(m * 1.0001, 0.5 * 100_000 / m), (m * 1.001, 100.0 * 100_000 / m)]}


class Store(dict):
    def get_meta(self, k, d=None):
        return self.get(k, d)

    def set_meta(self, k, v):
        self[k] = v


class NoPrices:
    def prices(self, chain, toks):
        return {}


@pytest.fixture
def env():
    hl, clk = FakeHL(), Clock()
    eng = Engine({}, NoPrices(), store=Store(), start_usd=500, clock=clk, hl=hl, hl_trading=True)
    return eng, hl, clk


def test_walk_book():
    px, sz, ntl = walk([(10.0, 1.0), (11.0, 5.0)], notional=32.0)
    assert sz == pytest.approx(3.0) and px == pytest.approx(32 / 3)
    px, sz, _ = walk([(10.0, 1.0), (9.0, 5.0)], size=2.0)
    assert px == pytest.approx(9.5)


def test_long_with_leverage_fee_and_profit(env):
    eng, hl, clk = env
    r = eng.submit({"side": "buy", "chain": "hl", "token": "BTC", "size_usd": 100, "lev": 10})
    assert r["ok"] and r["notional"] == pytest.approx(1000, rel=1e-6) and r["lev"] == 10
    assert r["liq"] == pytest.approx(liq_price(r["fill_usd"], 10, 40, True))
    assert eng.state["cash_usd"] == pytest.approx(500 - 100 - 1000 * 0.00045)
    hl.mark["BTC"] = 102_000.0
    out = eng.submit({"side": "sell", "chain": "hl", "token": "BTC", "reduce": True})
    c = out["closed"]
    assert c["net_usd"] == pytest.approx(1000 * (102_000 * 0.9999 / (100_000 * 1.0001) - 1) - 0.9, abs=0.05)
    assert eng.state["cash_usd"] == pytest.approx(500 + c["net_usd"], abs=1e-3)


def test_short_stock_and_stop(env):
    eng, hl, clk = env
    r = eng.submit({"side": "sell", "chain": "hl", "token": "xyz:TSLA", "size_usd": 50, "lev": 50,
                    "exits": {"sl_pct": 2}})
    assert r["ok"] and r["side"] == "short" and r["lev"] == 10        # capped at the market max
    hl.mark["xyz:TSLA"] = 409.0
    eng.tick()
    c = eng.state["closed"][-1]
    assert c["why"].startswith("stop") and c["side"] == "short" and c["net_usd"] < 0


def test_liquidation_loses_margin_only(env):
    eng, hl, clk = env
    eng.submit({"side": "buy", "chain": "hl", "token": "BTC", "size_usd": 100, "lev": 40})
    hl.mark["BTC"] = 98_000.0
    eng.tick()
    c = eng.state["closed"][-1]
    assert c["why"].startswith("LIQUIDATED") and c["net_usd"] == pytest.approx(-c["cost_usd"], abs=0.01)
    assert eng.state["cash_usd"] == pytest.approx(500 - c["cost_usd"], abs=0.01)


def test_hourly_funding_and_tp_trail(env):
    eng, hl, clk = env
    eng.submit({"side": "buy", "chain": "hl", "token": "BTC", "size_usd": 100, "lev": 5,
                "exits": {"tp": [[1, 0.5]], "trail_pct": 0.5, "trail_arm_pct": 1}})
    cash = eng.state["cash_usd"]
    clk.t += 2 * 3600 + 5
    eng.tick()
    assert eng.state["cash_usd"] == pytest.approx(cash - 2 * 0.0001 * 500, rel=1e-3)   # longs pay positive funding
    hl.mark["BTC"] = 101_500.0
    eng.tick()
    p = eng.state["perps"]["BTC"]
    assert p["tp_done"] == [0] and p["size"] == pytest.approx(0.0025, rel=0.01)
    hl.mark["BTC"] = 100_900.0
    eng.tick()
    assert "BTC" not in eng.state["perps"] and eng.state["closed"][-1]["why"].startswith("trail")


def test_resting_limit_long_and_snapshot(env):
    eng, hl, clk = env
    assert eng.submit({"side": "buy", "chain": "hl", "token": "BTC", "size_usd": 20, "lev": 3, "kind": "limit",
                       "limit_usd": 99_000})["resting"]
    eng.tick()
    assert not eng.state["perps"]
    hl.mark["BTC"] = 98_900.0
    eng.tick()
    s = eng.snapshot()
    assert s["perps"][0]["coin"] == "BTC" and "hl" in s["chains"]


def test_rejects(env):
    eng, hl, clk = env
    assert not eng.submit({"side": "buy", "chain": "hl", "token": "NOPE", "size_usd": 5})["ok"]
    assert not eng.submit({"side": "sell", "chain": "hl", "token": "BTC", "reduce": True})["ok"]
    eng.submit({"side": "buy", "chain": "hl", "token": "BTC", "size_usd": 5})
    assert "opposite" in eng.submit({"side": "sell", "chain": "hl", "token": "BTC", "size_usd": 5})["error"]


def test_tg_perps(env, monkeypatch):
    eng, hl, clk = env
    monkeypatch.setattr(tg, "PERP_VENUE", "hl")   # chat commands default to Coinbase; this test drives the HL path
    api.install(eng)
    try:
        assert "Paper long BTC" in tg.handle("/elong", "btc 50 lev=5 sl=2", None)
        assert "Paper short xyz:TSLA" in tg.handle("/eshort", "xyz:tsla 20 lev=3", None)
        out = tg.handle("/engine", "", None)
        assert "BTC long 5x" in out and "xyz:TSLA short" in out
        assert "Paper close BTC" in tg.handle("/eclose", "BTC", None)
    finally:
        api.install(None)


def test_hl_client_parses():
    calls = []

    def post(body):
        calls.append(body)
        if body["type"] == "metaAndAssetCtxs":
            return [{"universe": [{"name": "BTC", "szDecimals": 5, "maxLeverage": 40}, {"name": "OLD", "isDelisted": True}]},
                    [{"markPx": "100000", "funding": "0.0000125", "dayNtlVlm": "1e9", "openInterest": "10"}, {"markPx": "1"}]]
        if body["type"] == "l2Book":
            return {"levels": [[{"px": "99999", "sz": "1", "n": 1}], [{"px": "100001", "sz": "2", "n": 3}]]}
        if body["type"] == "perpDexs":
            return [None, {"name": "xyz"}]
        if body["type"] == "clearinghouseState":
            return {"assetPositions": [{"position": {"coin": "ETH", "szi": "-2", "entryPx": "3000", "leverage": {"value": 5}, "unrealizedPnl": "10"}}]}
    h = Hyperliquid(poster=post)
    m = h.markets("")
    assert list(m) == ["BTC"] and m["BTC"]["max_lev"] == 40 and m["BTC"]["oi_usd"] == 1e6
    assert h.book("BTC")["asks"] == [(100001.0, 2.0)]
    assert h.dexes() == ["", "xyz"]
    assert h.user_positions("0xabc")["ETH"]["szi"] == -2.0


def test_self_check_reports_each_venue(env):
    from trader.service import self_check
    eng, hl, clk = env
    hl.all_markets = lambda: hl.markets("") | hl.markets("xyz")
    eng.perps.hl.all_markets = hl.all_markets
    r = self_check(eng)
    assert r["hl"].startswith("ok 2 markets (1 on builder")
