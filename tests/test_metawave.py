"""Strong meta comeback (Jack Dec 8, 401K9): hot theme + holds above post-migration low + growing pool + buyers lead."""
from desk import metawave
from desk.metawave import MetaWave, words


def tk(mint, sym, name="", px=1.0, liq=10000.0, b=400, s=300, stage="graduated", age=60.0):
    return {"mint": mint, "symbol": sym, "name": name, "price_usd": px, "liq_usd": liq, "buys_1h": b, "sells_1h": s,
            "stage": stage, "pair_age_min": age}


def test_words_and_hot_theme():
    assert "401k" in words({"symbol": "401K9", "name": "401k Dog"})
    mw = MetaWave(None)
    mw.observe({"a": tk("a", "401K9"), "b": tk("b", "401k", "Retirement"), "c": tk("c", "RETIRE", "My 401k")}, now=1000)
    assert "401k" in mw.hot(tk("a", "401K9"))
    assert mw.hot(tk("z", "BWICK", "Beyond The Wick")) == []


def test_401k9_path_signals_once_and_scales_small_pool():
    mw = MetaWave(None)
    others = {"b": tk("b", "401k", stage="bonding_curve"), "c": tk("c", "RETIRE", "401k fund", stage="bonding_curve")}
    t0 = 1_000_000 * 300   # bucket aligned
    # post-migration dump to the low, then 5-min lows stepping up on a growing pool (401K9 20:00-20:30Z)
    path = [(0, 9.1, 6300), (300, 10.2, 6800), (600, 12.3, 7600), (900, 14.3, 8300), (1200, 14.6, 8900), (1500, 18.3, 9200)]
    sigs = []
    for dt, px, liq in path:
        toks = {**others, "k": tk("k", "401K9", px=px, liq=liq, b=414, s=332)}
        sigs += mw.scan(toks, now=t0 + dt + 1)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["mint"] == "k" and "401k" in s["themes"] and s["off_low_x"] >= 1.15 and s["liq_x"] >= 1.3
    assert s["size_mult"] == round(3.0 * 0.67, 2)   # pool under $15k: smaller, not vetoed
    assert "[meta comeback]" in metawave.note(s)


def test_no_signal_when_pool_not_growing_or_sellers_lead():
    for liq_end, b, s in ((6400, 414, 332), (9200, 300, 332)):
        mw = MetaWave(None)
        others = {"b": tk("b", "401k"), "c": tk("c", "RETIRE", "401k fund")}
        t0 = 1_000_000 * 300
        out = []
        for i, px in enumerate((9.1, 10.2, 12.3, 14.3, 14.6, 18.3)):
            liq = 6300 + (liq_end - 6300) * i / 5
            out += mw.scan({**others, "k": tk("k", "401K9", px=px, liq=liq, b=b, s=s)}, now=t0 + i * 300 + 1)
        assert out == []


def test_lookup_keeps_watching_after_coin_leaves_universe():
    mw = MetaWave(None)
    others = {"b": tk("b", "401k"), "c": tk("c", "RETIRE", "401k fund")}
    t0 = 1_000_000 * 300
    mw.scan({**others, "k": tk("k", "401K9", px=9.1, liq=6300)}, now=t0 + 1)
    calls = []
    path = iter([(10.2, 6800), (12.3, 7600), (14.3, 8300), (14.6, 8900), (18.3, 9200)])

    def lookup(ms):
        calls.append(list(ms))
        px, liq = next(path)
        return {"k": tk("k", "401K9", px=px, liq=liq, b=414, s=332)}
    out = []
    for i in range(1, 6):
        out += mw.scan(others, lookup=lookup, now=t0 + i * 300 + 1)
    assert calls and "k" in calls[0] and len(out) == 1


def _buy(desk, **kw):
    from tests.conftest import MINT, tok
    desk.cfg["risk"]["per_coin_cap_pct"] = 60   # room above the normal target so the multiplier is visible
    desk.cfg["risk"]["per_trade_pct_of_equity"] = 5
    desk.md.toks = {}
    desk.md.discover = lambda ucfg, extra=(): ([], {}, [])
    desk.queue_manual_buy(MINT, kw.pop("note", "desk call"), **kw)
    desk.md.toks = {MINT: tok(c5=-1.0, c1h=-5.0)}
    desk.scan_cycle()
    opens = list(desk.book.open.values())
    assert len(opens) == 1
    return opens[0]


def test_plain_desk_call_size(desk):
    eq = desk.book.equity()
    t = _buy(desk)
    assert t.get("trade_style") != "core_hold" and t["size_usd"] <= eq * 0.05 * 2


def test_meta_comeback_buy_is_bigger_and_held_as_core(desk):
    eq = desk.book.equity()
    t = _buy(desk, note="[meta comeback] test", size_mult=3.0, style="meta_comeback")
    assert t["trade_style"] == "core_hold" and t["size_usd"] > eq * 0.05 * 2
    assert "meta comeback" in str(t.get("entry_reason") or "")


def test_generic_words_are_not_themes():
    from desk.metawave import words
    assert "buy" not in words({"symbol": "NOTHING", "name": "Buy nothing"})
    assert "money" not in words({"symbol": "MIM", "name": "Make it money"})
    assert "401k" in words({"symbol": "401K9", "name": "401k"})


def test_meta_comeback_x_size_dropped_on_a_scalp_plan(desk):
    # UPDOG (Dec 9 12:20Z): meta comeback re-buy sized 3x but its plan was capped to scalp -> -18% in 80 s on 3x size
    eq = desk.book.equity()
    desk.cfg["plans"] = {"enabled": True}
    t = _buy(desk, note="[meta comeback] test", size_mult=3.0, style="meta_comeback")
    assert t["plan"] == "scalp" and t["size_usd"] <= eq * 0.05 * 2   # normal desk-call size, not 3x
    assert "x size dropped" in str((t.get("entry_tape") or {}).get("size_note"))
    assert t["room"] == 1 and t["deep_hold"] == 1 and t["stop"] < t["entry_ref"] * 0.7   # scalp room: rug exits only, wide floor


def test_desk_calls_follow_the_rebuy_wait(desk):
    # desk calls are the bot's own idea: they wait 60 min after selling a coin like any buy. Jack's Telegram paste skips it.
    from tests.conftest import MINT, tok
    desk.cfg["rebuy_wait"] = {"minutes": 60}
    t = _buy(desk, note="[meta comeback] test")
    with desk.book.lock:
        desk.executor.close(desk.book.open[t["id"]], t["entry_ref"], "test close")
    assert not desk.book.open
    desk.queue_manual_buy(MINT, "[meta comeback] again")
    desk.md.toks = {MINT: tok(c5=-1.0, c1h=-5.0)}
    desk.scan_cycle()
    assert not desk.book.open
    desk.queue_manual_buy(MINT)   # Jack's own paste
    desk.scan_cycle()
    assert len(desk.book.open) == 1
