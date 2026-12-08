"""Execution engine (trader/): paper fills on quotes, exit plans, resting orders, multi-chain, live lock."""
import json

import pytest

from trader import api, live, tg
from trader.engine import Engine, pkey
from trader.jup import Jupiter
from trader.kyber import Kyber, NATIVE
from trader.net import NetError
from trader.prices import DexPrices

TOK = "TokenAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAApump"
EVM = "0x1111111111111111111111111111111111111111"
WSOL = "So11111111111111111111111111111111111111112"
WETH_BASE = "0x4200000000000000000000000000000000000006"


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


class FakePrices:
    def __init__(self):
        self.p = {("sol", WSOL): 200.0, ("sol", TOK): 0.001, ("base", WETH_BASE): 4000.0, ("base", EVM): 2.0}

    def prices(self, chain, tokens):
        return {t: {"usd": self.p[(chain, t)], "liq": 50000, "vol_24h": 1e6, "symbol": "TKN"} for t in tokens if (chain, t) in self.p}


class FakeVenue:
    """Quotes at the current fake price with a fixed impact; dec = token decimals."""
    def __init__(self, chain, prices, native, wrapped, ndec, dec, impact=1.0, gas=0.05):
        self.chain, self.prices, self.native, self.wrapped = chain, prices, native, wrapped
        self.native_decimals, self.dec, self.impact, self.gas = ndec, dec, impact, gas
        self.dead = False

    def quote(self, tin, tout, raw, native_usd=None):
        if self.dead:
            raise NetError("no route")
        f = 1 - self.impact / 100
        tok_px = self.prices.p[(self.chain, tout if tin == self.native else tin)]
        if tin == self.native:   # buy
            usd = raw / 10 ** self.native_decimals * native_usd
            out = int(usd / tok_px * f * 10 ** self.dec)
        else:
            usd = raw / 10 ** self.dec * tok_px
            out = int(usd * f / native_usd * 10 ** self.native_decimals)
        return {"out": out, "impact_pct": self.impact, "route": "fake", "gas_usd": self.gas}


class Store:
    def __init__(self):
        self.m = {}

    def get_meta(self, k, default=None):
        return self.m.get(k, default)

    def set_meta(self, k, v):
        self.m[k] = v


@pytest.fixture
def env():
    fp, clk, store = FakePrices(), Clock(), Store()
    v = {"sol": FakeVenue("sol", fp, WSOL, WSOL, 9, 6),
         "base": FakeVenue("base", fp, NATIVE, WETH_BASE, 18, 18, gas=0.02)}
    eng = Engine(v, fp, store=store, start_usd=500, clock=clk)
    return eng, fp, clk, store, v


def buy(eng, usd=100, chain="sol", token=TOK, **kw):
    return eng.submit(dict(side="buy", chain=chain, token=token, size_usd=usd, **kw))


def test_market_buy_and_sell_net_of_impact_and_gas(env):
    eng, fp, clk, store, v = env
    r = buy(eng)
    assert r["ok"] and r["usd"] == 100
    assert eng.state["cash_usd"] == pytest.approx(500 - 100 - 0.05)
    p = eng.state["positions"][pkey("sol", TOK)]
    assert p["decimals"] == 6                         # learned from the quote
    assert p["avg_usd"] == pytest.approx(0.001 / 0.99, rel=1e-3)
    s = eng.submit(dict(side="sell", chain="sol", token=TOK))
    assert s["ok"] and s["closed"]["net_usd"] < 0       # round trip at flat price loses impact + gas
    assert s["closed"]["net_usd"] == pytest.approx(-(100 - 100 * 0.99 * 0.99) - 0.1, abs=0.05)
    assert not eng.state["positions"]


def test_evm_chain_and_one_dollar_wallet(env):
    eng, fp, clk, store, v = env
    assert buy(eng, 50, chain="base", token=EVM)["ok"]
    assert buy(eng, 50)["ok"]
    snap = eng.snapshot()
    assert {p["chain"] for p in snap["positions"]} == {"sol", "base"}
    assert eng.state["positions"][pkey("base", EVM)]["decimals"] == 18
    assert snap["cash_usd"] == pytest.approx(400 - 0.07, abs=0.01)


