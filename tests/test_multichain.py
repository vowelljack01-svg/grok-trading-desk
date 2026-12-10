from desk import multichain as mc


def p(chain, addr, px, liq, vol1h, sym="X"):
    return {"chainId": chain, "baseToken": {"address": addr, "symbol": sym, "name": sym}, "quoteToken": {"symbol": "USDG"},
            "dexId": "uniswap", "priceUsd": str(px), "marketCap": 300000, "liquidity": {"usd": liq},
            "volume": {"h1": vol1h, "h24": vol1h * 5}, "priceChange": {"h1": 50}, "txns": {"h1": {"buys": 10, "sells": 5}},
            "pairCreatedAt": 0}


def test_best_pair_and_rank():
    bp = mc.best_pair([p("base", "a", 1, 100, 5), p("base", "a", 1.1, 5000, 9)])
    assert bp["liquidity"]["usd"] == 5000
    rows = [mc.row_of(p("base", "a", 1, 5000, 100), 0), mc.row_of(p("robinhood", "b", 1, 9000, 900), 0),
            mc.row_of(p("base", "c", 1, 5000, 50), 0)]
    r = mc.rank(rows)
    assert [c["chain"] for c in r] == ["robinhood", "base"] and r[1]["tokens"] == 2 and r[1]["top"][0]["token"] == "a"


def test_follow_grades_after_window():
    cfg = dict(mc.DEFAULTS, follow_h=1.0)
    f = {}
    mc.update_follow(f, [mc.row_of(p("base", "a", 1.0, 5000, 100), 0)], 0, cfg)
    mc.update_follow(f, [mc.row_of(p("base", "a", 3.0, 5000, 100), 0)], 1800, cfg)
    done = mc.update_follow(f, [mc.row_of(p("base", "a", 0.05, 100, 1), 0)], 3600, cfg)
    assert done[0]["max_x"] == 3.0 and done[0]["rugged"] and not f


class FakeAPI:
    def __init__(self, positions=()):
        self.positions, self.orders = list(positions), []

    def status(self):
        return {"positions": self.positions}

    def submit(self, o):
        self.orders.append(o)
        return {"ok": True}


def good(chain="base", addr="0xabc", **kw):
    r = {"chain": chain, "token": addr, "symbol": "GOOD", "name": "Good", "liq": 30000, "vol_1h": 80000, "buys_1h": 300,
         "sells_1h": 150, "chg_1h": 60.0, "age_h": 1.0, "mcap": 300000}
    r.update(kw)
    return r


def test_paper_pick_rule_and_submit():
    from desk import copycat
    copycat.reset()
    m = mc.MultiChain(desk=None)
    m.hp_check = lambda chain, tok: (tok != "0xbad", {"buy_tax": 0, "sell_tax": 1})
    api = FakeAPI()
    rows = [good(), good(addr="0xdef", liq=1000), good(chain="elysium", addr="0x1"), good(chain="ethereum", addr="0x2", sells_1h=290)]
    assert m.paper_trade(rows, api=api) == ["0xabc"]
    o = api.orders[0]
    assert o["chain"] == "base" and o["tag"].startswith("mc_runner;") and o["exits"]["sl_pct"] == 15
    api2 = FakeAPI(positions=[{"chain": "base", "token": "0xABC", "source": "brain:mc_runner"}])
    assert m.paper_trade([good()], api=api2) == []          # already held
    assert mc.paper_pick(good(chg_1h=900), mc.PAPER) == "1h move"


