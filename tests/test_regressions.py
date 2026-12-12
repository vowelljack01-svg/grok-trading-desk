"""REGRESSION WALL (Jack Dec 11 7:50 AM CT: "It's like we're refixing the same stuff every day").

Every bug class that ever booked fake money or stopped trading has a test here, or is named in BUG_CLASSES with the test
that guards it. The Dockerfile runs the whole suite, so a deploy fails if any of them comes back. When a new bug class
shows up: add its test AND a line to BUG_CLASSES."""
import importlib
import json
import os
import time

from desk import pricecheck
from tests.test_aitrader import TOK, _ai, _live

DATA = os.path.join(os.path.dirname(__file__), "data", "closes_dec10_11.json")
KNOWN_FAKES = {"AI-call-8H6a-1796930770", "AI-BITPE-4y9v-1796953299", "AI-AU79-CQAQ-1796965769",
               "AI-Jimothy-Ge87-1796975288"}

# bug class -> the test(s) that keep it dead (module, function)
BUG_CLASSES = {
    "a loose WATCH->BUY conversion (under 5 reasons) promised the smallest stake but Jack-profile / brain size-ups opened it at $30-75 (Grok 14:23Z Dec 12)": [("tests.test_regressions", "test_loose_watch_conversion_stays_at_the_smallest_stake")],
    "a graduated pool printing a market cap 100x+ its liquidity (NBR pumpswap pools, Grok 13:39Z Dec 12) sized like any coin; now a smallest-stake spoof_risk tag (not a block: 100x pools can be sellable)": [("tests.test_regressions", "test_spoofed_pool_price_is_a_launch_block")],
    "loss memory killed a shape on every trade against a synthetic $0 baseline when no trades lacked it (ChatGPT 10:29Z)": [("tests.test_regressions", "test_loss_memory_needs_real_controls_in_both_halves")],
    "loss memory killed every common shape because the whole book was red (absolute -$1/tr bar), 0 buys 2 h (Dec 12 09:51Z)": [("tests.test_regressions", "test_loss_memory_only_kills_shapes_worse_than_the_rest")],
    "a stale watch40/watch35 tag from an earlier look made a fresh AI BUY skip the Sonnet final + few-reasons checks (ChatGPT 09:28Z)": [("tests.test_regressions", "test_stale_watch40_tag_never_makes_a_fresh_ai_buy_skip_the_final_check")],
    "fit_all graded H1/H2 EV with a 'neither' value computed from held-out rows (ChatGPT 06:31Z)": [("tests.test_tradebrain", "test_held_out_neither_returns_cannot_change_earlier_ev_or_rank")],
    "boot rows stamped an AI answer given up to 60 s after the call as a call-time input (ChatGPT 06:31Z)": [("tests.test_tradebrain", "test_boot_rows_use_ai_first_only_when_given_at_call_time")],
    "H2 calibration used H1 outcomes not yet available at H2's prediction time": [("tests.test_tradebrain", "test_unavailable_h1_outcomes_cannot_change_h2_calibration"), ("tests.test_tradebrain", "test_h2_calibrator_receives_only_mature_h1_outcomes")],
    "call_book stored only the LATEST AI answer, so replays read a later BUY as a call-time input (ChatGPT 05:34Z)": [("tests.test_regressions", "test_call_follow_freezes_the_first_ai_answer")],
    "deploy overlap: two containers took the same audit_log seq and the new one crashed on SERVICE_START (05:05Z Dec 12)": [("tests.test_regressions", "test_audit_append_retries_when_another_process_took_the_seq")],
    "a finished CALL_FOLLOW record stayed in the saved state up to 60 s and was logged again after a deploy (research loop 05:16Z)": [("tests.test_regressions", "test_call_follow_finish_saves_at_once_so_a_restart_never_relogs")],
    "lookalike base rate for p_take counted +20 only while we held, so early sells read as misses (ChatGPT review)": [("tests.test_pipeline", "test_first_passage_label_ignores_when_our_position_exited")],
    "a heuristic rug close flag or an out-of-window event set a label, and 3 early quotes then 27 min unseen read as neither (ChatGPT 04:31Z)": [("tests.test_pipeline", "test_label_is_exit_invariant_and_needs_coverage")],
    "quoted curve converted with impossible reserves (millions of SOL) would book fake prices/flow": [("tests.test_regressions", "test_quoted_curve_with_impossible_reserves_is_skipped")],
    "pump.fun curves quoted in WBTC/USDC read as empty trades, so no live tape and rug-blocked (ECASH +172%)": [("tests.test_regressions", "test_pump_curve_quoted_in_wbtc_gets_a_live_tape")],
    "fresh migration pool buy filled at a stale quote 1.6x the new pool, floor -40% in 2 s (NOSWAPS)": [("tests.test_regressions", "test_fresh_migration_pool_buy_fills_at_the_pool_price")],
    "sells never learned from what the coin did after (Jack 'learn from bad exits', NOSWAPS)": [("tests.test_regressions", "test_exit_book_grades_sells_and_feeds_the_judge")],
    "exit review booked a price seen after its 30-min window as the 30-min path (ChatGPT P1 7654452560)": [("tests.test_callfollow", "test_exit_review_only_counts_prices_inside_the_30_min_window")],
    "curve buy filled at a stale quote far above the live curve price, instant fake floor loss (QUANTA)": [("tests.test_regressions", "test_curve_buy_fills_at_the_live_curve_price_below_a_stale_quote")],
    "held spike buys silently dropped on every deploy (in-memory only) and at the 30-min expiry": [("tests.test_spike_wait", "test_spike_wait_survives_a_restart_and_buys_at_expiry")],
    "raw scan straight to a buy (worst entry path: +50% 16%/9% vs watch_entry 36%/27%)": [("tests.test_pipeline", "test_raw_scan_buy_becomes_a_watch_and_buys_on_the_relook")],
    "4 reasons with buyers leading refused although it beats 6+ without (Grok 16:29Z)": [("tests.test_pipeline", "test_four_reasons_with_buyers_leading_is_enough")],
    "young curve coins with strong money flow held back only because nobody posted on X yet": [("tests.test_aitrader", "test_quiet_fresh_coin_with_money_pouring_in_goes_to_the_ai")],
    "call score did not rank runners (flat ~20% at every score)": [("tests.test_callscore", "test_live_flow_ranks_curve_runners_above_duds")],
    "zero X talk acting as a buy gate on micro curve coins via the 5-of-9 reasons": [("tests.test_pipeline", "test_micro_curve_coin_counts_tape_reasons_not_x")],
    "real old closes quarantined for missing price fields (Dec 11 13:57Z)": [("tests.test_regressions", "test_old_rows_without_price_fields_are_not_quarantined")],
    "one-dimensional buys (watch40/watch35 or a BUY on one tell) without 5+ of 9 reasons": [("tests.test_pipeline", "test_buy_needs_five_reasons_and_watch_conversions_too")],
    "red trades sold in 1-5 min, never given time to come back (hold experiment)": [("tests.test_pipeline", "test_hold_experiment_keeps_red_trades_and_sells_back_at_even")],
    "young red trade sold on a 30s sell burst inside the hold window (DONATEGG -22%)": [("tests.test_pipeline", "test_hold_experiment_keeps_red_trades_and_sells_back_at_even")],
    "buying 1 h+ old curve coins that already ran 50%+ in the hour (Patrick)": [("tests.test_pipeline", "test_curve_coin_that_already_ran_is_not_bought")],
    "stacked perps cut back to first fill (one-time Dec 11)": [("tests.test_cbbreakout", "test_one_time_unstack_cuts_positions_back_to_the_first_fill")],
    "perps bot blind to its own open perps, stacked BTC/ETH 9x shorts on every bar/deploy": [("tests.test_cbbreakout", "test_open_perp_is_never_stacked_after_a_restart")],
    "phishing/drainer links read as NEWS, coin bought (PINO)": [("tests.test_pipeline", "test_scam_link_promo_buys_smallest_size")],
    "smallest-size buy sized back up by X talk (puchi $25 at value 48)": [("tests.test_pipeline", "test_smallest_size_buy_is_not_sized_back_up_by_x")],
    "stream price 21x the quote marks/sells ('call' +2056%)": [("tests.test_pipeline", "test_stream_outlier_21x_the_quote_never_marks_or_sells")],
    "stream px 3x the quote on a big graduated coin (BITPE +168%)": [("tests.test_regressions", "test_guard_caps_a_graduated_exit_at_the_agreed_high")],
    "impossible rug sell bigger than the pool (AU79 -97.5%)": [("tests.test_regressions", "test_real_fakes_are_flagged_and_real_trades_pass")],
    "quote from another pool books a fake rug floor (Jimothy -66.6%)": [("tests.test_aitrader", "test_quote_outlier_does_not_book_a_fake_rug_floor"),
                                                                        ("tests.test_regressions", "test_guard_books_a_crash_print_at_the_live_pool_price")],
    "real rug still books the crash": [("tests.test_regressions", "test_guard_lets_a_real_rug_book_the_crash")],
    "anything impossible that slips through is quarantined at close": [("tests.test_regressions", "test_impossible_close_is_quarantined_at_once")],
    "old unaudited rows are quarantined by the self-check": [("tests.test_regressions", "test_book_self_check_quarantines_old_rows")],
    "SOL/USD estimate drift inflates every stream price": [("tests.test_smartmoney", "test_exchange_sol_usd_anchors_the_swap_estimate")],
    "fill at a stale quote far from the pool": [("tests.test_aitrader", "test_buy_fills_at_fresh_live_price_when_quote_lags"),
                                                ("tests.test_aitrader", "test_buy_fills_at_live_price_when_quote_sits_above_the_pool"),
                                                ("tests.test_pipeline", "test_no_buy_when_live_price_and_quote_disagree")],
    "known fake closes voided once": [("tests.test_pipeline", "test_known_fake_close_is_voided_once")],
    "X reads run out overnight (AI blind all morning)": [("tests.test_aitrader", "test_x_reads_are_paced_through_the_day"),
                                                         ("tests.test_regressions", "test_x_read_budget_lasts_the_day")],
    "voided trades counted in the loss memory": [("tests.test_regressions", "test_loss_memory_ignores_voided_trades")],
    "an AI BUY refused after the AI said buy": [("tests.test_pipeline", "test_every_ai_buy_fills_whatever_the_coin")],
    "old coins bought as quick flips at value 50 (mihao, JOB Dec 11)": [("tests.test_pipeline", "test_old_coins_are_not_quick_flips_and_hold_a_little")],
    "dev-bag rug block forgotten when the dev rolled out of the tape window (BF -42% Dec 11)": [("tests.test_regressions", "test_dev_bag_block_is_remembered_after_the_dev_leaves_the_tape_window")],
    "re-buy of a coin that already lost for us (JOB Dec 11)": [("tests.test_aitrader", "test_rebuy_of_a_loser_is_refused_and_caller_ring_x_goes_in_at_half_size")],
}


