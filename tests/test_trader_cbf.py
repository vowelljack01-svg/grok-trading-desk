"""Coinbase US perpetual-style futures venue: US products only, whole contracts, margin-capped leverage, paper fills."""
import pytest

from trader import api, tg
from trader.cbf import CoinbaseFutures
from trader.engine import Engine
from tests.test_trader_perps import Clock, NoPrices, Store


def products(btc=47_500.0):
    def fut(pid, root, price, lot, rate, venue="FCM", vol="1000", funding="0.00001", interval="3600s"):
        return {"product_id": pid, "price": str(price), "volume_24h": vol, "product_venue": venue, "status": "online",
                "trading_disabled": False,
                "future_product_details": {"contract_root_unit": root, "contract_size": str(lot), "contract_expiry_type": "PERPETUAL",
                                           "funding_rate": funding, "funding_interval": interval, "open_interest": "50",
                                           "intraday_margin_rate": {"long_margin_rate": str(rate), "short_margin_rate": str(rate)}}}
    return {"products": [fut("BIP-20DEC30-CDE", "BTC", btc, 0.01, 0.1), fut("ETP-20DEC30-CDE", "ETH", 1400, 0.1, 0.1),
                         fut("DOP-20DEC30-CDE", "DOGE", 0.1, 1000, 0.2, vol="10"),
                         fut("BTC-PERP-INTX", "BTC", btc, 0.0001, 0.02, venue="INTX", vol="99999"),
                         dated("BIT-26DEC26-CDE", "BTC", btc, 0.01)]}


def dated(pid, root, price, lot):   # a monthly (not perpetual-style): no funding, expires soon -> ignored
    return {"product_id": pid, "price": str(price), "volume_24h": "1e9", "product_venue": "FCM", "status": "online",
            "future_product_details": {"contract_root_unit": root, "contract_size": str(lot), "contract_expiry_type": "EXPIRING",
                                       "contract_expiry": "1970-01-30T00:00:00Z",
                                       "intraday_margin_rate": {"long_margin_rate": "0.1", "short_margin_rate": "0.1"}}}


class FakeCB:
    def __init__(self):
        self.btc = 47_500.0

    def __call__(self, url, h):
        if "/market/products?" in url:
            return products(self.btc)
        if "/market/product_book?" in url:
            assert "BIP-20DEC30-CDE" in url or "DOP" in url or "ETP" in url
            px = self.btc if "BIP" in url else (0.1 if "DOP" in url else 1400)
            return {"pricebook": {"bids": [{"price": str(px * 0.9999), "size": "500"}],
                                  "asks": [{"price": str(px * 1.0001), "size": "500"}]}}
        raise AssertionError(url)


@pytest.fixture
def env():
    clk, fake = Clock(), FakeCB()
    cbf = CoinbaseFutures(getter=fake, clock=clk, taker_fee=0.0005)
    eng = Engine({}, NoPrices(), store=Store(), start_usd=500, clock=clk, cbf=cbf)
    return eng, fake, clk


def test_us_products_only_and_caps():
    m = CoinbaseFutures(getter=FakeCB(), taker_fee=0).markets()
    assert set(m) == {"BTC", "ETH", "DOGE"}                       # INTX (non-US) dropped even with more volume
    assert m["BTC"]["pid"] == "BIP-20DEC30-CDE" and m["BTC"]["max_lev"] == 10 and m["DOGE"]["max_lev"] == 5
    assert m["BTC"]["lot"] == 0.01


def test_whole_contracts_and_min_size(env):
    eng, fake, clk = env
    r = eng.submit({"side": "buy", "chain": "cb", "token": "BTC", "size_usd": 20, "lev": 10})
    assert not r["ok"] and "below one contract" in r["error"]       # $200 notional < 0.01 BTC ($475)
    r = eng.submit({"side": "buy", "chain": "cb", "token": "BTC", "size_usd": 100, "lev": 10})
    assert r["ok"] and r["notional"] == pytest.approx(2 * 0.01 * 47_500 * 1.0001, abs=0.01)   # 2 contracts (floor of 2.1)
    p = eng.state["perps_cb"]["BTC"]
    assert p["size"] == pytest.approx(0.02)
    r = eng.submit({"side": "sell", "chain": "cb", "token": "BTC", "size_usd": 50, "lev": 50})
    assert not r["ok"] and "opposite" in r["error"]


def test_profit_close_and_leverage_cap(env):
    eng, fake, clk = env
    r = eng.submit({"side": "sell", "chain": "cb", "token": "ETH", "size_usd": 50, "lev": 40, "exits": {"tp": [[2, 1.0]]}})
    assert r["ok"] and r["side"] == "short" and r["lev"] <= 10
    products_eth = 1400 * 0.97
    orig = fake.__call__

    def drop(url, h):
        d = orig(url, h)
        if "/market/products?" in url:
            for p in d["products"]:
                if p["product_id"].startswith("ETP"):
                    p["price"] = str(products_eth)
        if "/market/product_book?" in url and "ETP" in url:
            d["pricebook"]["asks"][0]["price"] = str(products_eth * 1.0001)
        return d
    eng.perpv["cb"].hl._get = drop
    clk.t += 5
    eng.tick()
    c = eng.state["closed"][-1]
    assert c["chain"] == "cb" and c["why"].startswith("tp1") and c["net_usd"] > 0


def test_hl_refused_cb_allowed_and_tg(env):
    eng, fake, clk = env
    assert not eng.submit({"side": "buy", "chain": "hl", "token": "BTC", "size_usd": 50})["ok"]
    api.install(eng)
    try:
        assert "Paper long BTC" in tg.handle("/elong", "btc 100 lev=10", None)
        out = tg.handle("/engine", "", None)
        assert "BTC long 10x" in out and "cb" in out
        assert "Paper close BTC" in tg.handle("/eclose", "BTC", None)
    finally:
        api.install(None)
