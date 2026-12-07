import datetime
from conftest import tok
from desk import clock
from scripts_path import replay  # noqa


def test_replay_trail_trade(cfg):
    base = datetime.datetime(2026, 12, 7, 18, 0, tzinfo=clock.UTC)
    prices = [0.01, 0.0115, 0.0135, 0.014, 0.0125]
    rows = []
    for i, p in enumerate(prices):
        t = tok(p)
        rows.append({"ts": clock.iso(base + datetime.timedelta(minutes=i)), "mint": t["mint"], "symbol": "T", "stage": "graduated",
                     "pair": "P", "url": "u", "price": p, "mcap": t["mcap"], "liq": t["liq_usd"], "vol_5m": t["vol_5m"],
                     "vol_1h": t["vol_1h"], "chg_5m": t["chg_5m"], "chg_1h": t["chg_1h"], "buys_5m": 40, "sells_5m": 30,
                     "buys_1h": 600, "sells_1h": 450, "pair_age_min": 300})
    s, trades = replay.run(cfg, rows)
    assert trades and "trailing" in trades[0]["reason"] and trades[0]["pnl"] > 0