def test_every_bug_class_has_a_live_test():
    missing = []
    for bug, refs in BUG_CLASSES.items():
        for mod, fn in refs:
            if not callable(getattr(importlib.import_module(mod), fn, None)):
                missing.append(f"{bug}: {mod}::{fn}")
    assert not missing, "regression test missing: " + "; ".join(missing)


def test_real_fakes_are_flagged_and_real_trades_pass():
    # 174 real closes Dec 10 14:00Z - Dec 11 13:50Z: the 4 known fakes fail the audit, every other row passes
    rows = json.load(open(DATA))
    flagged = {r["id"] for r in rows if pricecheck.audit_close(r)}
    assert flagged == KNOWN_FAKES


def _open(ai, stage="graduated"):
    tok = dict(TOK, stage=stage)
    p = ai.open(tok, 5, "flip", "test")
    assert p
    return p


def test_guard_caps_a_graduated_exit_at_the_agreed_high(desk, monkeypatch):
    # BITPE Dec 11 01:49Z: sold at "+182%" while both price sources only ever agreed on +4.4%
    ai = _ai(desk, monkeypatch, [])
    p = _open(ai)
    p["high"], p["last_px"] = 1.044, 2.96
    row = ai.close("AIm1nt", "AI trim: up 182%")
    assert abs(row["exit_px"] - 1.044 * 1.10) < 1e-9 and row.get("px_guard") and not row.get("quarantined")
    assert row["pnl_pct"] < 12


