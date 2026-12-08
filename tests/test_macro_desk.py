"""Macro desk (Jack Dec 8 2:09 PM CT): perp long/short calls via calls.jsonl, MACRO_SNAPSHOT rows."""
import json

from desk import calls, macro


def test_perp_call_parsed_and_mapped():
    line = json.dumps({"id": "20261208T2015Z-btc", "chain": "hl", "coin": "BTC", "side": "short", "usd": 50, "lev": 20,
                       "sl_pct": 3, "tp_pct": 6, "max_minutes": 240, "why": "funding hot"})
    items = calls.parse(line + "\nnot json\n")
    assert len(items) == 1 and calls.is_perp(items[0])
    o = calls.perp_order(items[0])
    assert o["side"] == "sell" and o["chain"] == "cb" and o["token"] == "BTC"   # HL calls route to Coinbase US
    assert o["size_usd"] == 50.0 and o["lev"] == 10.0                    # paper caps ($60 margin, 10x)
    assert o["exits"] == {"sl_pct": 3.0, "max_minutes": 240.0, "tp": [[6.0, 1.0]]}
    c = calls.perp_order({"chain": "cb", "coin": "CDEGLD", "side": "close"})
    assert c["reduce"] and c["side"] == "sell" and c["token"] == "CDEGLD" and c["chain"] == "cb"
    assert calls.is_perp({"chain": "cb", "coin": "ETH", "side": "long"})
    assert not calls.is_perp({"chain": "hl", "coin": "BTC", "side": "moon"})


def test_perp_call_submitted_not_queued(monkeypatch):
    sent, queued = [], []

    class Db:
        meta = {"desk_calls_seen": "[]"}
        def get_meta(self, k): return self.meta.get(k)
        def set_meta(self, k, v): self.meta[k] = v
        def query(self, *a): return []

    class Desk:
        db = Db()
        def queue_manual_buy(self, mint, note=None):
            queued.append(mint)
            return 1

    import trader.api as api
    monkeypatch.setattr(api, "submit", lambda o: sent.append(o) or {"ok": True, "side": "long", "fill_usd": 100.0})
    c = calls.Calls(Desk())
    c.booted = True
    c.fetch = lambda: json.dumps({"id": "20261208T2015Z-eth", "chain": "hl", "coin": "ETH", "side": "long", "usd": 10, "lev": 3})
    fresh = c.poll()
    assert len(fresh) == 1 and sent and sent[0]["token"] == "ETH" and sent[0]["side"] == "buy" and not queued and not c.armed


def test_macro_summary_majors_and_hip3():
    mk = {"BTC": {"mark": 100.0, "prev_day": 95.0, "funding": 0.00001, "oi_usd": 2e9, "vol_24h": 5e9},
          "ETH": {"mark": 10.0, "prev_day": None, "funding": -0.00002, "oi_usd": 1e9, "vol_24h": 2e9},
          "DOGE": {"mark": 0.1, "prev_day": 0.1, "funding": 0, "oi_usd": 1e8, "vol_24h": 1e8},
          "xyz:TSLA": {"mark": 400.0, "prev_day": 410.0, "funding": 0, "oi_usd": 5e7, "vol_24h": 3e8},
          "xyz:NVDA": {"mark": 180.0, "prev_day": 170.0, "funding": 0, "oi_usd": 5e7, "vol_24h": 4e8}}
    rows = macro.summarize(mk, last={"BTC": 99.0})
    coins = [r["coin"] for r in rows]
    assert coins == ["BTC", "ETH", "xyz:NVDA", "xyz:TSLA"]
    btc = rows[0]
    assert btc["chg_24h"] == 5.26 and btc["chg_since"] == 1.01 and btc["fund_apr"] == 8.8
    assert rows[1]["chg_24h"] is None and rows[1]["fund_apr"] == -17.5


def test_hl_opens_refused_when_trading_off():
    from trader.engine import Engine

    class NoPrices:
        def prices(self, *a, **k): return {}

    class HL:
        taker_fee = 0.00045
        meta = {}
        def dex_of(self, c): return ""
        def markets(self, d=""): return {}

    eng = Engine({}, NoPrices(), start_usd=500, hl=HL())
    r = eng.submit({"side": "buy", "chain": "hl", "token": "BTC", "size_usd": 10, "lev": 3})
    assert not r["ok"] and "not tradable live" in r["error"]
