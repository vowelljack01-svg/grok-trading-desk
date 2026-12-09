import datetime
from desk import clock
from desk.progress import (UNTAGGED, build_progress, config_version, digest_line, install_summary_hook, install_version_tag,
                           max_drawdown, metrics, scorecard_text, trend)


def closed(desk, i, pnl, stage="graduated", reason="stop loss (-12%)", ver=None, minutes_ago=None):
    opened = clock.now() - datetime.timedelta(minutes=(minutes_ago if minutes_ago is not None else 1000 - i) + 5)
    closed_at = clock.now() - datetime.timedelta(minutes=(minutes_ago if minutes_ago is not None else 1000 - i))
    t = {"id": f"t{i}", "mint": f"M{i}", "symbol": f"S{i}", "stage": stage, "status": "closed", "opened_at": clock.iso(opened),
         "closed_at": clock.iso(closed_at), "entry_ref": 1.0, "fill_price": 1.0, "qty": 10, "size_usd": 10, "slippage_pct": 0,
         "fee_pct": 0, "entry_fee": 0, "pnl_usd": pnl, "pnl_pct": pnl * 10, "exit_reason": reason, "config_version": ver}
    desk.db.upsert_trade(t)
    return t


def test_metrics_basic():
    ts = [{"pnl_usd": p, "pnl_pct": p} for p in (2, -1, 3, -4, 1)]
    m = metrics(ts)
    assert m["trades"] == 5 and m["wins"] == 3 and m["losses"] == 2
    assert m["expectancy_usd"] == 0.2 and m["pnl_usd"] == 1
    assert m["avg_win_usd"] == 2 and m["avg_loss_usd"] == -2.5
    assert m["profit_factor"] == 1.2  # 6 / 5
    assert m["win_rate"] == 60.0
    assert max_drawdown([2, -1, 3, -4, 1]) == 4  # peak 4 -> 0
    assert metrics([{"pnl_usd": 1}])["profit_factor"] == "inf"
    assert metrics([])["expectancy_usd"] is None


def test_trend_needs_samples():
    mk = lambda p: {"pnl_usd": p}
    assert trend([mk(-1)] * 30)["verdict"] == "not enough trades yet"  # prev window only 5
    worse_then_better = [mk(-1)] * 25 + [mk(1)] * 25
    t = trend(worse_then_better)
    assert t["verdict"] == "improving" and t["delta_expectancy_usd"] == 2
    assert trend([mk(1)] * 25 + [mk(-1)] * 25)["verdict"] == "worse"
    assert trend([mk(0.5)] * 25 + [mk(0.55)] * 25)["verdict"] == "flat"


def test_config_version_and_tagging(desk):
    v = install_version_tag(desk)
    assert v == config_version(desk.cfg) and v.startswith(desk.cfg.get("profile", "default") + "-") and "+" in v
    cfg2 = dict(desk.cfg, profile="other")
    assert config_version(cfg2) != v
    desk.book._open({"id": "x1", "mint": "m", "symbol": "X", "status": "open", "opened_at": clock.iso(), "size_usd": 5,
                     "entry_fee": 0, "qty": 1, "entry_ref": 1, "slippage_pct": 0, "fee_pct": 0})
    assert desk.db.trades("id='x1'")[0]["config_version"] == v


def test_build_progress_groups_and_summary(desk):
    install_summary_hook(desk)
    for i in range(12):
        closed(desk, i, 1 if i % 3 == 0 else -0.5, stage="bonding_curve" if i % 2 else "graduated",
               reason="trailing stop (10% off high)" if i % 3 == 0 else "stop loss (-12%)", ver="learning-abc+1234567" if i > 5 else None)
    p = build_progress(desk)
    assert p["windows"]["all_time"]["trades"] == 12 and p["windows"]["last_10"]["trades"] == 10
    assert {g["group"] for g in p["by_config_version"]} == {UNTAGGED, "learning-abc+1234567"}
    assert {g["group"] for g in p["by_exit_reason"]} == {"trailing stop", "stop loss"}
    assert len(p["realized_curve"]) == 12 and p["rolling_expectancy"][0]["n"] == 5
    s = desk.summary()
    assert s["progress"]["closed_trades"] == 12
    txt = scorecard_text(p)
    assert "Progress scorecard" in txt and "not enough rounds yet" in txt and "this round" in txt
    assert digest_line(p).startswith("📊 Round 1: $100.00 (+$0.00) · 12/100")


def test_daily_scorecard_once_per_day(desk, monkeypatch):
    from desk.telegram import TelegramFeed

    class API:
        def call(self, *a, **k):
            return {"ok": True, "result": []}
    f = TelegramFeed(desk, "t", "1", api=API())
    clock.set_now(datetime.datetime(2026, 12, 8, 1, 30, tzinfo=clock.UTC))  # 7:30 PM Chicago
    f._check_daily_scorecard()
    assert f.out.empty()
    clock.set_now(datetime.datetime(2026, 12, 8, 2, 0, tzinfo=clock.UTC))  # 8:00 PM Chicago
    f._check_daily_scorecard()
    f._check_daily_scorecard()
    msgs = []
    while not f.out.empty():
        msgs.append(f.out.get()[2])
    assert len(msgs) == 1 and "Day end" in msgs[0] and "RULES BOT" in msgs[0]


def test_rounds_inferred_and_tagged(desk):
    from desk.progress import build_rounds, digest_line, scorecard_text
    mk = lambda i, pnl, r=None: {"id": str(i), "pnl_usd": pnl, "pnl_pct": pnl * 10, "round": r}
    R = build_rounds([mk(i, 1 if i % 2 else -2) for i in range(240)])
    assert R["source"] == "inferred"
    assert [x["progress"] for x in R["rounds"]] == ["100/100", "100/100", "40/100"]
    assert R["current"]["label"] == "R3" and not R["current"]["finished"]
    assert R["round_trend"]["verdict"] in ("improving", "flat", "worse")
    tagged = [mk(i, -1) for i in range(12)] + [mk(i, -1, 1) for i in range(100)] + [mk(i, 1, 2) for i in range(100)] \
        + [mk(i, 0.5, 3) for i in range(4)]
    R = build_rounds(tagged)
    assert R["source"] == "tagged"
    assert [x["label"] for x in R["rounds"]] == ["pre-1", "R1", "R2", "R3"]
    assert R["current"]["label"] == "R3" and R["current"]["progress"] == "4/100"
    rt = R["round_trend"]
    assert rt["verdict"] == "improving" and rt["latest_round"] == "R2"
    R = build_rounds(tagged[:12 + 20])  # pre-1 (12) + R1 in progress (20) -> no finished round
    assert R["round_trend"]["verdict"] == "not enough rounds yet"


def test_progress_payload_has_rounds(desk):
    for i in range(35):
        closed(desk, i, 0.5 if i % 2 else -1)
    p = build_progress(desk)
    assert p["rounds"]["rounds"] and p["rounds"]["current"]["progress"] == "35/100"
    txt = scorecard_text(p)
    assert "🎯 <b>Round 1: $" in txt and "Round-by-round" in txt