def test_guard_books_a_crash_print_at_the_live_pool_price(desk, monkeypatch):
    # Jimothy: the quote said 0.35x, the pool kept trading at entry
    ai = _ai(desk, monkeypatch, [])
    _open(ai)
    led = _live(desk, 1.0, flow=[(time.time(), True, 0.5, "w1"), (time.time(), False, 0.4, "w2")])
    ai.state["open"]["AIm1nt"]["last_px"] = 0.35
    row = ai.close("AIm1nt", "safety: rug floor (price under half of entry)")
    assert abs(row["exit_px"] - 1.0) < 1e-6 and row["pnl_pct"] > -5
    assert led.mints["AIm1nt"]["px"]


def test_guard_lets_a_real_rug_book_the_crash(desk, monkeypatch):
    # a pulled pool has no swaps: the crash is real and must be booked
    ai = _ai(desk, monkeypatch, [])
    _open(ai)
    _live(desk, 1.0, flow=[])
    ai.state["open"]["AIm1nt"]["last_px"] = 0.05
    row = ai.close("AIm1nt", "safety: rug floor (price under half of entry)")
    assert row["pnl_pct"] < -90 and not row.get("quarantined")


def test_impossible_close_is_quarantined_at_once(desk, monkeypatch):
    # a curve coin (guard exempt) sold 3x above any price both sources agreed on: booked at $0, cash unchanged
    ai = _ai(desk, monkeypatch, [])
    c0 = ai.state["cash"]
    p = _open(ai, stage="bonding_curve")
    p["high"], p["last_px"] = 1.0, 3.0
    row = ai.close("AIm1nt", "first green: sold 100% at +200% (live tick)")
    assert row["quarantined"] == ["exit_above_high"] and row["voided"] and row["pnl_usd"] == 0.0
    assert row["fake_pnl_usd"] > 0 and abs(ai.state["cash"] - c0) < 0.01
    assert ai.state["closed"][-1]["id"] == row["id"]


