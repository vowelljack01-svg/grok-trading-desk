"""Tape check (Dec 8): last look at the live on-chain stream before a paper buy."""
import collections, threading, time

from conftest import MINT, tok
from desk import tape


class FakeLedger:
    def __init__(self):
        self.mints = {}


class FakeSmart:
    def __init__(self, sol_usd=100.0):
        self.sol_usd, self.lock, self.led = sol_usd, threading.RLock(), FakeLedger()

    def put(self, mint, px_sol, trades, last_ago=1.0, now=None):
        now = now or time.time()
        self.led.mints[mint] = {"px": px_sol, "last": now - last_ago,
                                "flow": collections.deque((now - ago, buy, sol, w) for ago, buy, sol, w in trades)}


class D:
    def __init__(self, smart=None):
        self.smart = smart
        self.cfg = {"tape": {"enabled": True, "mode": "enforce"}}


GOOD = [(5, True, 0.6, "a"), (8, True, 0.4, "b"), (12, False, 0.3, "c")]


def run(px_sol, trades=GOOD, last_ago=1.0, quoted=0.01, smart=True, cfg=None):
    sm = FakeSmart() if smart else None
    now = time.time()
    if sm is not None and px_sol is not None:
        sm.put(MINT, px_sol, trades, last_ago, now)
    d = D(sm)
    if cfg:
        d.cfg["tape"].update(cfg)
    return tape.check(d, tok(price=quoted), now=now)


def test_clean_tape_passes_and_fills_at_worse_price():
    ok, why, info = run(0.0001025)   # live $0.01025 vs quoted $0.01: +2.5%
    assert ok and why == "tape ok" and info["buyers"] == 2
    assert tape.fill_ref(tok(price=0.01), info) == 0.01   # fills on the quote (same source as the marks)


def test_blocks_falling_chasing_stale_sellers_thin():
    assert run(0.00009)[1].startswith("already falling")                  # -10%
    assert run(0.00012)[1].startswith("chasing")                          # +20%
    assert run(0.0001, last_ago=60)[1].startswith("stale")
    assert run(0.0001, trades=[(5, True, 0.3, "a"), (6, True, 0.2, "b"), (7, False, 1.2, "c")])[1].startswith("sellers")
    assert run(0.0001, trades=[(5, True, 0.6, "a"), (9, True, 0.4, "a")])[1].startswith("only 1 buyer")
    assert run(0.0001, trades=[(45, True, 5, "a"), (50, True, 5, "b")])[1].startswith("only 0")   # flow outside 30s window


def test_no_live_price_blocks_unless_not_required():
    assert run(None)[1].startswith("no live on-chain price")
    assert run(None, smart=False)[1].startswith("no live on-chain price (no stream)")
    ok, _, info = run(None, cfg={"require_live": False})
    assert ok and info["live"] is False


def test_shadow_mode_never_blocks_but_records():
    ok, why, info = run(0.00009, cfg={"mode": "shadow"})
    assert ok and info["would_block"].startswith("already falling")
    assert tape.fill_ref(tok(price=0.01), info) == 0.01   # shadow keeps the quoted price


def test_executor_skips_on_bad_tape(desk, monkeypatch):
    desk.cfg["tape"] = {"enabled": True, "mode": "enforce"}
    live = {"px": 0.008}                           # quote is $0.01: live 20% under it = falling knife
    monkeypatch.setattr(tape, "read", lambda d, m, now=None: {"px_usd": live["px"], "age_s": 1.0, "now": time.time(),
                                                               "flow": [(time.time() - 3, True, 0.6, "a"),
                                                                        (time.time() - 4, True, 0.5, "b")]})
    r = desk.scan_cycle()
    assert r["opened"] == []
    live["px"] = 0.0102                            # tape clean (+2%)
    from conftest import advance
    advance(20)
    r = desk.scan_cycle()
    assert r["opened"], "clean tape should buy"
    t = r["opened"][0]
    assert t["entry_tape"]["live"] is True and abs(t["entry_ref"] - 0.01) < 1e-12   # fills on the quote (same source as the marks)


def test_enforce_rules_block_only_listed_rules():
    # default: chasing is recorded, not blocked (2 of 3 winners on Dec 8 were flagged chasing)
    ok, why, info = run(0.00012)
    assert ok and why.startswith("chasing") and info["rule"] == "chasing" and not info["blocked"]
    ok, why, info = run(0.00009)
    assert not ok and info["rule"] == "falling" and info["blocked"]
    ok, _, info = run(0.0001, last_ago=60)
    assert not ok and info["rule"] == "stale"
    ok, _, info = run(None)
    assert not ok and info["rule"] == "no_live"
    # chasing can be switched on from config
    ok, _, info = run(0.00012, cfg={"enforce_rules": ["chasing"]})
    assert not ok and info["blocked"]
    ok, _, info = run(0.00009, cfg={"enforce_rules": ["chasing"]})
    assert ok and info["would_block"].startswith("already falling")


def test_mismatched_live_price_blocks():
    ok, why, info = run(0.0005)      # live 5x the quote: wrong pool/unit, not a move
    assert not ok and info["rule"] == "mismatch"


def test_chasing_pays_live_price_but_keeps_quote_ref():
    ok, why, info = run(0.00012)      # live +20% over the quote
    assert ok and info["rule"] == "chasing"
    assert abs(tape.pay_px(tok(price=0.01), info) - 0.012) < 1e-12
    ok, _, info = run(0.0001025)      # +2.5%: not chasing, pays the quote
    assert tape.pay_px(tok(price=0.01), info) == 0.01


