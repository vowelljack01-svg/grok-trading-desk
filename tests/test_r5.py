import datetime
"""Round-5 upgrades: real-time exits (shadow + live), entry model, narratives, second wave, round-start switch-on + revert."""
import collections, math, threading, time

from conftest import tok, MINT, advance
from desk import clock, r5 as R5mod
from desk.shadowlab import VARIANTS
from test_desk import open_trade


class FakeLed:
    def __init__(self):
        self.mints = {}


class FakeSmart:
    def __init__(self, sol=100.0):
        self.led, self.sol_usd, self.lock = FakeLed(), sol, threading.RLock()
        self.cfg = {"exit_min_sellers": 99}

    def set(self, mint, usd_px, flow=()):
        self.led.mints[mint] = {"px": usd_px / self.sol_usd, "last": time.time(), "flow": collections.deque(flow)}

    def sellers_since(self, *a):
        return 0

    def features(self, tok):
        return {}

    def on_scan(self, toks):
        pass

    def recent_mints(self):
        return []


def test_narratives_and_ridge():
    assert set(R5mod.narratives("TRUMPDOG")) >= {"animal", "celebrity"}
    assert R5mod.narratives("XQZ") == []
    X = [{"a": float(i % 7), "b": float(i % 3)} for i in range(60)]
    y = [2.0 * x["a"] - 1.0 * x["b"] for x in X]
    m = R5mod.fit_ridge(X, y, 1.0)
    assert m["w"]["a"] > 0 > m["w"]["b"]
    assert abs(R5mod.ridge_predict(m, {"a": 6.0, "b": 0.0}) - 12.0) < 1.5


