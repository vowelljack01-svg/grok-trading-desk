import time
from desk import holdreason

T = {"entry_ref": 1.0, "fill_price": 1.0, "entry_vol_5m": 30000.0, "liq_at_entry": 30000.0, "entry_chg_1h": 160.0}
GOOD = {"buys_5m": 500, "sells_5m": 400, "vol_5m": 25000.0, "liq_usd": 31000.0}


def test_dip_with_evidence_is_held():
    t = dict(T)
    now = time.time()
    flow = [(now - 5, True, 3.0, "a"), (now - 6, False, 2.0, "b")]
    hold, note = holdreason.decide(t, GOOD, 0.87, flow, {}, now=now)
    assert hold and t["hold_reason"]["held"] and t["hold_reason"]["first_hit_pct"] == -13.0 and "5/5" in note


def test_dump_breaks_the_hold():
    t = dict(T)
    now = time.time()
    holdreason.decide(t, GOOD, 0.87, [(now - 5, True, 3.0, "a")], {}, now=now)
    dump = [(now - 2, False, 20.0, "s"), (now - 3, True, 1.0, "b")]
    hold, note = holdreason.decide(t, {**GOOD, "sells_5m": 900}, 0.85, dump, {}, now=now)
    assert not hold and t["hold_reason"]["broke"] and "flow" in note


def test_floor_always_sells():
    t = dict(T)
    hold, note = holdreason.decide(t, GOOD, 0.74, None, {}, now=time.time())
    assert not hold and "floor" in note


def test_weak_coin_sells_at_stop():
    t = {**T, "entry_chg_1h": 20.0}
    hold, _ = holdreason.decide(t, {**GOOD, "buys_5m": 100, "vol_5m": 5000.0}, 0.87, None, {}, now=time.time())
    assert not hold


def test_shadow_mode_records_but_sells():
    t = dict(T)
    hold, _ = holdreason.decide(t, GOOD, 0.87, None, {"hold_reason": {"mode": "shadow"}}, now=time.time())
    assert not hold and t["hold_reason"]["would_hold"] and t["hold_reason"]["shadow"]


def test_mark_cycle_holds_runner_dip_then_floor_sells(desk):
    from conftest import tok, MINT
    from test_desk import open_trade
    t = open_trade(desk)
    t["entry_chg_1h"] = 160.0
    desk.md.toks[MINT] = tok(t["fill_price"] * 0.86)           # -14%: under the -12% stop, evidence intact
    assert not desk.mark_cycle() and t["id"] in desk.book.open
    assert desk.book.open[t["id"]]["hold_reason"]["held"]
    desk.md.toks[MINT] = tok(t["fill_price"] * 0.72)           # -28%: floor
    c = desk.mark_cycle()[0]
    assert c["exit_reason"].startswith("hold broke") and "floor" in c["exit_reason"] and c["hold_reason"]["first_hit_pct"] < -12


def test_small_coin_heavy_dip_volume_never_held():
    t = dict(T)
    hold, note = holdreason.decide(t, {**GOOD, "mcap": 120000.0, "vol_5m": 6000.0}, 0.87, None, {}, now=time.time())
    assert not hold and "dump" in note


def test_stream_features_track_top_buyers_selling():
    from desk import clock
    t = {**T, "opened_at": clock.iso(), "entry_tape": {"top_buyers": ["whale", "b2"]}}
    now = time.time() + 5
    flow = [(now - 3, False, 9.0, "whale"), (now - 4, True, 1.0, "new1"), (now - 5, True, 0.5, "new2")]
    holdreason.decide(t, GOOD, 0.87, flow, {}, now=now)
    st = t["hold_reason"]["first_stream"]
    assert st["top_buyers_sold"] == 1 and st["max_sell"] == 9.0 and st["buyers"] == 2 and st["sellers"] == 1


def test_dump_veto_is_logged_for_grading():
    t = dict(T)
    now = time.time()
    tk = {**GOOD, "mcap": 120000.0, "vol_5m": 25000.0}           # all 5 reasons, but 21% of mcap traded on a small coin
    hold, note = holdreason.decide(t, tk, 0.87, [(now - 5, True, 3.0, "a")], {}, now=now)
    assert not hold and t["hold_reason"]["vetoed"] == "dump"