def test_stop_loss_and_tp_ladder_and_trailing(env):
    eng, fp, clk, store, v = env
    buy(eng, exits={"tp": [[20, 0.5]], "sl_pct": 12, "trail_pct": 10, "trail_arm_pct": 25})
    k = pkey("sol", TOK)
    fp.p[("sol", TOK)] = 0.00125            # ~+24%: tp1 sells half
    eng.tick()
    assert eng.state["positions"][k]["sells"] == 1
    fp.p[("sol", TOK)] = 0.0014             # peak ~+39%, trail armed
    eng.tick()
    assert k in eng.state["positions"]
    fp.p[("sol", TOK)] = 0.00125            # -10.7% from peak -> trail closes
    eng.tick()
    assert k not in eng.state["positions"]
    assert eng.state["closed"][-1]["why"].startswith("trail")
    assert eng.state["closed"][-1]["net_usd"] > 0
    buy(eng, exits={"sl_pct": 12})
    fp.p[("sol", TOK)] = 0.0008             # gap through the stop: fills at the real (gapped) price
    eng.tick()
    c = eng.state["closed"][-1]
    assert c["why"].startswith("stop") and c["pct"] < -20


def test_limit_twap_scale_chase(env):
    eng, fp, clk, store, v = env
    r = eng.submit(dict(side="buy", chain="sol", token=TOK, size_usd=40, kind="limit", limit_usd=0.0009, minutes=30))
    assert r["resting"]
    eng.tick()
    assert not eng.state["positions"]
    fp.p[("sol", TOK)] = 0.0009
    eng.tick()
    assert eng.state["positions"] and not eng.state["orders"]
    # twap sell the whole thing in 2 slices
    eng.submit(dict(side="sell", chain="sol", token=TOK, kind="twap", minutes=2, slices=2))
    eng.tick()
    assert eng.state["positions"][pkey("sol", TOK)]["sells"] == 1
    clk.t += 61
    eng.tick()
    assert not eng.state["positions"]
    # scale buys: 3 levels from 0.0009 down to 0.0007
    eng.submit(dict(side="buy", chain="sol", token=TOK, size_usd=30, kind="scale", high_usd=0.0009, low_usd=0.0007, levels=3))
    eng.tick()
    assert eng.state["positions"][pkey("sol", TOK)]["buys"] == 1
    fp.p[("sol", TOK)] = 0.0007
    eng.tick()
    assert eng.state["positions"][pkey("sol", TOK)]["buys"] == 3 and not eng.state["orders"]
    # chase fills at once when within slippage
    assert eng.submit(dict(side="buy", chain="sol", token=TOK, size_usd=10, kind="chase"))["ok"]


def test_impact_cap_and_rug(env):
    eng, fp, clk, store, v = env
    v["sol"].impact = 40
    r = buy(eng)
    assert not r["ok"] and "impact" in r["error"]
    v["sol"].impact = 1
    buy(eng, exits={"sl_pct": 10})
    v["sol"].dead = True
    fp.p[("sol", TOK)] = 0.0001
    eng.tick()
    assert eng.state["closed"][-1]["pct"] < -95


def test_state_survives_restart(env):
    eng, fp, clk, store, v = env
    buy(eng)
    eng2 = Engine(v, fp, store=store, clock=clk)
    assert pkey("sol", TOK) in eng2.state["positions"]
    assert json.loads(store.m["trader_state_v1"])["cash_usd"] == pytest.approx(eng2.state["cash_usd"])


def test_bad_orders_rejected(env):
    eng, *_ = env
    assert not eng.submit({"side": "buy", "chain": "doge", "token": TOK, "size_usd": 5})["ok"]
    assert not eng.submit({"side": "buy", "chain": "sol", "token": TOK})["ok"]
    assert not eng.submit({"side": "sell", "chain": "sol", "token": TOK})["ok"]
    assert not eng.submit({"side": "buy", "chain": "sol", "token": TOK, "size_usd": 5, "bogus": 1, "kind": "x"})["ok"]


