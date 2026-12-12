import time
from desk import cbbreakout as cb


def _bars(n=30, last=None):
    bars = [{"start": i, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 10.0} for i in range(n)]
    if last:
        bars[-1] = {"start": n - 1, **last}
    return bars


def test_breakout_long_short_and_no_signal():
    up = cb.signal(_bars(last={"high": 103.5, "low": 100.5, "close": 103.0, "volume": 20.0}))
    assert up["side"] == "long" and up["sl_pct"] > 0 and up["trail_pct"] > 0 and up["vol_x"] >= 1.5
    dn = cb.signal(_bars(last={"high": 99.5, "low": 96.5, "close": 97.0, "volume": 20.0}))
    assert dn["side"] == "short"
    assert cb.signal(_bars(last={"high": 103.5, "low": 100.5, "close": 103.0, "volume": 11.0})) is None   # no volume
    assert cb.signal(_bars(last={"high": 100.8, "low": 99.2, "close": 100.5, "volume": 30.0})) is None   # inside range
    assert cb.signal(_bars(n=10)) is None


def test_parse_candles_drops_the_open_bar_and_sorts():
    now = int(time.time())
    r = {"candles": [{"start": str(now - 600), "high": "2", "low": "1", "close": "1.5", "volume": "3"},
                     {"start": str(now - 4200), "high": "2", "low": "1", "close": "1.2", "volume": "3"},
                     {"start": str(now - 7800), "high": "2", "low": "1", "close": "1.1", "volume": "3"}]}
    b = cb.parse_candles(r)
    assert [x["close"] for x in b] == [1.1, 1.2]


class _Mk:
    def markets(self):
        return {"BTC": {"pid": "BIP-CDE", "lot": 0.01, "mark": 90000.0, "max_lev": 10},
                "ETH": {"pid": "ETP-CDE", "lot": 0.1, "mark": 3000.0, "max_lev": 10}}


class _Api:
    def __init__(self):
        self.orders = []
        eng = type("E", (), {})()
        eng.perpv = {"cb": type("C", (), {"hl": _Mk()})()}
        self._eng = eng

    def engine(self):
        return self._eng

    def status(self):
        return {"positions": []}

    def submit(self, o):
        self.orders.append(o)
        return {"ok": True}


def test_tick_submits_one_paper_perp_per_new_breakout(monkeypatch):
    api = _Api()
    b = cb.CbBreakout(None, {"coins": ["BTC", "ETH"], "setups": ["break1h"]}, api=api)
    monkeypatch.setattr(b, "bars", lambda pid, *a: _bars(last={"high": 103.5, "low": 100.5, "close": 103.0, "volume": 20.0}))
    assert b.tick() == ["BTC", "ETH"]
    o = api.orders[0]
    assert o["chain"] == "cb" and o["side"] == "buy" and o["source"] == "brain:cb_breakout"
    assert o["size_usd"] >= 0.01 * 90000 / 10        # at least one whole contract of margin
    assert b.tick() == []                             # same bar: no second order


def test_pullback_long_in_up_trend_and_short_in_down_trend():
    up = [{"start": i, "high": 100 + i * 0.5 + 0.5, "low": 100 + i * 0.5 - 0.5, "close": 100 + i * 0.5, "volume": 10.0}
          for i in range(60)]
    e20 = cb._ema([b["close"] for b in up], 20)
    up[-1] = {"start": 59, "high": up[-2]["high"] + 1.0, "low": e20, "close": up[-2]["high"] + 0.5, "volume": 10.0}
    sig = cb.pullback(up)
    assert sig and sig["side"] == "long" and 0 < sig["sl_pct"] <= 4.0
    dn = [{"start": i, "high": 200 - i * 0.5 + 0.5, "low": 200 - i * 0.5 - 0.5, "close": 200 - i * 0.5, "volume": 10.0}
          for i in range(60)]
    e20d = cb._ema([b["close"] for b in dn], 20)
    dn[-1] = {"start": 59, "high": e20d, "low": dn[-2]["low"] - 1.0, "close": dn[-2]["low"] - 0.5, "volume": 10.0}
    assert cb.pullback(dn)["side"] == "short"
    assert cb.pullback(up[:30]) is None


