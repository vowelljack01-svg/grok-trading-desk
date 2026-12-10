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
