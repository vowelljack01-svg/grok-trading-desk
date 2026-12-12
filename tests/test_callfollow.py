import json
import logging

from desk import callfollow as cf


def _tok(px, m="M1pump", **kw):
    return dict({"mint": m, "symbol": "M1", "price_usd": px, "mcap": 10000, "stage": "bonding_curve", "pair_age_min": 5}, **kw)


def test_missed_runner_is_a_big_miss_with_the_gate_that_held_it():
    f = cf.CallFollow(follow_s=100)
    f.called(_tok(1.0), {"signal": "scan", "call_score": 60}, now=0)
    f.fate("M1pump", "rug_screen")
    f.event("AI_LOW_CONVICTION", {"mint": "M1pump", "value": 45, "reason": "no setup"})
    f.tick({"M1pump": _tok(2.5)}, now=50)
    f.tick({"M1pump": _tok(1.2)}, now=90)
    out = f.finish([], now=101)
    assert len(out) == 1
    g = out[0]
    assert g["verdict"] == "big_miss" and g["peak_pct"] == 150.0 and g["end_pct"] == 20.0
    assert g["fate"] == "AI_LOW_CONVICTION" and g["fates"]["rug_screen"] == 1 and g["ai"]["value"] == 45
    assert f.day["verdicts"] == {"big_miss": 1}


def test_bad_buy_and_sold_early():
    f = cf.CallFollow(follow_s=100)
    f.called(_tok(1.0), now=0)
    f.event("AI_OPEN", {"mint": "M1pump", "value": 55, "why": "floor"})
    f.event("AI_CLOSE", {"mint": "M1pump", "exit_px": 1.1, "pnl_pct": 10.0, "exit_reason": "judge"})
    f.tick({"M1pump": _tok(2.4)}, now=10)
    assert f.finish([], now=101)[0]["verdict"] == "sold_early"
    f.called(_tok(1.0, m="R2pump"), now=200)
    f.event("AI_OPEN", {"mint": "R2pump"})
    f.event("AI_CLOSE", {"mint": "R2pump", "exit_px": 0.5, "pnl_pct": -50.0, "rug": True})
    g = f.finish([], now=301)[0]
    assert g["verdict"] == "bad_buy" and g["pnl_pct"] == -99.0


def test_dodged_and_lookup_for_coins_off_the_scan():
    f = cf.CallFollow(follow_s=100)
    f.called(_tok(1.0), now=0)
    asked = []
    f.tick({}, lookup=lambda ms: asked.extend(ms) or {"M1pump": _tok(0.3)}, now=10)
    assert asked == ["M1pump"]
    assert f.finish([], now=101)[0]["verdict"] == "dodged"


def test_event_tap_reads_ai_log_lines():
    f = cf.CallFollow(follow_s=100)
    f.called(_tok(1.0), now=0)
    lg = logging.getLogger("desk.test_tap")
    lg.setLevel(logging.INFO)
    tap = cf.EventTap(f)
    lg.addHandler(tap)
    try:
        lg.info("AI_SKIP %s", json.dumps({"mint": "M1pump", "value": 30, "reason": "ring"}))
    finally:
        lg.removeHandler(tap)
    assert f.recs["M1pump"]["ai"]["action"] == "skip" and f.recs["M1pump"]["fate"] == "AI_SKIP"


def test_never_priced_call_is_unseen_not_dodged():
    f = cf.CallFollow(follow_s=100)
    f.called(_tok(1.0), now=0)
    g = f.finish([], now=101)[0]
    assert g["verdict"] == "unseen" and g["n_px"] == 0


def test_record_from_before_n_px_keeps_its_real_verdict():
    f = cf.CallFollow(follow_s=100)
    f.recs["OLDpump"] = {"mint": "OLDpump", "symbol": "OLD", "t0": 0, "px0": 1.0, "hi": 150.0, "hi_min": 5, "lo": 0.0,
                         "last": 20.0, "last_t": 50, "fates": {}, "fate": None, "ai": None, "bought": False, "calls": 1}
    assert f.finish([], now=101)[0]["verdict"] == "big_miss"


def test_after_exit_snapshots_at_5_15_30_min():
    # Jack Dec 10 6:20 PM CT "Are we not holding long enough?": price vs our exit at 5/15/30 min, with best/worst by then
    f = cf.CallFollow(follow_s=3600)
    f.called(_tok(1.0), now=0)
    f.event("AI_OPEN", {"mint": "M1pump"})
    f.event("AI_CLOSE", {"mint": "M1pump", "exit_px": 1.0, "pnl_pct": -10.0, "exit_reason": "cut"})
    f.recs["M1pump"]["exit_t"] = 0
    f.tick({"M1pump": _tok(1.3)}, now=120)
    f.tick({"M1pump": _tok(0.9)}, now=310)
    f.tick({"M1pump": _tok(0.5)}, now=910)
    f.tick({"M1pump": _tok(0.6)}, now=1810)
    ax = f.finish([], now=3601)[0]["after_exit"]
    assert ax["5"] == {"at": -10.0, "hi": 30.0, "lo": -10.0}
    assert ax["15"] == {"at": -50.0, "hi": 30.0, "lo": -50.0} and ax["30"]["at"] == -40.0


def _sold(follow_s=7200, t_exit=1000):
    f = cf.CallFollow(follow_s=follow_s)
    f.called(_tok(1.0), now=0)
    f.event("AI_OPEN", {"mint": "M1pump"})
    f.event("AI_CLOSE", {"id": "AI-M1-1", "mint": "M1pump", "exit_px": 1.0, "pnl_pct": -10.0, "exit_reason": "cut"})
    f.recs["M1pump"]["exit_t"] = t_exit
    return f


def test_exit_review_only_counts_prices_inside_the_30_min_window():
    """ChatGPT P1 7654452560: the only price 45 min after the sell was booked as the 30-min review (+50%)."""
    f = _sold()
    f.tick({"M1pump": _tok(1.5)}, now=3700)                 # missed the first 30 min, rally later
    assert not f.exit_reviews
    f = _sold()
    for t, px in ((1060, 1.0), (1200, 1.1)):                 # sparse early points, then a long gap past the window
        f.tick({"M1pump": _tok(px)}, now=t)
    f.tick({"M1pump": _tok(3.0)}, now=2900)
    assert not f.exit_reviews                                 # no coverage after minute 20 -> unknown, no lesson
    f = _sold()                                               # fully observed window
    for t, px in ((1060, 1.0), (1300, 1.4), (1700, 1.6), (2300, 1.3), (2700, 1.2)):
        f.tick({"M1pump": _tok(px)}, now=t)
    f.tick({"M1pump": _tok(5.0)}, now=2900)                  # after the window: never folded in
    assert len(f.exit_reviews) == 1
    rv = f.exit_reviews[0]
    assert rv["id"] == "AI-M1-1" and rv["hi"] == 60.0 and rv["at30"] == 20.0 and rv["n"] == 5
    f = _sold(follow_s=1500, t_exit=1000)                    # sell near the follow lifetime: window never completes
    for t, px in ((1060, 1.0), (1300, 1.4)):
        f.tick({"M1pump": _tok(px)}, now=t)
    f.finish([], now=1600)
    assert not f.exit_reviews