def test_book_self_check_quarantines_old_rows(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    c0 = ai.state["cash"]
    ai.state["closed"] = [
        {"id": "real", "entry_px": 1.0, "exit_px": 1.15, "mfe_pct": 16.0, "size_usd": 20, "pnl_usd": 2.8, "held_min": 3,
         "stage": "graduated"},
        {"id": "fake", "entry_px": 1.0, "exit_px": 0.02, "mfe_pct": 0.0, "size_usd": 20, "pnl_usd": -19.5, "held_min": 0.9,
         "stage": "graduated", "tape30": [[34, -0.3, 7, 4, 0.72, 0.43]]}]
    assert ai.audit_book() == 1
    real, fake = ai.state["closed"]
    assert not real.get("voided") and fake["quarantined"] == ["tape_disagrees"] and fake["pnl_usd"] == 0.0
    assert abs(ai.state["cash"] - (c0 + 19.5)) < 1e-6
    assert ai.audit_book() == 0                                       # each row once


def test_old_rows_without_price_fields_are_not_quarantined(desk, monkeypatch):
    # Dec 11 13:57Z: ~250 real Dec 9-10 closes (no entry_px/exit_px yet) were quarantined as bad_price_fields (~+$106 lost)
    ai = _ai(desk, monkeypatch, [])
    c0 = ai.state["cash"]
    ai.state["closed"] = [
        {"id": "old", "size_usd": 20, "pnl_usd": 3.0, "held_min": 3},
        {"id": "hit", "size_usd": 20, "pnl_usd": 0.0, "pnl_pct": 0.0, "voided": True, "quarantined": ["bad_price_fields"],
         "fake_pnl_usd": -4.0, "exit_reason": "QUARANTINE (bad_price_fields): AI sell"}]
    assert ai.audit_book() == 0
    old, hit = ai.state["closed"]
    assert not old.get("voided") and not hit.get("voided") and hit["pnl_usd"] == -4.0 and hit["pnl_pct"] == -20.0
    assert hit["exit_reason"] == "AI sell" and abs(ai.state["cash"] - (c0 - 4.0)) < 1e-6
    ai.audit_book()
    assert abs(ai.state["cash"] - (c0 - 4.0)) < 1e-6                 # restored once


def test_loss_memory_ignores_voided_trades(desk, monkeypatch):
    from datetime import timedelta
    from desk import clock
    ai = _ai(desk, monkeypatch, [])
    base = clock.now() - timedelta(hours=2)
    ai.state["closed"] = [{"mint": f"V{i}", "closed_at": (base + timedelta(minutes=i)).isoformat(), "pnl_usd": -5.0,
                           "voided": True, "src": {"watch40": 42}} for i in range(12)]
    ai._lossmem = None
    assert "watch40" not in (ai.loss_memory().get("killed") or [])


def test_loss_memory_only_kills_shapes_worse_than_the_rest(desk, monkeypatch):
    # Dec 12 07:39-09:51Z: baseline -$1.3/tr, so young_curve/two_sided/small_value all 'lost both halves' and every
    # G1-passed BUY died as repeat_loser. A shape is killed only when it is worse than trades without it, both halves.
    from datetime import timedelta
    from desk import clock
    ai = _ai(desk, monkeypatch, [])
    base = clock.now() - timedelta(hours=3)
    rows = []
    for i in range(48):      # everything red; two_sided no worse than the rest, watch40 much worse
        src = {"two_sided": True} if i % 2 else {}
        rows.append({"mint": f"R{i}", "closed_at": (base + timedelta(seconds=15 * i + 5)).isoformat(), "pnl_usd": -1.5, "src": src})
    for i in range(12):
        rows.append({"mint": f"W{i}", "closed_at": (base + timedelta(minutes=i, seconds=30)).isoformat(),
                     "pnl_usd": -4.0, "src": {"watch40": 42}})
    ai.state["closed"] = rows
    ai._lossmem = None
    killed = ai.loss_memory().get("killed") or []
    assert "watch40" in killed and "two_sided" not in killed


def test_loss_memory_needs_real_controls_in_both_halves(desk, monkeypatch):
    from datetime import timedelta
    from desk import clock
    ai = _ai(desk, monkeypatch, [])
    base = clock.now() - timedelta(hours=3)
    every = [{"mint": f"A{i}", "closed_at": (base + timedelta(minutes=i)).isoformat(), "pnl_usd": -1.5,
              "src": {"two_sided": True}} for i in range(12)]
    ai.state["closed"] = list(every)                       # no controls in either half
    ai._lossmem = None
    lm = ai.loss_memory()
    assert "two_sided" not in lm["killed"] and lm["stats"]["two_sided"]["controls"] == [0, 0]
    late = [{"mint": f"C{i}", "closed_at": (base + timedelta(minutes=30 + i)).isoformat(), "pnl_usd": 1.0, "src": {}}
            for i in range(12)]
    ai.state["closed"] = every + late                      # controls only in the second half
    ai._lossmem = None
    assert "two_sided" not in ai.loss_memory()["killed"]


def test_spoofed_pool_price_is_a_launch_block():
    # name kept for BUG_CLASSES history: since ChatGPT/Grok 14:24-14:25Z the ratio is a smallest-stake risk tag, not a block
    from desk.aitrader import launch_block, spoof_risk
    base = {"mint": "DEzPpump", "chain": "solana", "dex": "pumpswap", "stage": "graduated"}
    big = dict(base, mcap=88_800_000, liq_usd=601_000)
    assert launch_block(big) is None and spoof_risk(big) == 148
    assert spoof_risk(dict(base, mcap=53_427, liq_usd=13_837)) is None             # Starknet-like normal pool
    assert spoof_risk(dict(big, stage="bonding_curve")) is None
    import inspect
    from desk import aitrader as A
    assert 'spoof_risk")) and tm_ > 1.0' in inspect.getsource(A.AITrader._entry_body)   # no brain size-up off the floor


def test_loose_watch_conversion_stays_at_the_smallest_stake(desk, monkeypatch):
    from tests.test_pipeline import _live_ai, _reasons, COIN
    w = {"action": "WATCH", "value": 44, "story_score": 30, "watch_for": "higher low", "rules_used": [], "reason": "maybe",
         "reasons": _reasons(2)}
    ai = _live_ai(desk, monkeypatch, [dict(w)])
    c = dict(COIN, mint="Loose2jackpump", mcap=10000, pair_age_min=40.0, _src={"signal": "watch_entry"})
    ai._entry(c, {"coin": {}})
    p = ai.state["open"]["Loose2jackpump"]
    assert p["src"].get("reasons_loose") is True and "jack_profile" not in p["src"]
    assert p["size_usd"] <= 20.0 + 1e-6


def test_x_read_budget_lasts_the_day(desk, monkeypatch):
    # Dec 11: 1000 reads were gone by 06:30Z and the AI had no X all morning; the cap must leave room for a full
    # day at the overnight pace (~140 reads/h), and the monthly $ cap must not be the thing that cuts it
    ai = _ai(desk, monkeypatch, [])
    assert float(ai.cfg["x_daily_reads"]) >= 24 * 120


def test_dev_bag_block_is_remembered_after_the_dev_leaves_the_tape_window(desk, monkeypatch):
    # BF Dec 11: blocked 4x 'dev holds a big bag', then the dev's buys rolled out of the stream window and it was bought (-42%)
    from tests.test_pipeline import _live_ai, COIN, TAPE, BUY50
    from desk import aitrader as A
    bag = dict(TAPE, dev={"bought_sol": 25.0, "sold_sol": 66.7})
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(bag))
    ai = _live_ai(desk, monkeypatch, [dict(BUY50), dict(BUY50)])
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(bag))
    c = dict(COIN, mint="BagDev1111pump", pair_age_min=38.0, _src={"signal": "watch_entry"})
    ai._entry(dict(c), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("out:rug_screen") == 1
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: dict(TAPE, dev={}))
    ai._entry(dict(c), {"coin": {}})
    assert not ai.state["open"] and ai.pipe.get("out:rug_screen") == 2 and not ai.client.calls
    ai._entry(dict(c, mint="CleanDev111pump"), {"coin": {}})     # other coins are not affected
    assert "CleanDev111pump" in ai.state["open"]


