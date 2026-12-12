"""END-TO-END PATH (Jack Dec 10 10:19 AM CT "No more bugs please"): one coin through call -> AI WATCH -> watch look ->
AI BUY -> open -> exit, on the LIVE config defaults (no legacy test overrides). The watch-look shadow bug (#274) passed
every unit test because the helper config turned the best-calls bar off; this test runs what production runs."""
import json

import desk.aitrader as A
from desk.aitrader import AITrader

from test_aitrader import _Client

COIN = {"mint": "E2Ecoin1111pump", "symbol": "E2E", "name": "End To End", "stage": "graduated", "dex": "pumpswap",
        "price_usd": 1.0, "liq_usd": 30000, "mcap": 60000, "vol_5m": 20000, "vol_1h": 120000, "buys_5m": 400,
        "sells_5m": 150, "chg_5m": 4.0, "chg_1h": 30.0, "pair_age_min": 90.0}
TAPE = {"live": True, "last_trade_s_ago": 2, "dev": {"bought_sol": 1.0, "sold_sol": 0.0},
        "30s": {"buyers": 6, "sellers": 2, "sol_bought": 4.0, "sol_sold": 1.0},
        "5m": {"buyers": 60, "sellers": 30, "sol_bought": 40.0, "sol_sold": 15.0}}


def _live_ai(desk, monkeypatch, bodies):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE))
    ai = AITrader(desk, {})           # production defaults
    ai.client = _Client(bodies)
    ai._start = lambda: None
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai.pace_ahead = lambda: False
    ai.cfg["scan_buy_watch"] = False   # scan->watch has its own end-to-end test; these check what a BUY does after
    return ai


def test_call_watch_ai_buy_exit_on_live_defaults(desk, monkeypatch):
    ai = _live_ai(desk, monkeypatch, [
        {"action": "WATCH", "value": 33, "story_score": 40, "watch_for": "higher low with buyers back", "rules_used": [],
         "reason": "good crowd, wait for the floor"},
        {"action": "BUY", "value": 62, "setup": "higher low, buyers leading", "story_score": 40, "mode": "flip",
         "size_pct": 6, "exit_plan": "half into the first push", "watch_for": "", "rules_used": [], "reason": "floor held"}])
    jobs = []
    ai._put = lambda job: jobs.append(job) or True

    # 1 call bot -> queued
    assert ai.consider(dict(COIN), src={"signal": "scan", "call_score": 60}) is True
    # 2 entry path -> AI says WATCH -> on the watchlist
    ai._entry(*jobs.pop()[1:])
    assert COIN["mint"] in ai.state["watch"] and not ai.state["open"]
    # 3 momentum shows -> watch look -> queued again with the watch note
    w = ai.state["watch"][COIN["mint"]]
    w["last_look"] = 0
    assert ai.watch_tick({COIN["mint"]: dict(COIN, price_usd=0.95, chg_5m=8)}) == [COIN["mint"]]
    tok, snap = jobs[-1][1:]
    assert tok["_src"]["signal"] == "watch_entry"
    # 4 the watch look reaches the AI (no call_score on a re-offer) and the BUY opens
    ai._entry(tok, snap)
    assert len(ai.client.calls) == 2
    assert COIN["mint"] in ai.state["open"]
    # 5 the pool is pulled -> code safety exit closes it, no AI round trip needed
    ai.mark(lookup=lambda ms: {COIN["mint"]: dict(COIN, price_usd=0.6, liq_usd=4000)})
    assert COIN["mint"] not in ai.state["open"] and ai.state["closed"][-1]["mint"] == COIN["mint"]
    # every stage counted, nothing dropped silently, no alert
    st = ai.pipe
    assert st["queued"] == 2 and st["watch_looks"] == 1 and st["watch_queued"] == 1 and st["ai_asked"] == 2
    assert st["out:ai_watch"] == 1 and st["out:bought"] == 1 and "out:SILENT" not in st
    assert ai.pipe_check(now=ai._pipe_t + 601) == []


def test_pipe_alert_when_watch_looks_never_reach_the_ai(desk, monkeypatch, caplog):
    ai = _live_ai(desk, monkeypatch, [])
    ai.cfg["fresh_lane"] = dict(ai.cfg["fresh_lane"], watch_asks=False)   # the #274 bug, switched back on
    for _ in range(3):
        ai._entry(dict(COIN, _src={"signal": "watch_entry"}), {"coin": {}})
    assert not ai.client.calls
    alerts = ai.pipe_check(now=ai._pipe_t + 601)
    assert [a[0] for a in alerts] == ["watch_never_asked"] and "fresh_only" in alerts[0][1]


def test_pipe_alerts_on_buy_that_does_not_open_and_on_stale_position(desk, monkeypatch):
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 70, "setup": "floor", "story_score": 30, "mode": "flip", "size_pct": 6,
         "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}])
    ai.cfg["max_open"] = 0           # the AI says BUY, the book can't take it
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 70}), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("out:open_failed") == 1
    ai.cfg["max_open"] = 10
    ai.open(dict(COIN, mint="OLDcoin1pump"), 5, "flip", "x")
    ai.state["open"]["OLDcoin1pump"]["last_seen"] -= 900
    kinds = [a[0] for a in ai.pipe_check(now=ai._pipe_t + 601)]
    assert "open_failed" in kinds and "stale_marks" in kinds


def test_no_buy_when_live_price_and_quote_disagree(desk, monkeypatch):
    # Amy Dec 10 16:22Z: bought on a live tick 59% over the quote, sold at the quote 3 s later = -40% on a price gap
    import time as _t
    buy = {"action": "BUY", "value": 60, "setup": "higher low", "story_score": 30, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy, buy])
    st = {"px": 1.59, "last": _t.time()}
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {COIN["mint"]: st}})(), "sol_usd": 1.0})()
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("out:price_mismatch") == 1 and COIN["mint"] not in ai.asked
    st["px"] = 1.05                         # sources agree within 25%: buys at the live price
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert abs(ai.state["open"][COIN["mint"]]["entry_px"] - 1.05) < 1e-9


def test_real_move_fills_and_marks_on_live_price(desk, monkeypatch):
    # Grok #8 16:34Z: 2+ swaps at the live level = the quote is lagging a real move; buy at live AND mark on live,
    # so the position is never judged on the lagging quote (Amy: bought live, judged on the quote = fake -40%)
    import collections
    import time as _t
    buy = {"action": "BUY", "value": 60, "setup": "higher low", "story_score": 30, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy])
    now = _t.time()
    st = {"px": 1.59, "last": now, "flow": collections.deque([(now - 3, True, 1.0, "w1"), (now - 1, True, 2.0, "w2")])}
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {COIN["mint"]: st}})(), "sol_usd": 1.0})()
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    assert abs(p["entry_px"] - 1.59) < 1e-9
    ai.mark(lookup=lambda ms: {COIN["mint"]: dict(COIN, price_usd=1.0)})   # quote still lagging
    p = ai.state["open"][COIN["mint"]]
    assert abs(p["last_px"] - 1.59) < 1e-9                                 # marked on live: no fake -37%
    assert p["high"] <= 1.59
    # RISKYGIGA Dec 10 23:48Z: the tape goes quiet for 60 s; the last swap is still the price, not the stale quote
    st["last"] = now - 60
    ai.mark(lookup=lambda ms: {COIN["mint"]: dict(COIN, price_usd=1.0)})
    assert abs(ai.state["open"][COIN["mint"]]["last_px"] - 1.59) < 1e-9
    st["last"] = now - 900                                                 # long-dead stream: the quote takes over
    ai.mark(lookup=lambda ms: {COIN["mint"]: dict(COIN, price_usd=1.0)})
    assert abs(ai.state["open"][COIN["mint"]]["last_px"] - 1.0) < 1e-9


def test_outlier_buy_plus_sell_into_it_is_still_a_mismatch(desk, monkeypatch):
    # Grok #8 16:39Z: one big buy + a sell into it = 2 swaps but 1 buyer wallet: the Amy shape, still skipped
    import collections
    import time as _t
    buy = {"action": "BUY", "value": 60, "setup": "higher low", "story_score": 30, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy])
    now = _t.time()
    st = {"px": 1.59, "last": now, "flow": collections.deque([(now - 3, True, 2.0, "w1"), (now - 1, False, 1.5, "w2")])}
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {COIN["mint"]: st}})(), "sol_usd": 1.0})()
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("out:price_mismatch") == 1


def test_watch_look_shows_the_money_catching_up_tell(desk, monkeypatch):
    # Grok #8 17:35Z: count lead + SOL accelerating from 3+ wallets + new watch high = entry tell, shown to the AI
    import collections
    import time as _t
    ai = _live_ai(desk, monkeypatch, [{"action": "WATCH", "value": 33, "story_score": 30, "watch_for": "money",
                                       "rules_used": [], "reason": "wait"}])
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    ai.consider(dict(COIN), src={"signal": "scan", "call_score": 60})
    ai._entry(*jobs.pop()[1:])
    w = ai.state["watch"][COIN["mint"]]
    w["last_look"] = 0
    now = _t.time()
    flow = collections.deque([(now - 40, True, 0.5, "a"), (now - 10, True, 1.0, "b"), (now - 8, True, 0.8, "c"),
                              (now - 3, True, 0.7, "d"), (now - 2, False, 0.4, "e")])
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {COIN["mint"]: {"flow": flow, "px": 1.2, "last": now}}})(),
                                "sol_usd": 1.0})()
    assert ai.watch_tick({COIN["mint"]: dict(COIN, price_usd=1.2, chg_5m=8)}, now=now) == [COIN["mint"]]
    tok, snap = jobs[-1][1:]
    assert "ENTRY TELL IS ON" in snap["note"] and tok["_src"]["tell"] is True


