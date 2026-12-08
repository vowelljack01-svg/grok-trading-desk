from desk import iq


def T(pnl_pct, mfe, size=10.0, hold=None):
    return {"pnl_pct": pnl_pct, "pnl_usd": size * pnl_pct / 100, "size_usd": size, "mfe_pct": mfe, "hold_reason": hold}


def test_parts_and_iq_range():
    d = iq.day_parts([T(-12, 0), T(15, 30), T(5, 12), T(-5, 3)], proven=3)
    assert d["n"] == 4 and d["raw"]["never_green_pct"] == 25.0 and 70 <= d["iq"] <= 150
    assert d["points"]["holds"] is None and d["points"]["knowledge"] == 30


def test_good_hold_rate():
    h_good = {"held": True, "first_hit_pct": -13.0}
    d = iq.day_parts([T(5, 10, hold=h_good), T(-20, 1, hold=h_good), T(-2, 1, hold=h_good)], proven=0)
    assert d["raw"]["good_hold_pct"] == round(2 / 3 * 100, 1)


def test_better_trading_scores_higher():
    bad = iq.day_parts([T(-12, 0)] * 6 + [T(10, 20)] * 2, proven=0)
    good = iq.day_parts([T(-12, 0)] * 2 + [T(10, 20)] * 6, proven=0)
    assert good["iq"] > bad["iq"]


def test_proven_count_reads_brain_md():
    assert iq.proven_count() >= 1


def test_build_on_desk(desk):
    out = iq.build(desk)
    assert "ready" in out and len(out["ready"]) == 4