def test_curve_buy_fills_at_the_live_curve_price_below_a_stale_quote(desk, monkeypatch):
    """QUANTA Dec 11 20:43Z: quote 1.55x the live curve price, one swap in 15 s -> filled at the quote, floor -38.8% in 2 s."""
    import collections, time as _t
    from tests.test_aitrader import _ai, TOK
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"px": 0.0064, "last": _t.time(), "flow": collections.deque([(_t.time() - 3, True, 1.0, "w1")])}}
    led.pos = {}
    desk.smart = type("S", (), {"led": led, "sol_usd": 100.0})()
    ai = _ai(desk, monkeypatch, [])
    p = ai.open(dict(TOK, stage="bonding_curve", price_usd=1.0), 4, "flip", "t")
    assert p and abs(ai.state["open"]["AIm1nt"]["entry_px"] / 0.64 - 1) < 0.01


def test_pump_curve_quoted_in_wbtc_gets_a_live_tape():
    """ECASH/QBADGER Dec 11: pump.fun curves quoted in WBTC (399-byte TradeEvent, sol fields 0) were read as empty,
    so the rug screen blocked them 16-19x as 'no live tape' while ECASH ran +172% (Grok #8 21:24Z layout)."""
    import struct
    from desk import smartmoney as S
    disc = next(k for k, v in S._D.items() if v == "TradeEvent")
    mint, user = b"\x05" * 32, b"\x06" * 32
    wbtc = [k for k, v in S.QUOTES.items() if v[1] == "BTC"][0]

    def b58d(s):
        n = 0
        for ch in s:
            n = n * 58 + S._A.index(ch)
        return n.to_bytes(32, "big")
    raw = bytearray(399)
    raw[0:8] = disc
    raw[8:40] = mint
    struct.pack_into("<QQ", raw, 40, 0, 5_000_000_000)          # sol 0, 5,000 tokens
    raw[56] = 1
    raw[57:89] = user
    struct.pack_into("<qQQQ", raw, 89, 1_700_000_000, 0, 1_000_000_000_000_000, 0)   # vtr 1e9 tokens
    raw[303:335] = b58d(wbtc)
    struct.pack_into("<QQQ", raw, 335, 100_000, 7_335_516, 2_000_000)   # 0.001 WBTC in, v quote 0.0733 WBTC
    ev = S.parse_event(bytes(raw))
    assert ev and ev["quote_mint"] == wbtc and ev["sol"] == 0
    sm = S.SmartMoney.__new__(S.SmartMoney)
    sm.sol_usd, sm._quote_usd = 100.0, {"BTC": 100000.0}
    assert sm._quoted_to_sol(ev)
    assert abs(ev["sol"] - 1.0) < 1e-9                             # 0.001 BTC x $100k / $100 = 1 SOL
    assert abs(ev["px"] - (0.07335516 * 1000 / 1e9)) < 1e-15        # SOL per token
    sm._quote_usd = {}
    ev2 = S.parse_event(bytes(raw))
    assert not sm._quoted_to_sol(ev2)                               # no BTC price yet -> skipped, never mispriced


