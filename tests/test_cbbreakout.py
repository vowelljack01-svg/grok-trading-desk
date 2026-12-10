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
    b = cb.CbBreakout(None, {"coins": ["BTC", "ETH"]}, api=api)
    monkeypatch.setattr(b, "bars", lambda pid: _bars(last={"high": 103.5, "low": 100.5, "close": 103.0, "volume": 20.0}))
    assert b.tick() == ["BTC", "ETH"]
    o = api.orders[0]
    assert o["chain"] == "cb" and o["side"] == "buy" and o["source"] == "brain:cb_breakout"
    assert o["size_usd"] >= 0.01 * 90000 / 10        # at least one whole contract of margin
    assert b.tick() == []                             # same bar: no second order