def test_no_runner_no_hold():
    t = {**T, "entry_chg_1h": 30.0}
    now = time.time()
    hold, note = holdreason.decide(t, GOOD, 0.87, [(now - 5, True, 3.0, "a")], {}, now=now)
    assert not hold and "needs runner" in note


def test_dip_buyers_after_first_hit():
    from desk import clock
    t = {**T, "opened_at": clock.iso()}
    now = time.time() + 5
    holdreason.decide(t, GOOD, 0.87, [(now - 5, True, 3.0, "a")], {}, now=now)
    flow = [(now - 5, True, 3.0, "a"), (now + 10, True, 2.0, "dipper"), (now + 12, True, 1.0, "dipper2")]
    holdreason.decide(t, GOOD, 0.86, flow, {}, now=now + 15, sol_usd=200.0)
    st = t["hold_reason"]["last_stream"]
    assert st["dip_buyers_after"] == 2 and st["dip_buy_sol_after"] == 3.0


def test_full_trade_key_holder_counter():
    t = dict(T)
    now = time.time()
    watch = {"whale": [2, 14.0], "b2": [0, 0.0]}
    holdreason.decide(t, GOOD, 0.87, [(now - 5, False, 7.0, "x")], {}, now=now, watch=watch, liq_sol=70.0)
    st = t["hold_reason"]["first_stream"]
    assert st["top_sold_full"] == 1 and st["top_sold_sol"] == 14.0 and st["max_sell_pct_pool"] == 10.0


def test_ledger_counts_watched_sells_beyond_flow_window():
    from desk.smartmoney import Ledger, DEFAULTS
    led = Ledger(dict(DEFAULTS))
    st = led.mint("M", 1.0)
    st["watch"] = {"whale": [0, 0.0]}
    led.on_trade({"mint": "M", "user": "whale", "buy": False, "sol": 5.0, "tok": 1, "ts": 2.0, "px": 1e-6})
    for i in range(300):   # flow deque (150) rolls over; the counter keeps it
        led.on_trade({"mint": "M", "user": f"u{i}", "buy": True, "sol": 0.1, "tok": 1, "ts": 3.0 + i, "px": 1e-6})
    assert st["watch"]["whale"] == [1, 5.0] and all(x[3] != "whale" for x in st["flow"])


def test_top_sold_frac_trim_vs_exit():
    t = dict(T)
    now = time.time()
    watch = {"whale": [1, 2.0, 20.0], "gone": [1, 9.0, 10.0]}   # whale trimmed 10%, "gone" sold 90%
    holdreason.decide(t, GOOD, 0.87, [(now - 5, True, 1.0, "x")], {}, now=now, watch=watch)
    st = t["hold_reason"]["first_stream"]
    assert st["top_sold_frac"] == round(11.0 / 30.0, 3) and st["top_exited"] == 1


def test_crowd_ratio_logged():
    t = dict(T)
    now = time.time()
    crowd = [now - 100, now - 200, now - 700, now - 800, now - 900, now - 1000]
    holdreason.decide(t, GOOD, 0.87, [(now - 5, True, 1.0, "x")], {}, now=now, crowd=crowd)
    st = t["hold_reason"]["first_stream"]
    assert st["new_buyers_10m"] == 2 and st["new_buyers_prev_10m"] == 4 and st["crowd_ratio"] == 0.5


def test_ledger_tracks_new_buyers_on_watched_mint():
    from desk.smartmoney import Ledger, DEFAULTS
    led = Ledger(dict(DEFAULTS))
    st = led.mint("M", 1.0)
    st["watch"] = {}
    for i, w in enumerate(["a", "b", "a", "c"]):
        led.on_trade({"mint": "M", "user": w, "buy": True, "sol": 0.1, "tok": 1, "ts": 10.0 + i, "px": 1e-6})
    assert list(st["crowd"]["new"]) == [10.0, 11.0, 13.0]
