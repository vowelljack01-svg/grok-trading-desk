from datetime import datetime, timezone

from desk import profilefit


def _rows(mint, pxs, t0=1_800_000_000, mcap0=10000.0, stage="bonding_curve"):
    for k, p in enumerate(pxs):
        ts = datetime.fromtimestamp(t0 + k * 90, tz=timezone.utc).isoformat()
        yield {"mint": mint, "symbol": mint, "ts": ts, "stage": stage, "price": p, "mcap": mcap0 * p,
               "liq": 3000.0, "vol_5m": 500.0, "vol_1h": 3000.0, "chg_5m": 0, "chg_1h": 0,
               "buys_5m": 20, "sells_5m": 10, "pair_age_min": 10}


def _L(pxs):
    coins, _ = profilefit.prerun.reads(_rows("A", pxs), step_s=90.0, min_mcap=0.0)
    return coins["A"]


def test_take_then_floor_and_dca_average():
    L = _L([1.0, 1.1, 1.35, 1.2, 0.5])
    pnl, took = profilefit.sim(L, 0, 75.0, take=30.0, frac=0.5)
    assert took and -40 < pnl < 0           # half sold +30, rest hit the -40 floor
    L2 = _L([1.0, 0.78, 0.9, 1.08, 1.08])
    pnl2, took2 = profilefit.sim(L2, 0, 75.0, dca=-20.0, take=20.0, frac=1.0)
    assert took2 and pnl2 > 0               # average 0.877 -> +20% at 1.052 sells all
    L3 = _L([1.0, 0.7, 0.5])
    pnl3, _ = profilefit.sim(L3, 0, 75.0)
    assert -45 < pnl3 < -30                  # full size out at the -40 floor read (-50%), cost on top


def test_run_logs_cells_and_splits_halves():
    rows = []
    for k in range(80):
        up = k % 3 == 0
        pxs = [1.0, 1.25, 1.4, 1.6, 1.5] if up else [1.0, 0.9, 0.55, 0.5, 0.5]
        rows += list(_rows(f"M{k}", pxs, t0=1_800_000_000 + k * 3600))

    class D:
        class db:
            @staticmethod
            def set_meta(*a):
                pass
    top = profilefit.run(D(), rows_iter=iter(rows), closed=[])
    assert top and all("H1" in r["res"] and "HO" in r["res"] for r in top)
    assert sum(r["res"]["H1"]["n"] for r in top if r["set"] == "band:all")


def test_age_band_takes_the_first_in_band_read_at_that_age():
    rows = []
    for k in range(40):
        pxs = [1.0, 1.1, 1.2, 1.3, 1.5, 1.6]
        for j, r in enumerate(_rows(f"M{k}", pxs, t0=1_800_000_000 + k * 3600)):
            r["pair_age_min"] = 2 + j * 5      # 2, 7, 12, 17, 22, 27 min
            rows.append(r)

    class D:
        class db:
            @staticmethod
            def set_meta(*a):
                pass
    top = profilefit.run(D(), rows_iter=iter(rows), closed=[])
    sets = {r["set"] for r in top}
    assert "band:age15m-3h" in sets and "band:age30m-3h" not in sets   # nobody reached 30 min in band