def test_quoted_curve_with_impossible_reserves_is_skipped():
    """Sanity on #392: a quoted curve whose converted reserves are millions of SOL is never priced or counted."""
    from desk import smartmoney as S
    wbtc = [k for k, v in S.QUOTES.items() if v[1] == "BTC"][0]
    sm = S.SmartMoney.__new__(S.SmartMoney)
    sm.sol_usd, sm._quote_usd = 100.0, {"BTC": 100000.0}
    ev = {"quote_mint": wbtc, "q_amt": 10**8, "vq": 10**14, "rq": 10**13, "vtr": 10**15, "mint": "X"}
    assert not sm._quoted_to_sol(ev) and ev.get("px") is None


def test_call_follow_finish_saves_at_once_so_a_restart_never_relogs():
    # research loop 05:16Z Dec 12: doge64 CALL_FOLLOW logged 3x around deploys (finished record still in the saved state)
    from desk import callfollow

    class _DB:
        def __init__(self):
            self.meta = {}

        def get_meta(self, k):
            return self.meta.get(k)

        def set_meta(self, k, v):
            self.meta[k] = __import__("json").loads(__import__("json").dumps(v, default=str))

        def insert(self, *a, **k):
            pass

    db = _DB()
    cf = callfollow.CallFollow(db)
    cf.called({"mint": "D1", "symbol": "D", "price_usd": 1.0}, {}, now=1000.0)
    cf.tick({"D1": {"price_usd": 1.1}}, now=1030.0)          # saved with the record open
    assert "D1" in (db.meta["call_follow"]["recs"])
    assert len(cf.finish([], now=1000.0 + cf.follow_s + 5)) == 1
    again = callfollow.CallFollow(db)                         # a deploy right after the finish
    assert again.finish([], now=1000.0 + cf.follow_s + 20) == []