class _MkMany:
    def markets(self):
        return {"BTC": {"pid": "BIP", "lot": 0.01, "mark": 90000.0, "max_lev": 10, "vol_24h": 9e8},
                "SOL": {"pid": "SLP", "lot": 1, "mark": 140.0, "max_lev": 8, "vol_24h": 5e7},
                "DOGE": {"pid": "DGP", "lot": 1000, "mark": 0.2, "max_lev": 6, "vol_24h": 2e7},
                "TINY": {"pid": "TNY", "lot": 1, "mark": 1.0, "max_lev": 4, "vol_24h": 1e5}}


def test_auto_universe_alt_leverage_and_stop_inside_liquidation(monkeypatch):
    api = _Api()
    api._eng.perpv = {"cb": type("C", (), {"hl": _MkMany()})()}
    b = cb.CbBreakout(None, {"setups": ["break1h"], "max_sl_pct": 15.0}, api=api)
    assert b.universe(_MkMany().markets()) == ["BTC", "SOL", "DOGE"]        # TINY under min volume
    monkeypatch.setattr(b, "bars", lambda pid, *a: _bars(last={"high": 125.0, "low": 100.5, "close": 124.0, "volume": 20.0}))
    assert b.tick() == ["BTC", "SOL", "DOGE"]
    by = {o["token"]: o for o in api.orders}
    assert by["BTC"]["lev"] == 10 and by["SOL"]["lev"] == 5 and by["DOGE"]["lev"] == 5
    for o in api.orders:
        assert o["exits"]["sl_pct"] <= 0.6 * 100 / o["lev"] + 1e-9       # stop well before liquidation
        assert "setup=break1h" in o["tag"]


def test_max_open_caps_new_positions(monkeypatch):
    api = _Api()
    api._eng.perpv = {"cb": type("C", (), {"hl": _MkMany()})()}
    b = cb.CbBreakout(None, {"setups": ["break1h"], "max_open": 1}, api=api)
    monkeypatch.setattr(b, "bars", lambda pid, *a: _bars(last={"high": 103.5, "low": 100.5, "close": 103.0, "volume": 20.0}))
    assert b.tick() == ["BTC"]


def test_break1h_skips_breakouts_against_the_1h_trend(monkeypatch):
    api = _Api()
    b = cb.CbBreakout(None, {"coins": ["BTC"], "setups": ["break1h"]}, api=api)
    # down trend (falling closes) then an upside breakout = against the trend -> no order
    dn = [{"start": i, "high": 200 - i + 0.5, "low": 200 - i - 0.5, "close": 200 - i, "volume": 10.0} for i in range(69)]
    dn.append({"start": 69, "high": 160.0, "low": 131.0, "close": 158.0, "volume": 30.0})
    monkeypatch.setattr(b, "bars", lambda pid, *a: dn)
    assert b.tick() == [] and not api.orders
    # same shape as a down break with the trend -> short
    dn2 = dn[:-1] + [{"start": 69, "high": 131.0, "low": 120.0, "close": 121.0, "volume": 30.0}]
    b2 = cb.CbBreakout(None, {"coins": ["BTC"], "setups": ["break1h"]}, api=api)
    monkeypatch.setattr(b2, "bars", lambda pid, *a: dn2)
    assert b2.tick() == ["BTC"] and api.orders[-1]["side"] == "sell"


