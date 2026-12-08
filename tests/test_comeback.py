"""Comeback watchlist: proven coins tracked for days, pulled-back ones fed to the revival scan with relaxed floors."""
import json

from desk import revival
from desk.comeback import Watch


class DB:
    def __init__(self):
        self.m = {}

    def get_meta(self, k, default=None):
        return self.m.get(k, default)

    def set_meta(self, k, v):
        self.m[k] = v


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


def tok(mc, liq=30_000, stage="graduated", sym="RUN"):
    return {"mcap": mc, "liq_usd": liq, "stage": stage, "symbol": sym}


def test_add_track_pullback_and_persist():
    db, clk = DB(), Clock()
    w = Watch(db, {}, clock=clk)
    w.observe({"small": tok(100_000), "curve": tok(400_000, stage="bonding_curve"), "run": tok(300_000)})
    assert set(w.coins) == {"run"}
    w.observe({"run": tok(900_000)})            # new peak
    clk.t += 3600
    w.observe({"run": tok(300_000)})            # -67%
    assert w.pulled_back() == []                # only 1 h since peak
    clk.t += 6 * 3600
    w.update("run", 450_000)
    s = w.stats("run")
    assert s["peak"] == 900_000 and s["drawdown_pct"] == 66.7 and s["off_low_x"] == 1.5 and s["h_since_peak"] == 7.0
    assert w.pulled_back() == ["run"]
    w2 = Watch(db, {}, clock=clk)               # survives a restart
    assert w2.coins["run"]["peak"] == 900_000
    clk.t += 8 * 86400
    w2.observe({})
    assert not w2.coins                         # dropped after keep_days


def test_revival_universe_relaxed_for_comeback_and_text():
    rcfg = revival.cfg_of({})
    t = {"mint": "run", "symbol": "RUN", "stage": "graduated", "token_age_days": 1.0, "liq_usd": 20_000, "mcap": 120_000}
    assert revival.universe_fails(t, rcfg)      # too young / too small for plain revival
    t.update(sources=["comeback"], comeback_cfg={"min_age_days": 0.25, "min_mcap_usd": 60_000, "min_liquidity_usd": 15_000})
    assert revival.universe_fails(t, rcfg) == []
    t.update(vol_24h=24_000, vol_5m=1_000, vol_1h=5_000, chg_1h=20.0, chg_5m=3.0, buys_1h=80, sells_1h=40,
             buys_24h=200, sells_24h=200, comeback={"peak": 900_000, "low": 300_000, "now": 450_000, "drawdown_pct": 66.7,
                                                     "off_low_x": 1.5, "h_since_peak": 30.0})
    sig, why = revival.signal(t, rcfg)
    assert sig, why
    assert sig["text"].startswith("[revival] comeback (peak") and sig["comeback"]["peak"] == 900_000


def test_revival_signal_rejects_micro_buy_bot():
    rcfg = revival.cfg_of({})
    t = {"vol_24h": 24_000, "vol_5m": 1_000, "vol_1h": 9_318, "chg_1h": 20.0, "chg_5m": 3.0, "buys_1h": 2835,
         "sells_1h": 889, "buys_24h": 9000, "sells_24h": 3000}
    sig, why = revival.signal(t, rcfg)
    assert sig is None and any("micro-buy" in w for w in why)