def test_thin_curve_coin_waits_busy_one_buys():
    sm = FakeSmart()
    now = time.time()
    d = D(sm)
    t = {**tok(price=0.01), "stage": "bonding_curve"}
    sm.put(MINT, 0.0001, GOOD, 1.0, now)                       # 1 SOL bought by 2 wallets: thin for a curve coin
    ok, why, info = tape.check(d, t, now=now)
    assert not ok and info["rule"] == "thin"
    busy = [(2 + i, True, 1.5, f"w{i}") for i in range(7)] + [(3, False, 2.0, "s")]   # 10.5 SOL by 7 buyers
    sm.put(MINT, 0.0001, busy, 1.0, now)
    ok, why, info = tape.check(d, t, now=now)
    assert ok and info["rule"] is None
    sm.put(MINT, 0.0001, GOOD, 1.0, now)                       # graduated coins keep the normal rules
    ok, _, info = tape.check(d, {**t, "stage": "graduated"}, now=now)
    assert ok


def test_levels_from_fill(desk, monkeypatch):
    desk.cfg["tape"] = {"enabled": True, "mode": "enforce"}
    desk.cfg["strategy"]["levels_from_fill"] = True
    monkeypatch.setattr(tape, "read", lambda d, m, now=None: {"px_usd": 0.0101, "age_s": 1.0, "now": time.time(),
                                                               "flow": [(time.time() - 3, True, 0.6, "a"),
                                                                        (time.time() - 4, True, 0.5, "b"),
                                                                        (time.time() - 5, True, 0.5, "c")]})
    r = desk.scan_cycle()
    assert r["opened"]
    t = r["opened"][0]
    assert t["entry_ref"] == t["fill_price"] > 0.01 and t["entry_tape"]["quote_px"] == 0.01
    assert t["stop"] < t["fill_price"] and abs(t["stop"] / t["fill_price"] - t["stop"] / t["entry_ref"]) < 1e-12


def test_graduated_trend_needs_buying_and_shadow_floor():
    sm = FakeSmart()
    now = time.time()
    d = D(sm)
    d.cfg["tape"]["playbook_min"] = {"graduated_trend": {"buy_sol": 5.0}}
    d.cfg["tape"]["shadow_min_buy_sol"] = 5.0
    sm.put(MINT, 0.0001, GOOD, 1.0, now)               # 1 SOL bought
    ok, _, info = tape.check(d, {**tok(price=0.01), "playbook": "graduated_trend"}, now=now)
    assert not ok and info["rule"] == "thin"
    ok, _, info = tape.check(d, {**tok(price=0.01), "playbook": "post_migration"}, now=now)
    assert ok and info["would_thin_all"] is True


def test_fragile_pop_waits_deep_pool_or_crowd_buys():
    """Fragile pop rule (record-only by default since Grok's recheck); enforced here to test the math at live SOL ~$60."""
    crew = [(5, True, 2.46, "a"), (10, True, 2.43, "b"), (20, True, 2.36, "c"), (25, True, 0.3, "d"), (28, False, 0.2, "e")]
    sm = FakeSmart(sol_usd=60.0)
    now = time.time()
    sm.put(MINT, 0.01 / 60.0, crew, 1.0, now)
    d = D(sm)
    d.cfg["tape"]["enforce_rules"] = ["fragile"]
    ok, why, info = tape.check(d, tok(price=0.01, liq=10400.0), now=now)
    assert ok and info["rule"] is None and 4.0 < info["top_pool_pct"] < 4.5 and info["would_fragile_tight"]   # Jeje: 4.2%
    ok, why, info = tape.check(d, tok(price=0.01, liq=6000.0), now=now)
    assert not ok and info["rule"] == "fragile" and info["top_pool_pct"] > 7
    ok, why, info = tape.check(d, tok(price=0.01, liq=70000.0), now=now)   # same buyers, deep pool: fine
    assert ok and info["top_pool_pct"] < 1 and info["would_fragile_tight"] is False
    ok, why, info = tape.check(d, tok(price=0.01, liq=10400.0, stage="bonding_curve"), now=now)
    assert info["rule"] != "fragile"   # curve coins have their own 'thin' floor


def test_crowd_gate_waits_for_30_buyers():
    """#99: under 30 distinct buyers in the 30 s window the buy waits (re-checked next scan); 30+ buys."""
    cfg = {"min_buyers_all": 30, "enforce_rules": ["crowd"]}
    few = [(5, True, 0.5, f"w{i}") for i in range(12)]
    ok, why, info = run(0.01 / 100.0, trades=few, cfg=cfg)
    assert not ok and info["rule"] == "crowd"
    many = [(5, True, 0.5, f"w{i}") for i in range(31)]
    ok, why, info = run(0.01 / 100.0, trades=many, cfg=cfg)
    assert ok and info["rule"] is None


def test_record_only_fragile_does_not_skip_crowd_gate():
    """#101: a record-only 'fragile' pop used to end the rule chain before the crowd check (ForeFork/LDR overnight)."""
    crew = [(5, True, 2.46, "a"), (10, True, 2.43, "b"), (20, True, 2.36, "c"), (25, True, 0.3, "d")]
    sm = FakeSmart(sol_usd=60.0)
    now = time.time()
    sm.put(MINT, 0.01 / 60.0, crew, 1.0, now)
    d = D(sm)
    d.cfg["tape"].update(min_buyers_all=30, enforce_rules=["crowd"])
    ok, why, info = tape.check(d, tok(price=0.01, liq=6000.0), now=now)
    assert not ok and info["rule"] == "crowd" and info["top_pool_pct"] > 7
