from datetime import datetime, timezone

from desk import prerun


def _rows(mint, prices, t0=1765300000, step=120, **kw):
    out = []
    for i, p in enumerate(prices):
        ts = datetime.fromtimestamp(t0 + i * step, tz=timezone.utc).isoformat()
        out.append(dict({"mint": mint, "symbol": mint.upper(), "ts": ts, "stage": "graduated", "price": p, "mcap": 50000 * p,
                         "liq": 10000, "vol_5m": 1000, "vol_1h": 6000, "chg_5m": 0, "chg_1h": 0, "buys_5m": 30,
                         "sells_5m": 20, "pair_age_min": 30 + i * 2}, **kw))
    return out


def test_labels_a_300pct_run_and_its_start():
    base = [1.0] * 100 + [1.2, 1.8, 2.6, 4.5, 5.0] + [4.8] * 70
    flat = [1.0] * 175
    rows = sorted(_rows("run", base) + _rows("flat", flat, t0=1765300001), key=lambda r: r["ts"])
    coins, sym = prerun.reads(iter(rows))
    assert len(coins["run"]) == 175
    reads, runners = prerun.study(coins, sym=sym)
    assert [r["symbol"] for r in runners] == ["RUN"]
    assert runners[0]["o"]["x4"] and runners[0]["30m_before"] is not None
    assert any(r["o"]["x4"] for r in reads) and not all(r["o"]["x4"] for r in reads)
    split = reads[len(reads) // 2]["t"]
    tabs = prerun.tables(reads, split)
    assert "chg1h" in tabs and "stage" in tabs
    c = prerun.combos(reads, split)
    assert c["all"]["H1"]["n"] + c["all"]["H2"]["n"] == len(reads)


def test_reads_downsample_and_mcap_floor():
    rows = _rows("a", [1.0] * 10, step=30) + _rows("tiny", [0.01] * 10, t0=1765300005)
    rows.sort(key=lambda r: r["ts"])
    coins, _ = prerun.reads(iter(rows), step_s=120)
    assert len(coins["a"]) == 3 and "tiny" not in coins
    assert coins["a"][0]["px"] == 1.0 and coins["a"][0].get("stage") == "graduated"


def test_sim_exits():
    from desk.prerun import R, sim
    def path(ps):
        return [R((i * 120.0, p, None, None, None, None, None, None, None, None, None, None, "")) for i, p in enumerate(ps)]
    assert abs(sim(path([1.0, 0.8, 1.5]), 0, cost=2.0) + 22.0) < 1e-9                # cut at the read that crossed -15 (gap counts)
    assert abs(sim(path([1.0, 1.2, 2.0, 1.6]), 0, cost=2.0) - (0.5 * 15 + 0.5 * 60 - 2)) < 1e-9  # half at +20, trail from 2.0 -> 1.7 floor hit at 1.6
    assert abs(sim(path([1.0, 1.05]), 0, cost=2.0) - 3.0) < 1e-9   # still open at the end
    assert sim(path([1.0, 1.05]), 0, cost=0.0, end_t=99999.0) == -99.0   # vanished from the scan long before the end
    # wide trail after +100%: the -20% dip at 2.4 holds under a 30% trail and the runner goes on to 4.0
    pth = path([1.0, 1.2, 3.0, 2.4, 4.0, 3.5])
    assert abs(sim(pth, 0, cost=0.0) - 77.5) < 1e-9 and abs(sim(pth, 0, cost=0.0, wide_after=100.0) - 132.5) < 1e-9


def test_robust_views():
    from desk.prerun import robust
    r = robust([-20.0] * 98 + [10.0, 5000.0])
    assert r["ev_cap300"] < 0 < sum([-20.0] * 98 + [10.0, 5000.0]) / 100 and r["ev_median"] == -20.0 and r["win_pct"] == 2.0


def test_x_table_buckets_young_curve_reads():
    from desk import prerun
    rows = [{"t": i, "m": f"m{i}", "f": {"x_auth": a}, "o": {"x4": (a or 0) >= 6, "x2": (a or 0) >= 3, "rug": a == 0, "ev": 10.0 if (a or 0) >= 3 else -20.0}}
            for i, a in enumerate([0, 0, 1, 4, 7, 9, None])]
    tab = prerun.x_table(rows, split_t=3)
    assert set(tab) == {"0", "1-2", "3-5", "6+", "na"}
    assert tab["6+"]["H2"]["x4"] == 2 and tab["0"]["H1"]["rug"] == 2


def test_exit_plans_on_same_entries():
    from desk.prerun import R, sim, exit_table
    def path(ps):
        return [R((i * 120.0, p, None, None, None, None, None, None, None, None, None, None, "")) for i, p in enumerate(ps)]
    pth = path([1.0, 1.2, 3.0, 2.4, 4.0, 3.5])
    assert abs(sim(pth, 0, cost=0.0, take=15.0, take_frac=1.0) - 15.0) < 1e-9          # scalp all at +15
    assert abs(sim(pth, 0, cost=0.0, cut=-99.0, take=1e9) - 250.0) < 1e-9             # plain 2 h hold: last read
    assert abs(sim(path([1.0, 0.88, 1.5]), 0, cost=0.0, cut=-10.0) + 12.0) < 1e-9      # faster cut
    rows = [{"t": 1, "f": {"age_min": 5, "stage": "bonding_curve"}, "o": {"evx": {"base": -10.0, "hold_2h": 50.0}}},
            {"t": 2, "f": {"age_min": 500, "stage": "graduated"}, "o": {"evx": {"base": 5.0, "hold_2h": -20.0}}}]
    t = exit_table(rows, 2, groups=("all", "young<15 curve"))
    assert t["all"]["base"]["H1"]["n"] == 1 and t["all"]["base"]["H2"]["n"] == 1
    assert t["young<15 curve"]["hold_2h"]["H1"]["ev_median"] == 50.0 and t["young<15 curve"]["hold_2h"]["H2"]["n"] == 0