def test_live_switch_locked_until_broker_and_env(monkeypatch):
    s = Store()
    monkeypatch.setenv("TRADER_LIVE_ARMED", "1")
    assert "locked" in live.set_live(s, True)
    assert not live.is_live(s)
    assert "OFF" in live.set_live(s, False)
    assert "OFF" in tg.handle("/live", "", s)


def test_tg_engine_commands(env):
    eng, fp, clk, store, v = env
    api.install(eng)
    try:
        assert "Paper buy" in tg.handle("/ebuy", f"sol {TOK} 25 sl=10 tp=30", store)
        out = tg.handle("/engine", "", store)
        assert "Engine (paper)" in out and "TKN" in out
        assert "Paper sell" in tg.handle("/esell", f"sol {TOK} 50", store)
    finally:
        api.install(None)


def test_real_clients_parse_responses():
    seen = []

    def jget(url, h):
        seen.append(url)
        return {"inAmount": "1000000000", "outAmount": "123456", "priceImpactPct": "0.0123",
                "routePlan": [{"swapInfo": {"label": "PumpSwap"}}]}
    q = Jupiter(api_key="", getter=jget, min_gap_s=0).quote(WSOL, TOK, 10 ** 9, native_usd=200)
    assert q == {"out": 123456, "impact_pct": 1.23, "route": "PumpSwap", "gas_usd": pytest.approx(0.12)}
    assert "/swap/v2/order" in seen[0]

    def kget(url, h):
        assert "/base/api/v1/routes" in url and h["x-client-id"]
        return {"code": 0, "data": {"routeSummary": {"amountOut": "5000", "amountInUsd": "100", "amountOutUsd": "97",
                                                      "gasUsd": "0.03", "route": [[{"exchange": "uniswapv3"}]]}}}
    q = Kyber("base", getter=kget).quote(NATIVE, EVM, 10 ** 16)
    assert q["out"] == 5000 and q["impact_pct"] == 3.0 and q["gas_usd"] == 0.03 and q["route"] == "uniswapv3"

    def dget(url, h):
        assert "/tokens/v1/base/" in url
        return [{"baseToken": {"address": EVM.upper().replace("0X", "0x"), "symbol": "AAA"}, "priceUsd": "1.5", "liquidity": {"usd": 10}},
                {"baseToken": {"address": EVM, "symbol": "AAA"}, "priceUsd": "2.0", "liquidity": {"usd": 900}, "volume": {"h24": 5}}]
    assert DexPrices(getter=dget).prices("base", [EVM])[EVM]["usd"] == 2.0


def test_token_tax_is_booked_multiplicatively(env):
    eng, fp, clk, store, v = env
    for x in v.values():
        x.impact, x.gas = 0.0, 0.0
    # no tax: net == gross
    assert buy(eng, 100, chain="base", token=EVM, buy_tax_pct=0, sell_tax_pct=0)["ok"]
    fp.p[("base", EVM)] = 2.6
    s = eng.submit(dict(side="sell", chain="base", token=EVM))
    assert s["closed"]["pct"] == pytest.approx(30.0, abs=0.01)
    # 5% + 5% on a +30% exit -> 0.95 * 1.30 * 0.95 - 1 = +17.3%
    fp.p[("base", EVM)] = 2.0
    assert buy(eng, 100, chain="base", token=EVM, buy_tax_pct=5, sell_tax_pct=5)["ok"]
    p = eng.state["positions"][pkey("base", EVM)]
    assert p["avg_usd"] == pytest.approx(2.0)          # exits still trigger on the market price
    fp.p[("base", EVM)] = 2.6
    eng.submit(dict(side="sell", chain="base", token=EVM, pct=50))   # tax hits each leg
    s = eng.submit(dict(side="sell", chain="base", token=EVM))
    assert s["closed"]["pct"] == pytest.approx(17.325, abs=0.02)
    assert s["closed"]["sell_tax_pct"] == 5 and s["closed"]["buy_tax_pct"] == 5