def test_universe_skips_coins_whose_one_contract_cannot_fit():
    # Dec 11: gold/PAXG needed ~$780 margin for one lot (max $120) and took universe slots without ever trading
    mk = dict(_MkMany().markets(), GOLD={"pid": "GLD", "lot": 1, "mark": 3900.0, "max_lev": 5, "vol_24h": 8e8})
    b = cb.CbBreakout(None, {"setups": ["break1h"], "max_coins": 3}, api=_Api())
    assert b.universe(mk) == ["BTC", "SOL", "DOGE"]


def test_open_perp_is_never_stacked_after_a_restart(monkeypatch):
    # Dec 11: open perps are in status()["perps"], not "positions"; the bot re-shorted BTC 7x and ETH 4x on new bars and
    # every deploy (fresh 'done' memory), 9x leverage each, ~$4.7k notional instead of one $60-margin trade per coin
    api = _Api()
    api.status = lambda: {"positions": [], "perps": [{"venue": "cb", "coin": "BTC", "side": "short"}]}
    b = cb.CbBreakout(None, {"coins": ["BTC", "ETH"], "setups": ["break1h"], "max_open": 2}, api=api)
    monkeypatch.setattr(b, "bars", lambda pid, *a: _bars(last={"high": 103.5, "low": 100.5, "close": 103.0, "volume": 20.0}))
    assert b.tick() == ["ETH"]                       # BTC already open: no add; ETH takes the one free slot
    b2 = cb.CbBreakout(None, {"coins": ["BTC", "ETH"], "setups": ["break1h"], "max_open": 1}, api=api)   # a 'restart'
    monkeypatch.setattr(b2, "bars", lambda pid, *a: _bars(last={"high": 103.5, "low": 100.5, "close": 103.0, "volume": 20.0}))
    assert b2.tick() == []                           # the open perp counts toward max_open


def test_one_time_unstack_cuts_positions_back_to_the_first_fill():
    import threading
    saved = []
    eng = type("E", (), {})()
    eng.lock = threading.RLock()
    eng._save = lambda: saved.append(1)
    eng.state = {"cash_usd": 10.0, "perps_cb": {
        "BTC": {"coin": "BTC", "long": False, "size": 0.07, "entry": 46752.0, "margin": 362.0, "lev": 9.0, "max_lev": 10,
                "fees": 1.63, "funding": -0.7, "returned": 0.0, "cost_usd": 363.6, "best": 45900.0, "source": "brain:cb_breakout"},
        "ETH": {"coin": "ETH", "long": False, "size": 1.0, "entry": 1447.45, "margin": 160.8, "lev": 9.0, "max_lev": 10,
                "fees": 0.72, "funding": -0.3, "returned": 0.0, "cost_usd": 161.5, "best": 1420.0, "source": "brain:cb_breakout"}}}
    b = cb.CbBreakout(None, {"coins": ["BTC"]}, api=_Api())
    assert sorted(b.unstack(eng)) == ["BTC", "ETH"]
    btc, eth = eng.state["perps_cb"]["BTC"], eng.state["perps_cb"]["ETH"]
    assert btc["size"] == 0.01 and btc["entry"] == 46605.0 and abs(btc["lev"] - 9.0) < 0.1
    assert eth["size"] == 0.3 and eth["entry"] == 1449.0 and btc["liq"] > btc["entry"]
    # adds' margin + fees come back to the wallet; adds' funding share is taken back out
    exp = 10.0 + (362.0 - 51.7833 + 1.63 - 0.233 - 0.7 * (1 - 0.01 / 0.07)) + (160.8 - 48.3 + 0.72 - 0.2174 - 0.3 * 0.7)
    assert abs(eng.state["cash_usd"] - exp) < 0.01
    assert b.unstack(eng) == [] and eng.state["perps_unstack_dec11"]          # runs once only