def test_honeypot_and_tax_skip_and_copy_setup():
    from desk import copycat
    copycat.reset()
    m = mc.MultiChain(desk=None)
    m.hp_check = lambda chain, tok: (tok != "0xbad", {"buy_tax": 0, "sell_tax": 30 if tok == "0xtax" else 0})
    api = FakeAPI()
    assert m.paper_trade([good(addr="0xbad"), good(addr="0xtax", symbol="TAX", name="Tax"), good(addr="0xok", symbol="OK", name="Ok")], api=api) == ["0xok"]

    class W:
        calls = []
        def watch(self, a, l, u, lev):
            self.calls.append((a, u, lev))
            return {"ok": True}
    w = W()
    m.copy_setup(api=w)
    assert w.calls == []                     # HL copy off by default (US geo-block, Jack Dec 8)
    m.cfg["copy_on"] = True
    m.copy_setup(api=w)
    m.copy_setup(api=w)
    assert len(w.calls) == 3 and w.calls[0][1:] == (10.0, 5.0)


def test_arb_is_rug_checked_by_goplus_and_unknown_chains_never_trade(monkeypatch):
    # NO RUGS (Jack Dec 9 8:14 PM CT): Arbitrum used to trade "unchecked"
    from desk import copycat
    copycat.reset()
    assert mc.honeypot("zzz", "0x1") == (False, {"unchecked": True})
    ok_d = {"result": {"0xarb": {"is_honeypot": "0", "sell_tax": "0.02", "buy_tax": "0"}}}
    bad_d = {"result": {"0xarb": {"is_honeypot": "0", "cannot_sell_all": "1", "sell_tax": "0"}}}
    assert mc.goplus_verdict(ok_d, "0xARB")[0] is True
    assert mc.goplus_verdict(bad_d, "0xarb") == (False, {"goplus": "ok", "flags": ["cannot_sell_all"], "buy_tax": 0.0, "sell_tax": 0.0})
    assert mc.goplus_verdict({"result": {}}, "0xarb")[0] is False
    assert mc.goplus_verdict({"result": {"0xarb": {"sell_tax": "0.25"}}}, "0xarb")[0] is False
    monkeypatch.setattr(mc, "goplus", lambda chain, token, timeout=10: mc.goplus_verdict(ok_d, token))
    m = mc.MultiChain(desk=None)
    api = FakeAPI()
    assert m.paper_trade([good(chain="arbitrum", addr="0xarb")], api=api) == ["0xarb"]
    assert api.orders[0]["tag"] == "mc_runner;tax=2;hp=goplus"
    assert mc.CHAIN_MAP["polygon"] == "polygon" and mc.CHAIN_MAP["avalanche"] == "avax"


def test_gecko_feed_meme_filter_and_micro_buy_guard():
    from desk import multichain as mc
    d = {"data": [{"relationships": {"base_token": {"data": {"id": "base_0xabc"}}}},
                  {"relationships": {"base_token": {"data": {"id": "eth_0xdef"}}}}]}
    assert mc.gecko_tokens(d, "base") == ["0xabc"]
    assert mc.not_a_meme("NVDAc") and mc.not_a_meme("USDC") and not mc.not_a_meme("noice") and not mc.not_a_meme("ALM")
    cfg = dict(mc.PAPER)
    row = {"chain": "base", "symbol": "NOICE", "liq": 50_000, "vol_1h": 30_000, "buys_1h": 300, "sells_1h": 100,
           "chg_1h": 40.0, "age_h": 2.0, "mcap": 700_000}
    assert mc.paper_pick(row, cfg) is None
    assert "micro-buy" in mc.paper_pick({**row, "buys_1h": 2835, "sells_1h": 889}, cfg)   # ~$8/trade
    assert "tokenized" in mc.paper_pick({**row, "symbol": "MSTRc"}, cfg)


def test_gecko_rotation_paced(monkeypatch):
    from desk import multichain as mc, data
    calls, sleeps = [], []
    monkeypatch.setattr(data, "get_json", lambda url, **kw: calls.append(url) or {"data": []})
    m = mc.MultiChain(None, {})
    m.sleep = sleeps.append
    toks = {}
    m.gecko_fetch(toks)
    m.gecko_fetch(toks)
    assert len(calls) == 4 and sleeps == [6.0, 6.0]
    assert "/base/trending_pools" in calls[0] and "/base/new_pools" in calls[1] and "/bsc/trending_pools" in calls[2]
