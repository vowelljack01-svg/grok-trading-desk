from desk import thesis, plans

TOK = {"vol_5m": 20000, "buys_5m": 300, "sells_5m": 200, "liq_usd": 20000, "mcap": 80000}


def _t():
    t = {"symbol": "X", "entry_ref": 1.0, "entry_reason": "pop"}
    thesis.open_thesis(t, TOK, {"buy_sol": 30, "buyers": 60, "x_early": {"heat": "hot", "authors": 8}})
    return t


def test_open_writes_reasons():
    t = _t()
    assert "volume" in t["thesis"]["why"] and "X talk 8" in t["thesis"]["why"]


def test_normal_dip_with_volume_and_buyers_holds():
    t = _t()
    dip = dict(TOK, liq_usd=17000, buys_5m=250, sells_5m=240)   # -30% dip, pool moved with price, buyers still there
    for m in (1, 2, 3, 4, 5):
        why, ch = thesis.read(t, dip, 0.70, m)
        assert why is None
    assert t["thesis"]["score"] >= 3


def test_dead_coin_with_sellers_breaks_after_two_reads():
    t = _t()
    dead = dict(TOK, vol_5m=2000, buys_5m=40, sells_5m=120, liq_usd=16000)
    why, _ = thesis.read(t, dead, 0.80, 2.0)
    assert why is None   # inside the scalp room: only rug exits act
    why, _ = thesis.read(t, dead, 0.80, 21.0)
    assert why is None   # one bad read is noise
    why, _ = thesis.read(t, dead, 0.78, 21.5)
    assert why and "thesis broke" in why and "story" in why


def test_green_trade_never_thesis_sold():
    t = _t()
    dead = dict(TOK, vol_5m=2000, buys_5m=40, sells_5m=120)
    for m in (1, 2, 3):
        why, _ = thesis.read(t, dead, 1.10, m)
        assert why is None   # locks/trail run green trades


def test_pool_pulled_breaks_floor():
    t = _t()
    pulled = dict(TOK, liq_usd=5000, vol_5m=1000, buys_5m=50, sells_5m=200)
    thesis.read(t, pulled, 0.9, 21)
    why, ch = thesis.read(t, pulled, 0.9, 22)
    assert why and not ch["floor"]


def test_room_does_not_end_with_brain_on():
    c = plans.conf({"plans": {"enabled": True}})
    t = _t()
    t.update(stop=0.88, plan="scalp")
    plans.give_room(t, c)
    assert not plans.end_room(t, 30.0, {"plans": {"enabled": True}})
    assert t["deep_hold"] == 1 and abs(t["stop"] - 0.60) < 1e-9
    # downgrade day -> scalp keeps the room floor, not a -12 line
    t.update(plan="day", stop=0.70)
    plans.apply(t, "scalp", c)
    assert t["deep_hold"] == 1 and abs(t["stop"] - 0.70) < 1e-9


def test_flow_and_story_alone_never_break():
    t = _t()
    quiet = dict(TOK, vol_5m=1000, buys_5m=200, sells_5m=400)   # story + flow fail, floor + crowd hold
    for m in (21, 22, 23, 24):
        why, ch = thesis.read(t, quiet, 0.85, m)
        assert why is None and ch["floor"] and ch["crowd"]


def test_floor_and_crowd_lost_breaks_even_with_volume_and_flow():
    # Grok #8 14:50Z: minute 25, red, floor + crowd gone, story + flow pass -> sell
    t = _t()
    t["thesis"]["lows"] = [1.0, 0.95, 0.80]   # lower 3-min low, not reclaimed
    tok = dict(TOK, buys_5m=60, sells_5m=60, liq_usd=8000)   # buyers gone, pool shrinking; volume still there
    why, ch = thesis.read(t, tok, 0.78, 25.0)
    assert why is None and not ch["floor"] and not ch["crowd"] and ch["story"] and ch["flow"]
    why, _ = thesis.read(t, tok, 0.77, 25.5)
    assert why and "floor" in why and "crowd" in why


def test_scan_mark_spike_cannot_arm_trail():
    # RUMORS Dec 9 (Grok #8 15:03Z): +5% then a +32% single mark then +2% -> today the trail arms at +32 and sells at +2
    from desk import strategy
    cfg = {"strategy": {"stop_pct": 12.0, "lock_grace_min": 0, "time_stop_minutes": 999}}
    pos = {"entry_ref": 1.0, "stop": 0.6, "activation_price": 1.15, "trail_pct": 10.0, "high_water": 1.0, "last_mark": 1.0}
    for px in (1.05, 1.32, 1.02):
        r, _ = strategy.check_exit(pos, px, 10.0, cfg, high_px=pos["last_mark"])
        pos["last_mark"] = px
        assert r is None
    assert abs(pos["high_water"] - 1.05) < 1e-9 and not pos.get("trail_armed")
    # a high confirmed by the next mark does count
    for px in (1.30, 1.31):
        strategy.check_exit(pos, px, 11.0, cfg, high_px=pos["last_mark"])
        pos["last_mark"] = px
    assert abs(pos["high_water"] - 1.30) < 1e-9 and pos.get("trail_armed")