def test_donchian_fresh_day_break_and_wide_exit_plan(monkeypatch):
    up = [{"start": i, "high": 100 + i * 0.2 + 0.5, "low": 100 + i * 0.2 - 0.5, "close": 100 + i * 0.2, "volume": 10.0}
          for i in range(70)]
    up[-2] = {**up[-2], "close": up[-3]["high"] - 0.1, "high": up[-3]["high"]}
    up[-1] = {"start": 69, "high": up[-2]["high"] + 2, "low": up[-2]["close"], "close": up[-2]["high"] + 1.5, "volume": 10.0}
    sig = cb.donchian(up)
    assert sig and sig["side"] == "long"
    api = _Api()
    b = cb.CbBreakout(None, {"coins": ["BTC"], "setups": ["donch24"]}, api=api)
    monkeypatch.setattr(b, "bars", lambda pid, *a: up)
    assert b.tick() == ["BTC"]
    ex = api.orders[0]["exits"]
    assert ex["max_minutes"] == 4320 and abs(ex["trail_pct"] - 3 * sig["atr_pct"]) < 0.01
    assert abs(ex["trail_arm_pct"] - 2 * sig["atr_pct"]) < 0.01 and ex["sl_pct"] <= 4.0


def test_daily_trend_long_after_day_close_short_when_down_and_waits_if_late(monkeypatch):
    day0 = 1_790_000_000 - 1_790_000_000 % 86400
    up = [{"start": day0 + 86400 * k, "high": 101 + k, "low": 99 + k, "close": 100 + k, "volume": 1.0} for k in range(28)]
    close_t = up[-1]["start"] + 86400
    sig = cb.trend_day(up, None, close_t + 300)
    assert sig["side"] == "long" and 0 < sig["sl_pct"] <= 4.0
    dn = [{**b, "close": 200 - i, "high": 201 - i, "low": 199 - i} for i, b in enumerate(up)]
    assert cb.trend_day(dn, None, close_t + 300)["side"] == "short"
    assert cb.trend_day(up, None, close_t + 3 * 3600) is None          # deploy mid-day: wait for the next close
    api = _Api()
    b = cb.CbBreakout(None, {"coins": ["BTC"]}, api=api)                  # default setups = trend20d
    monkeypatch.setattr(b, "bars", lambda pid, *a: up)
    monkeypatch.setattr(cb.time, "time", lambda: close_t + 300)
    assert b.tick() == ["BTC"]
    o = api.orders[0]
    assert o["side"] == "buy" and o["exits"]["max_minutes"] == 4320 and "setup=trend20d" in o["tag"]


def test_perps_wallet_sizes_trades_and_stops_when_full(monkeypatch):
    import threading
    day0 = 1_790_000_000 - 1_790_000_000 % 86400
    up = [{"start": day0 + 86400 * k, "high": 101 + k, "low": 99 + k, "close": 100 + k, "volume": 1.0} for k in range(28)]
    close_t = up[-1]["start"] + 86400
    api = _Api()
    eng = api._eng
    eng.lock = threading.Lock()
    eng.state = {"perps_unstack_dec11": True, "perps_wallet_t0": 0.0,
                 "closed": [{"source": "brain:cb_breakout", "closed_at": 5.0, "net_usd": 100.0}],
                 "perps_cb": {"SOL": {"margin": 500.0, "source": "brain:cb_breakout"}}}
    b = cb.CbBreakout(None, {"coins": ["BTC", "ETH"]}, api=api)
    w = b.wallet(eng, {"perps": []})
    assert w["equity_usd"] == 600.0 and w["margin_used_usd"] == 500.0
    monkeypatch.setattr(b, "bars", lambda pid, *a: up)
    monkeypatch.setattr(cb.time, "time", lambda: close_t + 300)
    assert b.tick() == []                     # $500 in use of $600 equity: 90% cap leaves no room for a $72 trade
    eng.state["perps_cb"] = {}
    b.done = {}
    assert b.tick() == ["BTC", "ETH"]
    assert abs(api.orders[1]["size_usd"] - 0.12 * 600) < 0.01   # ETH; BTC needs one whole contract ($94.50)