def test_rt_stop_shadow_records_then_compares(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    sm.set(MINT, 0.0086)                    # live price -14%: below the -12% stop while DexScreener still shows 0.01
    desk.r5.tick()
    assert t["id"] in desk.r5.trig["rt_exits"] and t["id"] in desk.book.open   # shadow: nothing closed
    rt_pct = desk.r5.trig["rt_exits"][t["id"]]["rt_pct"]
    desk.md.toks[MINT] = tok(0.0070)        # stale mark catches up 25 s later: gapped stop at -30%
    desk.mark_cycle()
    assert t["id"] not in desk.book.open
    desk.r5.tick()
    row = dict(desk.db.one("SELECT rt_pct, actual_pct, rule FROM r5_rt"))
    assert row["rule"] == "rt_exits" and row["rt_pct"] == rt_pct and row["rt_pct"] > row["actual_pct"] + 10


def test_rt_live_exit_when_flag_on(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    desk.r5.set_flag("rt_exits", True)
    sm.set(MINT, 0.0099)
    desk.r5.tick()
    assert t["id"] in desk.book.open
    sm.set(MINT, 0.0087)
    desk.r5.tick()
    assert t["id"] not in desk.book.open and "[real-time price]" in t["exit_reason"]
    assert -20 < t["pnl_pct"] < -12   # incl. fixed tx fees on both sides


def test_rt_ignores_stale_or_mismatched_prices(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    desk.r5.set_flag("rt_exits", True)
    sm.set(MINT, 0.004)                     # -60% vs the mark: treated as a bad conversion, ignored
    desk.r5.tick()
    sm.set(MINT, 0.0085)
    sm.led.mints[MINT]["last"] -= 60        # no trade for a minute: stale
    desk.r5.tick()
    assert t["id"] in desk.book.open and desk.r5.cov["mismatch"] == 1 and desk.r5.cov["stale"] == 1


def test_rt_flow_rule(desk):
    t = open_trade(desk, 0.01)
    desk.r5.cfg["flow_grace_min"] = 0   # past the early shakeout grace
    sm = desk.smart = FakeSmart()
    now = time.time()
    sm.set(MINT, 0.0093, flow=[(now - 5, False, 2.0, "w1"), (now - 3, True, 0.3, "w2")])
    desk.r5.tick(now)
    assert "sell flow" in desk.r5.trig["rt_flow"][t["id"]]["reason"]
    assert t["id"] not in desk.r5.trig["rt_exits"]


def _rt_rows(desk, gain, n=10):
    for i in range(n):
        desk.db.insert("r5_rt", {"ts": f"2026-12-07T18:{i:02d}:00+00:00", "trade_id": f"T{i}", "symbol": "X", "stage": "graduated",
                                 "rule": "rt_exits", "reason": "stop loss (-12%)", "at_min": 1.0, "rt_pct": -15.0,
                                 "actual_pct": -15.0 - gain, "actual_reason": "stop loss (-12%) - gapped"})


def test_round_start_switches_on_positive_evidence_with_revert_watch(desk):
    _rt_rows(desk, 8.0)
    assert desk.r5.rt_evidence("rt_exits")["ok"] and not desk.r5.rt_evidence("rt_flow")["ok"]
    desk.rounds.end_round()                 # round-reset event -> r5.on_round_start(next round)
    assert desk.r5.flags["rt_exits"] and not desk.r5.flags["rt_flow"] and not desk.r5.flags["ml_gate"]
    assert desk.r5.flags["gt_young"]       # replay-positive in both halves -> on at the round start
    pend = [p for p in desk.learner.lstate()["pending"] if p["kind"] == "r5_flag"]
    assert [p["key"] for p in pend] == ["rt_exits", "gt_young"]
    assert desk.db.get_meta("r5_flags")["rt_exits"] is True
    assert desk.r5.evaluate_round(desk.rounds.current()) is None      # once per round
    desk.learner._restore(pend[0])          # revert watch fires -> switched back off
    assert desk.r5.flags["rt_exits"] is False


def test_round_start_keeps_shadow_when_evidence_weak(desk):
    _rt_rows(desk, 0.5)
    rec = desk.r5.evaluate_round(5)
    assert rec["enabled"] == ["gt_young"] and [k for k, v in desk.r5.flags.items() if v] == ["gt_young"]
    _rt_rows(desk, 8.0, n=3)               # too few rows for rt_flow / still weak overall -> nothing
    assert desk.r5.evaluate_round(5) is None


def test_entry_gates_only_when_flagged(desk):
    d = {"ml_ok": False, "ml_pred": -12.0, "chase": True}
    assert desk.r5.entry_block(d) is None
    desk.r5.set_flag("chase_cap", True)
    assert "vertical spike" in desk.r5.entry_block(d)
    desk.r5.set_flag("chase_cap", False)
    desk.r5.set_flag("ml_gate", True)
    assert "entry model" in desk.r5.entry_block(d)


def test_annotate_model_and_lab_variants(desk):
    for i in range(110):
        desk.db.upsert_trade({"id": f"H{i}", "mint": f"M{i}", "symbol": "DOG" if i % 2 else "XYZ", "stage": "graduated",
                              "status": "closed", "opened_at": f"2026-12-0{1 + i // 30}T10:{i % 60:02d}:00+00:00",
                              "entry_chg_5m": float(i % 50), "entry_vol_5m": 1000.0 + i, "entry_buys_5m": 40, "entry_sells_5m": 30,
                              "mcap_at_entry": 100000.0, "liq_at_entry": 20000.0, "pnl_pct": 10.0 - (i % 50), "size_usd": 3.0,
                              "trail_armed": 0})
    d = desk.r5.annotate(tok(chg_5m=45.0, symbol="DOGE"), {"pre_gate": "enter", "action": "enter"})
    assert d["narrative"] == "animal" and d["chase"] is True and d["ml_ok"] is False and desk.r5.model_n == 110
    assert VARIANTS["ml_gate"]["require"](d) is False and VARIANTS["chase_cap_40"]["require"](d) is False
    assert VARIANTS["ml_gate"]["require"]({}) is True


def test_second_wave_shadow_observation(desk):
    m = "SWmint" + "x" * 38
    r5 = desk.r5
    for i in range(12):
        r5.hist.setdefault(m, collections.deque()).append((time.time() - 1800 + i * 60, 1.0 if i == 3 else 0.9))
    t = tok(mint=m, price=0.75, pair_age_min=200.0, vol_5m=5000.0, buys_5m=60, sells_5m=20)
    r5.on_scan({m: t})
    obs = [o for o in desk.lab.active.values() if o["mint"] == m]
    assert len(obs) == 1 and list(obs[0]["entries"]) == ["second_wave"] and obs[0]["playbook"] == "second_wave"
    o = obs[0]
    o["t0"] -= 46 * 60
    desk.lab.update({m: {**t, "price_usd": 0.84}})
    rows = [dict(r) for r in desk.db.query("SELECT variant, entered, sim_pct FROM shadow_lab")]
    assert [r["variant"] for r in rows] == ["second_wave"] and rows[0]["sim_pct"] > 0
    assert "second_wave" not in desk.lab.report()["promotable"]


def test_learner_does_not_claim_r5_variants(desk):
    rows = []
    for i in range(40):
        oid, ts = f"o{i:03d}", f"2026-12-07T18:{i:02d}:00+00:00"
        rows.append({"oid": oid, "ts": ts, "variant": "current", "entered": 1, "sim_pct": -5.0, "sim_usd": -0.25})
        rows.append({"oid": oid, "ts": ts, "variant": "chase_cap_40", "entered": 1, "sim_pct": 4.0, "sim_usd": 0.2})
    desk.db.insert_many("shadow_lab", rows)
    assert desk.lab.report()["promotable"] == ["chase_cap_40"]
    out = desk.learner.check_shadow_lab()
    assert out[0]["verdict"] == "keep" and not desk.brain.state.get("gate_overrides")
    assert desk.r5.lab_evidence("chase_cap_40")["ok"]
    rec = desk.r5.evaluate_round(5)
    assert rec["enabled"] == ["chase_cap", "gt_young"]


def test_rt_anchor_corrects_biased_sol_usd(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart(sol=100.0)
    for _ in range(4):                      # stream thinks SOL is 6% higher than it is: raw USD price reads 0.0106
        t["last_mark_at"] = clock.iso(__import__("datetime").datetime.fromtimestamp(time.time(), __import__("datetime").timezone.utc))
        sm.led.mints[MINT] = {"px": 0.0106 / 100.0, "last": time.time(), "flow": collections.deque()}
        desk.r5.tick()
    sm.led.mints[MINT] = {"px": 0.0094 / 100.0, "last": time.time(), "flow": collections.deque()}   # true -11.3%
    desk.r5.tick()
    assert t["id"] not in desk.r5.trig["rt_exits"]          # raw would read -6%; anchored reads -11.3%: no stop yet
    sm.led.mints[MINT] = {"px": 0.0092 / 100.0, "last": time.time(), "flow": collections.deque()}   # true -13.2%
    desk.r5.tick()
    assert t["id"] in desk.r5.trig["rt_exits"]               # raw (-2.5%) would have missed it


def test_rt_triggers_survive_restart(desk):
    t = open_trade(desk, 0.01)
    desk.smart = FakeSmart()
    desk.smart.set(MINT, 0.0086)
    desk.r5.tick()
    from desk.r5 import R5
    again = R5(desk, desk.cfg)
    assert t["id"] in again.trig["rt_exits"]


def test_gt_young_blocks_old_graduated_trend_only_when_on(desk):
    d = desk.r5.annotate(tok(pair_age_min=5000.0), {"pre_gate": "enter", "playbook": "graduated_trend"})
    young = desk.r5.annotate(tok(pair_age_min=300.0), {"pre_gate": "enter", "playbook": "graduated_trend"})
    pm = desk.r5.annotate(tok(pair_age_min=5000.0), {"pre_gate": "enter", "playbook": "post_migration"})
    assert d["gt_old"] and not young["gt_old"] and not pm["gt_old"]
    assert desk.r5.entry_block(d) is None
    desk.r5.set_flag("gt_young", True)
    assert "graduated_trend" in desk.r5.entry_block(d)
    assert desk.r5.entry_block(young) is None and desk.r5.entry_block(pm) is None
    assert VARIANTS["gt_young"]["require"](d) is False and VARIANTS["gt_young"]["require"](young) is True


def test_second_wave_live_pick_and_brain_plan(desk):
    m = "SWlive" + "x" * 38
    r5 = desk.r5
    for i in range(12):
        r5.hist.setdefault(m, collections.deque()).append((time.time() - 1800 + i * 60, 1.0 if i == 3 else 0.9))
    t = tok(mint=m, price=0.75, pair_age_min=200.0, vol_5m=5000.0, buys_5m=60, sells_5m=20)   # bsp ln(61/21)=1.07
    r5.cfg["sw_live"] = False
    r5.on_scan({m: t})
    assert r5.sw_picks == []
    r5.cfg["sw_live"] = True
    r5.on_scan({m: t})
    assert len(r5.sw_picks) == 1 and r5.sw_picks[0][1]["source"] == "second_wave"
    r5.on_scan({m: {**t, "vol_5m": 9000.0}})     # outside the tested slice: shadow only
    assert r5.sw_picks == []
    d = desk.brain.decide(t, {"source": "second_wave", "text": "test", "strength": 50.0})
    assert d["playbook"] == "second_wave" and d["action"] == "enter" and d["plan"]["partial_frac"] == 1.0


def test_rt_live_highs_raise_the_real_stop(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    assert not desk.r5.flags.get("rt_exits")     # must work with rt_exits OFF (as live)
    t["profit_locks"] = [[10.0, 5.0], [20.0, 12.0]]
    for px in (0.0100,) * 8 + (0.0105, 0.0110, 0.0118, 0.0124, 0.0124):   # steady (anchor ~1.0), then a live spike to +24% between two DexScreener marks
        sm.set(MINT, px)
        desk.r5.tick()
    assert t["id"] in desk.book.open and t["high_water"] >= 0.0123 and t["stop"] >= 0.0111   # +12% lock on the real position
    sm.set(MINT, 0.0110)                                    # dump: closes on the live price at the lock, not at the next mark
    desk.r5.tick()
    assert t["id"] not in desk.book.open and "profit lock" in t["exit_reason"] and t["pnl_pct"] > 0


def test_rt_stop_loss_stays_gated(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    for px in (0.0100,) * 8 + (0.0080,):
        sm.set(MINT, px)
        desk.r5.tick()
    assert t["id"] in desk.book.open     # red stop waits for the mark while rt_exits is off


def test_rt_anchor_freezes_after_entry_samples(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    for _ in range(20):
        sm.set(MINT, 0.0100)
        t["last_mark_at"] = clock.iso(clock.now())   # mark just refreshed
        desk.r5.live_price(t, now=clock.now().timestamp())
    sm.set(MINT, 0.0150)                     # +50% live while the mark is stale at 0.01
    for _ in range(30):
        px, _ = desk.r5.live_price(t, now=clock.now().timestamp())
    assert len(desk.r5.anchor[t["id"]]) == 15 and abs(px - 0.015) < 1e-9   # no drift toward the stale mark


def test_rt_big_spike_vs_stale_mark_raises_high_water(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    for _ in range(8):
        sm.set(MINT, 0.0100)
        t["last_mark_at"] = clock.iso(clock.now())
        desk.r5.tick(now=clock.now().timestamp())
    assert len(desk.r5.anchor[t["id"]]) >= 3
    t["last_mark_at"] = clock.iso(clock.now() - datetime.timedelta(seconds=25))   # mark goes stale
    for _ in range(2):                       # +80% live between two marks, held for two ticks
        sm.set(MINT, 0.0180)
        desk.r5.tick(now=clock.now().timestamp())
    assert t["high_water"] >= 0.0179 and t["id"] in desk.book.open


def test_rt_unanchored_spike_still_mismatch(desk):
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    sm.set(MINT, 0.0180)
    px, why = desk.r5.live_price(t, now=clock.now().timestamp())
    assert px is None and why == "mismatch"


def test_higher_low_entry_tag(desk):
    import time as _t
    r = desk.r5
    now = _t.time()
    base = {"mint": "HLxx", "symbol": "HL", "stage": "graduated", "liq_usd": 30000.0, "pair_age_min": 60.0}
    seq = [(1.12, 15.0), (1.20, 5.0), (1.08, 1.0), (1.06, 1.0), (1.11, 1.0)]   # pop, higher high, pullback, low, bounce +4.7%
    picks = []
    for i, (px, c5) in enumerate(seq):
        picks = r.hl_scan({"HLxx": {**base, "price_usd": px, "chg_5m": c5}}, set(), now + i * 20)
    assert picks and picks[0][1]["source"] == "higher_low"


def test_higher_low_broken_pre_pop_cancels(desk):
    import time as _t
    r = desk.r5
    now = _t.time()
    base = {"mint": "HLyy", "symbol": "HL", "stage": "graduated", "liq_usd": 30000.0, "pair_age_min": 60.0}
    for i, px in enumerate((1.15, 0.99, 1.05)):           # pre-pop = 1.0; dips below it -> no entry
        picks = r.hl_scan({"HLyy": {**base, "price_usd": px, "chg_5m": 15.0 if i == 0 else 1.0}}, set(), now + i * 20)
    assert not picks and "HLyy" not in r.hl


def test_rt_lock_gap_below_fill_closes_at_live(desk):
    t = open_trade(desk, 0.01)
    desk.cfg["strategy"]["lock_grace_min"] = 0   # past the early lock guard
    sm = desk.smart = FakeSmart()
    t["profit_locks"] = [[10.0, 5.0]]
    for px in (0.0100,) * 8 + (0.0112, 0.0112):  # +12% held two ticks: lock arms at +5%
        sm.set(MINT, px)
        desk.r5.tick()
    assert t["stop"] > t["fill_price"]
    sm.set(MINT, 0.0098)                        # one tick gaps from +12% to under the fill
    desk.r5.tick()
    assert t["id"] not in desk.book.open and "profit lock" in t["exit_reason"]


def test_early_lock_guard_holds_red_trade_until_real_stop(desk):
    """Dec 8 4:19 PM CT (Jack: "still buying and instantly selling"): a spike-armed lock must not sell a red trade early."""
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    t["profit_locks"] = [[10.0, 5.0]]
    for px in (0.0100,) * 8 + (0.0112, 0.0112):
        sm.set(MINT, px)
        desk.r5.tick()
    assert t["stop"] > t["fill_price"]
    sm.set(MINT, 0.0098)                        # under the fill, above the real -12% stop: hold
    desk.r5.tick()
    assert t["id"] in desk.book.open
    from desk import strategy
    reason, px = strategy.check_exit(dict(t), 0.0085, 1.0, desk.cfg)   # through the real stop: a stop loss
    assert reason.startswith("stop loss") and px == 0.0085
    assert strategy.check_exit(dict(t), 0.0098, 5.0, desk.cfg)[0].startswith("profit lock")   # after the guard window
    # #96: a give-back to just over the fill inside the window also holds (BITCAT/GME +17% -> sold ~breakeven in 10-35 s)
    assert strategy.check_exit(dict(t), 0.0102, 1.0, desk.cfg) == (None, None)
    r, _ = strategy.check_exit(dict(t), 0.0102, 1.0, {**desk.cfg, "strategy": {**desk.cfg["strategy"], "lock_grace_keep_pct": 0}})
    assert r.startswith("profit lock")


def test_rt_flow_respects_reason_to_hold(desk):
    """Dec 8 12:30 PM CT (NOTHING): a live sell-flow exit asks the reason-to-hold first, like the -12 stop."""
    t = open_trade(desk, 0.01)
    desk.r5.cfg["flow_grace_min"] = 0   # past the early shakeout grace
    sm = desk.smart = FakeSmart()
    desk.r5.set_flag("rt_flow", True)
    now = time.time()
    flow = [(now - 5, False, 2.0, "w1"), (now - 3, True, 0.3, "w2")]
    desk.hold_check = lambda tr, tok_, px: (True, "runner + pool intact")
    sm.set(MINT, 0.0093, flow=flow)
    desk.r5.tick(now)
    assert t["id"] in desk.book.open and t["flow_held"] == 1
    desk.hold_check = lambda tr, tok_, px: (False, "hold broke")
    desk.r5.tick(now)
    assert t["id"] not in desk.book.open and "sell flow" in t["exit_reason"]


def test_rt_survives_db_reloaded_trade_with_null_json(desk):
    # Snowflake, Dec 8: a trade reloaded from the db had rt_cov None -> every r5 tick crashed, no live stop for ~100 s
    t = open_trade(desk, 0.01)
    t["rt_cov"] = None
    t["exit_tells"] = None
    sm = desk.smart = FakeSmart()
    desk.r5.set_flag("rt_exits", True)
    sm.set(MINT, 0.0099)
    desk.r5.tick()
    sm.set(MINT, 0.0105)    # new live high -> exit tells snapshot on a None field
    desk.r5.tick()
    sm.set(MINT, 0.0087)
    desk.r5.tick()
    assert t["id"] not in desk.book.open and "[real-time price]" in t["exit_reason"]
    assert t["rt_cov"]["live"] >= 2


def test_rt_flow_early_grace_holds_shakeout_but_not_rug(desk):
    """Dec 8 2 PM CT (Jack: in and out too fast): first 3 min, a normal sell burst is held; a rug-size dump still exits."""
    t = open_trade(desk, 0.01)
    t["liq_at_entry"] = t["last_liq"] = 20000.0
    sm = desk.smart = FakeSmart()
    desk.r5.set_flag("rt_flow", True)
    desk.hold_check = lambda tr, tok_, px: (False, "no")
    now = time.time()
    sm.set(MINT, 0.0093, flow=[(now - 5, False, 2.0, "w1"), (now - 3, True, 0.3, "w2")])   # 2 SOL on a $20k pool: 0.1
    desk.r5.tick(now)
    assert t["id"] in desk.book.open and t["flow_grace"] == 1
    sm.set(MINT, 0.0093, flow=[(now - 5, False, 30.0, "w1"), (now - 3, True, 0.3, "w2")])  # 30 SOL: 1.5 per $1k = rug
    desk.r5.tick(now)
    assert t["id"] not in desk.book.open and "sell flow" in t["exit_reason"]


def test_rt_one_tick_spike_does_not_raise_stop(desk):
    """SHITCAT Dec 8 13:55 CT: one +68% tick raised the lock to +20% and the next normal tick closed the trade at -7.6%."""
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    t["profit_locks"] = [[50.0, 20.0]]
    for px in (0.0100,) * 8 + (0.0168, 0.0100):
        sm.set(MINT, px)
        if px == 0.0100 and len(desk.r5.anchor.get(t["id"]) or ()) < 8:
            t["last_mark_at"] = clock.iso(clock.now())
        desk.r5.tick(now=clock.now().timestamp())
    assert t["id"] in desk.book.open and (t.get("high_water") or 0) < 0.0105


def test_rt_same_bad_print_read_twice_does_not_confirm(desk):
    """Grok on #79: one swap's price is re-read every 1 s tick; it must not confirm itself."""
    t = open_trade(desk, 0.01)
    sm = desk.smart = FakeSmart()
    t["profit_locks"] = [[50.0, 20.0]]
    for px in (0.0100,) * 8:                 # fresh marks so the anchor forms and +68% is inside the anchored band
        sm.set(MINT, px)
        t["last_mark_at"] = clock.iso(clock.now())
        desk.r5.tick(now=clock.now().timestamp())
    assert len(desk.r5.anchor[t["id"]]) >= 3
    sm.set(MINT, 0.0168)                     # one bad print, no new swap after it
    for _ in range(3):
        desk.r5.tick(now=clock.now().timestamp())
    sm.set(MINT, 0.0100)
    desk.r5.tick(now=clock.now().timestamp())
    assert t["id"] in desk.book.open and (t.get("high_water") or 0) < 0.0105


def test_never_on_keeps_ml_gate_off(desk):
    """Jack Dec 9 9:42 AM CT 'trade more': ml_gate had no gain in its own walk-forward (-4.74 -> -4.75%/trade)."""
    from desk.r5 import R5
    desk.db.set_meta("r5_flags", {"ml_gate": True, "gt_young": True})
    r = R5(desk, {"r5": {"never_on": ["ml_gate"]}})
    assert r.flags["ml_gate"] is False and r.flags["gt_young"] is True
