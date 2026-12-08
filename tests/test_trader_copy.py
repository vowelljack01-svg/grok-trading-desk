"""Wallet tracking + paper copy trading of Hyperliquid wallets."""
import pytest

from trader import api, tg
from trader.copy import Copier
from trader.engine import Engine
from tests.test_trader_perps import Clock, FakeHL, NoPrices, Store

W = "0x" + "ab" * 20


class WalletHL(FakeHL):
    def __init__(self):
        super().__init__()
        self.pos = {}

    def dexes(self):
        return ["", "xyz"]

    def user_positions(self, user, dex=""):
        return {c: dict(p) for c, p in self.pos.items() if self.dex_of(c) == dex}


@pytest.fixture
def env():
    hl, clk = WalletHL(), Clock()
    eng = Engine({}, NoPrices(), store=Store(), start_usd=500, clock=clk, hl=hl, hl_trading=True)
    return eng, hl, clk


def step(eng, clk):
    clk.t += 31
    eng.tick()


def test_diff_kinds():
    o = {"BTC": {"szi": 1.0}, "ETH": {"szi": -2.0}, "SOL": {"szi": 5.0}}
    n = {"BTC": {"szi": 2.0}, "ETH": {"szi": 1.0}, "HYPE": {"szi": 3.0, "entry": 1, "lev": 1}}
    kinds = sorted(k for k, *_ in Copier.diff(o, n))
    assert kinds == ["ADD", "CLOSE", "FLIP", "OPEN"]


def test_baseline_then_copy_open_cut_close(env):
    eng, hl, clk = env
    hl.pos = {"BTC": {"szi": 0.5, "entry": 100_000.0, "lev": 20.0, "upnl": 0}}
    assert eng.copier.watch(W, "whale", copy_usd=20, max_lev=5)["ok"]
    step(eng, clk)
    assert not eng.state["perps"]                       # existing positions are only the baseline
    hl.pos["xyz:TSLA"] = {"szi": -10.0, "entry": 400.0, "lev": 3.0, "upnl": 0}
    step(eng, clk)
    p = eng.state["perps"]["xyz:TSLA"]
    assert not p["long"] and p["lev"] == pytest.approx(3) and p["source"] == "copy"
    size0 = p["size"]
    hl.pos["xyz:TSLA"]["szi"] = -5.0                    # leader cuts half
    step(eng, clk)
    assert eng.state["perps"]["xyz:TSLA"]["size"] == pytest.approx(size0 / 2, rel=0.02)
    hl.pos.pop("xyz:TSLA")
    step(eng, clk)
    assert "xyz:TSLA" not in eng.state["perps"] and eng.state["closed"][-1]["source"] == "copy"
    hl.pos["BTC"]["szi"] = -0.5                         # flip -> we open a capped-leverage short
    step(eng, clk)
    assert not eng.state["perps"]["BTC"]["long"] and eng.state["perps"]["BTC"]["lev"] == pytest.approx(5)


def test_alerts_only_and_commands(env):
    eng, hl, clk = env
    api.install(eng)
    try:
        assert "alerts only" in tg.handle("/ewatch", W + " name=whale", None)
        step(eng, clk)
        hl.pos["BTC"] = {"szi": 1.0, "entry": 100_000.0, "lev": 10.0, "upnl": 0}
        said = []
        eng.notify = said.append
        step(eng, clk)
        assert any("whale OPEN BTC long" in s for s in said) and not eng.state["perps"]
        assert "1 open, 1 moves" in tg.handle("/ewallets", "", None)
        assert "Stopped" in tg.handle("/eunwatch", W, None)
        assert "need a 0x" in tg.handle("/ewatch", "nope", None)
    finally:
        api.install(None)
