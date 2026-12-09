from desk.cbtrend import CBTrend, parse_app, parse_ex, SOURCES, EX_STATS
from desk import plans

MINT = "26fF1MMy3w1m2VniEcGDX1W9a2bUG412LsSWgERQpump"
APP = {"data": [{"symbol": "SHIT", "name": "Shitcoin", "latest_price": {"percent_change": {"day": 0.42}},
                 "networks": [{"name": "solana", "contract_address": MINT}]}, {"symbol": "DOGE", "name": "Dogecoin"}]}
EX = {"PEPE-USD": {"stats_24hour": {"open": "1", "last": "1.5", "volume": "1000"}},
      "BTC-USD": {"stats_24hour": {"open": "100", "last": "101", "volume": "5"}}, "X-EUR": {"stats_24hour": {"open": "1", "last": "9"}}}


def test_parse():
    r = parse_app(APP)
    assert r[0]["symbol"] == "SHIT" and r[0]["change_day"] == 42.0 and MINT in r[0]["addrs"]
    e = parse_ex(EX)
    assert e[0]["symbol"] == "PEPE" and e[0]["change_day"] == 50.0 and len(e) == 2


def test_poll_hit_and_score():
    def get(u):
        if u == EX_STATS:
            return EX
        if u == SOURCES[1][1]:
            raise OSError("403")
        return APP
    cb = CBTrend(cfg={}, get=get)
    cb.poll()
    assert cb.status["app_gainers"].startswith("fail") and cb.status["app_trending"] == "ok 2"
    assert cb.hit(MINT, "X") == {"match": "mint", "lists": ["app_trending"]}
    assert cb.hit("other", "pepe")["match"] == "symbol"
    assert cb.hit("other", "ZZZ") is None
    tok = {"mcap": 100000, "liq_usd": 25000}
    a = plans.score(tok, {"cb_trend": {"match": "mint"}})["score"]
    b = plans.score(tok, {"cb_trend": {"match": "symbol"}})["score"]
    assert a == b + 5
