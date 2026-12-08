"""Honest scorecard (Dec 8): '%/trade' is net P&L $ over $ traded, not a plain mean of per-trade %; all-time total shown."""
import json, logging

from desk import learner, rounds, tradelog


# round 6 shape: small trades with big % wins, big trades with modest % losses -> plain mean looks green, wallet bleeds
ROWS = [{"size_usd": 2.0, "pnl_usd": 4.0, "pnl_pct": 200.0}] * 3 + [{"size_usd": 100.0, "pnl_usd": -20.0, "pnl_pct": -20.0}] * 3


def test_plain_mean_lies_weighted_does_not():
    plain = sum(r["pnl_pct"] for r in ROWS) / len(ROWS)
    assert plain == 90.0                                 # the old number: "+90%/trade"
    w = rounds.net_pct_on_size(ROWS)
    assert abs(w - (12 - 60) / 306 * 100) < 1e-9 and w < 0   # the money: lost
    assert abs(learner.wpct(ROWS) - w) < 1e-9


def test_round_stats_use_weighted(desk):
    r = desk.rounds if getattr(desk, "rounds", None) is not None else None
    if r is None:
        return
    st = r.round_stats(ROWS, start=500)
    assert st["avg_pct_per_trade"] < 0 and st["avg_pct_unweighted"] == 90.0


def test_all_time_pnl_sums_rounds(desk):
    r = getattr(desk, "rounds", None)
    if r is None:
        return
    r.state["history"] = [{"round": 1, "start_balance": 100, "equity_before_reset": 35.43},
                          {"round": 2, "start_balance": 100, "equity_before_reset": 53.81},
                          {"round": 3, "start_balance": 500, "equity_before_reset": 234.71}]
    eq = r.book.equity()
    assert abs(r.all_time_pnl() - round(-64.57 - 46.19 - 265.29 + eq - r.start_balance, 2)) < 0.02


def test_tradelog_lines(caplog):
    caplog.set_level(logging.INFO, logger="desk.trades")
    tradelog.closed({"id": "a", "symbol": "X", "size_usd": 10.123456, "pnl_usd": -1.5, "exit_reason": "stop", "junk": 1})
    line = [r.getMessage() for r in caplog.records if r.getMessage().startswith("TRADE_CLOSED ")][0]
    d = json.loads(line.split(" ", 1)[1])
    assert d == {"id": "a", "symbol": "X", "size_usd": 10.123, "pnl_usd": -1.5, "exit_reason": "stop"}


def test_tradelog_history_dumps_once(desk, caplog):
    caplog.set_level(logging.INFO, logger="desk.trades")
    n1 = tradelog.dump_history_once(desk.db)
    n2 = tradelog.dump_history_once(desk.db)
    assert n2 == 0 and n1 >= 0
