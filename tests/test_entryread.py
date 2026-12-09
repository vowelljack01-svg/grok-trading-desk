"""Entry read (Dec 9, Jack: 'these percentages are killing us'): judgment entry, no fixed dip % or timer."""
from desk import entryread


def _w(px=1.0):
    w = {"ref": px, "high": px, "low": px, "last": px}
    entryread.start(w, {"vol_5m": 10000})
    return w


def _look(w, px, b, s, vol=10000, mins=1.0):
    w["high"], w["low"] = max(w["high"], px), min(w["low"], px)
    return entryread.read(w, {"price_usd": px, "buys_5m": b, "sells_5m": s, "vol_5m": vol, "mcap": 500000}, {}, mins)


def test_small_pullback_with_floor_and_buyers_buys():
    w = _w()
    _look(w, 1.10, 300, 100)                 # pumps
    _look(w, 1.04, 150, 200)                 # 5% pullback, sellers
    assert _look(w, 1.05, 180, 170)[0] is None
    assert _look(w, 1.05, 200, 150)[0] is None   # floor needs a couple of reads above the low
    v, why = _look(w, 1.07, 250, 120)        # floor held, turning up, buyers back, sellers fading
    assert v == "buy" and "floor held" in why


def test_falling_no_floor_never_buys():
    w = _w()
    _look(w, 1.10, 300, 100)
    for px in (1.05, 1.00, 0.96, 0.93):
        assert _look(w, px, 100, 300)[0] is None


def test_story_dies_drops_watch_not_a_clock():
    w = _w()
    _look(w, 1.10, 300, 100, mins=50)        # 50 min in: still watching (no 15-min timer)
    assert _look(w, 0.95, 20, 30, vol=1000, mins=51)[0] == "drop"


def test_starter_needs_heavy_crowd_on_a_graduated_coin():
    f = {"stage": "graduated", "buys_5m": 900, "sells_5m": 190, "liq": 26000}
    assert entryread.strong_crowd(f, {})
    assert not entryread.strong_crowd({**f, "sells_5m": 600}, {})
    assert not entryread.strong_crowd({**f, "stage": "bonding_curve"}, {})
