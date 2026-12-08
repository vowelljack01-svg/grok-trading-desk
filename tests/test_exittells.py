from desk import exittells


def test_two_tells_record_first2():
    t = {}
    f1 = [(100 + i, True, 1.0, f"w{i}") for i in range(10)]          # 10 buys, 10 SOL
    exittells.on_high(t, f1, 10.0, now=110, watch={"a": [0, 0.0, 10.0]})
    f2 = [(200 + i, True, 0.5, f"x{i}") for i in range(10)]          # same count, half size, less SOL, holders sold 20%
    exittells.on_high(t, f2, 20.0, now=210, watch={"a": [1, 2.0, 10.0]})
    et = t["exit_tells"]
    assert set(et["first2_tells"]) == {"holders_selling", "size_shrinking", "high_on_less_flow"}
    assert et["first2_pct"] == 20.0


def test_throttle_and_no_flow():
    t = {}
    exittells.on_high(t, [], 5.0, now=100)
    assert "exit_tells" not in t
    f = [(100, True, 1.0, "w")]
    exittells.on_high(t, f, 5.0, now=100)
    exittells.on_high(t, f, 6.0, now=105)
    assert len(t["exit_tells"]["peaks"]) == 1