def test_flow_tell_handles_a_swap_capped_deque(desk, monkeypatch):
    # Grok #8 17:38Z: 150 buys evenly over the last 30 s = flat flow, not acceleration
    import collections
    import time as _t
    ai = _live_ai(desk, monkeypatch, [])
    now = _t.time()
    flow = collections.deque([(now - 30 + i * 0.2, True, 0.1, f"w{i}") for i in range(150)], maxlen=150)
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {"M": {"flow": flow}}})()})()
    t = ai._flow_tell("M", now, at_high=True)
    assert t["sol_accel"] is False and t["tell"] is False and 14 <= t["flow_span_s"] <= 15.5
    short = collections.deque([(now - 18 + i * 0.1, True, 0.1, f"w{i}") for i in range(150)], maxlen=150)
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {"M": {"flow": short}}})()})()
    assert ai._flow_tell("M", now, at_high=True)["sol_accel"] is None


def test_sellers_ahead_on_curve_coin_is_a_note_and_logged(desk, monkeypatch):
    # Grok #8 17:41Z: sellers ahead on a curve coin = worse entries; shown to the AI and logged, never a skip
    buy = {"action": "BUY", "value": 60, "setup": "base", "story_score": 30, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy])
    tape = dict(TAPE, **{"30s": {"buyers": 6, "sellers": 4, "sol_bought": 2.0, "sol_sold": 5.0}})
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(tape))
    desk.smart = type("S", (), {"features": lambda self, tok: {"flow_buy_sol": 3.0, "flow_sell_sol": 7.0}})()
    ai._entry(dict(COIN, stage="bonding_curve", flow_buy_sol=9.0, flow_sell_sol=1.0,   # stale scan values: ignored
                   _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "sellers ahead on the recent flow" in json.dumps(ai.client.calls[0]["messages"])
    p = ai.state["open"][COIN["mint"]]
    assert p["sellers_ahead"] == {"flow": True, "30s": True}
    ai.close(COIN["mint"], "test")
    assert ai.state["closed"][-1]["sellers_ahead"]["flow"] is True



def test_sellers_ahead_unknown_without_fresh_flow(desk, monkeypatch):
    buy = {"action": "BUY", "value": 60, "setup": "base", "story_score": 30, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy])
    desk.smart = type("S", (), {"features": lambda self, tok: {"sm_n": 0}})()
    ai._entry(dict(COIN, stage="bonding_curve", _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert ai.state["open"][COIN["mint"]]["sellers_ahead"]["flow"] is None


def test_small_old_coin_is_a_normal_flip_not_big_old(desk, monkeypatch):
    # SUKI Dec 10 ~17:50Z: $16.8k curve coin, 7.7 h old, AI said BUY value 50 as a flip -> refused big_old_flip
    buy = {"action": "BUY", "value": 55, "setup": "base held, buyers back", "story_score": 30, "mode": "flip",
           "size_pct": 4, "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    # Dec 11: old coins (2 h+) are holds, not flips (Jack 6:36 AM CT) -> a flip is refused, a conviction hold opens
    hold = dict(buy, mode="conviction_hold", story_score=75)
    ai = _live_ai(desk, monkeypatch, [buy, hold, hold])
    small_old = dict(COIN, mint="SmallOld111pump", mcap=16800, pair_age_min=462.0)
    ai._entry(dict(small_old, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "SmallOld111pump" not in ai.state["open"] and ai.pipe.get("out:old_no_flip") == 1
    ai._entry(dict(small_old, mint="SmallOld222pump", _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "SmallOld222pump" in ai.state["open"] and not ai.pipe.get("out:big_old_flip")
    # a $120k coin 7.7 h old is still big/old: flips refused
    big_old = dict(COIN, mint="BigOld1111pump", mcap=120000, pair_age_min=462.0)
    ai._entry(dict(big_old, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "BigOld1111pump" in ai.state["open"] and not ai.pipe.get("out:big_old_flip")


def test_small_old_coin_gets_the_fast_exit_clock_and_unknown_mcap_uses_liquidity(desk, monkeypatch):
    # Grok #8 18:06Z: #286 left the 300 s big/old clock on small old flips, and mcap0 None read as a small coin
    ai = _live_ai(desk, monkeypatch, [])
    assert ai._exit_clock({"mcap0": 16800, "age0": 462}) == 60
    assert ai._exit_clock({"mcap0": 120000, "age0": 462}) == 300
    assert ai._exit_clock({"mcap0": 400000, "age0": 20}) == 300
    assert ai._mcap_of({"mcap": None, "fdv": 0, "liq_usd": 30000}) == (60000.0, "liq_usd")
    assert ai._mcap_of({"mcap": None, "fdv": 90000}) == (90000.0, "fdv")
    # unknown mcap but a $30k pool on a 7.7 h coin: big/old, flips refused
    buy = {"action": "BUY", "value": 55, "setup": "base held", "story_score": 30, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai2 = _live_ai(desk, monkeypatch, [buy])
    ai2.cfg["big_old_flip_small"] = False
    ai2._entry(dict(COIN, mint="NoMcap1111pump", mcap=None, pair_age_min=462.0,
                    _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "NoMcap1111pump" not in ai2.state["open"] and (ai2.pipe.get("out:big_old_flip") or ai2.pipe.get("out:old_no_flip"))


def test_paper_wallet_refills_once_per_ct_day_from_8am(desk, monkeypatch):
    # Dec 10 18:16Z: AI wallet at $19.21 cash, FOMOCAT's BUY failed to open (min size $20); never reset since Dec 9
    from datetime import datetime, timezone
    ai = _live_ai(desk, monkeypatch, [])
    ai.state.update(cash=19.21, start=500.0, open={})
    t = datetime(2026, 12, 10, 18, 31, tzinfo=timezone.utc)          # 12:31 PM CT
    assert ai.wallet_refill(t) == 480.79
    assert ai.state["cash"] == 500.0 and ai.state["start"] == 980.79   # all-time P&L stays -$480.79
    assert ai.wallet_refill(t) is None                                  # once per day
    ai.state["cash"] = 100.0
    assert ai.wallet_refill(datetime(2026, 12, 11, 13, 59, tzinfo=timezone.utc)) is None   # 7:59 AM CT: same day
    assert ai.wallet_refill(datetime(2026, 12, 11, 14, 1, tzinfo=timezone.utc)) == 400.0   # 8:01 AM CT: new day


def test_paper_cash_never_blocks_a_buy_and_pnl_is_wins_and_losses(desk, monkeypatch):
    # Jack Dec 10 1:02 PM CT: unlimited paper cash; only wins and losses matter
    buy = {"action": "BUY", "value": 55, "setup": "higher low", "story_score": 30, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy])
    ai.state.update(cash=5.0, start=500.0, open={})
    pnl0 = ai.equity() - ai.state["start"]
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    assert p["size_usd"] == 20.0                           # 4% of the $500 start, not of a shrunken wallet
    assert abs((ai.equity() - ai.state["start"]) - pnl0) < 1.0     # only fee/slippage, no $500 jump


def test_stream_outlier_21x_the_quote_never_marks_or_sells(desk, monkeypatch):
    # 'call' Dec 10 19:26Z: stream px 21x the quote 6 s after the buy -> mark took it -> green watch booked +2056%
    import time as _t
    buy = {"action": "BUY", "value": 55, "setup": "floor", "story_score": 25, "mode": "flip", "size_pct": 5,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy])
    desk.smart = None
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    st = {"px": 21.0, "last": _t.time()}
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {COIN["mint"]: st}})(), "sol_usd": 1.0})()
    ai.mark(lookup=lambda ms: {COIN["mint"]: dict(COIN, price_usd=1.0)})
    assert p["last_px"] == 1.0 and p["high"] <= 1.01
    for _ in range(3):
        st["last"] += 0.01
        assert ai.green_watch() == []
    assert COIN["mint"] in ai.state["open"]


def test_known_fake_close_is_voided_once(desk, monkeypatch):
    ai = _live_ai(desk, monkeypatch, [])
    ai.state["closed"].append({"id": "AI-call-8H6a-1796930770", "symbol": "call", "pnl_usd": 487.7, "pnl_pct": 1950.8,
                               "exit_reason": "first green: sold 100% at +2056% (live tick)"})
    c0 = ai.state["cash"]
    ai._void_fake_closes()
    ai._void_fake_closes()
    r = ai.state["closed"][-1]
    assert r["voided"] and r["pnl_usd"] == 0.0 and r["fake_pnl_usd"] == 487.7 and abs(ai.state["cash"] - (c0 - 487.7)) < 1e-6


def test_no_rebuy_of_a_coin_we_traded_in_the_last_6_hours(desk, monkeypatch):
    # Jack Dec 11 5:41 AM CT "why do you keep repeating bad trades": overnight re-buys after a win 20 trades -$22.40
    # (red both halves) -> 6 h block. After a loss 14 -$2.80 -> back to 60 min (Jack 7:12 AM CT "Why aren't we trading more?").
    from datetime import timedelta
    from desk import clock
    ai = _live_ai(desk, monkeypatch, [])
    ai._put = lambda job: True
    t20 = (clock.now() - timedelta(minutes=20)).isoformat()
    t7h = (clock.now() - timedelta(hours=7)).isoformat()
    t90 = (clock.now() - timedelta(minutes=90)).isoformat()
    ai.state["closed"] += [{"mint": "WIN1pump", "closed_at": t20, "pnl_usd": 2.0},
                           {"mint": "WIN2pump", "closed_at": t90, "pnl_usd": 2.0},
                           {"mint": "LOSS1pump", "closed_at": t20, "pnl_usd": -2.0},
                           {"mint": "LOSS2pump", "closed_at": t90, "pnl_usd": -2.0},
                           {"mint": "OLD1pump", "closed_at": t7h, "pnl_usd": -2.0}]
    src = {"signal": "scan", "call_score": 60}
    assert ai.consider(dict(COIN, mint="WIN1pump"), src=src) is False
    assert ai.consider(dict(COIN, mint="WIN2pump"), src=src) is False
    assert ai.consider(dict(COIN, mint="LOSS1pump"), src=src) is False
    assert ai.consider(dict(COIN, mint="LOSS2pump"), src=src) is True
    assert ai.consider(dict(COIN, mint="OLD1pump"), src=src) is True


def test_loss_memory_kills_a_shape_that_lost_in_both_halves(desk, monkeypatch):
    # Jack Dec 11 5:43 AM CT "Why isn't the bot learning": shapes graded live on the last 24 h of closes
    from datetime import timedelta
    from desk import clock
    ai = _live_ai(desk, monkeypatch, [])
    base = clock.now() - timedelta(hours=3)
    rows = []
    for i in range(12):
        rows.append({"mint": f"T{i}pump", "closed_at": (base + timedelta(minutes=2 * i)).isoformat(), "pnl_usd": -2.0,
                     "src": {"signal": "watch_entry", "watch40": 42, "playbook": 3}})
    for i in range(12):
        rows.append({"mint": f"G{i}pump", "closed_at": (base + timedelta(minutes=2 * i + 1)).isoformat(), "pnl_usd": 1.0,
                     "src": {"signal": "watch_entry", "two_sided": True, "playbook": 3}})
    ai.state["closed"] = rows
    lm = ai.loss_memory()
    assert "watch40" in lm["killed"] and "two_sided" not in lm["killed"]
    assert "copy" in lm["killed"] and "playbook_low" in lm["killed"]     # killed outright (Dec 11 overnight, both halves)
    assert "WHAT LOST FOR US" in (ai._loss_memory_note() or "")
    assert set(ai._shapes({"meta_wave": "meta: 4 new coins", "playbook": 1})) >= {"copy", "playbook_low"}


def test_quick_flip_path_note_on_watched_reset_with_buyers_and_depth(desk, monkeypatch):
    # Grok #8 20:16Z: floor (watch_entry) + buyers lead 5m SOL + liq >= $15k -> tell the AI it's a 50 flip; log src.flip_path
    buy = {"action": "BUY", "value": 50, "setup": "reset held", "story_score": 20, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy, buy])
    ai._entry(dict(COIN, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert "QUICK FLIP PATH IS ON" in ai.client.calls[-1][-1] if isinstance(ai.client.calls[-1], (list, tuple)) else \
        "QUICK FLIP PATH IS ON" in str(ai.client.calls[-1])
    assert ai.state["open"][COIN["mint"]]["src"]["flip_path"] is True
    ai._entry(dict(COIN, mint="Other111pump", _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "QUICK FLIP PATH" not in str(ai.client.calls[-1])


def test_dust_buyers_are_not_a_flip_path(desk, monkeypatch):
    # PQC Dec 10 20:25Z: 53 buyers, 1.87 SOL in 5m = volume bot; must not light the QUICK FLIP PATH
    buy = {"action": "SKIP", "value": 30, "story_score": 20, "rules_used": [], "reason": "x", "watch_for": ""}
    ai = _live_ai(desk, monkeypatch, [buy])
    tape = dict(TAPE, **{"5m": {"buyers": 53, "sellers": 3, "sol_bought": 1.87, "sol_sold": 0.05}})
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(tape))
    ai._entry(dict(COIN, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    sent = str(ai.client.calls[-1])
    assert "DUST BUYERS" in sent and "QUICK FLIP PATH" not in sent


def test_rug_screened_coin_is_rechecked_next_scan_not_locked_as_asked(desk, monkeypatch):
    # Dec 10 miss trace: 31 of 69 missed runners ended on asked_recently after a rug_screen nope that never called the AI
    # (Nestle +295%: rug_screen 5x, asked_recently 11x). The free screen re-runs every scan; the AI lockout is only for asks.
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 60, "setup": "floor with buyers", "story_score": 40, "mode": "flip", "size_pct": 5,
         "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "tape cleared"}])
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE, dev={"bought_sol": 12.0, "sold_sol": 0.0}))
    assert ai.consider(dict(COIN), src={"signal": "scan", "call_score": 60}) is True
    ai._entry(*jobs.pop()[1:])
    assert ai.pipe.get("out:rug_screen") == 1 and not ai.client.calls
    # next scan, the tape is clean: the coin is queued again (not asked_recently) and the AI is asked
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE))
    assert ai.consider(dict(COIN), src={"signal": "scan", "call_score": 60}) is True
    ai._entry(*jobs.pop()[1:])
    assert len(ai.client.calls) == 1 and COIN["mint"] in ai.state["open"]


def test_two_sided_watch_look_gets_the_confidence_note(desk, monkeypatch):
    # Grok #8 22:44Z: watch buys into a two-sided 30 s tape (sold 0.2-0.6x of bought) + 5m SOL leading hit +15% 50% vs 38%
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 50, "setup": "two-sided reset", "story_score": 30, "mode": "flip", "size_pct": 4,
         "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "absorbed sells"}])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(
        TAPE, **{"30s": {"buyers": 8, "sellers": 4, "sol_bought": 5.0, "sol_sold": 2.0}}))
    tok = dict(COIN, _src={"signal": "watch_entry"})
    ai._entry(tok, {"coin": {}, "note": "watched"})
    assert "TWO-SIDED ENTRY IS ON" in json.dumps(ai.client.calls[0]) and tok["_src"]["two_sided"]


def test_pnl_template_ring_gets_a_half_size_note_and_surge30_is_logged(desk, monkeypatch):
    # Grok #8 00:22Z: CUP -3.81 was a caller ring of '$38K -> 81K, 2X' posts; surge30 = 30 s / 5m SOL bought, log only
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 50, "setup": "floor", "story_score": 30, "mode": "flip", "size_pct": 4,
         "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "ok"}])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(
        TAPE, **{"30s": {"buyers": 8, "sellers": 4, "sol_bought": 5.0, "sol_sold": 2.0}}))
    texts = ["@a: $38K \u2192 81K, 2X", "@b: called at 20k -> 60k", "@c: 3x already", "@d: gm"]
    tok = dict(COIN, _src={"signal": "watch_entry"}, _x_pre={"heat": 1, "authors": 4, "posts": 4, "texts": texts,
                                                              "news_domains": []})
    ai._entry(tok, {"coin": {}, "note": "watched"})
    assert "CALLER-RING PNL TEMPLATES" in json.dumps(ai.client.calls[0]) and tok["_src"]["pnl_ring"] == 3
    assert tok["_src"]["surge30"] > 0
    # two template authors is not a ring
    assert len(A._pnl_ring_authors(texts[:2] + ["@d: gm", "@e: 0x12ab contract"])) == 2


def test_entry_red_flags_note_and_smallest_size(desk, monkeypatch):
    # Jack Dec 10 6:25 PM CT "Fix the entries": 2+ red flags (young + sellers hitting it + already ran) were 44 trades,
    # 13% win, -$6.15/tr. The AI is told (WATCH unless a story) and a BUY through it fills at the smallest size.
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 65, "setup": "news coin", "story_score": 70, "mode": "flip", "size_pct": 10,
         "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "story"},
        {"action": "BUY", "value": 65, "setup": "floor with buyers", "story_score": 30, "mode": "flip", "size_pct": 10,
         "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "clean"}])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(
        TAPE, **{"30s": {"buyers": 5, "sellers": 6, "sol_bought": 3.0, "sol_sold": 2.5}}))
    tok = dict(COIN, chg_1h=120.0, pair_age_min=40.0, _src={"signal": "watch_entry"})
    ai._entry(tok, {"coin": {}, "note": "watched"})
    sent = json.dumps(ai.client.calls[0])
    assert "WORST PROFILE" in sent and set(tok["_src"]["entry_flags"]) >= {"sellers_30s", "ran_1h"}
    assert ai.state["open"][COIN["mint"]]["size_pct"] <= 4 and tok["_src"]["entry_flags_cap"]
    # an old coin with the same tape is clean: no cap, confident size applies
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE))
    tok2 = dict(COIN, mint="Old2coin1111pump", chg_1h=5.0, pair_age_min=110.0, _src={"signal": "watch_entry"})
    ai._entry(tok2, {"coin": {}, "note": "watched"})
    assert "ENTRY CHECK - clean" in json.dumps(ai.client.calls[1]) and "entry_flags" not in tok2["_src"]
    assert ai.state["open"]["Old2coin1111pump"]["size_pct"] >= 10
    assert A.entry_flags({"stage": "graduated", "liq_usd": 12000, "pair_age_min": 900}, {}) == ["thin_pool"]