def test_audit_append_retries_when_another_process_took_the_seq():
    # 05:05Z Dec 12: during a deploy overlap the old container appended first; the new one crashed on SERVICE_START
    from desk import logger

    class _DB:
        lock = __import__("threading").RLock()

        def __init__(self):
            self.rows, self.fail = [], 1

        def one(self, q, a=()):
            return dict(self.rows[-1]) if self.rows else None

        def execute(self, q, a=()):
            if self.fail:
                self.fail -= 1
                self.rows.append({"seq": a[0], "hash": "x" * 64})          # the other process wins this seq
                raise RuntimeError('duplicate key value violates unique constraint "audit_log_pkey"')
            self.rows.append({"seq": a[0], "hash": a[7]})

    db = _DB()
    h = logger.AuditLog(db).append("LOGGER", "SERVICE_START", None, {"paper": True})
    assert [r["seq"] for r in db.rows] == [1, 2] and db.rows[-1]["hash"] == h


def test_call_follow_freezes_the_first_ai_answer():
    # trade brain / ChatGPT 05:34Z: call_book's `ai` is the LATEST answer; the first one is frozen with its time
    from desk import callfollow
    cf = callfollow.CallFollow(None)
    cf.called({"mint": "F1", "symbol": "F", "price_usd": 1.0}, {}, now=__import__("time").time())
    cf.event("AI_WATCH", {"mint": "F1", "value": 20, "reason": "wait"})
    cf.event("AI_OPEN", {"mint": "F1", "value": 95, "why": "go"})
    r = cf.recs["F1"]
    assert r["ai"]["value"] == 95 and r["ai_first"]["value"] == 20 and r["ai_first"]["action"] == "watch"
    assert r["ai_first"]["t"] > 0 and r["ai_first"]["since_call_s"] >= 0
    g = cf.finish([], now=r["t0"] + cf.follow_s + 1)[0]
    assert g["ai_first"]["value"] == 20 and g["ai"]["value"] == 95


