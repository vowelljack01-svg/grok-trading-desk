from desk import data


GECKO = {"data": [{"type": "token", "attributes": {"address": "Abcpump", "symbol": "ABC", "name": "Abc"},
                   "relationships": {"top_pools": {"data": [{"id": "solana_P1", "type": "pool"}]}}}],
         "included": [{"id": "solana_P1", "type": "pool", "attributes": {
             "address": "P1", "name": "ABC / SOL", "base_token_price_usd": "0.0012", "market_cap_usd": "120000",
             "fdv_usd": "120000", "reserve_in_usd": "30000", "pool_created_at": "2026-12-09T20:00:00Z",
             "volume_usd": {"m5": "5000", "h1": "40000", "h24": "90000"},
             "price_change_percentage": {"m5": "3.1", "h1": "20", "h24": "50"},
             "transactions": {"m5": {"buys": 50, "sells": 30}, "h1": {"buys": 400, "sells": 300}}},
             "relationships": {"dex": {"data": {"id": "pumpswap"}}}}]}


def test_gecko_fallback_when_dexscreener_fails(monkeypatch):
    data._PAIR_CACHE.clear()

    def fake(url, **kw):
        if "dexscreener" in url:
            raise TimeoutError("timed out")
        return GECKO
    monkeypatch.setattr(data, "get_json", fake)
    out = data.lookup(["Abcpump"])
    t = out["Abcpump"]
    assert t["stage"] == "graduated" and t["price_usd"] == 0.0012 and t["liq_usd"] == 30000
    assert t["buys_5m"] == 50 and t["vol_1h"] == 40000 and t["chg_1h"] == 20 and t["pair_age_min"] is not None