def test_buy_at_40_to_49_opens_small_and_39_does_not(desk, monkeypatch):
    # Jack Dec 10 4:47 / 5:09 PM CT "more trades ... take risk with confidence": 40-49 + setup = smallest size; under 40 = low conviction
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 46, "setup": "floor holding, buyers back", "story_score": 30, "mode": "flip",
         "size_pct": 10, "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "ok"},
        {"action": "BUY", "value": 39, "setup": "floor holding", "story_score": 30, "mode": "flip",
         "size_pct": 8, "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "meh"}])
    tok = dict(COIN, _src={"signal": "watch_entry"})
    ai._entry(tok, {"coin": {}, "note": "watched"})
    p = ai.state["open"][COIN["mint"]]
    assert p["size_pct"] == 4 and p["src"]["small_value"] == 46
    tok2 = dict(COIN, mint="E2Ecoin2222pump", _src={"signal": "watch_entry"})
    ai._entry(tok2, {"coin": {}, "note": "watched"})
    assert "E2Ecoin2222pump" not in ai.state["open"] and ai.pipe.get("out:low_conviction") == 1


def test_confident_value_sizes_up(desk, monkeypatch):
    # Jack Dec 10 5:09 PM CT "Don't be scared to take risk with confidence": value 60+ -> 10%, 70+ -> 12% at least
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 63, "setup": "floor holding, two-sided tape", "story_score": 40, "mode": "flip",
         "size_pct": 6, "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "good"},
        {"action": "BUY", "value": 72, "setup": "floor holding, talk building", "story_score": 50, "mode": "flip",
         "size_pct": 6, "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "strong"}])
    ai._entry(dict(COIN, _src={"signal": "watch_entry"}), {"coin": {}, "note": "watched"})
    p = ai.state["open"][COIN["mint"]]
    assert p["size_pct"] == 10 and p["src"]["conf_size"] == 63
    ai._entry(dict(COIN, mint="E2Ecoin3333pump", _src={"signal": "watch_entry"}), {"coin": {}, "note": "watched"})
    assert ai.state["open"]["E2Ecoin3333pump"]["size_pct"] == 12


def test_other_launchpad_curve_coin_gets_the_note_and_smallest_size(desk, monkeypatch):
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 70, "setup": "curve floor with buyers", "story_score": 50, "mode": "flip",
         "size_pct": 12, "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "ok"}])
    m = "PIXIEcoin1111111111111111111111111pix"
    tok = dict(COIN, mint=m, stage="bonding_curve", dex="launchlab", chg_1h=5.0, pair_age_min=100.0,
               _src={"signal": "watch_entry"})
    ai._entry(tok, {"coin": {}, "note": "watched"})
    assert "OTHER LAUNCHPAD" in json.dumps(ai.client.calls[0]) and tok["_src"]["other_pad"] == "launchlab"
    assert ai.state["open"][m]["size_pct"] <= 4


def test_jacks_playbook_idea_history_wallets_and_the_five_point_read(desk, monkeypatch):
    # Jack Dec 10 6:59 PM CT: idea + done before? + X sentiment + a little price action + floor + good buying wallets
    import threading, time
    from desk.smartmoney import Ledger
    pb = {"idea_new": True, "x_good": True, "little_move": True, "floor": True, "wallets_good": False}
    ai = _live_ai(desk, monkeypatch, [
        {"action": "BUY", "value": 55, "setup": "new idea on a floor", "story_score": 60, "mode": "flip", "size_pct": 6,
         "exit_plan": "sell all into the first push", "watch_for": "", "rules_used": [], "reason": "ok", "playbook": pb},
        {"action": "SKIP", "value": 30, "setup": "", "story_score": 20, "mode": "flip", "size_pct": 4,
         "exit_plan": "", "watch_for": "", "rules_used": [], "reason": "copy", "playbook": pb}])
    led = Ledger({"max_mints": 100, "min_buy_sol": 0.1, "bundle_s": 5, "fast_flip_s": 10, "bot_trades_per_coin": 50})
    now = time.time()
    for w in ("smart1", "bot1", "new1"):
        led.on_trade({"mint": COIN["mint"], "user": w, "buy": True, "sol": 1.0, "tok": 1.0, "ts": now - 30, "px": 1e-6})
    led.tracked = {"smart1": 0.9}
    led.wallets = {"bot1": {"n": 5, "hits": 0, "ret": 0, "early": 0, "big": 0, "exits": 0, "bot": 3, "dev": 0,
                            "bundle": 0, "wash": 0, "t": now, "last": now, "coins": 5}}
    sm = type("SM", (), {})()
    sm.led, sm.lock = led, threading.RLock()
    monkeypatch.setattr(desk, "smart", sm, raising=False)
    bw = A.buyer_wallets(desk, COIN["mint"])
    assert bw["buyers_10m"] == 3 and bw["smart_wallets"] == 1 and bw["flagged_wallets"] == 1 and bw["fresh_wallets"] == 2
    tok = dict(COIN, _src={"signal": "watch_entry"})
    ai._entry(tok, {"coin": {}, "note": "watched"})
    sent = json.dumps(ai.client.calls[0])
    assert "JACK'S ENTRY PLAYBOOK" in sent and "first coin with this name" in sent and "buyer_wallets" in sent
    assert tok["_src"]["playbook"] == 4 and tok["_src"]["playbook_miss"] == ["wallets_good"]
    # a second coin with the same name: done before
    tok2 = dict(COIN, mint="Copy2coin111111111pump", _src={"signal": "watch_entry"})
    ai._entry(tok2, {"coin": {}, "note": "watched"})
    assert "done before: 1 other coins" in json.dumps(ai.client.calls[1])


BUY50 = {"action": "BUY", "value": 50, "setup": "floor held, buyers leading", "story_score": 30, "mode": "flip",
         "size_pct": 6, "exit_plan": "sell into the first push", "watch_for": "", "rules_used": [], "reason": "x",
         "playbook": {"idea_new": False, "x_good": False, "little_move": True, "floor": True, "wallets_good": True}}


def test_every_ai_buy_fills_whatever_the_coin(desk, monkeypatch):
    # AUDIT (Jack Dec 10 7:26 PM CT "Check for more bugs this keeps happening"): 18:30-19:15 CT the AI said BUY 5 times
    # and nothing filled (a morning big/old rule refused them). Any coin that passed the rug screen and got a BUY with
    # value 50 + a named setup must OPEN, on live defaults, whatever its size, age, stage, call score or signal.
    heavy = dict(TAPE, **{"30s": {"buyers": 2, "sellers": 6, "sol_bought": 1.0, "sol_sold": 3.0}})
    cases = [
        ("mid graduated", dict(COIN), {"signal": "scan", "call_score": 60}, TAPE),
        ("big old graduated", dict(COIN, mcap=1_500_000, pair_age_min=2200.0), {"signal": "scan", "call_score": 85}, TAPE),
        ("big young", dict(COIN, mcap=400_000, pair_age_min=40.0), {"signal": "scan", "call_score": 70}, TAPE),
        ("small old curve", dict(COIN, stage="bonding_curve", dex="pumpfun", mcap=16000, liq_usd=None, pair_age_min=480.0),
         {"signal": "scan", "call_score": 50}, TAPE),
        ("low call score", dict(COIN), {"signal": "scan", "call_score": 20}, TAPE),
        ("watch entry", dict(COIN, mcap=900_000, pair_age_min=500.0), {"signal": "watch_entry"}, TAPE),
        ("two red flags", dict(COIN, pair_age_min=60.0, chg_1h=80.0), {"signal": "scan", "call_score": 60}, heavy),
        ("other launchpad curve", dict(COIN, mint="OtherPad111paid", stage="bonding_curve", dex="pumpfun", mcap=8000,
                                       liq_usd=None, pair_age_min=120.0), {"signal": "scan", "call_score": 60}, TAPE),
    ]
    failed = []
    for i, (name, coin, src, tape) in enumerate(cases):
        coin["mint"] = coin["mint"][:-4] + f"{i:02d}" + coin["mint"][-4:] if coin["mint"].endswith("pump") else coin["mint"] + str(i)
        monkeypatch.setattr(A, "tape_view", lambda d, m, now=None, _t=tape: dict(_t))
        # Dec 11 (Jack 6:36 AM CT): a 2 h+ coin is bought as a hold, never a flip -> the old profiles get a hold BUY
        old_ = float(coin.get("pair_age_min") or 0) >= 120
        ai = _live_ai(desk, monkeypatch, [dict(BUY50, mode="conviction_hold", story_score=75) if old_ else dict(BUY50)])
        monkeypatch.setattr(A, "tape_view", lambda d, m, now=None, _t=tape: dict(_t))
        ai._entry(dict(coin, _src=dict(src)), {"coin": {}})
        if coin["mint"] not in ai.state["open"]:
            failed.append((name, {k: v for k, v in ai.pipe.items() if k.startswith("out:")}, len(ai.client.calls)))
        ai.state["open"].clear()   # the paper wallet persists through the desk: keep slots free for the next case
        ai._save()
    assert not failed, failed


def test_ai_watch_at_40_plus_buys_smallest_size(desk, monkeypatch):
    # Jack Dec 10 7:32 PM CT "No trades?": the AI said WATCH at 35-48 on nearly every look
    w = lambda v: {"action": "WATCH", "value": v, "story_score": 30, "watch_for": "higher low with buyers back",
                   "rules_used": [], "reason": "decent, not perfect"}
    ai = _live_ai(desk, monkeypatch, [w(42), w(33)])
    ai._entry(dict(COIN, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    assert p["src"]["watch40"] == 42 and p["size_pct"] <= 4
    ai.state["open"].clear()
    ai._save()
    ai.asked.clear()
    ai.state["watch"].clear()
    ai._entry(dict(COIN, mint="Low38coin11pump", _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert not ai.state["open"] and "Low38coin11pump" in ai.state["watch"]      # under 35 stays a watch (35-39: watch35)
    heavy = dict(TAPE, **{"30s": {"buyers": 2, "sellers": 6, "sol_bought": 1.0, "sol_sold": 3.0}})
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(heavy))
    ai2 = _live_ai(desk, monkeypatch, [w(45)])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(heavy))
    ai2._entry(dict(COIN, mint="Flag2coin11pump", pair_age_min=60.0, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert not ai2.state["open"]                                                 # 2+ red flags: WATCH stays WATCH


def test_big_graduated_coin_never_marks_a_stream_px_3x_the_quote(desk, monkeypatch):
    # BITPE Dec 11 01:49Z: $1M graduated coin, stream px 2.96x the quote (inside the old 0.5-3x band) marked the
    # position and the AI judge "trimmed" it at +182% = +$33.75 fake while the quote showed -5%
    import time as _t
    buy = {"action": "BUY", "value": 55, "setup": "floor", "story_score": 25, "mode": "flip", "size_pct": 5,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [buy])
    desk.smart = None
    big = dict(COIN, mcap=1_000_000)
    ai._entry(dict(big, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    st = {"px": 2.96, "last": _t.time()}
    desk.smart = type("S", (), {"led": type("L", (), {"mints": {COIN["mint"]: st}})(), "sol_usd": 1.0})()
    ai.mark(lookup=lambda ms: {COIN["mint"]: dict(big, price_usd=0.95)})
    assert p["last_px"] == 0.95
    for _ in range(3):
        st["last"] += 0.01
        assert ai.green_watch() == []
    # a curve coin keeps the wide band (real bursts outrun the lagging quote)
    assert ai._px_band({"stage0": "bonding_curve", "mcap0": 9000}) == (0.5, 3.0)
    assert ai._px_band({"stage0": "graduated", "mcap0": 1_000_000}) == (0.5, 1.5)


def test_watch40_skips_one_sided_thin_burst(desk, monkeypatch):
    # Jack Dec 11 11:13 PM CT "Why'd we buy this" (AU79): the AI's WATCH 42 said 'one-sided thin burst, 4 of 4 dropped'
    w = {"action": "WATCH", "value": 42, "story_score": 30, "watch_for": "two-sided flow", "rules_used": [],
         "reason": "one-sided thin burst"}
    ai = _live_ai(desk, monkeypatch, [dict(w)])
    ai._entry(dict(COIN, _src={"signal": "watch_entry", "call_score": 60, "thin_burst": True}), {"coin": {}})
    assert not ai.state["open"]
    ai2 = _live_ai(desk, monkeypatch, [dict(w)])
    ai2.asked.clear()
    ai2._entry(dict(COIN, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert COIN["mint"] in ai2.state["open"]                                     # same answer without the burst buys


def test_watch40_waits_while_30s_tape_is_sell_led(desk, monkeypatch):
    # Grok #8 06:53Z Dec 11 (young sell-led coins already carry 2 entry flags; this is for old coins): WATCH-40 bought into a sell-led 30s tape (JOB, TWO) went red; wait for the flip
    w = {"action": "WATCH", "value": 42, "story_score": 30, "watch_for": "30s flips back to buyers", "rules_used": [],
         "reason": "30s sell burst"}
    sold_tape = dict(TAPE, **{"30s": {"buyers": 4, "sellers": 5, "sol_bought": 2.0, "sol_sold": 3.0}})
    ai = _live_ai(desk, monkeypatch, [dict(w)])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(sold_tape))
    ai._entry(dict(COIN, pair_age_min=900.0, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert not ai.state["open"]
    assert COIN["mint"] in ai.state["watch"]                                      # still watched, re-asked later
    ai2 = _live_ai(desk, monkeypatch, [dict(w)])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(sold_tape))
    ai2.asked.clear()
    ai2.cfg["watch40_wait_flip"] = False
    ai2.cfg["old_coin"] = {"on": False}      # a 15 h coin is never a 40-49 flip now (Jack Dec 11); test the wait alone
    ai2._entry(dict(COIN, pair_age_min=900.0, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert COIN["mint"] in ai2.state["open"]                                     # flag off = old behavior


def test_old_coins_are_not_quick_flips_and_hold_a_little(desk, monkeypatch):
    # Jack Dec 11 6:36 AM CT: no quick flips on coins a couple of hours old; hold them a little because they go up
    w = {"action": "WATCH", "value": 42, "story_score": 30, "watch_for": "x", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [dict(w)])
    ai._entry(dict(COIN, pair_age_min=300.0, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("out:old_no_flip") == 1
    buy = {"action": "BUY", "value": 55, "setup": "held floor", "story_score": 40, "mode": "flip", "size_pct": 4,
           "watch_for": "", "rules_used": [], "reason": "x"}
    # Dec 11 JOB/mihao: value 50+ 'flip' on an old coin is refused too; only a conviction hold opens
    ai1 = _live_ai(desk, monkeypatch, [dict(buy)])
    ai1._entry(dict(COIN, mint="OldFlip111pump", pair_age_min=300.0, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert not ai1.state["open"] and ai1.pipe.get("out:old_no_flip") == 1
    buy = dict(buy, mode="conviction_hold", story_score=75)
    ai2 = _live_ai(desk, monkeypatch, [dict(buy)])
    ai2._entry(dict(COIN, pair_age_min=300.0, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    p = ai2.state["open"][COIN["mint"]]
    assert p["src"].get("old_hold") is True
    # an AI sell 5 min in is kept as a hold; after hold_min it sells
    ai2.client.bodies.append({"verdict": "SELL", "reason": "flat"})
    ai2._hold(COIN["mint"], {"position": {"symbol": "E2E", "pnl_pct": -6.0}, "coin_now": {}})
    assert COIN["mint"] in ai2.state["open"]
    ai2.state["open"][COIN["mint"]]["opened_ts"] -= 25 * 60
    ai2.client.bodies.append({"verdict": "SELL", "reason": "flat"})
    ai2._hold(COIN["mint"], {"position": {"symbol": "E2E", "pnl_pct": -6.0}, "coin_now": {}})
    assert COIN["mint"] not in ai2.state["open"]


def test_thin_playbook_kill_hits_old_coins_only(desk, monkeypatch):
    # Jack Dec 11 7:56 AM CT "You need to trade more": playbook 0-1 lost on old coins (16 tr -$22.03, both halves red)
    # but made money on young ones (15 tr +$9.50). Young coins with a thin playbook still buy; old ones are refused.
    thin = dict(BUY50, value=55, playbook={"idea_new": False, "x_good": False, "little_move": True, "floor": False,
                                           "wallets_good": False})
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE))
    ai = _live_ai(desk, monkeypatch, [dict(thin)])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE))
    ai._entry(dict(COIN, mint="Young111pump", pair_age_min=30.0, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "Young111pump" in ai.state["open"]
    ai.state["open"].clear()
    ai._save()
    ai2 = _live_ai(desk, monkeypatch, [dict(thin)])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE))
    ai2._entry(dict(COIN, mint="Old1111pump", pair_age_min=300.0, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert "Old1111pump" not in ai2.state["open"] and ai2.pipe.get("out:repeat_loser")


def test_scam_link_promo_buys_smallest_size(desk, monkeypatch):
    # PINO Dec 11 14:31Z: X posts linked wallet-drainer pages dressed as gmgn/pump.fun; they were read as NEWS links
    from desk.xread import scam_domain
    for d in ("gmgncomactiv.top", "pumq-live.pro", "pumpfun-christmas-reward.onrender.com"):
        assert scam_domain(d), d
    for d in ("nypost.com", "youtube.com", "reuters.com", "zoo.ichikawa.jp", "bbc.co.uk"):
        assert not scam_domain(d), d
    ai = _live_ai(desk, monkeypatch, [dict(BUY50)])
    ai._x_heat = lambda tok: {"heat": "ordinary", "authors": 17, "posts": 20, "texts": [], "news_domains": [],
                              "scam_domains": ["gmgncomactiv.top"], "first_post_min_ago": 700}
    ai._entry(dict(COIN, _src={"signal": "watch_entry"}), {"coin": {}})
    # 15:21Z: the same drainer spam sits under many real coins, so it shrinks the buy instead of refusing it
    p = ai.state["open"][COIN["mint"]]
    assert p["size_pct"] <= 4 and p["src"]["scam_x"]
    assert not __import__("desk.xread", fromlist=["x"]).scam_domain("phantom.com")


def test_smallest_size_buy_is_not_sized_back_up_by_x(desk, monkeypatch):
    # puchi Dec 11 14:36Z: value 48 capped to 4%, then 5 bot-template X authors sized it to 5% ($25), lost -$7.84
    buy48 = dict(BUY50, value=48, size_pct=8)
    ai = _live_ai(desk, monkeypatch, [buy48])
    ai._x_heat = lambda tok: {"heat": "ordinary", "authors": 5, "posts": 5, "texts": [], "news_domains": [],
                              "scam_domains": [], "first_post_min_ago": 10}
    ai._entry(dict(COIN, pair_age_min=30.0, _src={"signal": "watch_entry"}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    assert p["size_pct"] == 4
    ai.state["open"].clear()
    ai._save()
    # a real 50+ BUY still gets the X size-up
    ai2 = _live_ai(desk, monkeypatch, [dict(BUY50, value=55, size_pct=6)])
    ai2._x_heat = ai._x_heat
    ai2._entry(dict(COIN, mint="Xsize11coinpump", pair_age_min=30.0, _src={"signal": "watch_entry"}), {"coin": {}})
    assert ai2.state["open"]["Xsize11coinpump"]["size_pct"] > 6


def test_young_watch_35_with_buyers_leading_buys_smallest(desk, monkeypatch):
    # Jack Dec 11 8:55 AM CT "quit being scary ... build some confidence": a young coin the AI rates 35-39 (WATCH) with
    # buyers leading the 30s tape opens at the smallest size; sellers leading or an old coin stays a watch
    w = lambda v: {"action": "WATCH", "value": v, "story_score": 30, "watch_for": "higher low", "rules_used": [],
                   "reason": "maybe"}
    ai = _live_ai(desk, monkeypatch, [w(37)])
    ai._entry(dict(COIN, pair_age_min=40.0, _src={"signal": "watch_entry"}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    assert p["src"]["watch35"] == 37 and p["size_pct"] <= 4 and p["src"]["watch35_grad"]
    assert "watch35_grad" in ai._shapes(p["src"]) and "watch35_curve" not in ai._shapes(p["src"])
    ai.state["open"].clear()
    ai._save()
    ai2 = _live_ai(desk, monkeypatch, [w(37)])
    ai2._entry(dict(COIN, mint="Old35coin11pump", pair_age_min=400.0, _src={"signal": "watch_entry"}), {"coin": {}})
    assert not ai2.state["open"]                                                   # old coin: stays a watch
    sell = dict(TAPE, **{"30s": {"buyers": 2, "sellers": 4, "sol_bought": 1.0, "sol_sold": 2.0}})
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(sell))
    ai3 = _live_ai(desk, monkeypatch, [w(37)])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(sell))
    ai3._entry(dict(COIN, mint="Sel35coin11pump", pair_age_min=40.0, _src={"signal": "watch_entry"}), {"coin": {}})
    assert not ai3.state["open"]                                                   # sellers leading: stays a watch


def test_watch35_treats_missing_age_as_old(desk, monkeypatch):
    # Grok #8 15:03Z: a coin with no age data read as 0 min old and passed the young check
    ai = _live_ai(desk, monkeypatch, [{"action": "WATCH", "value": 37, "story_score": 30, "watch_for": "x",
                                       "rules_used": [], "reason": "maybe"}])
    c = dict(COIN, mint="NoAge35coinpump", _src={"signal": "watch_entry"})
    c.pop("pair_age_min")
    ai._entry(c, {"coin": {}})
    assert not ai.state["open"]


def test_curve_coin_that_already_ran_is_not_bought(desk, monkeypatch):
    # Jack Dec 11 9:23 AM CT "You have to stop trading bad": 1 h+ curve coins after +50% in 1h = 25 trades -$20.31, red both halves
    ai = _live_ai(desk, monkeypatch, [dict(BUY50)])
    ran = dict(COIN, mint="Ran233coinpump", stage="bonding_curve", dex="pumpfun", mcap=6700, liq_usd=None,
               pair_age_min=1312.0, chg_1h=233.0, _src={"signal": "watch_entry"})
    ai._entry(ran, {"coin": {}})
    assert not ai.state["open"] and not ai.client.calls and ai.pipe.get("out:curve_ran") == 1
    ai2 = _live_ai(desk, monkeypatch, [dict(BUY50, value=60)])
    ai2._entry(dict(ran, mint="Cool20coinpump", chg_1h=20.0), {"coin": {}})
    assert ai2.pipe.get("out:curve_ran") is None and ai2.client.calls       # cooled: asked as usual


def test_hold_experiment_keeps_red_trades_and_sells_back_at_even(desk, monkeypatch):
    # Jack Dec 11 9:30 AM CT: "holding for a minute to 5 minutes ... then a loss. Experiment ... hold a little bit longer"
    ai = _live_ai(desk, monkeypatch, [dict(BUY50, value=60), {"verdict": "SELL", "reason": "never green, tape soft"}])
    desk.smart = None
    ai._entry(dict(COIN, pair_age_min=30.0, _src={"signal": "watch_entry"}), {"coin": {}})
    m = COIN["mint"]
    p = ai.state["open"][m]
    snap = {"position": {"symbol": "E2E", "pnl_pct": -8.0}, "coin_now": {}}
    ai._hold(m, snap)                                  # AI says SELL at -8% after a minute: held instead
    assert m in ai.state["open"] and p["src"]["hold_exp"]
    ai.mark(lookup=lambda ms: {m: dict(COIN, price_usd=p["entry_px"] * 1.02)})   # back above entry: out at even
    assert m not in ai.state["open"] and "back to even" in ai.state["closed"][-1]["exit_reason"]
    assert ai.state["closed"][-1]["src"]["hold_exp"]
    # a 30s sell burst no longer sells a red trade early (Grok 17:25Z: the tested B exit has no takeover; DONATEGG)
    ai0 = _live_ai(desk, monkeypatch, [dict(BUY50, value=60), {"verdict": "SELL", "reason": "sell burst"}])
    ai0._entry(dict(COIN, mint="Burst11coinpump", pair_age_min=30.0, _src={"signal": "watch_entry"}), {"coin": {}})
    burst = dict(TAPE, **{"30s": {"buyers": 1, "sellers": 9, "sol_bought": 0.5, "sol_sold": 6.0}})
    monkeypatch.setattr(A, "tape_view", lambda d, mm, now=None: dict(burst))
    ai0._hold("Burst11coinpump", {"position": {"symbol": "E2E", "pnl_pct": -8.0}, "coin_now": {}})
    assert "Burst11coinpump" in ai0.state["open"]
    # the takeover escape can still be switched back on
    ai2 = _live_ai(desk, monkeypatch, [dict(BUY50, value=60), {"verdict": "SELL", "reason": "sellers took over"}])
    ai2.cfg["hold_exp"] = dict(ai2.cfg.get("hold_exp") or {}, takeover_x=2.0)
    ai2._entry(dict(COIN, mint="Dump11coinpump", pair_age_min=30.0, _src={"signal": "watch_entry"}), {"coin": {}})
    assert "Dump11coinpump" in ai2.state["open"]
    dump = dict(TAPE, **{"30s": {"buyers": 1, "sellers": 9, "sol_bought": 0.5, "sol_sold": 6.0}})
    monkeypatch.setattr(A, "tape_view", lambda d, mm, now=None: dict(dump))
    ai2._hold("Dump11coinpump", {"position": {"symbol": "E2E", "pnl_pct": -8.0}, "coin_now": {}})
    assert "Dump11coinpump" not in ai2.state["open"]


def _reasons(n):
    ks = [k for k in A.REASON_KEYS if k != "buyers_leading"] + ["buyers_leading"]   # buyers_leading last (4+lead = enough)
    return {k: i < n for i, k in enumerate(ks)}


def test_buy_needs_five_reasons_and_watch_conversions_too(desk, monkeypatch):
    # Jack Dec 11 9:49 AM CT "make them off of 5 or 10 different reasons, not just it was busy in the first minute"
    ai = _live_ai(desk, monkeypatch, [dict(BUY50, value=60, reasons=_reasons(4))])
    ai._entry(dict(COIN, _src={"signal": "watch_entry"}), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("few_reasons") == 1
    ai2 = _live_ai(desk, monkeypatch, [dict(BUY50, value=60, reasons=_reasons(6))])
    ai2._entry(dict(COIN, mint="Six6reasonspump", _src={"signal": "watch_entry"}), {"coin": {}})
    p = list(ai2.state["open"].values())[0]
    assert p["src"]["reasons"] == 6 and p["src"]["reasons_miss"]
    ai2.state["open"].clear()
    ai2._save()
    w = {"action": "WATCH", "value": 37, "story_score": 30, "watch_for": "higher low", "rules_used": [], "reason": "maybe",
         "reasons": _reasons(4)}
    ai3 = _live_ai(desk, monkeypatch, [w])
    ai3.cfg["reasons_watch_gate"] = True
    ai3._entry(dict(COIN, mint="Four4w35coinpump", pair_age_min=40.0, _src={"signal": "watch_entry"}), {"coin": {}})
    assert not ai3.state["open"] and ai3.pipe.get("watch35") is None   # gate on: watch35 needs 5 reasons
    ai4 = _live_ai(desk, monkeypatch, [dict(w, value=44)])
    ai4.cfg["reasons_watch_gate"] = True
    ai4._entry(dict(COIN, mint="Four4w40coinpump", pair_age_min=40.0, _src={"signal": "watch_entry"}), {"coin": {}})
    assert not ai4.state["open"] and ai4.pipe.get("watch40") is None   # watch40 too
    # Jack Dec 11 10:02 PM CT "Wow it's dead": by default the reasons gate is off for watch conversions (tagged)
    ai6 = _live_ai(desk, monkeypatch, [dict(w, value=44)])
    ai6._entry(dict(COIN, mint="Four4loosecoinpump", pair_age_min=40.0, _src={"signal": "watch_entry"}), {"coin": {}})
    p6 = ai6.state["open"].get("Four4loosecoinpump")
    assert p6 is not None and p6["src"].get("reasons_loose") is True and p6["src"].get("watch40") == 44
    ai5 = _live_ai(desk, monkeypatch, [dict(w, value=44, reasons=_reasons(6))])
    ai5._entry(dict(COIN, mint="Six6w40coinpump", pair_age_min=40.0, _src={"signal": "watch_entry"}), {"coin": {}})
    assert ai5.pipe.get("watch40") == 1                                # 6 reasons: converts as before


def test_micro_curve_coin_counts_tape_reasons_not_x(desk, monkeypatch):
    # Grok #8 15:57Z: on a $3-15k curve coin story/X/hold are almost always 'no'; X must never be a gate (Jack)
    tape = {k: False for k in A.REASON_KEYS}
    tape.update(floor=True, buyers_leading=True, volume_live=True)   # 3 tape reasons incl. buyers leading, no X/story
    micro = dict(COIN, mint="Micro5kcurvepump", stage="bonding_curve", dex="pumpfun", mcap=5000, liq_usd=None,
                 pair_age_min=50.0, chg_1h=40.0, _src={"signal": "watch_entry"})
    ai = _live_ai(desk, monkeypatch, [dict(BUY50, value=55, reasons=tape)])
    ai._entry(micro, {"coin": {}})
    assert ai.pipe.get("few_reasons") is None and ai.state["open"]
    p = list(ai.state["open"].values())[0]
    assert p["src"]["reasons_tape"] == 3
    ai.state["open"].clear()
    ai._save()
    weak = dict(tape, buyers_leading=False)                             # 2 tape reasons: stays a watch
    ai2 = _live_ai(desk, monkeypatch, [dict(BUY50, value=55, reasons=weak)])
    ai2._entry(dict(micro, mint="Micro5kweakpump"), {"coin": {}})
    assert not ai2.state["open"] and ai2.pipe.get("few_reasons") == 1


def test_four_reasons_with_buyers_leading_is_enough(desk, monkeypatch):
    # Grok #8 16:29Z: buyers leading is the only reason that separates in $ both halves; 4-5 reasons = 6+
    four = {k: False for k in A.REASON_KEYS}
    four.update(buyers_leading=True, floor=True, story=True, volume_live=True)
    ai = _live_ai(desk, monkeypatch, [dict(BUY50, value=55, reasons=four)])
    ai._entry(dict(COIN, mint="Four4buyleadpump", _src={"signal": "watch_entry"}), {"coin": {}})
    assert ai.state["open"] and ai.pipe.get("few_reasons") is None
    ai.state["open"].clear()
    ai._save()
    no_lead = dict(four, buyers_leading=False, x_talk=True)
    ai2 = _live_ai(desk, monkeypatch, [dict(BUY50, value=55, reasons=no_lead)])
    ai2._entry(dict(COIN, mint="Four4nolead1pump", _src={"signal": "watch_entry"}), {"coin": {}})
    assert not ai2.state["open"] and ai2.pipe.get("few_reasons") == 1


def test_raw_scan_buy_becomes_a_watch_and_buys_on_the_relook(desk, monkeypatch):
    # PLAYBOOK section 2: raw scan buys +50% 16%/9% vs watch_entry 36%/27% (both halves)
    ai = _live_ai(desk, monkeypatch, [dict(BUY50, value=55), dict(BUY50, value=55)])
    ai.cfg["scan_buy_watch"] = True
    ai._entry(dict(COIN, mint="Scan2watchcoinpump", _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("scan_watch") == 1 and "Scan2watchcoinpump" in ai.state["watch"]
    ai._entry(dict(COIN, mint="Scan2watchcoinpump", _src={"signal": "watch_entry"}), {"coin": {}})
    assert "Scan2watchcoinpump" in ai.state["open"]                    # the re-look buys


def test_watch_climb_shadow_logs_once_and_never_buys(desk, monkeypatch, caplog):
    # Grok #8 00:01Z Dec 12: 3rd+ watch answer, above the first-watch price, 30s not sell-led = best slice so far but
    # red both halves (-0.83/-1.89 per trade) -> shadow log only, graded at day end
    import logging
    import time as _t
    w = {"action": "WATCH", "value": 33, "story_score": 30, "watch_for": "x", "rules_used": [], "reason": "x"}
    ai = _live_ai(desk, monkeypatch, [dict(w), dict(w)])
    ai.state["watch"][COIN["mint"]] = {"symbol": "E2E", "t0": _t.time() - 600, "px0": 0.8, "liq0": 30000, "looks": 2,
                                       "last_look": 0.0, "hi": 0.0, "lo": 0.0, "src": {}}
    caplog.set_level(logging.INFO)
    for _ in range(2):
        ai.asked.clear()
        ai._entry(dict(COIN, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert not ai.state["open"]
    rows = [r.getMessage() for r in caplog.records if r.getMessage().startswith("WATCH_CLIMB_SHADOW")]
    assert len(rows) == 1 and '"pct": 25.0' in rows[0]
    assert ai.pipe.get("watch_climb_shadow") == 1


def test_past_lookalikes_note_uses_first_passage_labels(desk, monkeypatch):
    # Jack Dec 11 6:34 PM CT "dial in these brains" + ChatGPT review 02:00Z Dec 12: the base rate shown next to p_take is
    # the same target (+20 before -35 within 30 min of a past look), labelled on the coin's own path
    ai = _live_ai(desk, monkeypatch, [])
    f = ai._look_feats(90.0, "graduated", 60000, 4.0, 4.0, 1.0)
    ai.follow.labels.clear()
    for i in range(10):
        ai.follow.labels.append({"mint": f"m{i}", "symbol": f"W{i}", "t": 1000.0 * i, "feats": f,
                                 "label": "take" if i < 3 else "floor" if i < 5 else "neither"})
    ai.follow.labels.append({"mint": "u", "symbol": "U", "t": 1.0, "feats": f, "label": "unknown"})
    ai.follow.labels.append({"mint": "o", "symbol": "OTHER", "t": 2.0, "label": "take",
                             "feats": ai._look_feats(3.0, "bonding_curve", 5000, 80.0, 0.0, 3.0)})
    tok = dict(COIN, _src={})
    note = ai._lookalikes_note(tok, TAPE)
    assert note and "10 earlier AI looks at coins shaped like this: 3 went +20% before -35% within 30 min (30%)" in note
    assert "2 hit -35% first" in note
    assert "OTHER" not in note and "U," not in note
    assert tok["_src"]["look_n"] == 10 and tok["_src"]["look_hit"] == 30
    assert "p_take" in A.ENTRY_SCHEMA["required"]
    ai.follow.labels.clear()
    assert ai._lookalikes_note(dict(COIN), TAPE) is None                      # too few labels = no note


def test_first_passage_label_ignores_when_our_position_exited():
    # ChatGPT review 02:00Z Dec 12 (regression): the same future price path gets the same label whether we sold after
    # 12 seconds or held; it used to count 'mfe while held', so an early sell before a +25% run read as a miss
    from desk import callfollow
    labels = []
    for sell_early in (True, False):
        cf = callfollow.CallFollow(None)
        cf.called({"mint": "P1", "symbol": "P", "price_usd": 1.0}, {}, now=0.0)
        cf.anchor("P1", 1.0, kind="BUY", p_take=30, now=0.0)
        if sell_early:
            cf.event("AI_OPEN", {"mint": "P1"})
            cf.event("AI_CLOSE", {"mint": "P1", "exit_px": 0.98, "pnl_pct": -7.0})
        for t, px in ((60, 1.02), (180, 1.08), (300, 1.25), (600, 0.6)):
            cf.tick({"P1": {"price_usd": px}}, now=float(t))
        labels.append([r["label"] for r in cf.labels])
    assert labels[0] == labels[1] == ["take"]
    cf = callfollow.CallFollow(None)
    cf.called({"mint": "R1", "symbol": "R", "price_usd": 1.0}, {}, now=0.0)
    cf.anchor("R1", 1.0, now=0.0)
    cf.event("AI_CLOSE", {"mint": "R1", "rug": True, "pnl_pct": -99})
    assert list(cf.labels) == []                                                    # our heuristic rug exit never labels
    cf = callfollow.CallFollow(None)
    cf.called({"mint": "Q1", "symbol": "Q", "price_usd": 1.0}, {}, now=0.0)
    cf.anchor("Q1", 1.0, now=0.0)
    cf.tick({"Q1": {"price_usd": 1.05}}, now=60.0)
    cf.tick({}, now=1900.0)
    assert [r["label"] for r in cf.labels] == ["unknown"]                       # too few prices = unknown, excluded


def _final_on(ai):
    ai.cfg["final_check"] = dict(A.DEFAULTS["final_check"], on=True)


def test_final_check_sonnet_confirms_or_vetoes_a_buy(desk, monkeypatch):
    # Jack Dec 11 6:37 PM CT "Yes": Sonnet 5.5 on the final buy decisions only (+~$2/day, own budget)
    buy = {"action": "BUY", "value": 55, "setup": "held floor, buyers back", "story_score": 40, "mode": "flip", "size_pct": 5,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x", "p_take": 40}
    watch = dict(buy, action="WATCH", value=38, p_take=20, watch_for="higher low", reason="sellers ahead")
    ai = _live_ai(desk, monkeypatch, [dict(buy), dict(buy)])
    _final_on(ai)
    ai._entry(dict(COIN, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    assert p["src"]["final"]["action"] == "BUY" and p["src"]["final"]["haiku"]["value"] == 55
    assert ai.client.calls[1]["model"] == "claude-sonnet-5-5" and ai.client.calls[0]["model"] == "claude-haiku-5-5"
    assert ai.spend["final"]["day_calls"] == 1 and ai.spend.get("day_calls", 0) == 1   # Sonnet booked apart from Haiku
    ai2 = _live_ai(desk, monkeypatch, [dict(buy), dict(watch)])
    _final_on(ai2)
    ai2._entry(dict(COIN, mint="Veto1coin11pump", _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert "Veto1coin11pump" not in ai2.state["open"] and "Veto1coin11pump" in ai2.state["watch"] and ai2.pipe.get("out:final_veto") == 1
    ai3 = _live_ai(desk, monkeypatch, [dict(buy)])
    _final_on(ai3)
    ai3.spend["final"] = {"day": __import__("time").strftime("%Y-%m-%d", __import__("time").gmtime()), "day_usd": 9.0,
                          "month": __import__("time").strftime("%Y-%m", __import__("time").gmtime()), "usd": 9.0}
    ai3._entry(dict(COIN, mint="Cap1coin11pump", _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    assert "Cap1coin11pump" in ai3.state["open"] and ai3.pipe.get("final_over_cap") == 1     # over budget = Haiku decides


def test_curve_buys_open_at_the_minimum_stake(desk, monkeypatch):
    # Grok #8 01:23Z Dec 12: curve entries -20% median at 30 min, nothing separates them -> smallest size, keep trading
    buy = {"action": "BUY", "value": 60, "setup": "held floor", "story_score": 40, "mode": "flip", "size_pct": 10,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x", "p_take": 40}
    ai = _live_ai(desk, monkeypatch, [dict(buy)])
    ai.cfg["old_coin"] = {"on": False}
    ai.cfg["spike_wait"] = {"on": False}
    ai._entry(dict(COIN, mint="Curve1coin1pump", stage="bonding_curve", pair_age_min=30.0,
                   _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    p = ai.state["open"].get("Curve1coin1pump")
    assert p is not None and p["size_pct"] <= 4 and p["src"].get("curve_min_stake") == 10


def test_first_passage_label_edge_cases_from_grok_review():
    # Grok #8 02:04Z: no silent anchor drops, a cut-short window is unknown (not neither), a coin whose price vanishes
    # after a 20%+ fall is a floor, and every label row carries its anchor price + max sample gap
    from desk import callfollow
    cf = callfollow.CallFollow(None)
    cf.called({"mint": "A1", "symbol": "A", "price_usd": 1.0}, {}, now=0.0)
    for i in range(33):
        cf.anchor("A1", 1.0, now=60.0 * i)
    assert [r["label"] for r in cf.labels] == ["unknown", "unknown"]            # 2 pushed out, counted
    cf = callfollow.CallFollow(None, follow_s=7200)
    cf.called({"mint": "C1", "symbol": "C", "price_usd": 1.0}, {}, now=0.0)
    cf.anchor("C1", 1.0, now=6600.0)
    for t in (6700, 6800, 6900, 7000):
        cf.tick({"C1": {"price_usd": 1.01}}, now=float(t))
    cf.finish([], now=7300.0)
    assert cf.labels[-1]["label"] == "unknown"                                  # 12 min seen of 30 = censored
    cf = callfollow.CallFollow(None)
    cf.called({"mint": "G1", "symbol": "G", "price_usd": 1.0}, {}, now=0.0)
    cf.anchor("G1", 1.0, now=0.0, src="quote")
    cf.tick({"G1": {"price_usd": 0.75}}, now=60.0)
    cf.tick({}, now=120.0)
    cf.tick({}, now=500.0)
    row = cf.labels[-1]
    assert row["label"] == "floor" and row["px0"] == 1.0 and row["src"] == "quote" and row["gap_max_s"] == 60



def test_label_backfill_seeds_once_and_stays_apart(desk, monkeypatch, tmp_path):
    # Grok #8 02:10Z Dec 12: 438 historical buy labels seeded as BUY_BACKFILL, joined to our closed rows for features
    ai = _live_ai(desk, monkeypatch, [])
    ai.follow.labels.clear()
    ai.follow.labels.append({"kind": "BUY_BACKFILL", "rev": 1, "label": "take", "feats": {}})   # an old seed is replaced
    f = tmp_path / "b.csv"
    lines = ["id,entry_utc,ct_day,held_min,hit20_while_held,label,rug"]
    ai.state["closed"] = []
    for i in range(9):
        ai.state["closed"].append({"id": f"AI-X{i}", "mint": f"bm{i}", "symbol": f"B{i}", "pair_age_min": 90.0,
                                   "stage": "graduated", "mcap0": 60000, "chg5_0": 4.0,
                                   "tape0": {"30s": {"sol_bought": 4.0, "sol_sold": 1.0}}})
        lines.append(f"AI-X{i},2026-12-10T0{i}:00:00Z,2026-12-10,5,0,{'take' if i < 3 else 'floor'},0")
    lines.append("AI-missing,2026-12-10T00:00:00Z,2026-12-10,5,0,take,0")
    ai.state["closed"].append({"id": "AI-RUGTAKE", "mint": "rt1", "symbol": "RT", "pair_age_min": 90.0, "stage": "graduated",
                               "mcap0": 60000, "chg5_0": 4.0, "tape0": {}})
    lines.append("AI-RUGTAKE,2026-12-10T00:00:00Z,2026-12-10,5,0,unknown,1")   # contract v3: unknown never seeded, rug is info only
    f.write_text("\n".join(lines) + "\n")
    assert ai._seed_label_backfill(str(f)) == 9
    assert ai._seed_label_backfill(str(f)) == 0                                  # once
    tok = dict(COIN, _src={})
    note = ai._lookalikes_note(tok, TAPE)
    assert "9 of our past BUYS shaped like this (Dec 9-11): 3 went +20% before -35% (33%), 6 hit -35% first" in note
    assert "earlier AI looks" not in note and tok["_src"]["look_buy_hit"] == 33
    import os
    dd = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(A.__file__))), "docs", "data")
    assert sum(1 for _ in open(os.path.join(dd, "label_backfill_438_rev5_closedbar.csv"))) == 439
    # rev 6 (Grok 04:53Z): the fill-anchored label wins where we have one; a fill > 50% off the closed bar = unknown
    g = tmp_path / "fill.csv"
    g.write_text("id,label,why,entry_px,t0,event_bar_t,gap_max_s,nbars_full,off_vs_closedbar_pct\n"
                 "AI-X0,floor,,1,1,1,60,29,12.0\nAI-X1,take,,1,1,1,60,29,10664.4\n")
    ai.follow.labels.clear()
    assert ai._seed_label_backfill(str(f), str(g)) == 8
    labs = {r["symbol"]: (r["label"], r["anchor"]) for r in ai.follow.labels}
    assert labs["B0"] == ("floor", "fill") and "B1" not in labs and labs["B2"] == ("take", "closed_bar")


def test_jack_profile_buys_size_to_supply_share(desk, monkeypatch):
    # Jack Dec 11 8:13-8:48 PM CT: $5-20k coins 5 min-3 h old buy ~0.75% of supply ($25-200), "It's paper!"
    buy = {"action": "BUY", "value": 60, "setup": "held floor", "story_score": 40, "mode": "flip", "size_pct": 4,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x", "p_take": 40}
    ai = _live_ai(desk, monkeypatch, [dict(buy), dict(buy)])
    ai.cfg["old_coin"] = {"on": False}
    ai.cfg["spike_wait"] = {"on": False}
    ai._entry(dict(COIN, mint="Jack1coin1pump", stage="bonding_curve", pair_age_min=30.0, mcap=12000.0, fdv=12000.0,
                   liq_usd=50000.0, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    p = ai.state["open"].get("Jack1coin1pump")
    assert p is not None and p["src"]["jack_profile"]["usd"] == 90.0 and abs(p["size_usd"] - 90.0) < 0.01
    assert "curve_min_stake" not in p["src"]
    ai._entry(dict(COIN, mint="Baby2coin2pump", stage="bonding_curve", pair_age_min=30.0, mcap=40000.0, fdv=40000.0,
                   liq_usd=50000.0, _src={"signal": "watch_entry", "call_score": 60}), {"coin": {}})
    q = ai.state["open"].get("Baby2coin2pump")
    assert q is not None and "jack_profile" not in q["src"] and q["size_usd"] <= 20.0   # above $20k: curve minimum


def test_label_is_exit_invariant_and_needs_coverage():
    # ChatGPT P1s (PR #8 04:31Z Dec 12): (1) a heuristic 'safety: rug' close flag never decides a label and nothing after
    # t0+30 min can set one; (2) 3 early quotes then 27 min unseen is unknown, not neither (tail gap counted)
    from desk import callfollow
    path = ((60, 1.02), (120, 1.05), (300, 1.25))
    out = []
    for rug_close in (True, False):
        cf = callfollow.CallFollow(None)
        cf.called({"mint": "E1", "symbol": "E", "price_usd": 1.0}, {}, now=0.0)
        cf.anchor("E1", 1.0, now=0.0)
        if rug_close:
            cf.event("AI_OPEN", {"mint": "E1"})
            cf.event("AI_CLOSE", {"mint": "E1", "rug": True, "pnl_pct": -40, "exit_reason": "safety: rug dump"})
        for t, px in path:
            cf.tick({"E1": {"price_usd": px}}, now=float(t))
        out.append([r["label"] for r in cf.labels])
    assert out[0] == out[1] == ["take"]
    cf = callfollow.CallFollow(None)                                               # rug close at 31.7 min: no label
    cf.called({"mint": "O1", "symbol": "O", "price_usd": 1.0}, {}, now=0.0)
    cf.anchor("O1", 1.0, now=1000.0)
    for t in range(1060, 2800, 120):
        cf.tick({"O1": {"price_usd": 1.01}}, now=float(t))
    cf.event("AI_CLOSE", {"mint": "O1", "rug": True, "pnl_pct": -99})
    assert list(cf.labels) == []
    cf.tick({"O1": {"price_usd": 0.3}}, now=2900.0)                                # past the window: can't make a floor
    assert [r["label"] for r in cf.labels] == ["neither"]
    cf = callfollow.CallFollow(None)                                               # vanish after the window != floor
    cf.called({"mint": "V1", "symbol": "V", "price_usd": 1.0}, {}, now=0.0)
    cf.anchor("V1", 1.0, now=0.0)
    for t in range(60, 1800, 120):
        cf.tick({"V1": {"price_usd": 0.78}}, now=float(t))
    cf.tick({}, now=1850.0)
    cf.tick({}, now=2200.0)
    assert cf.labels[-1]["label"] == "neither"
    cf = callfollow.CallFollow(None)                                               # 3 early quotes then 27 min gap
    cf.called({"mint": "T1", "symbol": "T", "price_usd": 1.0}, {}, now=0.0)
    cf.anchor("T1", 1.0, now=0.0)
    for t in (60, 120, 180):
        cf.tick({"T1": {"price_usd": 1.01}}, now=float(t))
    cf.tick({"T1": {"price_usd": 1.01}}, now=1801.0)
    row = cf.labels[-1]
    assert row["label"] == "unknown" and row["tail_gap_s"] == 1620 and row["gap_max_s"] == 1620 and row["last_obs_min"] == 3.0


def test_fill_premium_halves_size_never_skips(desk, monkeypatch):
    # Grok #8 04:59Z Dec 12: buys filled > +10% over the last fully closed 1-min bar lost -$1.97/-$1.70 per trade on
    # Dec 10/11 (47%/62% never green) vs -$0.58 -> weight, not a gate: half size, src.fill_premium_pct on every buy
    import time as _t
    now = _t.time()
    mn = int(now // 60)
    bars = [[mn - 2, 1.0, 1.0, 1.0, 1.0], [mn - 1, 1.0, 1.1, 1.0, 1.0], [mn, 1.0, 1.4, 1.0, 1.3]]   # last bar still open
    assert A.fill_premium_pct(bars, 1.3, 1.0, now) == 30.0          # vs the closed bar (1.0), not the open one
    assert A.fill_premium_pct(bars, 1.05, 1.0, now) == 5.0
    assert A.fill_premium_pct(bars, 100.0, 1.0, now) is None        # unit mismatch, not a premium
    assert A.fill_premium_pct([], 1.0, 1.0, now) is None
    ai = _live_ai(desk, monkeypatch, [])
    sol = 100.0
    desk.smart = type("S", (), {"sol_usd": sol, "led": None})()
    monkeypatch.setattr(A, "px_bars", lambda d, m: [[mn - 1, 1e-7, 1e-7, 1e-7, 1e-7]])
    hot = dict(COIN, mint="Prem1coin1pump", price_usd=1.3e-5, _src={"signal": "watch_entry"})
    calm = dict(COIN, mint="Calm1coin1pump", price_usd=1.02e-5, _src={"signal": "watch_entry"})
    p1 = ai.open(hot, 8, "flip", "x")
    p2 = ai.open(calm, 8, "flip", "x")
    assert p1 is not None and p1["src"]["fill_premium_pct"] == 30.0 and p1["src"]["fill_premium_half"] is True
    assert p2["src"]["fill_premium_pct"] == 2.0 and "fill_premium_half" not in p2["src"]
    assert abs(p1["size_usd"] * 2 - p2["size_usd"]) < 0.02
    assert 0 <= p1["src"]["fill_premium_bar_age_s"] <= 60
    # Grok 05:05Z: a stale reference bar (quiet coin, last closed bar 6 min old) is logged, never halves
    monkeypatch.setattr(A, "px_bars", lambda d, m: [[mn - 7, 1e-7, 1e-7, 1e-7, 1e-7]])   # closed >= 6 min ago, never on the 300 s edge
    p3 = ai.open(dict(COIN, mint="Stale1coin1pump", price_usd=1.3e-5, _src={"signal": "watch_entry"}), 8, "flip", "x")
    assert p3["src"]["fill_premium_pct"] == 30.0 and p3["src"]["fill_premium_bar_age_s"] >= 360
    assert "fill_premium_half" not in p3["src"] and abs(p3["size_usd"] - p2["size_usd"]) < 0.02
