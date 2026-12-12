"""Reconciliation + entry-path instrumentation (Jack Dec 12 7:10 PM CT: prove why it loses from fills, exits, balances, costs)."""
from desk import reconcile as R
from tests.test_aitrader import TOK, _ai

CFG = {"slippage_pct": 1.5, "fee_pct": 1.0, "start_usd": 500.0}


def test_costs_are_exact_for_a_flat_round_trip():
    # buy $100 and sell at the same mid: P&L is exactly minus the two costs
    s, f = 0.015, 0.01
    proceeds = 100 * (1 - f) / (1 + s) * (1 - s) * (1 - f)
    row = {"size_usd": 100.0, "pnl_usd": proceeds - 100}
    b, c = R.costs_of(row, CFG)
    assert abs((b + c) - (100 - proceeds)) < 1e-9
    book = R._book([row], CFG)
    assert abs(book["gross_usd"]) < 0.01 and 4.8 < book["cost_pct"] < 5.0


def test_balance_identity_flags_a_cash_move_without_a_ledger_row():
    st = {"start": 500.0, "cash": 470.0, "closed": [{"size_usd": 20, "pnl_usd": -5.0, "mfe_pct": 1}],
          "open": {"m": {"size_usd": 30.0, "realized_usd": 5.0}}}
    rec = R.reconcile(st, CFG)
    assert rec["balance"]["expected_cash"] == 470.0 and rec["balance"]["ok"]
    st["cash"] = 480.0
    assert not R.reconcile(st, CFG)["balance"]["ok"]


def test_dead_entries_and_voids_counted():
    rows = [{"size_usd": 20, "pnl_usd": -4, "mfe_pct": 0.5, "entry_px": 1, "exit_px": 0.8},
            {"size_usd": 20, "pnl_usd": 3, "mfe_pct": 30},
            {"size_usd": 20, "pnl_usd": 0, "voided": True, "fake_pnl_usd": 99}]
    rec = R.reconcile({"start": 500, "cash": 499, "closed": rows, "open": {}}, CFG)
    a = rec["all_time"]
    assert a["trades"] == 2 and a["dead_entries"] == 1 and a["dead_net_usd"] == -4 and a["unauditable"] == 1
    assert rec["voided"] == {"rows": 1, "fake_usd": 99.0}


def test_live_wallet_reconciles_after_buys_trims_and_sells(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.open(dict(TOK), 5, "scalp", "test")
    ai.open(dict(TOK, mint="AIm2", symbol="B"), 5, "scalp", "test")
    ai.state["open"]["AIm1nt"]["last_px"] = 1.3
    ai.close("AIm1nt", "AI trim: test", frac=0.5)
    ai.close("AIm1nt", "AI sell: test")
    ai.state["open"]["AIm2"]["last_px"] = 0.7
    ai.close("AIm2", "AI sell: test")
    rec = ai.reconcile_log(force=True)
    assert rec["balance"]["ok"], rec["balance"]
    assert rec["all_time"]["trades"] == 2
    # gross + costs = net, and costs are what a flat trade would pay (~5% round trip)
    assert 4.0 < rec["all_time"]["cost_pct"] < 6.0


def test_entry_path_marks_1_5_15_30_min_and_keeps_going_after_the_sell(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.open(dict(TOK), 5, "scalp", "test")
    e = ai.entry_log[-1]
    t0 = e["t"]
    ai.close("AIm1nt", "AI sell: test")          # sold; the path still runs
    look = lambda px: (lambda ms: {m: {"price_usd": px} for m in ms})
    for m, px in ((1, 1.1), (5, 0.9), (15, 0.8), (30, 1.2)):
        ai._grade_entries(look(px), now=t0 + m * 60 + 1)
    assert not ai.entry_log and len(ai.entry_paths) == 1
    p = ai.entry_paths[-1]
    assert p["fwd"] == {"1": 10.0, "5": -10.0, "15": -20.0, "30": 20.0} and p["best"] == 20.0 and p["worst"] == -20.0
    assert p["obs"]["30"][1] == "quote" and 1800 <= p["obs"]["30"][0] <= 1802
    edge = R.entry_edge(ai.entry_paths, cost_pct=5.0)
    assert edge["m5"]["avg"] == -10.0 and edge["best_over_cost_share"] == 1.0


def test_entry_path_leaves_a_late_mark_empty(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.open(dict(TOK), 5, "scalp", "test")
    t0 = ai.entry_log[-1]["t"]
    ai._grade_entries(lambda ms: {m: {"price_usd": 2.0} for m in ms}, now=t0 + 31 * 60)   # deploy gap: all marks late
    p = ai.entry_paths[-1]
    assert p["fwd"]["1"] is None and p["fwd"]["5"] is None and p["fwd"]["30"] == 100.0


def test_learning_scorecard_calibration_and_ranking():
    labels = ([{"p_take": 80, "label": "take", "kind": "BUY", "d": "a"}] * 6 + [{"p_take": 80, "label": "floor", "d": "a"}] * 4
              + [{"p_take": 20, "label": "neither", "d": "a"}] * 8 + [{"p_take": 20, "label": "take", "d": "a"}] * 2
              + [{"p_take": 50, "label": "unknown", "d": "a"}, {"p_take": 50, "label": "take", "d": "b"}])
    sc = R.learning_day(labels, lambda r: r["d"], "a")
    assert sc["n"] == 20 and sc["said"] == 50.0 and sc["real"] == 40.0
    assert sc["top_real"] == 60.0 and sc["bottom_real"] == 20.0 and sc["buy_real"] == 100.0
    assert abs(sc["brier"] - (6 * 0.04 + 4 * 0.64 + 8 * 0.04 + 2 * 0.64) / 20) < 1e-4


def test_learning_scorecard_kept_by_day_in_state(desk, monkeypatch):
    import time as _t
    ai = _ai(desk, monkeypatch, [])
    ai.follow.labels.extend([{"t": __import__("desk.clock").clock.now().timestamp(), "p_take": 30, "label": "take", "kind": "BUY"}] * 3)
    rec = ai.reconcile_log(force=True)
    today = rec["today_key"]
    assert ai.state["learning"][today]["n"] == 3 and rec["learning"][-1]["real"] == 100.0


def test_diff_ci_is_wide_on_small_samples_and_tight_on_big_ones():
    small = R.diff_ci([1, -1, 2], [0, 1, -1])
    big = R.diff_ci([1.0, 0.0] * 200, [0.0, -1.0] * 200)
    assert small["hi"] - small["lo"] > big["hi"] - big["lo"]
    assert big["lo"] > 0.8 and big["p_better"] == 1.0
    assert R.diff_ci([], [1])["diff"] is None