def test_stale_watch40_tag_never_makes_a_fresh_ai_buy_skip_the_final_check(desk, monkeypatch):
    # ChatGPT 09:28Z Dec 12: a watch re-look carried watch40 from an earlier look; a genuine AI BUY then skipped the
    # Sonnet final check (and the few-reasons check) as if it were a smallest-stake conversion
    from tests.test_pipeline import _live_ai, _final_on, COIN
    buy = {"action": "BUY", "value": 55, "setup": "held floor, buyers back", "story_score": 40, "mode": "flip", "size_pct": 5,
           "exit_plan": "x", "watch_for": "", "rules_used": [], "reason": "x", "p_take": 40}
    ai = _live_ai(desk, monkeypatch, [dict(buy), dict(buy)])
    _final_on(ai)
    ai._entry(dict(COIN, _src={"signal": "watch_entry", "call_score": 60, "watch40": 42, "reasons_loose": True}), {"coin": {}})
    p = ai.state["open"][COIN["mint"]]
    assert ai.client.calls[1]["model"] == "claude-sonnet-5-5" and p["src"]["final"]["action"] == "BUY"
    assert "watch40" not in p["src"] and p["src"]["prev_watch40"] == 42 and "reasons_loose" not in p["src"]


def test_fresh_migration_pool_buy_fills_at_the_pool_price(desk, monkeypatch):
    """NOSWAPS Dec 12 15:02Z: graduated 1.4 min earlier, quote 1.6x the fresh PumpSwap pool, floor -40% in 2 s while the
    coin then ran +312%. A fresh migration pool backed by 2+ swaps fills at the pool; an old pool keeps the 0.8x guard."""
    import collections, time as _t
    from tests.test_aitrader import _ai, TOK
    def mk(age):
        led = type("L", (), {})()
        now = _t.time()
        led.mints = {"AIm1nt": {"px": 0.0064, "last": now,
                                "flow": collections.deque([(now - 3, True, 1.0, "w1"), (now - 2, False, 2.0, "w2")])}}
        led.pos = {}
        desk.smart = type("S", (), {"led": led, "sol_usd": 100.0})()
        ai = _ai(desk, monkeypatch, [])
        return ai, ai.open(dict(TOK, stage="graduated", pair_age_min=age, price_usd=1.0), 4, "flip", "t")
    ai, p = mk(1.4)
    assert p and abs(ai.state["open"]["AIm1nt"]["entry_px"] / 0.64 - 1) < 0.01
    ai.state["open"].clear(); ai._save()
    ai, p = mk(600.0)     # old graduated pool: 0.64x is outside the 0.8x band -> the quote stands (Jimothy guard)
    assert p and abs(ai.state["open"]["AIm1nt"]["entry_px"] - 1.0) < 1e-9


def test_exit_book_grades_sells_and_feeds_the_judge(desk, monkeypatch):
    """Jack Dec 12 9:07 AM CT 'learn from bad exits': each sell's 30-min after path is booked (sold_early / good_sell),
    the judge sees both lists, a sold-early sell gets an exit lesson, and voided closes are never booked."""
    from tests.test_aitrader import _ai
    ai = _ai(desk, monkeypatch, [])
    ai.state["closed"] = [{"id": "A1", "mint": "MA", "symbol": "RUN", "held_min": 1.0, "plan": "flip", "why": "w"},
                          {"id": "B1", "mint": "MB", "symbol": "DUMP", "held_min": 2.0},
                          {"id": "AI-NOSWAPS-Y7kH-1797087722", "mint": "MC", "symbol": "NOSWAPS"}]
    rv = ai.follow.exit_reviews
    rv.append({"mint": "MA", "symbol": "RUN", "pnl_pct": -12.0, "exit_why": "AI sell: 30s sellers", "hi": 85.0, "lo": -3.0, "at30": 60.0})
    rv.append({"mint": "MB", "symbol": "DUMP", "pnl_pct": -10.0, "exit_why": "AI sell", "hi": 2.0, "lo": -45.0, "at30": -40.0})
    rv.append({"mint": "MC", "symbol": "NOSWAPS", "pnl_pct": -40.0, "exit_why": "floor", "hi": 300.0, "lo": 0.0, "at30": 250.0})
    ai.learn_todo.clear()
    ai._exit_book_drain()
    kinds = [(e["symbol"], e["kind"]) for e in ai.state["exit_book"]]
    assert kinds == [("RUN", "sold_early"), ("DUMP", "good_sell")]
    note = ai.exit_book_note()
    assert note["sold_too_early"][0].startswith("RUN") and note["good_sells"][0].startswith("DUMP")
    les = [j for j in ai.learn_todo if j[0] == "lesson"]
    assert len(les) == 1 and les[0][1]["symbol"] == "RUN" and les[0][1]["after_our_sell"]["best_pct_vs_exit_30m"] == 85.0
