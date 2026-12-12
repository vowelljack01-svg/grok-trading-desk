"""AI trader (Dec 9, Jack: 'why can't you or Grok trade for me'): Haiku's own $500 paper wallet, call-channel style."""
import json
import time

from desk.aitrader import AITrader
import desk.aitrader as A


class _Blk:
    type = "text"

    def __init__(self, text):
        self.text = text


class _Resp:
    def __init__(self, body):
        self.content = [_Blk(json.dumps(body))]
        self.stop_reason = "end_turn"
        self.usage = type("U", (), {"input_tokens": 1500, "output_tokens": 80})()


class _Client:
    def __init__(self, bodies):
        self.bodies, self.calls = list(bodies), []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return _Resp(self.bodies.pop(0))


TOK = {"mint": "AIm1nt", "symbol": "AIC", "stage": "graduated", "price_usd": 1.0, "liq_usd": 30000, "mcap": 300000,
       "vol_5m": 20000, "buys_5m": 400, "sells_5m": 150}


def _ai(desk, monkeypatch, bodies):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    # most tests have no stream tape for their coin; the blind-buy block has its own test below
    ai = AITrader(desk, {"ai_trader": {"every_min": 0.0, "first_check_min": 0.0, "followup_gap_s": 0,
                                       "rug_screen": {"need_tape": False, "pump_only": False},
                                       "fresh_lane": {"on": True, "age_max": 45.0, "size_pct": 6, "x_daily": 200,
                                                      "reread_s": 1800, "only": False, "need_talk": False},
                                       # exits act on every tick in tests; the per-coin clock has its own test
                                       "exit_clock": {"big_mcap": 300000, "old_min": 360, "slow_s": 1e-6, "normal_s": 1e-6},
                                       # legacy code-exit tests; the exit judge has its own tests
                                       "exit_judge": {"on": False},
                                       # entry-path tests use generic coins; the big/old skip has its own test
                                       "big_old_skip": False, "need_setup": False,
                                       # runner/trail tests sell half at the first take; sell-all has its own test
                                       "first_take_frac": 0.5, "moon_bag": False,   # the moon bag has its own test
                                       "hold_exp": {"on": False},   # the hold-to-even experiment has its own test
                                       "scan_buy_watch": False,   # scan->watch has its own test (test_pipeline)
                                       # skip follow-up tests; passes-onto-watchlist has its own test
                                       "watch_pass_min": 101,
                                       # legacy % gates keep their own tests; live default hands them to the AI as notes
                                       "size_code_soft": True,
                                       "pump_watch": {"on": True, "chg_1h": 100.0, "chg_5m": 25.0, "off_high_pct": -5.0,
                                                      "micro_mcap": 30000}}})
    ai.client = _Client(bodies)
    ai._start = lambda: None   # run jobs inline in tests
    return ai


def test_ai_buys_and_sells_on_its_own_wallet(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "day_hold", "reason": "buyers stepping in"},
                                 {"verdict": "SELL", "reason": "buyers gone"}])
    ai.cfg["first_take_pct"] = None   # this test is about the AI's own sell; the mechanical first take has its own test
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" in ai.state["open"] and abs(ai.state["cash"] - 480.0) < 0.01
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.2}})
    job = ai.q.get_nowait()
    ai._hold(*job[1:])
    assert not ai.state["open"] and ai.state["closed"][-1]["pnl_usd"] > 0
    assert "SKIP" in json.dumps(ai.client.calls[0]["output_config"])


def test_code_safety_exit_without_asking_ai(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.open(dict(TOK), 5, "scalp", "test")
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.9, "liq_usd": 5000}})
    assert not ai.state["open"] and "pool drained" in ai.state["closed"][-1]["exit_reason"]


def test_skip_and_reask_window(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    assert ai.consider(dict(TOK)) is True
    assert ai.consider(dict(TOK)) is False          # asked within 10 min
    ai.q.get_nowait()


def test_capped_ai_makes_no_new_buys(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.spend = {"month": time.strftime("%Y-%m", time.gmtime()), "usd": 1.3, "day": time.strftime("%Y-%m-%d", time.gmtime()),
                "day_usd": 3.01}
    assert ai.over_cap() and ai.consider(dict(TOK)) is False


def test_live_tape_and_dev_reach_the_ai(desk, monkeypatch):
    import collections
    from desk import aitrader as at
    now = time.time()
    led = type("L", (), {})()
    flow = collections.deque([(now - 20, True, 1.0, "w1"), (now - 10, True, 0.5, "w2"), (now - 5, False, 0.3, "w3"),
                              (now - 200, True, 2.0, "w4")])
    led.mints = {"AIm1nt": {"flow": flow, "dev": "dev1", "last": now - 5, "create": now - 900}}
    led.pos = {("dev1", "AIm1nt"): {"bs": 1.0, "ss": 0.9}}
    desk.smart = type("S", (), {"led": led})()
    tv = at.tape_view(desk, "AIm1nt", now=now)
    assert tv["30s"]["buyers"] == 2 and tv["30s"]["sol_sold"] == 0.3 and tv["5m"]["buyers"] == 3
    assert tv["dev"] == {"bought_sol": 1.0, "sold_sol": 0.9} and tv["new_buyers_10m"] == 3
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 1, "plan": "scalp", "reason": "dev dumped"}])
    ai._entry(dict(TOK, _src={"signal": "scan", "found_by": "gecko:trending_pools"}), {"coin": {}})
    sent = ai.client.calls[0]["messages"][0]["content"]
    assert "live_tape" in json.dumps(sent) and "no X talk is NOT bad" in ai.client.calls[0]["system"]


def test_hot_x_adds_size_and_hold_never_blocks(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "crowd"}])
    ai._x_heat = lambda tok: {"heat": "hot", "last5": 5, "peak5": 6}
    ai._entry(dict(TOK, _src={"signal": "scan"}), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert p["plan"] == "flip" and p["size_pct"] == 5 and p["x"]["heat"] == "hot" and p["src"] == {"signal": "scan"}


def test_rug_close_is_graded_at_minus_99(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.open(dict(TOK), 5, "scalp", "test")
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.4, "liq_usd": 29000}})
    row = ai.state["closed"][-1]
    assert row["rug"] and row["pnl_usd_rug99"] < row["pnl_usd"] and row["pnl_usd_rug99"] <= -0.98 * row["size_usd"]


def test_prompt_says_skip_the_vertical_candle():
    from desk.aitrader import SYSTEM
    assert "Never buy the vertical candle" in SYSTEM and "SKIP" in SYSTEM


def test_dev_net_seller_is_rug_blocked(desk, monkeypatch):
    import collections
    now = time.time()
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 5, True, 1.0, "w1")]), "dev": "dev1", "last": now, "create": now - 120}}
    led.pos = {("dev1", "AIm1nt"): {"bs": 0.5, "ss": 0.8}}
    desk.smart = type("S", (), {"led": led})()
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 6, "plan": "day_hold", "reason": "crowd"}])
    ai._x_heat = lambda tok: None
    ai._entry(dict(TOK, pair_age_min=15), {"coin": {}})
    # Jack Dec 10 3:06-3:08 PM CT ("why do you care about the dev stuff", "dynamic and nuanced"): dev sold is a weight the
    # AI sees, not a block
    assert ai.client.calls and "DEV SOLD" in str(ai.client.calls[0]) and not ai.why_not.get("rug_screen")


def test_dev_who_sold_the_whole_bag_and_crowd_kept_buying_reaches_the_ai(desk, monkeypatch):
    # Eisenkot Dec 10 (Jack 3:04 PM CT "you are missing bangers"): blocked at ~$5k for dev sold 5.48 vs 2.96 SOL, then
    # +1,000% in 30 min. A dev with no bag left whose dump the crowd absorbed is not a rug in progress: the AI decides.
    import collections
    from desk.aitrader import tape_view, rug_block
    now = time.time()
    flow = [(now - 400, False, 5.48, "dev1")] + [(now - 300 + i * 10, True, 0.8, f"w{i}") for i in range(20)]
    flow += [(now - 50, False, 2.0, "w0")]
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque(flow), "dev": "dev1", "last": now - 1, "create": now - 900}}
    led.pos = {("dev1", "AIm1nt"): {"bs": 2.96, "bt": 1e6, "ss": 5.48, "st": 1e6, "last_sell": now - 400}}
    desk.smart = type("S", (), {"led": led})()
    tv = tape_view(desk, "AIm1nt", now=now)
    assert tv["dev"]["sold_tok_frac"] == 1.0 and tv["dev"]["after"]["buyers"] == 20
    assert rug_block(tv) is None and tv["dev_exit_survivor"]
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "flip", "reason": "crowd absorbed the dev"}])
    ai._x_heat = lambda tok: None
    ai._entry(dict(TOK, pair_age_min=15), {"coin": {}})
    assert ai.client.calls and "DEV EXITED" in str(ai.client.calls[0])
    # still holding a bag, too soon after the dump, or the crowd sold into it: no survivor tag, dev-sold warning only
    for pos in ({"bs": 2.96, "bt": 1e6, "ss": 5.48, "st": 5e5, "last_sell": now - 400},
                {"bs": 2.96, "bt": 1e6, "ss": 5.48, "st": 1e6, "last_sell": now - 60}):
        led.pos = {("dev1", "AIm1nt"): pos}
        tv_ = tape_view(desk, "AIm1nt", now=now)
        assert rug_block(tv_) is None and not tv_.get("dev_exit_survivor") and tv_["dev_sold_warn"]
    led.pos = {("dev1", "AIm1nt"): {"bs": 2.96, "bt": 1e6, "ss": 5.48, "st": 1e6, "last_sell": now - 400}}
    led.mints["AIm1nt"]["flow"].append((now - 5, False, 30.0, "w5"))
    tv_ = tape_view(desk, "AIm1nt", now=now)
    assert "unloading" in rug_block(tv_) and not tv_.get("dev_exit_survivor")   # sellers dumping into the crowd still blocks


def test_news_coin_beats_the_dev_sold_block(desk, monkeypatch):
    # Jack Dec 10 3:06 PM CT, Eisenkot: "why do you care about the dev stuff", "it's huge news Israel new prime come on"
    import collections
    now = time.time()

    def setup(x):
        led = type("L", (), {})()
        led.mints = {"AIm1nt": {"flow": collections.deque([(now - 5, True, 1.0, "w1")]), "dev": "dev1", "last": now,
                                "create": now - 120}}
        led.pos = {("dev1", "AIm1nt"): {"bs": 0.5, "ss": 0.8}}
        desk.smart = type("S", (), {"led": led})()
        ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "flip", "reason": "news"}])
        ai._x_heat = lambda tok: x
        return ai

    ai = setup({"authors": 3, "news_domains": ["timesofisrael.com"], "texts": []})
    ai._entry(dict(TOK, pair_age_min=15), {"coin": {}})
    assert ai.client.calls, ai.why_not
    assert "NEWS COIN" in str(ai.client.calls[0]) and "timesofisrael" in str(ai.client.calls[0])
    ai = setup({"authors": 2, "news_domains": [], "texts": []})
    ai._entry(dict(TOK, pair_age_min=15), {"coin": {}})
    assert ai.client.calls and "DEV SOLD" in str(ai.client.calls[0]) and "NEWS COIN" not in str(ai.client.calls[0])
    # meta wave: 3 coins named after the same thing in the last 2 h, no X read needed
    ai = setup(None)
    desk.metawave = type("M", (), {"seen": {TOK["symbol"].lower(): {"a": now, "b": now - 60, "c": now - 600}}})()
    ai._entry(dict(TOK, pair_age_min=15), {"coin": {}})
    assert ai.client.calls and "NEWS COIN" in str(ai.client.calls[0])
    desk.metawave = None


def test_meta_wave_flags_a_news_coin_on_every_ask(desk, monkeypatch):
    # Jack 3:15 PM CT (Eisenkot vs BODEN): the AI called Eisenkot a generic name while 3 coins carried the new PM's name
    now = time.time()
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "flip", "reason": "news"}])
    ai._x_heat = lambda tok: None
    desk.metawave = type("M", (), {"seen": {"aic": {"a": now, "b": now - 60, "c": now - 600}}})()
    ai._entry(dict(TOK, pair_age_min=15), {"coin": {}})
    assert ai.client.calls and "NEWS COIN" in str(ai.client.calls[0]) and "DEV SOLD" not in str(ai.client.calls[0])
    desk.metawave = None


def test_copy_that_already_ran_gets_a_note_and_tag(desk, monkeypatch):
    # Grok #8 11:23Z: 1h +300%+ meta-wave copies lost (n5 -$6.54/tr) while 300%+ non-copies were green
    now = time.time()
    for ch1, want in ((400, True), (50, False)):
        ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "flip", "reason": "news"}])
        ai._x_heat = lambda tok: None
        desk.metawave = type("M", (), {"seen": {"aic": {"a": now, "b": now - 60, "c": now - 600}}})()
        tok = dict(TOK, pair_age_min=15, chg_1h=ch1, mcap=8000, _src={"signal": "watch_entry"})
        ai._entry(tok, {"coin": {}})
        assert ai.client.calls, ch1
        assert ("COPY THAT ALREADY RAN" in str(ai.client.calls[0])) is want
        desk.metawave = None


def test_one_sided_thin_burst_is_a_note_not_a_gate(desk, monkeypatch):
    # Dec 10 deep dive: Carlow/QuantOS/qSOL/trust bought into 4-9 wallets buying 2+ SOL in 30 s with 0 sellers: 0/4 wins
    import collections
    now = time.time()
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 5 - i, True, 1.2, f"w{i}") for i in range(4)]), "dev": None,
                            "last": now, "create": now - 900}}
    led.pos = {}
    desk.smart = type("S", (), {"led": led})()
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "flip", "reason": "burst"}])
    ai._x_heat = lambda tok: None
    ai._entry(dict(TOK, pair_age_min=15), {"coin": {}})
    assert ai.client.calls and "ONE-SIDED THIN BURST" in str(ai.client.calls[0])


def test_young_curve_coin_gets_a_size_note_and_bonded_pct(desk, monkeypatch):
    # Grok #8 22:00Z: curve under 1 h = -$223.92 of -$290.44; size ~0.6x (note, not a gate); log bonded_pct at entry
    import collections
    now = time.time()
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 5, True, 0.5, "w1"), (now - 8, False, 0.2, "w2")]),
                            "dev": None, "last": now, "create": now - 900, "liq_sol": 42.5}}
    led.pos = {}
    desk.smart = type("S", (), {"led": led})()
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "flip", "reason": "curve"}])
    ai._x_heat = lambda tok: None
    tok = dict(TOK, pair_age_min=15, stage="bonding_curve", _src={"signal": "scan"})
    ai._entry(tok, {"coin": {}})
    assert ai.client.calls and "YOUNG CURVE COIN" in str(ai.client.calls[0])
    assert tok["_src"]["bonded_pct"] == 50.0 and tok["_src"]["young_curve"]


def test_ai_writes_lessons_and_its_own_playbook(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [
        {"action": "BUY", "size_pct": 4, "plan": "scalp", "rules_used": [], "reason": "crowd"},
        {"verdict": "SELL", "reason": "sellers"},
        {"lesson": "Coins under 5 min that just went vertical dumped within 2 min", "about": "entry"},
        {"rules": [{"id": "R1", "rule": "Skip curve coins under 5 min old right after a vertical 5m candle",
                    "evidence": "1 trade, -20% (weak)", "status": "new"}], "dropped": [], "summary": "first rule"}])
    ai.cfg["playbook_every"] = 1
    ai._x_heat = lambda tok: None
    ai._entry(dict(TOK), {"coin": {}})
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.8}})
    ai._hold(*ai.q.get_nowait()[1:])
    while ai.learn_todo:
        job = ai.learn_todo.pop(0)
        ai._lesson(*job[1:]) if job[0] == "lesson" else ai._playbook()
    assert ai.state["lessons"][-1]["about"] == "entry"
    assert ai.state["playbook"]["rules"][0]["id"] == "R1" and ai.state["playbook"]["version"] == 1
    assert "YOUR OWN PLAYBOOK" in ai.system_text() and "R1:" in ai.system_text()
    assert "STARTING HINTS" in ai.system_text()
    assert ai.summary()["playbook"]["rules"][0]["rule"].startswith("Skip curve")


def test_losing_rule_is_flagged_for_drop(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.state["closed"] = [{"pnl_usd": -1.0, "rules_used": ["R2"]} for _ in range(6)]
    st = ai.rule_stats()
    assert st["R2"]["n"] == 6 and st["R2"]["net"] == -6.0


def test_chart_words_reads_vertical_and_floor():
    from desk.aitrader import chart_words
    flat = [[i, 1.0, 1.01, 0.99, 1.0, 100] for i in range(10)]
    vert = flat + [[10, 1.0, 1.15, 1.0, 1.15, 500], [11, 1.15, 1.35, 1.15, 1.35, 800], [12, 1.35, 1.6, 1.35, 1.6, 900]]
    w = chart_words(vert)
    assert "VERTICAL" in w and "volume rising" in w
    pull = [[i, 1.0, 1.0, 1.0, 1.0, 100] for i in range(3)] + [[3, 1.0, 2.0, 1.0, 2.0, 500]]
    pull += [[4, 2.0, 2.0, 1.6, 1.6, 300], [5, 1.6, 1.62, 1.5, 1.55, 200], [6, 1.55, 1.6, 1.52, 1.58, 200],
             [7, 1.58, 1.65, 1.55, 1.63, 200], [8, 1.63, 1.7, 1.6, 1.68, 200]]
    w2 = chart_words(pull)
    assert "higher lows" in w2 and "VERTICAL" not in w2
    assert chart_words([[0, 1, 1, 1, 1, 1]]) is None


def test_coin_memory_reaches_the_ai(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.state["closed"] = [{"mint": "AIm1nt", "closed_at": "2020-01-01T16:00:00+00:00", "pnl_pct": -20.0, "high_pct": 5.0,
                           "held_min": 3.0, "exit_reason": "AI sell: sellers took over", "pnl_usd": -2.0}]
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    ai.consider(dict(TOK))
    assert jobs[0][2]["your_history_with_this_coin"][0]["result_pct"] == -20.0


def test_smart_money_mint_becomes_a_call(desk):
    from conftest import tok as mk
    t = mk(stage="graduated")
    t["mint"] = "SMRTmint"
    desk.smart = type("S", (), {"recent_mints": lambda self: ["SMRTmint"]})()
    import desk.strategy as st
    orig = st.signal
    st.signal = lambda tok, cfg: (None, "no momentum")
    try:
        cands, rows = desk.scout.scan([t], set(), set())
    finally:
        st.signal = orig
    assert any(c.signal.get("source") == "smart_money" for c in cands)


def test_vertical_skip_is_reoffered_only_at_a_floor(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 4, "plan": "scalp", "rules_used": [], "reason": "vertical candle, chasing"},
                                 {"action": "BUY", "size_pct": 8, "plan": "scalp", "rules_used": [], "reason": "floor"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    ai.asked["AIm1nt"] = time.time()
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    assert ai.consider(dict(TOK, price_usd=1.01)) is False            # above the skip price
    assert ai.consider(dict(TOK, price_usd=0.97)) is True             # below it: offered to _entry
    ai._chart = lambda tok, **kw: "still making new lows after the high (no floor yet)"
    ai._entry(*jobs[0][1:])
    assert "AIm1nt" in ai.skipped_vertical and len(ai.client.calls) == 1   # no AI call spent, still queued
    ai._chart = lambda tok, **kw: "pulled back -20% from the high, then higher lows for 3 min (a floor is forming)"
    ai._entry(*jobs[0][1:])
    assert "AIm1nt" not in ai.skipped_vertical and ai.state["open"]["AIm1nt"]["reoffer"] == 1


def test_fresh_graduation_becomes_a_call(desk):
    from conftest import tok as mk
    from desk import data
    t = mk(stage="graduated", pair_age_min=20.0)
    t["mint"] = "GRADmint"
    data.LAST_SRC["GRADmint"] = "pumpportal:migration"
    import desk.strategy as st
    orig = st.signal
    st.signal = lambda tok, cfg: (None, "no momentum")
    try:
        cands, _ = desk.scout.scan([t], set(), set())
    finally:
        st.signal = orig
    assert any(c.signal.get("source") == "graduation" for c in cands)


def test_stream_hot_coin_becomes_a_call_not_a_graduation(desk):
    from conftest import tok as mk
    from desk import data
    t = mk(stage="graduated", pair_age_min=20.0)   # test config trades graduated only (prod also trades the curve)
    t["mint"] = "HOTmint"
    data.LAST_SRC["HOTmint"] = "stream:hot"
    import desk.strategy as st
    orig = st.signal
    st.signal = lambda tok, cfg: (None, "no momentum")
    try:
        cands, _ = desk.scout.scan([t], set(), set())
    finally:
        st.signal = orig
    srcs = [c.signal.get("source") for c in cands if c.mint == "HOTmint"]
    assert srcs == ["stream_hot"]


def test_reoffer_skip_keeps_original_skip_price(desk, monkeypatch):
    # Grok #8 17:45Z: a skipped re-offer must re-queue at the ORIGINAL skip price/time, or the floor above the dip never fires
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 4, "plan": "scalp", "rules_used": [], "reason": "vertical candle"},
                                 {"action": "SKIP", "size_pct": 4, "plan": "scalp", "rules_used": [], "reason": "no floor yet"},
                                 {"action": "BUY", "size_pct": 8, "plan": "scalp", "rules_used": [], "reason": "floor"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, price_usd=1.00), {"coin": {}})
    first = ai.skipped_vertical["AIm1nt"]
    ai.asked["AIm1nt"] = time.time()
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    ai._chart = lambda tok, **kw: "pulled back, higher lows for 2 min (a floor is forming)"
    assert ai.consider(dict(TOK, price_usd=0.85)) is True
    ai._entry(*jobs[-1][1:])
    assert ai.skipped_vertical["AIm1nt"] == first and len(ai.client.calls) == 2
    assert ai.consider(dict(TOK, price_usd=0.90)) is True             # above the dip, still below the 1.00 skip
    ai._entry(*jobs[-1][1:])
    assert len(ai.client.calls) == 3 and ai.state["open"]["AIm1nt"]["reoffer"] == 1


def test_failed_call_on_reoffer_keeps_it_queued(desk, monkeypatch):
    # Grok #8 17:48Z: a transient AI failure at the floor must not drop the coin from the re-offer queue
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 4, "plan": "scalp", "rules_used": [], "reason": "vertical candle"},
                                 {"action": "BUY", "size_pct": 8, "plan": "scalp", "rules_used": [], "reason": "floor"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, price_usd=1.00), {"coin": {}})
    first = ai.skipped_vertical["AIm1nt"]
    ai.asked["AIm1nt"] = time.time()
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    ai._chart = lambda tok, **kw: "pulled back, higher lows for 2 min (a floor is forming)"
    assert ai.consider(dict(TOK, price_usd=0.90)) is True
    real_call = ai._call
    ai._call = lambda *a, **k: None
    ai._entry(*jobs[-1][1:])
    assert ai.skipped_vertical["AIm1nt"] == first
    ai._call = real_call
    assert ai.consider(dict(TOK, price_usd=0.91)) is True
    ai._entry(*jobs[-1][1:])
    assert len(ai.client.calls) == 2 and ai.state["open"]["AIm1nt"]["reoffer"] == 1


def test_ai_is_asked_on_a_run_and_on_a_giveback(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["every_min"] = 999
    ai.open(dict(TOK), 5, "scalp", "test")
    moments = []
    ai._put = lambda job: moments.append(job[2]["position"]["moment"]) or True

    def at(px):
        ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": px}})
        for p in ai.state["open"].values():
            p["pending"] = False
    for px in (1.05, 1.20, 1.21, 1.12, 1.09, 1.08):
        at(px)
    assert moments == ["running (new high)", "giving back half of the run"]


def test_blocked_peak_and_giveback_asks_are_retried(desk, monkeypatch):
    # Grok #8 18:04Z: an ask blocked by an in-flight call must not use up the moment
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["every_min"] = 999
    ai.open(dict(TOK), 5, "scalp", "test")
    moments = []
    ai._put = lambda job: moments.append(job[2]["position"]["moment"]) or True
    p = ai.state["open"]["AIm1nt"]

    def at(px, pending):
        p["pending"] = pending
        ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": px}})
    at(1.22, True)     # +20% near the high while a call is in flight: nothing sent
    at(1.21, False)    # next tick: the run ask goes out
    at(1.09, True)     # half giveback while busy
    at(1.10, False)    # retried
    assert moments == ["running (new high)", "giving back half of the run"]


def test_activity_word_and_prompt():
    from desk.aitrader import activity, coin_view, SYSTEM
    assert activity({"vol_5m": 361, "vol_1h": 9000}) == "asleep"
    assert activity({"vol_5m": 3000, "vol_1h": 30000}) == "quiet"
    assert activity({"vol_5m": 8000, "vol_1h": 60000}) == "normal"
    assert activity({"vol_5m": 25000, "vol_1h": 90000}) == "busy"
    assert coin_view({"vol_5m": 88, "vol_1h": 2900})["activity"] == "asleep"
    assert "ASLEEP" in SYSTEM and "NEVER GAMBLE" in SYSTEM


def test_old_playbook_is_rewritten_once_after_a_prompt_change(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.state["playbook"] = {"rules": [{"id": "R1", "rule": "only buy when data is recorded"}], "version": 1}
    ai.state["closed"] = [{"pnl_usd": -1.0}] * 5
    ai._start = lambda: None
    ai.mark(lookup=lambda m: {})
    assert ("playbook",) in ai.learn_todo
    ai.learn_todo.clear()
    ai.state["pb_rev"] = __import__("desk.aitrader", fromlist=["PB_REV"]).PB_REV
    ai._boot_pb = False
    ai.mark(lookup=lambda m: {})
    assert ("playbook",) not in ai.learn_todo


def test_any_skip_gets_a_follow_up_call_at_a_floor_when_awake(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 4, "plan": "scalp", "rules_used": [], "reason": "sellers in control"},
                                 {"action": "BUY", "size_pct": 8, "plan": "scalp", "rules_used": [], "reason": "floor"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, price_usd=1.00), {"coin": {}})
    assert ai.skipped_vertical["AIm1nt"][2] == "other"
    ai.asked["AIm1nt"] = time.time()
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    ai._chart = lambda tok, **kw: "higher lows for 3 min (a floor is forming)"
    assert ai.consider(dict(TOK, price_usd=1.05)) is True              # not a vertical skip: no price condition
    asleep = dict(TOK, price_usd=1.05, vol_5m=300, vol_1h=20000)
    ai._entry(asleep, jobs[-1][2])
    assert len(ai.client.calls) == 1                                    # asleep: no AI call, still queued
    ai._entry(*jobs[-1][1:])
    assert len(ai.client.calls) == 2 and ai.state["open"]["AIm1nt"]["reoffer"] == 1
    assert jobs[-1][2]["call"]["trigger"] == "scan" and jobs[-1][2]["call"]["follow_up"] is True


def test_playbook_data_rules_are_reasked_and_dropped(desk, monkeypatch):
    bad = {"rules": [{"id": "R1", "rule": "Skip if stage is unrecorded", "evidence": "x", "status": "kept"},
                     {"id": "R2", "rule": "Buy busy coins at a higher low", "evidence": "y", "status": "changed"}],
           "dropped": [], "summary": "s"}
    ai = _ai(desk, monkeypatch, [bad, bad])
    ai.state["closed"] = [{"symbol": "A", "pnl_usd": -1.0, "pnl_pct": -5, "rules_used": ["R2"], "closed_at": "2026-12-09T18:00:00+00:00"}] * 3
    ai._playbook()
    rules = ai.state["playbook"]["rules"]
    assert len(ai.client.calls) == 2 and [r["rule"] for r in rules] == ["Buy busy coins at a higher low"]
    assert rules[0]["id"] == "R2.1"


def test_calls_are_graded_30_min_later(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    assert ai.consider(dict(TOK), src={"signal": "graduation"}) is True
    t0 = ai.call_log[0]["t"]
    assert ai.grade_calls(lookup=lambda ms: {}, now=t0 + 60) == []
    g = ai.grade_calls(lookup=lambda ms: {"AIm1nt": {"price_usd": 1.2}}, now=t0 + 1801)
    assert g[0]["trigger"] == "graduation" and round(g[0]["pct_30m"]) == 20 and not g[0]["bought"]
    assert ai.state["calls"]["graded"]["graduation"]["n"] == 1 and not ai.call_log


def test_asleep_follow_up_costs_no_chart_fetch(desk, monkeypatch):
    # Grok #8 19:29Z: the free activity check comes before the gecko chart read on follow-ups
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 4, "plan": "scalp", "rules_used": [], "reason": "sellers in control"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    ai.asked["AIm1nt"] = time.time()
    jobs, charts = [], []
    ai._put = lambda job: jobs.append(job) or True
    ai._chart = lambda tok, **kw: charts.append(1) or "a floor is forming"
    asleep = dict(TOK, vol_5m=300, vol_1h=20000)
    assert ai.consider(asleep) is True
    ai._entry(*jobs[-1][1:])
    assert charts == [] and len(ai.client.calls) == 1 and "AIm1nt" in ai.skipped_vertical


def test_no_routine_check_in_before_15_min_and_dip_ask_at_minus_25(desk, monkeypatch):
    # Jack Dec 9 ~2:57 PM CT: the AI sold ~20 trades at the 5-min check-in / -15% dip, nearly all red
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    ai = AITrader(desk, {"ai_trader": {"followup_gap_s": 0, "exit_judge": {"on": False}}})
    ai.client = _Client([])
    ai._start = lambda: None
    ai.open(dict(TOK), 5, "day_hold", "test")   # scalps ask at -15 (#179)
    p = ai.state["open"]["AIm1nt"]
    moments = []
    ai._put = lambda job: moments.append(job[2]["position"]["moment"]) or True

    def at(px, mins):
        p["opened_ts"] = time.time() - mins * 60
        p["pending"] = False
        ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": px}})
    at(0.90, 6)      # -10% at minute 6: no ask
    at(0.82, 8)      # -18%: below the old -15 dip ask, no ask now
    assert moments == []
    at(0.74, 9)      # -26%: first dip ask
    at(0.80, 14)     # minute 14: still no routine check-in
    at(0.80, 20)     # minute 20 (10 min after the dip ask): check-in
    assert moments == ["first dip", "check-in"]


def test_ai_after_exit_grade(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.open(dict(TOK), 5, "scalp", "test")
    ai.state["open"]["AIm1nt"]["last_px"] = 1.0
    ai.close("AIm1nt", "AI sell: test")
    assert len(ai.exit_log) == 1
    out = ai._grade_exits(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.3}}, now=time.time() + 1801)
    assert out and out[0]["after_30m_pct"] == 30.0 and not ai.exit_log


def test_call_grade_10m_and_queue_survives_restart(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    now = time.time()
    ai.call_log.append({"mint": "AIm1nt", "symbol": "AIC", "t": now - 700, "px": 1.0, "trigger": "scan"})
    out = ai._grade_calls_10m(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.5}}, now=now)
    assert out and out[0]["pct_10m"] == 50.0 and not out[0]["bought"]
    assert ai._grade_calls_10m(lookup=lambda m: {}, now=now) == []      # graded once
    ai._gq_saved = 0
    ai.grade_calls(lookup=lambda m: {}, now=now)
    ai2 = _ai(desk, monkeypatch, [])
    assert [c["mint"] for c in ai2.call_log] == ["AIm1nt"]


def test_no_buy_nudge_in_entry_ask(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "reason": "x"}, {"action": "SKIP", "reason": "x"}])
    ai._entry(dict(TOK), {"coin": {}})
    assert "have not bought anything" in json.dumps(ai.client.calls[0])
    ai.state["last_buy_ts"] = time.time()
    ai.asked.clear()
    ai._entry(dict(TOK, mint="AIm2"), {"coin": {}})
    assert "have not bought anything" not in json.dumps(ai.client.calls[-1])


def test_call_waits_while_5m_spike_is_hot(desk):
    # Dec 9 3:45 PM CT: calls sent at 5m >= +50% averaged -31.9% at 10 min, under +20% -1.4%
    import types
    seen = []
    desk.aitrader = types.SimpleNamespace(consider=lambda tok, **kw: seen.append(tok["mint"]) or True)
    desk.cfg.setdefault("call_bot", {})["max_chg_5m"] = 20
    sk = types.SimpleNamespace(hard=[], soft=[], holders={})
    a = types.SimpleNamespace(reasons=[], token=None)
    hot = types.SimpleNamespace(mint="HOTm", signal={"source": "scan"}, token=dict(TOK, mint="HOTm", chg_5m=60.0))
    cool = types.SimpleNamespace(mint="COOLm", signal={"source": "scan"}, token=dict(TOK, mint="COOLm", chg_5m=5.0))
    desk._ai_call(hot, a, sk)
    desk._ai_call(cool, a, sk)
    assert seen == ["COOLm"]


def test_playbook_drops_fixed_small_percent_cuts(desk, monkeypatch):
    rules = {"rules": [{"id": "R1", "rule": "Exit a losing scalp at -10% unless 5m buys are still ahead", "evidence": "x"},
                       {"id": "R2", "rule": "Sell when the pool shrinks under 80% of entry", "evidence": "x"}],
             "summary": "s"}
    ai = _ai(desk, monkeypatch, [rules])
    ai.state["closed"] = [{"pnl_usd": -1.0, "rules_used": ["R1"]}] * 3
    ai._playbook()
    kept = [r["rule"] for r in ai.state["playbook"]["rules"]]
    assert kept == ["Sell when the pool shrinks under 80% of entry"]


def test_stale_tape_guard():
    from desk.aitrader import trust_tape
    dead = {"live": True, "last_trade_s_ago": 1260, "5m": {"buyers": 0, "sellers": 0}, "30s": {"buyers": 0, "sellers": 0}}
    # Cupsey Dec 9: DexScreener busy, stream silent -> lagging note, not a dead tape
    out = trust_tape(dead, {"buys_5m": 1138, "sells_5m": 515})
    assert out["live"] is False and out["stale"] and "lagging" in out["note"]
    # really quiet coin: stream silence agrees with DexScreener -> unchanged
    assert trust_tape(dead, {"buys_5m": 2, "sells_5m": 1}) is dead
    ok = {"live": True, "last_trade_s_ago": 3, "5m": {"buyers": 40, "sellers": 20}}
    assert trust_tape(ok, {"buys_5m": 500, "sells_5m": 300}) is ok
    assert trust_tape({}, {"buys_5m": 50}) == {}


def test_trimmed_new_launch_sold_back_at_entry(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.open({**TOK, "pair_age_min": 2.0}, 4, "scalp", "new launch")
    ai.close("AIm1nt", "AI trim", frac=0.5)   # trimmed half
    assert "AIm1nt" in ai.state["open"]
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": TOK["price_usd"] * 0.99}})
    assert not ai.state["open"] and "house money" in ai.state["closed"][-1]["exit_reason"]
    # older coin, same path: no guard (AI decides)
    ai.open({**TOK, "pair_age_min": 60.0}, 4, "scalp", "older")
    ai.close("AIm1nt", "AI trim", frac=0.5)
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": TOK["price_usd"] * 0.99}})
    assert "AIm1nt" in ai.state["open"]


def test_scalp_dip_ask_at_minus_15(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["first_check_min"] = 99
    ai.cfg["every_min"] = 99
    ai.open(dict(TOK), 4, "scalp", "test")
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.84}})
    job = ai.q.get_nowait()
    assert "first dip" in json.dumps(job[2], default=str)
    ai2 = _ai(desk, monkeypatch, [])
    ai2.cfg["first_check_min"] = 99
    ai2.cfg["every_min"] = 99
    ai2.state["open"].clear()
    ai2.open({**TOK, "mint": "AIm2"}, 4, "day_hold", "test")
    ai2.mark(lookup=lambda m: {"AIm2": {**TOK, "mint": "AIm2", "price_usd": 0.84}})
    assert ai2.q.empty()


def test_first_green_sells_75_then_runner_trails(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["moon_bag"] = False   # the fixed-fraction runner (fallback when the moon bag is off)
    ai.open({**TOK, "pair_age_min": 60.0}, 4, "day_hold", "test")
    q0 = ai.state["open"]["AIm1nt"]["qty"]
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.11}})   # +11%: under the +15% lock, nothing
    assert not ai.state["open"]["AIm1nt"].get("first_take")
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.16}})
    p = ai.state["open"]["AIm1nt"]
    assert p["first_take"] and abs(p["qty"] - q0 * 0.5) < 1e-9
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 2.0}})    # runner rides to +100%
    assert "AIm1nt" in ai.state["open"]
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.65}})   # 17.5% off the high: a flip runner trails 40%
    assert "AIm1nt" in ai.state["open"]
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.15}})   # 42.5% off the high -> trail
    assert not ai.state["open"] and "runner trail" in ai.state["closed"][-1]["exit_reason"]
    assert ai.state["closed"][-1]["pnl_usd"] > 0


def test_watchlist_brings_coin_back_on_momentum_then_buys(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "WATCH", "size_pct": 4, "watch_for": "higher low after the pullback", "rules_used": [],
                                  "reason": "good crowd, just pumped"},
                                 {"action": "BUY", "size_pct": 6, "watch_for": "", "rules_used": [], "reason": "momentum back"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" in ai.state["watch"] and not ai.state["open"]
    assert ai.consider(dict(TOK)) is False   # watched coins only come back through watch_tick
    w = ai.state["watch"]["AIm1nt"]
    w["last_look"] = 0
    # dipped and asleep: no look
    assert ai.watch_tick({"AIm1nt": dict(TOK, price_usd=0.85, vol_5m=300, vol_1h=20000, chg_5m=-5)}) == []
    assert w["lo"] == -15.0
    # waking up, green but not vertical, buyers leading: brought back with what changed
    assert ai.watch_tick({"AIm1nt": dict(TOK, price_usd=0.95, vol_1h=120000, chg_5m=8)}) == ["AIm1nt"]
    assert "WATCHED COIN, look 1" in jobs[-1][2]["note"] and jobs[-1][2]["call"]["watched"]
    ai._entry(*jobs[-1][1:])
    assert "AIm1nt" in ai.state["open"] and "AIm1nt" not in ai.state["watch"]
    assert ai.state["open"]["AIm1nt"]["plan"] == "flip"


def test_watch_ends_after_window(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.state["watch"]["X"] = {"symbol": "X", "t0": time.time() - 130 * 60, "px0": 1.0, "liq0": 1000, "looks": 0, "last_look": 0}
    ai.watch_tick({})
    assert "X" not in ai.state["watch"]


def test_no_quick_rebuy_after_a_sell(desk, monkeypatch):
    from desk import clock
    ai = _ai(desk, monkeypatch, [])
    ai.state["closed"].append({"mint": "AIm1nt", "closed_at": clock.iso()})
    assert ai.consider(dict(TOK)) is False and ai.why_not.get("sold_recently")


def test_rug_screen_blocks_dec9_rug_shapes():
    from desk.aitrader import rug_block
    assert "big bag" in rug_block({"dev": {"bought_sol": 28.0, "sold_sol": 0.0}})                      # Every, Bridge
    tv_ = {"dev": {"bought_sol": 11.5, "sold_sol": 13.7}}
    assert "big bag" in rug_block(tv_) and "sold more" in tv_["dev_sold_warn"]                    # GI: bag still blocks
    assert "unloading" in rug_block({"5m": {"buyers": 57, "sellers": 9, "sol_bought": 6.18, "sol_sold": 14.26}})
    assert rug_block({}, soft=["copycat of X"]) == "copycat flag"
    # winners from the same day pass: STRKFUN +56% (dev 0.28 bought), PROGENY +12% (dev 4.88)
    assert rug_block({"dev": {"bought_sol": 0.28, "sold_sol": 0.0}, "5m": {"buyers": 67, "sellers": 39, "sol_bought": 30.4, "sol_sold": 27.5}}) is None
    assert rug_block({"dev": {"bought_sol": 4.88, "sold_sol": 0.0}}) is None
    assert rug_block({"dev": "no dev buy seen"}) is None
    assert "no live tape" in rug_block(None) and "no live tape" in rug_block({"live": False})   # Crack, BALLS: blind
    assert rug_block({"live": False, "stale": True, "note": "lagging"}) is None                       # lagging stream passes
    assert rug_block(None, rb={"need_tape": False}) is None


def test_ai_instant_rug_exit_from_stream(desk, monkeypatch):
    import collections
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "crowd"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    now = time.time()
    led = type("L", (), {})()
    # pool $30k: 20 SOL sold in 20 s = 0.67/$1k (hold), then 35 SOL = 1.17/$1k (rug)
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 5, False, 20.0, "w1"), (now - 4, True, 2.0, "w2")]), "px": 0.004}}
    led.pos = {}
    desk.smart = type("S", (), {"led": led, "sol_usd": 150.0})()
    p["opened_ts"] = now - 60
    assert ai.rug_watch(now) == [] and "AIm1nt" in ai.state["open"]
    led.mints["AIm1nt"]["flow"].append((now - 1, False, 15.0, "w3"))
    assert ai.rug_watch(now) == ["AIm1nt"]
    row = ai.state["closed"][-1]
    assert "rug dump" in row["exit_reason"] and row["pnl_pct"] < -35   # filled at the stream price (0.6), not the stale mark


def test_watch_trigger_buy_acceleration():
    from desk.aitrader import AITrader
    w = {"px0": 1.0, "liq0": 30000, "lo": 0}
    tok = dict(TOK, vol_5m=300, vol_1h=20000, chg_5m=0)   # asleep by DexScreener, but the stream shows the burst
    tv = {"live": True, "30s": {"sol_bought": 3.0, "buyers": 12, "sellers": 4}, "5m": {"sol_bought": 6.0}}
    assert "speeding up" in AITrader.watch_trigger(tok, w, tv)
    tv["5m"]["sol_bought"] = 40.0   # 3 SOL in 30 s is below the 5-min pace
    assert AITrader.watch_trigger(tok, w, tv) is None


def test_ai_rug_exit_books_deep_rug_at_stream_price(desk, monkeypatch):
    import collections
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "crowd"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    now = time.time()
    ai.state["open"]["AIm1nt"]["opened_ts"] = now - 60
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 2, False, 40.0, "w1")]), "px": 0.0005}}   # $0.075 vs $1 mark
    led.pos = {}
    desk.smart = type("S", (), {"led": led, "sol_usd": 150.0})()
    assert ai.rug_watch(now) == ["AIm1nt"] and ai.state["closed"][-1]["pnl_pct"] <= -90


def test_young_launch_goes_to_watch_not_ai(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "moving"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    ai._entry(dict(TOK, pair_age_min=3.0), {"coin": {}})
    assert not ai.client.calls and "AIm1nt" in ai.state["watch"] and not ai.state["open"]
    hot = dict(TOK, vol_1h=120000, chg_5m=8)
    assert ai.watch_tick({"AIm1nt": dict(hot, pair_age_min=5.0)}) == []          # still too young
    assert ai.watch_tick({"AIm1nt": dict(hot, pair_age_min=9.0)}) == ["AIm1nt"]  # old enough and moving
    ai._entry(*jobs[-1][1:])
    assert "AIm1nt" in ai.state["open"]


def test_ai_rug_exit_ignores_two_sided_volume(desk, monkeypatch):
    import collections
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "crowd"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    now = time.time()
    ai.state["open"]["AIm1nt"]["opened_ts"] = now - 60
    led = type("L", (), {})()
    # $1 shape: 40 SOL sold vs 38 bought on a $30k pool (1.33/$1k) while the stream price is above the mark
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 3, False, 40.0, "w1"), (now - 2, True, 38.0, "w2")]),
                            "px": 1.2 / 150}}
    led.pos = {}
    desk.smart = type("S", (), {"led": led, "sol_usd": 150.0})()
    assert ai.rug_watch(now) == [] and "AIm1nt" in ai.state["open"]
    led.mints["AIm1nt"]["px"] = 0.7 / 150   # same flow, price now -30%: a rug
    assert ai.rug_watch(now) == ["AIm1nt"]


def test_summary_hourly(desk, monkeypatch):
    from desk import clock
    ai = _ai(desk, monkeypatch, [])
    now = clock.iso()
    ai.state["closed"] = [{"closed_at": now, "pnl_usd": 2.0}, {"closed_at": now, "pnl_usd": -1.0}]
    h = ai.summary()["hourly"]
    assert len(h) == 1 and h[0]["trades"] == 2 and h[0]["wins"] == 1 and h[0]["pnl_usd"] == 1.0


def test_spike_goes_to_watch_and_buys_on_cooled_push(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "cooled push"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    jobs = []
    ai._put = lambda job: jobs.append(job) or True
    spike = dict(TOK, chg_5m=45.0, pair_age_min=30.0)
    assert ai.watch_spike(spike) is True and not ai.client.calls
    assert ai.watch_spike(spike) is False   # once
    assert ai.watch_tick({"AIm1nt": spike}) == []   # still spiking
    cooled = dict(TOK, vol_1h=120000, chg_5m=8, pair_age_min=34.0)
    assert ai.watch_tick({"AIm1nt": cooled}) == ["AIm1nt"]
    ai._entry(*jobs[-1][1:])
    assert "AIm1nt" in ai.state["open"]


def _live(desk, px, flow=()):
    import collections
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque(flow), "px": px / 150, "last": time.time()}}
    desk.smart = type("S", (), {"led": led, "sol_usd": 150.0})()
    return led


def _tick(ai, led, px, n=2):
    """n separate trades at px (green_watch acts only on two prints that agree)."""
    out = []
    for _ in range(n):
        led.mints["AIm1nt"]["px"] = px / 150
        led.mints["AIm1nt"]["last"] = led.mints["AIm1nt"]["last"] + 0.001
        out = ai.green_watch()
        if out:
            return out
    return out


def _bought(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    return ai


def test_green_watch_takes_first_green_on_live_tick(desk, monkeypatch):
    ai = _bought(desk, monkeypatch)
    led = _live(desk, 1.10)
    assert _tick(ai, led, 1.10) == []                               # +10% with no fade: hold, no fixed line under +15
    assert _tick(ai, led, 1.16, n=1) == []                          # one print at +16%: not confirmed yet
    assert _tick(ai, led, 1.16, n=1) == ["AIm1nt"]                  # second print agrees: first take
    p = ai.state["open"]["AIm1nt"]
    assert p["first_take"]
    assert _tick(ai, led, 1.30) == []                               # new high, trail moves up
    assert _tick(ai, led, 0.99) == ["AIm1nt"] and "AIm1nt" not in ai.state["open"]
    assert ai.state["closed"][-1]["pnl_usd"] > 0


def test_green_watch_ignores_one_stray_print(desk, monkeypatch):
    # TripleT Dec 9: one +38% print set a fake high and the trail sold the rest against it.
    ai = _bought(desk, monkeypatch)
    led = _live(desk, 1.02)
    assert _tick(ai, led, 1.02) == []
    assert _tick(ai, led, 1.40, n=1) == []                          # a lone spike print
    assert _tick(ai, led, 1.03, n=1) == []
    p = ai.state["open"]["AIm1nt"]
    assert not p.get("first_take") and p["high"] / p["entry_px"] < 1.1


def test_green_watch_sells_half_into_fading_push(desk, monkeypatch):
    ai = _bought(desk, monkeypatch)
    now = time.time()
    led = _live(desk, 1.09, [(now - 5, True, 0.4, "a"), (now - 3, False, 2.0, "b"), (now - 2, False, 1.5, "c")])
    assert _tick(ai, led, 1.09) == ["AIm1nt"]
    assert ai.state["open"]["AIm1nt"]["first_take"]
    assert "push fading" in json.dumps(ai.state["closed"]) or ai.state["open"]["AIm1nt"]["qty"] < 20
    led = _live(desk, 1.06, [(now - 5, True, 3.0, "a"), (now - 3, False, 1.0, "b")])
    # a strong push (buyers ahead) at +6% is left alone on a fresh trade
    ai.state["open"]["AIm1nt"]["first_take"] = False
    ai.state["open"]["AIm1nt"]["high"] = ai.state["open"]["AIm1nt"]["entry_px"] * 1.06
    assert _tick(ai, led, 1.06) == []


def test_green_watch_cuts_never_green_loser_when_sellers_lead(desk, monkeypatch):
    ai = _bought(desk, monkeypatch)
    now = time.time()
    led = _live(desk, 0.88, [(now - 4, True, 3.0, "a"), (now - 2, False, 1.0, "b")])
    assert _tick(ai, led, 0.88) == []                  # -12% but buyers ahead: a dip, leave it to the AI
    led.mints["AIm1nt"]["flow"].extend([(now - 1, False, 4.0, "c"), (now - 1, False, 2.0, "d")])
    assert _tick(ai, led, 0.88) == ["AIm1nt"] and "AIm1nt" not in ai.state["open"]
    assert "never went green" in ai.state["closed"][-1]["exit_reason"]


def test_green_watch_caps_curve_loss(desk, monkeypatch):
    ai = _bought(desk, monkeypatch)
    led = _live(desk, 0.90)
    p = ai.state["open"]["AIm1nt"]
    p["stage0"] = "graduated"
    assert _tick(ai, led, 0.84) == []                  # graduated, buyers not behind: left to the AI
    p["stage0"] = "bonding_curve"
    assert _tick(ai, led, 0.88) == []                  # curve at -12%: inside the cap
    assert _tick(ai, led, 0.84) == ["AIm1nt"]          # curve at -16% on two prints: cut
    assert "curve coin" in ai.state["closed"][-1]["exit_reason"]


def test_blind_buy_is_blocked_by_default(desk, monkeypatch):
    # Jack Dec 9 8:14 PM CT "NO MORE RUGS!!!": a coin the stream never saw has no tape to screen -> no buy, no AI call
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    ai = AITrader(desk, {"ai_trader": {"every_min": 0.0, "first_check_min": 0.0, "followup_gap_s": 0}})
    ai.client = _Client([{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._start = lambda: None
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    import collections
    led = type("L", (), {})()
    led.mints, led.pos = {}, {}
    desk.smart = type("S", (), {"led": led, "sol_usd": 150.0})()
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"] and not ai.client.calls


def test_rebuy_of_a_loser_is_refused_and_caller_ring_x_goes_in_at_half_size(desk, monkeypatch):
    # Dec 11 JOB: re-bought after it lost for us (was half size) -> refused now
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai.state["closed"].append({"mint": "AIm1nt", "pnl_usd": -2.0})
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"] and ai.pipe.get("out:rebuy_loser") == 1
    ai2 = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai2._x_heat = lambda tok: {"heat": "hot_unverified"}
    ai2._chart = lambda tok, **kw: None
    ai2.state["open"].clear()
    ai2.state["closed"] = []
    ai2._entry(dict(TOK), {"coin": {}})
    assert ai2.state["open"]["AIm1nt"]["half"] == ["hot_unverified X"]


def test_buy_fills_at_fresh_live_price_when_quote_lags(desk, monkeypatch):
    # OSCAR Dec 9: bought at a stale quote, "+21.6%" on the live tick 2 s later = fake trim
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    _live(desk, 1.20)
    ai._entry(dict(TOK), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert abs(p["entry_px"] - 1.20) < 1e-9
    assert ai.green_watch() == [] and not p.get("first_take")


def test_buy_fills_at_live_price_when_quote_sits_above_the_pool(desk, monkeypatch):
    # Koji Dec 11: quote 12% over the live pool -> instant fake -12% on the stream marks
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    now = time.time()
    _live(desk, 0.88, flow=[(now - 3, True, 1.0, "w1"), (now - 2, False, 0.5, "w2")])
    ai._entry(dict(TOK), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert abs(p["entry_px"] - 0.88) < 1e-9
    # one isolated swap is not enough: keep the quote
    ai2 = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai2._x_heat = lambda tok: None
    ai2._chart = lambda tok, **kw: None
    ai2.state["open"] = {}
    _live(desk, 0.88, flow=[(now - 3, True, 1.0, "w1")])
    ai2._entry(dict(TOK), {"coin": {}})
    assert abs(ai2.state["open"]["AIm1nt"]["entry_px"] - TOK["price_usd"]) < 1e-9


def test_buyer_burst_goes_in_at_half_size(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    import desk.aitrader as A
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: {"live": True, "30s": {"buyers": 31, "sellers": 31},
                                                               "5m": {"buyers": 38, "sellers": 34, "sol_bought": 27.6, "sol_sold": 22.9}})
    ai._entry(dict(TOK), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert abs(p["size_usd"] - 10.0) < 0.01 and "burst" in p["half"][0]


def test_green_watch_protects_a_trade_that_was_plus_8(desk, monkeypatch):
    # Dec 10 overnight: 57 trades peaked +2..15% (no +15% take) and closed near -15% = -$141.68
    ai = _bought(desk, monkeypatch)
    led = _live(desk, 1.05)
    assert _tick(ai, led, 1.05) == []                  # +5%: hold
    assert _tick(ai, led, 1.01) == []                  # back near entry but never +8: still hold
    assert _tick(ai, led, 1.09) == []                  # +9%: hold (no trim under +15)
    assert _tick(ai, led, 1.03) == []                  # pulling back, still green: hold
    assert _tick(ai, led, 0.995) == ["AIm1nt"] and "AIm1nt" not in ai.state["open"]
    assert ai.state["closed"][-1]["exit_reason"].startswith("protect: was +9%")


def test_half_size_on_curve_and_late_runs(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "x"}] * 3)
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, stage="graduated", chg_1h=50), {"coin": {}})
    full = ai.state["open"]["AIm1nt"]["size_usd"]
    ai.state["open"].clear()
    ai._entry(dict(TOK, stage="bonding_curve", chg_1h=50), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert p["size_usd"] < full * 0.6 and "bonding-curve coin" in p["half"]
    ai.state["open"].clear()
    ai.state["watch"]["AIm1nt"] = {"symbol": "AIC", "t0": time.time(), "px0": 1.0, "looks": 1, "last_look": 0, "hi": 0.0, "lo": -30.0}
    ai._entry(dict(TOK, stage="graduated", chg_1h=420, price_usd=0.8, _src={"signal": "watch_entry"}), {"coin": {}})
    assert any("1h" in h for h in ai.state["open"]["AIm1nt"]["half"])


def test_pumped_coin_goes_to_watch_not_bought(desk, monkeypatch):
    # Jack Dec 10 6:04 AM CT "Why would you buy coins that have already pumped"
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, chg_1h=180, chg_5m=4), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"]
    w = ai.state["watch"]["AIm1nt"]
    assert w["pumped"]
    tok = dict(TOK, chg_5m=8, buys_5m=400, sells_5m=150)
    w["hi"] = 10.0
    tok["price_usd"] = w["px0"] * 1.08
    assert AITrader.watch_trigger(tok, w) is None          # sitting at its high: no re-offer
    tok["price_usd"] = w["px0"] * 0.97                      # ~12% off the high, basing with buyers: offered (no fixed depth)
    assert AITrader.watch_trigger(tok, w)


def test_pumped_5m_candle_also_waits(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, chg_1h=20, chg_5m=40), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"] and ai.state["watch"]["AIm1nt"]["pumped"]


def test_watch_reoffer_needs_5m_net_inflow():
    w = {"px0": 1.0, "lo": -15.0, "hi": 0.0, "liq0": 30000}
    tok = dict(TOK, price_usd=0.95, chg_5m=8, buys_5m=400, sells_5m=150, vol_5m=20000)
    out = {"live": True, "30s": {"sol_bought": 3.0, "buyers": 9, "sellers": 2}, "5m": {"sol_bought": 6.0, "sol_sold": 9.0}}
    assert AITrader.watch_trigger(tok, w, out) is None          # 5m money net out: keep watching
    out["5m"] = {"sol_bought": 12.0, "sol_sold": 9.0}
    assert AITrader.watch_trigger(tok, w, out)                  # net in: offered


def test_hold_shadow_armed_at_first_take(desk, monkeypatch):
    ai = _bought(desk, monkeypatch)
    now = time.time()
    ai.state["open"]["AIm1nt"]["x"] = {"last5": 4, "peak5": 6, "authors": 7}
    led = _live(desk, 1.16, [(now - 5, True, 1.0, "a"), (now - 4, True, 1.0, "b"), (now - 3, False, 0.5, "c")])
    assert _tick(ai, led, 1.16) == ["AIm1nt"]
    sh = ai.state["open"]["AIm1nt"]["hold_shadow"]
    assert sh["on"] and sh["x_steady"] and sh["buyers_lead"]
    _tick(ai, led, 1.40)
    _tick(ai, led, 1.28)
    assert ai.state["open"]["AIm1nt"]["hold_shadow"]["exit_pct"] is not None


def test_watch_entry_of_pumped_coin_needs_pullback(desk, monkeypatch):
    # LOSS 06:11 CT: watch re-offer at 1h +422% got bought
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "x"}] * 2)
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai.state["watch"]["AIm1nt"] = {"symbol": "AIC", "t0": time.time(), "px0": 1.0, "looks": 1, "last_look": 0, "hi": 0.0, "lo": -8.0}
    ai._entry(dict(TOK, price_usd=1.0, chg_1h=420, chg_5m=10, _src={"signal": "watch_entry"}), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"] and ai.state["watch"]["AIm1nt"]["pumped"]   # at its high
    ai._entry(dict(TOK, price_usd=0.9, chg_1h=150, chg_5m=40, _src={"signal": "watch_entry"}), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"]                                              # vertical 5m candle
    ai._entry(dict(TOK, price_usd=0.92, chg_1h=150, chg_5m=6, _src={"signal": "watch_entry"}), {"coin": {}})
    assert "AIm1nt" in ai.state["open"]


def test_fresh_lane_buys_young_curve_coin_with_no_x_talk(desk, monkeypatch):
    # PRERUN_X Dec 10: young curve coin at first sighting with 0 X authors = + EV both halves; 1-2 authors = - both halves
    from desk import xread
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "value": 72,
                                  "exit_plan": "sell into the first push; out if buyers flip", "reason": "early, basing"}])
    monkeypatch.setattr(xread, "enabled", lambda: True)
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: {"authors": 0, "posts": 0, "heat": "cold"})
    young = dict(TOK, stage="bonding_curve", pair_age_min=6, chg_1h=400, chg_5m=60, liq_usd=0)
    ai._entry(dict(young), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    # Jack 7:19 AM CT: the fresh read is a call, the AI picks the entry (no pump/young wait, no curve half size)
    assert p["src"].get("lane") == "fresh" and p["half"] == [] and len(ai.client.calls) == 1
    assert "FRESH CALL" in ai.client.calls[0]["messages"][-1]["content"] if isinstance(ai.client.calls[0]["messages"][-1]["content"], str) else True
    assert p["value"] == 72 and "first push" in p["exit_plan"]
    # Grok 12:59Z: re-read the same X window later, logged next to the live 0
    import logging
    seen = []
    monkeypatch.setattr(logging.getLogger("desk.aitrader"), "info", lambda msg, *a: seen.append(msg % a))
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: {"authors": 2, "posts": 2})
    ai._fresh_reread_later("AIm1nt", "AIC", 6.0, time.time(), 0)
    assert any("AI_FRESH_REREAD" in x and '"x_reread": 2' in x for x in seen)
    # the buy queued a persisted re-read; the sweep runs it once due (also right after a restart)
    assert [r["mint"] for r in ai.state["fresh_reread"]] == ["AIm1nt"]
    assert ai.fresh_reread_sweep() == 0
    seen.clear()
    assert ai.fresh_reread_sweep(now=time.time() + 4000, inline=True) == 1 and not ai.state["fresh_reread"]
    assert any("AI_FRESH_REREAD" in x for x in seen)
    # a failed read is retried (3 tries in all), then logged with x_reread null
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: None)
    ai.state["fresh_reread"] = [{"mint": "M2", "symbol": "M2", "age": 5.0, "buy_ts": time.time(), "due": 0}]
    seen.clear()
    for _ in range(3):
        assert ai.fresh_reread_sweep(now=time.time() + 10000, inline=True) == 1
    assert not ai.state["fresh_reread"] and sum("AI_FRESH_REREAD" in x for x in seen) == 1 and '"x_reread": null' in seen[-1]
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: {"authors": 0, "posts": 0, "heat": "cold"})
    # second sighting never re-enters the lane
    ai.state["open"].clear()
    assert ai._fresh_lane(dict(young), {"coin": {}}) is False
    # X already talking: normal path (pumped -> watch, no buy)
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: {"authors": 2, "posts": 3})
    ai._entry(dict(young, mint="Other1"), {"coin": {}})
    assert "Other1" not in ai.state["open"] and ai.state["watch"]["Other1"]["pumped"]
    # old or graduated coins never take the lane
    assert ai._fresh_lane(dict(young, mint="Old1", pair_age_min=60), {"coin": {}}) is False
    assert ai._fresh_lane(dict(young, mint="Grad1", stage="graduated"), {"coin": {}}) is False


def test_fresh_lane_cut_on_two_minute_clock(desk, monkeypatch):
    ai = _bought(desk, monkeypatch)
    p = ai.state["open"]["AIm1nt"]
    p["src"] = {"lane": "fresh"}
    p["stage0"] = "bonding_curve"
    led = _live(desk, 0.80)
    assert _tick(ai, led, 0.80) == []                   # -20% on a 1 s tick inside the first 2 min: no cut
    p["opened_ts"] = time.time() - 130                  # the 2-min check
    out = _tick(ai, led, 0.80)
    assert out == ["AIm1nt"] and "2-min check" in ai.state["closed"][-1]["exit_reason"]


def test_fresh_only_mode_shadows_old_paths(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "x"}])
    ai.cfg["fresh_lane"] = dict(ai.cfg["fresh_lane"], only=True)
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    assert not ai.state["open"] and not ai.client.calls      # old path: logged only, no AI call, no buy
    ai._entry(dict(TOK, _src={"signal": "manual"}), {"coin": {}})
    assert "AIm1nt" in ai.state["open"]                        # Jack's manual buys still go through


def test_watch_looks_reach_the_ai_without_a_call_score(desk, monkeypatch):
    # Jack Dec 10 10:07 AM CT: durio +221% while every watch look was shadowed (no call_score on watch re-offers)
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "value": 60,
                                  "setup": "higher low", "exit_plan": "x", "reason": "x"}])
    ai.cfg["fresh_lane"] = dict(ai.cfg["fresh_lane"], only=True)
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, _src={"signal": "scan"}), {"coin": {}})
    assert not ai.client.calls                                  # unscored scan call: still shadowed
    ai._entry(dict(TOK, _src={"signal": "watch_entry"}), {"coin": {}})
    assert ai.client.calls and "AIm1nt" in ai.state["open"]     # watch look: the AI judges it


def test_big_old_coins_are_not_quick_flipped(desk, monkeypatch):
    # Jack Dec 10 7:48 AM CT: Quantum Pepe / Pois are holds for hours or days, not quick flips
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "value": 60,
                                  "exit_plan": "x", "reason": "x"}])
    ai.cfg["big_old_skip"] = True
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, mcap=1_200_000, pair_age_min=30, _src={"signal": "scan", "call_score": 85}), {"coin": {}})
    ai._entry(dict(TOK, mcap=50_000, pair_age_min=900, _src={"signal": "scan", "call_score": 85}), {"coin": {}})
    assert not ai.state["open"] and not ai.client.calls       # big or old: logged only, no AI call
    ai._entry(dict(TOK, mcap=50_000, pair_age_min=30, _src={"signal": "scan", "call_score": 85}), {"coin": {}})
    assert "AIm1nt" in ai.state["open"]


def test_big_old_coins_reach_the_ai_for_story_holds_only(desk, monkeypatch):
    # Jack Dec 10 9:02 AM CT "Why are so few trades": big/old coins go to the AI again, conviction_hold buys only
    flip = {"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "value": 60, "exit_plan": "x", "reason": "x",
            "mode": "flip", "story_score": 40, "setup": "floor"}
    hold = dict(flip, mode="conviction_hold", story_score=80)
    ai = _ai(desk, monkeypatch, [flip])
    ai.cfg["big_old_skip"] = "story"
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    big = dict(TOK, mcap=1_200_000, pair_age_min=30, _src={"signal": "scan", "call_score": 85})
    ai.pace_ahead = lambda: True
    ai._entry(dict(big), {"coin": {}})
    assert not ai.client.calls and ai.why_not.get("big_old_pace") == 1   # spend ahead of pace: big/old asks wait
    ai.pace_ahead = lambda: False
    ai._entry(dict(big), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]                             # a flip on a big coin opens at the smallest size
    assert p["src"].get("old_flip") and p["size_pct"] <= 4 and p["story"]["mode"] == "flip"
    ai.state["open"].clear()
    ai.cfg["big_old_flip_small"] = False                       # switch off: flips refused, story holds only
    ai.client.bodies = [flip, hold]
    ai.asked.clear()
    ai._entry(dict(big), {"coin": {}})
    assert not ai.state["open"]
    ai.asked.clear()
    ai._entry(dict(big), {"coin": {}})
    assert ai.state["open"]["AIm1nt"]["story"]["mode"] == "conviction_hold"



def test_x_hot_lifts_a_borderline_call_over_the_bar(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "value": 60,
                                  "exit_plan": "x", "reason": "x"}])
    ai.cfg["fresh_lane"] = dict(ai.cfg["fresh_lane"], only=True)
    ai._chart = lambda tok, **kw: None
    ai._x_heat = lambda tok: {"heat": "ordinary"}
    ai._entry(dict(TOK, _src={"signal": "scan", "call_score": 40}), {"coin": {}})
    assert not ai.state["open"]                                   # 40 < 45, X not hot: shadow only
    ai._x_heat = lambda tok: {"heat": "hot_unverified"}
    ai._entry(dict(TOK, _src={"signal": "scan", "call_score": 40}), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert p["src"]["x_hot"] == 10 and p["src"]["x_hot_heat"] == "hot_unverified" and "hot_unverified X" in p["half"]


def test_fresh_runner_rest_gets_room_after_first_take(desk, monkeypatch):
    # ETHPAD Dec 10: half sold at +17%, rest sold at entry 2 s later on a 1 s dip, then the coin doubled
    ai = _bought(desk, monkeypatch)
    p = ai.state["open"]["AIm1nt"]
    p["src"] = {"lane": "fresh"}
    p["stage0"], p["age0"] = "bonding_curve", 3.0
    led = _live(desk, 1.18)
    _tick(ai, led, 1.18)
    assert p["first_take"] and "AIm1nt" in ai.state["open"]
    assert _tick(ai, led, 0.99) == []                                 # back at entry on a tick: rest keeps riding
    assert ai._safety(p, {"liq_usd": None}, time.time()) is None      # no house-money guard on fresh coins
    p["opened_ts"] = time.time() - 130
    assert _tick(ai, led, 0.99) == ["AIm1nt"]                          # still at entry at the 2-min check: out


def test_big_old_coin_exits_on_a_slow_clock(desk, monkeypatch):
    # Jack Dec 10 7:34 AM CT: big older coins move slowly, don't buy and instantly sell
    ai = _bought(desk, monkeypatch)
    ai.cfg["exit_clock"] = {"big_mcap": 300000, "old_min": 360, "slow_s": 300, "normal_s": 60}
    p = ai.state["open"]["AIm1nt"]
    p["mcap0"], p["high"] = 900000, p["entry_px"] * 1.10      # was +10%: protect armed
    assert ai._exit_clock(p) == 300
    led = _live(desk, 0.99)
    assert _tick(ai, led, 0.99) == []                         # back at entry in the first 5 min: no quick dump
    p["opened_ts"] = time.time() - 310
    assert _tick(ai, led, 0.99) == ["AIm1nt"]                 # still there at the 5-min check: protect closes it


def test_exit_judge_turns_code_signals_into_ai_asks(desk, monkeypatch):
    # Jack Dec 10 7:38 AM CT: no one-dimensional rules; only rug safety is automatic
    ai = _bought(desk, monkeypatch)
    ai.cfg["moon_bag"] = False   # the trimmed-runner trail path (moon bags are judged by the AI, see the moon bag test)
    ai.cfg["exit_judge"] = {"on": True, "gap_s": 30, "small_check_s": 120, "big_check_s": 600}
    p = ai.state["open"]["AIm1nt"]
    led = _live(desk, 1.20)
    # QGUY Dec 10: a green take into the push fills at once (the judge round trip lost the +19% half)
    assert _tick(ai, led, 1.20) == ["AIm1nt"] and "AIm1nt" in ai.state["open"] and p["realized_usd"] > 0
    assert ai.q.empty()
    r0 = p["realized_usd"]
    # once half is banked, the rest's trail / entry floor fills at once (Hybrid, Netunyehu, QGUY Dec 10 went red on
    # the judge round trip after a +15-42% high)
    p["opened_ts"] = time.time() - 70
    led = _live(desk, 0.99)
    assert _tick(ai, led, 0.99) == ["AIm1nt"] and "AIm1nt" not in ai.state["open"] and ai.q.empty()
    assert "runner trail" in ai.state["closed"][-1]["exit_reason"] and r0 > 0
    # an untrimmed code signal is still a question to the AI, worded as not done yet
    ai2 = _bought(desk, monkeypatch)
    ai2.cfg["exit_judge"] = {"on": True, "gap_s": 30, "small_check_s": 120, "big_check_s": 600}
    p2 = ai2.state["open"]["AIm1nt"]
    p2["opened_ts"] = time.time() - 70
    led = _live(desk, 1.10)
    _tick(ai2, led, 1.10)
    led = _live(desk, 0.99)
    assert _tick(ai2, led, 0.99) == [] and "AIm1nt" in ai2.state["open"]
    job = ai2.q.get_nowait()
    mo = job[2]["position"]["moment"]
    assert job[0] == "hold" and "nothing sold yet" in mo and "protect" in mo
    assert "exit_plan_at_buy" in job[2]["position"]
    # the AI's answer decides
    ai2.client.bodies.append({"verdict": "SELL", "reason": "push over"})
    ai2._hold(*job[1:])
    assert "AIm1nt" not in ai2.state["open"] and ai2.state["closed"][-1]["pnl_usd"] is not None
    # rug safety stays automatic
    p["last_px"] = p["entry_px"] * 0.4
    assert ai._safety(p, {"liq_usd": None}, time.time()).startswith("safety: rug floor")


def test_catastrophe_floor_is_code_not_judged(desk, monkeypatch):
    ai = _bought(desk, monkeypatch)
    ai.cfg["exit_judge"] = {"on": True, "gap_s": 30, "small_check_s": 120, "big_check_s": 600, "hard_floor_pct": -35.0}
    led = _live(desk, 0.60)
    assert _tick(ai, led, 0.60) == ["AIm1nt"] and "catastrophe floor" in ai.state["closed"][-1]["exit_reason"]


def test_dead_coin_books_as_rug_at_minus_99(desk, monkeypatch):
    # ATT Dec 10: price data vanished after migration and it booked -4.9% at the stale price
    ai = _bought(desk, monkeypatch)
    ai.close("AIm1nt", "safety: price data gone for 5 min")
    r = ai.state["closed"][-1]
    assert r["rug"] and r["pnl_pct"] < -95
    ai.state["closed"] = []                      # a fresh book: re-buys of a loser are refused (Dec 11 JOB)
    ai._save()
    ai2 = _bought(desk, monkeypatch)
    ai2.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 1.0, "mcap": 46}})
    assert not ai2.state["open"] and "dead coin" in ai2.state["closed"][-1]["exit_reason"]


def test_fresh_call_needs_the_ais_own_conviction(desk, monkeypatch):
    # Jack Dec 10 8:16 AM CT: 1-2 min old $2-3k coins bought at value 38-45 on "buyers arriving, no rug signs"
    from desk import xread
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "value": 40,
                                  "exit_plan": "x", "reason": "buyers arriving"}])
    monkeypatch.setattr(xread, "enabled", lambda: True)
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: {"authors": 0, "posts": 0, "heat": "none"})
    ai._entry(dict(TOK, stage="bonding_curve", pair_age_min=2, liq_usd=0), {"coin": {}})
    assert not ai.state["open"] and ai.why_not.get("low_conviction") == 1



def test_fresh_coin_waits_for_a_little_x_talk_then_ai_reads_it(desk, monkeypatch):
    # Jack Dec 10 8:18 AM CT: "you want at least a few people talking about it ... a little bit of build"
    from desk import xread
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "value": 60,
                                  "exit_plan": "x", "reason": "real people riffing on the meme"}])
    ai.cfg["fresh_lane"] = dict(ai.cfg["fresh_lane"], need_talk=True, quiet_recheck_s=0)
    monkeypatch.setattr(xread, "enabled", lambda: True)
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: {"authors": 0, "posts": 0, "heat": "none"})
    young = dict(TOK, stage="bonding_curve", pair_age_min=4, liq_usd=0)
    ai._entry(dict(young), {"coin": {}})
    assert not ai.state["open"] and not ai.client.calls          # nobody talking yet: wait, no AI call
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw:
                        {"authors": 3, "posts": 4, "heat": "ordinary", "texts": ["@a: lol this meme"]})
    ai._entry(dict(young), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert p["src"]["lane"] == "fresh" and p["src"]["x_authors"] == 3
    assert "EARLY TALK" in json.dumps(ai.client.calls[0])


def test_strong_unrun_story_is_a_conviction_hold(desk, monkeypatch):
    # Jack Dec 10 8:26 AM CT: TOEVID19 = hot news + funny + hasn't run = hold for 2-4x
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 15, "watch_for": "", "rules_used": [], "value": 75,
                                  "exit_plan": "hold for 2-4x while the talk grows", "story_score": 85,
                                  "mode": "conviction_hold", "story_why": "Fauci news meme, new, funny, not run", "reason": "x"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert p["story"]["mode"] == "conviction_hold" and p["story"]["score"] == 85 and p["size_pct"] <= 10



def test_no_gamble_buy_without_a_named_setup(desk, monkeypatch):
    # Jack Dec 10 8:29 AM CT: "you don't have a deep basis on it. It's just a gamble, and you got to stop that"
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "value": 60,
                                  "exit_plan": "x", "setup": "", "reason": "buyers arriving, no rug signs"}])
    ai.cfg["need_setup"] = True
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    assert not ai.state["open"] and ai.why_not.get("low_conviction") == 1


def test_a_pass_goes_on_the_watchlist_and_comes_back_on_momentum(desk, monkeypatch):
    # Jack Dec 10 9:14 AM CT: "why aren't you constantly monitoring every call ... monitor the momentum and catch this"
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 8, "watch_for": "", "rules_used": [], "value": 42,
                                  "exit_plan": "", "reason": "no floor yet"}])
    ai.cfg["watch_pass_min"] = 30
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK, _src={"signal": "scan", "call_score": 60}), {"coin": {}})
    w = ai.state["watch"].get("AIm1nt")
    assert w and w["pass"] == "skip" and w["value0"] == 42
    assert ai.consider(dict(TOK)) is False and ai.why_not.get("watching")     # the call bot's re-sends wait on the watch
    # a junk pass (value under the bar) is not watched
    ai.state["watch"].clear()
    ai._watch_pass(dict(TOK), {"value": 20}, "skip")
    assert not ai.state["watch"]


def test_passed_coin_comes_back_when_the_story_builds_on_x(desk, monkeypatch):
    # Grok #8 15:21Z: a pass for story reasons re-looks when 2+ new X authors (or a first news link) show up
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["watch_pass_min"] = 30
    tok = dict(TOK, buys_5m=30, sells_5m=10, _x0={"authors": 1, "news_domains": []})
    assert ai._watch_pass(tok, {"value": 42, "reason": "quiet X"}, "skip")
    w = ai.state["watch"]["AIm1nt"]
    w["x_ck"] = 0
    w["last_look"] = 0
    ai.watch_trigger = lambda *a, **k: None
    ai._x_heat = lambda t: {"authors": 4, "news_domains": []}
    seen = []
    ai.consider = lambda t, src=None, watch_note=None: seen.append(watch_note) or True
    ai.watch_tick({"AIm1nt": dict(TOK, buys_5m=30, sells_5m=10)})
    assert seen and "story building on X: 4 authors" in seen[0] and w["x_authors0"] == 4


def test_watch_x_reads_have_their_own_cap_and_a_missing_baseline_is_set_first(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["watch_pass_min"] = 30
    assert ai._watch_pass(dict(TOK), {"value": 42}, "skip")          # no X read at the pass
    w = ai.state["watch"]["AIm1nt"]
    assert w["x_authors0"] is None
    w["x_ck"] = w["last_look"] = 0
    ai.watch_trigger = lambda *a, **k: None
    ai._x_heat = lambda t: {"authors": 5, "news_domains": []}
    seen = []
    ai.consider = lambda t, src=None, watch_note=None: seen.append(watch_note) or True
    hot = {"AIm1nt": dict(TOK, buys_5m=30, sells_5m=10)}
    ai.watch_tick(hot)
    assert not seen and w["x_authors0"] == 5                          # first read only sets the baseline
    w["x_ck"] = 0
    ai.x_reads = {"day": time.strftime("%Y-%m-%d", time.gmtime()), "n": int(0.9 * ai.cfg["x_daily_reads"])}
    ai._x_heat = lambda t: {"authors": 9, "news_domains": []}
    ai.watch_tick(hot)
    assert not seen                                                   # day's X reads past 75%: entries keep the rest


def test_x_read_counters_survive_a_restart(desk, monkeypatch):
    # Grok #8 15:26Z: the daily X caps reset on every deploy
    ai = _ai(desk, monkeypatch, [])
    day = time.strftime("%Y-%m-%d", time.gmtime())
    ai.x_reads = {"day": day, "n": 390}
    ai.watch_x = {"day": day, "n": 7}
    ai._save()
    ai2 = _ai(desk, monkeypatch, [])
    assert ai2.x_reads == {"day": day, "n": 390} and ai2.watch_x["n"] == 7


def test_junk_skip_is_not_re_asked_for_an_hour(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "size_pct": 8, "watch_for": "", "rules_used": [], "value": 25,
                                  "exit_plan": "", "reason": "dumping, no floor"}])
    ai.cfg["watch_pass_min"] = 30
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" in ai.junk and "AIm1nt" not in ai.state["watch"]
    ai.asked.clear()
    ai.skipped_vertical.clear()
    assert ai.consider(dict(TOK)) is False and ai.why_not.get("junk_recent")


def test_quick_flip_sells_all_at_first_take_conviction_hold_keeps_a_runner(desk, monkeypatch):
    # Jack Dec 10 12:18 PM CT: 134 half-sells replayed, sell-all +$226.58 vs actual +$32.58 -> flips sell everything
    from desk.aitrader import conf
    # Jack Dec 11 11:04 PM CT moon bag: the first take sells the stake back, the free rest is judged by the AI
    assert conf({})["moon_bag"] is True and conf({})["first_take_frac"] == 1.0          # live default
    ai = _bought(desk, monkeypatch)
    ai.cfg["first_take_frac"] = 1.0
    ai.cfg["moon_bag"] = True
    ai.cfg["exit_judge"] = {"on": True, "gap_s": 30, "small_check_s": 120, "big_check_s": 600}
    p = ai.state["open"]["AIm1nt"]
    q0, cost = p["qty"], p["size_usd"]
    p["opened_ts"] = time.time() - 60          # a steady take (0.5-2 min, under +25%) keeps the bag (Grok #8 05:05Z)
    led = _live(desk, 1.20)
    assert _tick(ai, led, 1.20) == ["AIm1nt"] and "AIm1nt" in ai.state["open"] and ai.q.empty()
    assert p["take_kind"] == "steady" and 50 <= p["take_s"] <= 70
    assert 0.85 < 1 - p["qty"] / q0 < 0.92                    # ~88% sold at +20%
    assert p["realized_usd"] >= cost * 0.99                    # the stake is back
    # no code trail / entry floor on the bag: back below entry it is the AI's call, on the moon bag note
    p["opened_ts"] = time.time() - 200
    led = _live(desk, 0.99)
    assert _tick(ai, led, 0.99) == [] and "AIm1nt" in ai.state["open"]
    p["judge_ts"] = 0
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.99}})
    job = ai.q.get_nowait()
    assert job[0] == "hold" and job[2]["position"]["moment"].startswith("MOON BAG")
    ai.close("AIm1nt", "test done", frac=1.0)
    # a fast take (instant fill) sells everything: 0 of 10 fast takes ran on Dec 10-11
    desk.smart = None
    ai3 = _bought(desk, monkeypatch)
    ai3.cfg["moon_bag"] = True
    ai3.cfg["exit_judge"] = {"on": True, "gap_s": 30, "small_check_s": 120, "big_check_s": 600}
    led = _live(desk, 1.20)
    assert _tick(ai3, led, 1.20) == ["AIm1nt"] and "AIm1nt" not in ai3.state["open"]
    assert ai3.state["closed"][-1]["take_kind"] == "fast"
    desk.smart = None
    # a conviction_hold story buy sells half and rides the rest
    desk.smart = None
    ai2 = _bought(desk, monkeypatch)
    ai2.cfg["first_take_frac"] = 1.0
    ai2.state["open"]["AIm1nt"]["story"] = {"mode": "conviction_hold", "score": 80}
    led = _live(desk, 1.20)
    assert _tick(ai2, led, 1.20) == ["AIm1nt"] and "AIm1nt" in ai2.state["open"]
    assert ai2.state["open"]["AIm1nt"]["realized_usd"] > 0


def test_first_take_logs_take_pct(desk, monkeypatch):
    # Grok #8 18:26Z: take % on every first take for the exact sell-all vs runner grade
    ai = _bought(desk, monkeypatch)
    ai.cfg["first_take_frac"] = 1.0
    ai.cfg["moon_bag"] = False
    led = _live(desk, 1.20)
    assert _tick(ai, led, 1.20) == ["AIm1nt"]
    assert ai.state["closed"][-1]["take_pct"] is not None and ai.state["closed"][-1]["take_pct"] > 0


def test_young_curve_steady_climb_re_looks_and_a_spike_is_flagged(desk, monkeypatch):
    # Grok #8 23:04Z: price 1.2x+ since the call with buys_5m up <150 = steady climb (bob/Caesar/FREEMAP); +150 = pop
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["watch_pass_min"] = 30
    young = dict(TOK, stage="bonding_curve", pair_age_min=12, buys_5m=40, sells_5m=10)
    assert ai._watch_pass(dict(young), {"value": 30, "reason": "asleep"}, "skip")
    w = ai.state["watch"]["AIm1nt"]
    ai.watch_trigger = lambda *a, **k: None
    ai._x_heat = lambda t: None
    seen = []
    ai.consider = lambda t, src=None, watch_note=None: seen.append((src, watch_note)) or True
    w["last_look"] = 0
    ai.watch_tick({"AIm1nt": dict(young)})                       # flat: baseline only, no look
    assert not seen and w["b5_0"] == 40
    w["last_look"] = 0
    ai.watch_tick({"AIm1nt": dict(young, price_usd=young["price_usd"] * 1.3, buys_5m=90)})
    assert seen and seen[0][0]["climb"] == "steady" and "STEADY CLIMB" in seen[0][1]
    w["last_look"] = 0
    ai.watch_tick({"AIm1nt": dict(young, price_usd=young["price_usd"] * 1.4, buys_5m=95)})
    assert len(seen) == 1                                          # the steady re-look fires once
    # a buys_5m spike is a pop, never a steady re-look
    w["last_look"] = 0
    ai.watch_trigger = lambda *a, **k: "buying speeding up"
    ai.watch_tick({"AIm1nt": dict(young, price_usd=young["price_usd"] * 2, buys_5m=260)})
    assert seen[-1][0]["climb"] == "pop" and "SPIKE WARNING" in seen[-1][1]


def test_heavy_sellers_count_double_and_a_pass_re_looks_when_sellers_ease(desk, monkeypatch):
    # Grok #8 00:30Z: young r30 >= 1x n11 -$9.32/tr; sellers >= buyers n8 0 wins -> counts as two flags (worst profile).
    # A pass made into it re-looks once 30 s SOL sold < 0.4x bought and buyers outnumber sellers.
    heavy = {"30s": {"buyers": 4, "sellers": 6, "sol_bought": 3.0, "sol_sold": 2.0}}
    fl = A.entry_flags({"pair_age_min": 30, "stage": "bonding_curve"}, heavy)
    assert "sellers_30s" in fl and "sellers_30s_heavy" in fl
    assert A.entry_flags({"pair_age_min": 300, "stage": "bonding_curve"}, heavy) == []   # old coins left out
    ai = _ai(desk, monkeypatch, [])
    ai.cfg["watch_pass_min"] = 30
    tok = dict(TOK, pair_age_min=30, _eflags=fl)
    assert ai._watch_pass(dict(tok), {"value": 40, "reason": "sellers hitting it"}, "watch")
    w = ai.state["watch"]["AIm1nt"]
    assert w["eflags"] == fl
    ai.watch_trigger = lambda *a, **k: None
    seen = []
    ai.consider = lambda t, src=None, watch_note=None: seen.append((src, watch_note)) or True
    tape = {"live": True, "30s": dict(heavy["30s"])}
    monkeypatch.setattr(A, "tape_view", lambda d, m, now=None: tape)
    monkeypatch.setattr(A, "trust_tape", lambda tv, cv: tv)
    w["last_look"] = 0
    ai.watch_tick({"AIm1nt": dict(TOK, pair_age_min=31)})
    assert not seen                                              # still heavy: no look
    tape["30s"] = {"buyers": 7, "sellers": 2, "sol_bought": 4.0, "sol_sold": 1.0}
    w["last_look"] = 0
    ai.watch_tick({"AIm1nt": dict(TOK, pair_age_min=32)})
    assert seen and seen[0][0]["eased"] and "sellers eased" in seen[0][1]
    w["last_look"] = 0
    ai.watch_tick({"AIm1nt": dict(TOK, pair_age_min=33)})
    assert len(seen) == 1                                        # once


def test_coverage_splits_stream_runners_into_called_early_late_never(desk, monkeypatch):
    # Jack Dec 10 6:39 PM CT "Are we seeing everything?": curve runners the stream saw vs what the call bot called
    import threading
    from desk.smartmoney import Ledger
    ai = _ai(desk, monkeypatch, [])
    led = Ledger({"max_mints": 1000, "min_buy_sol": 0.1, "bundle_s": 5, "fast_flip_s": 10, "bot_trades_per_coin": 50})
    t0 = 1_000_000.0

    def run(m, p0, p1, dt=600):
        led.on_trade({"mint": m, "user": "w1", "buy": True, "sol": 15.0, "tok": 1.0, "ts": t0, "px": p0})
        led.on_trade({"mint": m, "user": "w2", "buy": True, "sol": 15.0, "tok": 1.0, "ts": t0 + dt, "px": p1})
    run("EARLYpump", 1e-7, 3e-7)      # +200%, called before the peak
    run("LATEpump", 1e-7, 2.5e-7)     # +150%, called after the peak
    run("NEVERpump", 1e-7, 4e-7)      # +300%, never called
    run("FLATpump", 1e-7, 1.5e-7)     # +50%: not a runner
    run("TINYpump", 1e-9, 4e-9)       # runner but peak mcap ~$600: noise
    run("FASTpump", 1e-7, 9e-7, dt=60)   # +800% in 1 min: a launch pop, never callable
    run("JUNKpump", 2e-4, 2e-3)          # wake 07:01Z Dec 12: '$304M curve runner' = mis-scaled feed, not a miss
    sm = type("SM", (), {})()
    sm.led, sm.lock, sm.sol_usd = led, threading.RLock(), 150.0
    ai.desk.smart = sm
    ai.follow.called_t = {"EARLYpump": t0 + 100, "LATEpump": t0 + 900}
    ai._cov_t = t0 - 1
    out = ai.coverage_check(now=t0 + 1800)
    assert [r["mint"] for r in out["early"]] == ["EARLYpump"] and [r["mint"] for r in out["late"]] == ["LATEpump"]
    assert sorted(r["mint"] for r in out["never"]) == ["FASTpump", "NEVERpump"]
    assert ai.cov_day["runners"] == 4 and ai.coverage_check(now=t0 + 1900) is None   # every 30 min only
    assert ai.cov_day["junk"] == 1
    assert ai.cov_day["callable"] == 3 and ai.cov_day["callable_never"] == 1   # FASTpump is not callable


def test_open_flip_logs_30s_tape_windows_on_close(desk, monkeypatch):
    import collections
    # Grok #8 02:35Z Dec 11: log each 30s window while a flip is open, so 'two sell-led windows' can be graded later
    ai = _ai(desk, monkeypatch, [])
    ai.open({**TOK, "pair_age_min": 60.0}, 4, "flip", "test")
    now = time.time()
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 5, True, 1.0, "w1"), (now - 3, False, 2.5, "w2")]),
                            "dev": None, "last": now - 3}}
    led.pos = {}
    desk.smart = type("S", (), {"led": led})()
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.97}})
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.96}})   # same 30 s window: no second row
    rows = ai.state["open"]["AIm1nt"]["tape30"]
    assert len(rows) == 1 and rows[0][2:] == [1, 1, 1.0, 2.5]
    ai.close("AIm1nt", "AI sell: test")
    assert ai.state["closed"][-1]["tape30"] == rows


def test_sellers_5m_flag_at_half_on_young_coins_only():
    # Dec 10 day-end + Grok #8 03:53Z: young r5 >= 0.5 lost ~-$4.2/tr on Dec 9 and Dec 10; old coins no edge
    from desk.aitrader import entry_flags
    tape = {"5m": {"sol_bought": 10.0, "sol_sold": 5.5}}
    assert "sellers_5m" in entry_flags({"pair_age_min": 30}, tape)
    assert "sellers_5m" not in entry_flags({"pair_age_min": 600}, tape)
    assert "sellers_5m" not in entry_flags({"pair_age_min": 30}, {"5m": {"sol_bought": 10.0, "sol_sold": 4.0}})


def test_rug_watch_ignores_impossible_sell_print(desk, monkeypatch):
    # AU79 Dec 11 05:10Z: 3,622 SOL 'sold' in 20 s from a $493k pool booked -97.5%; sellers can't take out more SOL
    # than the pool holds ($30k pool at $150 = 100 SOL a side)
    import collections
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 8, "watch_for": "", "rules_used": [], "reason": "crowd"}])
    ai._x_heat = lambda tok: None
    ai._chart = lambda tok, **kw: None
    ai._entry(dict(TOK), {"coin": {}})
    now = time.time()
    ai.state["open"]["AIm1nt"]["opened_ts"] = now - 60
    led = type("L", (), {})()
    led.mints = {"AIm1nt": {"flow": collections.deque([(now - 2, False, 250.0, "w1")]), "px": 0.02 / 150}}
    led.pos = {}
    desk.smart = type("S", (), {"led": led, "sol_usd": 150.0})()
    assert ai.rug_watch(now) == [] and "AIm1nt" in ai.state["open"]



def test_catastrophe_floor_skips_impossible_print_on_graduated_pool(desk, monkeypatch):
    # QWOJAK Dec 11 07:34Z: two 0.58x stream prints on a 410 SOL pool with ~3 SOL sold sold the bag at -42%
    ai = _bought(desk, monkeypatch)
    ai.cfg["exit_judge"] = {"on": True, "gap_s": 30, "small_check_s": 120, "big_check_s": 600, "hard_floor_pct": -35.0}
    ai.state["open"]["AIm1nt"]["last_quote"] = ai.state["open"]["AIm1nt"]["entry_px"] * 1.05
    led = _live(desk, 0.60)
    assert _tick(ai, led, 0.60) == [] and "AIm1nt" in ai.state["open"]           # quote +5%, no SOL sold: bad print
    now = time.time()
    led.mints["AIm1nt"]["flow"].extend([(now, False, 30.0)])                    # 30 SOL net sold from a 100 SOL pool
    assert _tick(ai, led, 0.60) == ["AIm1nt"] and "catastrophe floor" in ai.state["closed"][-1]["exit_reason"]


def test_quote_outlier_does_not_book_a_fake_rug_floor(desk, monkeypatch):
    # Jimothy Dec 11 07:53Z: stream flat at entry on a deep pool, a 0.35x quote booked the rug floor at -66.6%
    ai = _ai(desk, monkeypatch, [])
    ai.open(dict(TOK), 5, "scalp", "test")
    led = _live(desk, 1.0)                                              # stream says 1.00 (entry), no SOL sold
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.35, "liq_usd": 30000}})
    assert "AIm1nt" in ai.state["open"] and abs(ai.state["open"]["AIm1nt"]["last_px"] - 1.0) < 1e-6
    led.mints["AIm1nt"]["flow"].append((time.time(), False, 40.0))     # real dump: 40 SOL net sold from 100 SOL
    led.mints["AIm1nt"]["last"] = time.time()
    ai.mark(lookup=lambda m: {"AIm1nt": {**TOK, "price_usd": 0.35, "liq_usd": 30000}})
    assert "AIm1nt" not in ai.state["open"]


def test_live_tick_takes_in_the_bad_sol_usd_window_are_tagged(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [])
    ai.state["closed"] = [
        {"id": "a", "closed_at": "2026-12-11T05:00:00+00:00", "exit_reason": "first green: sold 100% at +17% (live tick)", "pnl_usd": 2.0},
        {"id": "b", "closed_at": "2026-12-11T05:00:00+00:00", "exit_reason": "AI sell: x", "pnl_usd": -1.0},
        {"id": "c", "closed_at": "2026-12-11T10:00:00+00:00", "exit_reason": "first green: sold 100% at +17% (live tick)", "pnl_usd": 2.0}]
    ai._void_fake_closes()
    assert [bool(r.get("px_suspect")) for r in ai.state["closed"]] == [True, False, False]
    assert ai.state["closed"][0]["pnl_usd"] == 2.0                                    # tagged, not voided


def test_judge_sees_position_in_words_and_sign_mismatch_is_flagged():
    from desk.aitrader import _position_word, _sign_mismatch
    assert _position_word(-13.1, 0.0) == "DOWN 13.1% (losing, never green)"
    assert _position_word(-3.4, 9.0) == "DOWN 3.4% (losing)"
    assert _position_word(5.0, 9.0) == "UP 5.0% (winning)"
    # Koji Dec 11 10:50Z: said up while pnl_pct was -13.1
    assert _sign_mismatch("Position is up only 13.1% from entry on a flip", -13.1)
    assert _sign_mismatch("DFC is up only 3.4% in 2 minutes", -3.4)
    assert not _sign_mismatch("Position is down 13.4% and never went green", -13.4)
    assert not _sign_mismatch("coin is now +33% on 5m", -13.1)


def test_x_reads_are_paced_through_the_day(desk, monkeypatch):
    # Dec 11: the 1,000 daily X reads were gone by 06:30Z; reads now follow the day's share per hour (+ slack)
    import desk.aitrader as A
    ai = _ai(desk, monkeypatch, [])
    monkeypatch.setattr(A.time, "gmtime", lambda *a: time.struct_time((2026, 12, 11, 1, 0, 0, 4, 345, 0)))
    import desk.xread as X
    monkeypatch.setattr(X, "enabled", lambda: True)
    monkeypatch.setattr(X, "early_authors", lambda *a, **k: {"heat": 1, "authors": 2})
    ai.cfg["x_daily_reads"] = 240          # 10 per hour; at 01:00 UTC the share is 20, +60 slack = 80
    ai.x_reads = {"day": "2026-12-11", "n": 79}
    assert ai._x_heat(dict(TOK, pair_age_min=10)) is not None
    assert ai._x_heat(dict(TOK, pair_age_min=10)) is None


def test_quiet_fresh_coin_with_money_pouring_in_goes_to_the_ai(desk, monkeypatch):
    # Grok #8 15:57Z: curve call moments with net flow >= 6 SOL ran +50% 41-53% both halves; 0 X on a 3-min coin is normal
    from desk import xread
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "watch_for": "", "rules_used": [], "value": 55,
                                  "exit_plan": "x", "setup": "floor + buyers leading", "reason": "money in"}])
    monkeypatch.setattr(xread, "enabled", lambda: True)
    monkeypatch.setattr(xread, "early_authors", lambda m, since, cfg=None, **kw: {"authors": 0, "posts": 0, "heat": "none"})
    young = dict(TOK, stage="bonding_curve", pair_age_min=3, liq_usd=0, flow_buy_sol=12.0, flow_sell_sol=3.0, flow_buyers=60)
    # pulled by default (Grok 16:47Z: red both halves in $): a quiet coin keeps waiting for talk
    off = _ai(desk, monkeypatch, [])
    off.cfg["fresh_lane"] = dict(off.cfg["fresh_lane"], need_talk=True, quiet_recheck_s=0)
    off.cfg["fresh_lane"].pop("quiet_flow_ask", None)
    off._entry(dict(young, mint="Offflowmint"), {"coin": {}})
    assert not off.client.calls
    ai.cfg["fresh_lane"] = dict(ai.cfg["fresh_lane"], need_talk=True, quiet_recheck_s=0, quiet_flow_ask=True)
    ai._entry(dict(young), {"coin": {}})
    assert ai.client.calls and "MONEY BEFORE TALK" in json.dumps(ai.client.calls[0])
    p = ai.state["open"]["AIm1nt"]
    assert p["src"]["fresh_flow"] == 9.0 and "fresh_flow" in ai._shapes(p["src"])
    ai2 = _ai(desk, monkeypatch, [])
    ai2.cfg["fresh_lane"] = dict(ai2.cfg["fresh_lane"], need_talk=True, quiet_recheck_s=0, quiet_flow_ask=True)
    ai2._entry(dict(young, mint="Weakflowmint", flow_buy_sol=3.0), {"coin": {}})
    assert not ai2.client.calls                                     # weak flow + no talk: still waits


def test_every_brain_opens_with_the_profit_mission():
    # Jack Dec 11 9:23 PM CT: "all the brains ... the desire to maximize profit ... seek it out"
    from desk.aitrader import SYSTEM, PROFIT_MISSION
    from desk import judge
    assert SYSTEM.startswith(PROFIT_MISSION) and "EXPECTED NET DOLLARS" in SYSTEM and "runner we passed on" in SYSTEM
    assert "MAXIMIZE PROFIT" in judge.SYSTEM


def test_thin_tape_is_context_not_a_pass():
    # Jack Dec 11 9:27 PM CT: "Don't be scared of a coin if it's trading too thin. Things can slow moon"
    from desk.aitrader import SYSTEM
    assert "THIN IS NOT DEAD" in SYSTEM and "Never pass on thin tape alone" in SYSTEM


def test_brain_buy_when_ai_skips_and_the_learned_brain_reads_strong(desk, monkeypatch):
    """Jack Dec 12 9:32 PM CT 'Let it go right now ... Let it work': the trade brain acts on paper now (force_live)."""
    from desk import tradebrain as tb
    monkeypatch.setattr(tb, "read", lambda f, var="pre": {"p_take": 0.7, "p_floor": 0.05, "ev_pct": 6.0, "rank": "top10",
                                                          "status": "live", "earned": "shadow", "boot": True})
    ai = _ai(desk, monkeypatch, [{"action": "SKIP", "value": 30, "size_pct": 4, "reason": "meh", "p_take": 20}])
    ai.cfg["final_check"] = {"on": False}
    ai._entry(dict(TOK, _src={"signal": "scan"}), {"coin": {}})
    assert "AIm1nt" in ai.state["open"]
    p = ai.state["open"]["AIm1nt"]
    assert p["src"]["brain_buy"] == "top10" and p["src"]["tbrain"]["post"]["rank"] == "top10"
    assert "OUR LEARNED BRAIN" in json.dumps(ai.client.calls[0]["messages"])   # the AI saw the brain's read


def test_entry_tells_log_range_buyers_and_x_recaps():
    # Grok #8 03:52Z Dec 12: log the never-green candidate tells on every AI trade (log only)
    import time as _t
    from desk.aitrader import entry_tells

    class Led:
        def __init__(self):
            now = _t.time()
            self.mints = {"M1": {"flow": [(now - 5, True, 1.0, "w1"), (now - 4, True, 1.0, "w1"), (now - 3, True, 0.5, "w2"),
                                          (now - 2, False, 0.2, "w3")],
                                 "bars": [[1, 1.0, 1.2, 0.9, 1.1], [2, 1.1, 1.5, 1.0, 1.4]]}}
    class SM:
        led = Led()
        lock = None
    class D:
        smart = SM()
    t = entry_tells(D(), {"mint": "M1", "price_usd": 1.45}, {"total_holders": 120, "top10_pct": 31},
                    {"buyers_10m": 10, "fresh_wallets": 4, "flagged_wallets": 2, "smart_wallets": 0},
                    {"texts": ["$Calypsius $18K → $361K mcap 20.1x gain", "nice art"]})
    assert t["holders"] == 120 and t["top10_pct"] == 31
    assert t["buys_30s"] == 3 and t["buyers_30s_unique"] == 2
    assert t["range2m_pos"] == 0.83 and t["fresh_share"] == 0.4 and t["x_recap_late"] == 1   # last close 1.4 in 0.9-1.5


def _low_read(rank):
    return lambda f, var="pre": {"p_take": 0.2, "p_floor": 0.4, "ev_pct": -12.0, "rank": rank, "status": "live",
                                 "earned": "shadow", "boot": True, "ev_raw": -10.0, "var": var}


def test_graduated_buy_needs_a_top_half_brain_read(desk, monkeypatch):
    """EXPERIMENTS.md U4 (Jack Dec 12 'so we're buying the wrong thing'): graduated BUYs took 22% vs curve 77%."""
    from desk import tradebrain as tb
    monkeypatch.setattr(tb, "read", _low_read("bottom30"))
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "crowd"}])
    ai.cfg["final_check"] = {"on": False}
    ai.cfg["grad_brain_gate_mode"] = "watch"
    ai._entry(dict(TOK, _src={"signal": "scan_x"}), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"] and "AIm1nt" in ai.state["watch"]
    assert ai.pipe.get("grad_brain_gate") == 1


def test_low_read_graduated_buy_opens_at_half_size_by_default(desk, monkeypatch, caplog):
    """Jack Dec 12 8:44 AM CT card: 'Buy at half size' instead of skipping (default mode)."""
    import logging
    from desk import tradebrain as tb
    monkeypatch.setattr(tb, "read", _low_read("bottom30"))
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "crowd"}])
    ai.cfg["final_check"] = {"on": False}
    caplog.set_level(logging.INFO, logger="desk.aitrader")
    ai._entry(dict(TOK, _src={"signal": "scan_x"}), {"coin": {}})
    p = ai.state["open"]["AIm1nt"]
    assert p["src"]["grad_gate_half"] is True and p["src"]["tbrain_size"] == [4, 2] and p["size_pct"] == 2
    assert _gate_events(caplog)[-1]["decision"] == "half"


def test_graduated_gate_off_and_curve_buys_untouched(desk, monkeypatch):
    from desk import tradebrain as tb
    monkeypatch.setattr(tb, "read", _low_read("bottom30"))
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "crowd"}])
    ai.cfg["final_check"] = {"on": False}
    ai.cfg["grad_brain_gate"] = False   # rollback switch
    ai._entry(dict(TOK, _src={"signal": "scan_x"}), {"coin": {}})
    assert ai.state["open"]["AIm1nt"]["src"]["grad_gate"] == "low_grad"


def test_graduated_buy_with_top_half_read_goes_through(desk, monkeypatch):
    from desk import tradebrain as tb
    monkeypatch.setattr(tb, "read", _low_read("upper"))
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "crowd"}])
    ai.cfg["final_check"] = {"on": False}
    ai._entry(dict(TOK, _src={"signal": "scan_x"}), {"coin": {}})
    src = ai.state["open"]["AIm1nt"]["src"]
    assert src["grad_gate"] == "top_grad" and src["grad_gate_path"] == "ai_buy"


def test_top_half_places_the_median_inside_lower():
    from desk import tradebrain as tb
    monkeypatch_m = {"models": {"post": {"ev_cuts": [-9.0, -6.0, -3.0, 0.0]}}}
    old = tb.STATE.get("m")
    tb.STATE["m"] = monkeypatch_m
    try:
        assert tb.top_half(None) is None
        assert tb.top_half({"rank": "top20"}) is True and tb.top_half({"rank": "bottom30"}) is False
        assert tb.top_half({"rank": "lower", "ev_raw": -6.5, "var": "post"}) is True    # median ~ -7
        assert tb.top_half({"rank": "lower", "ev_raw": -8.0, "var": "post"}) is False
        h = tb.half_info({"rank": "lower", "ev_raw": -8.0, "var": "post"})
        assert h["thr"] == -7.0 and h["thr_src"] == "interp"
        tb.STATE["m"] = {"models": {"post": {"ev_cuts": [-9.0, -6.0, -3.0, 0.0], "ev_p50": -8.5}}}
        assert tb.half_info({"rank": "lower", "ev_raw": -8.0, "var": "post"}) ["top"] is True    # exact median wins
    finally:
        tb.STATE["m"] = old


def _gate_events(caplog):
    return [json.loads(r.getMessage().split("AI_GRAD_BRAIN_GATE ", 1)[1]) for r in caplog.records
            if "AI_GRAD_BRAIN_GATE" in r.getMessage()]


def test_g1_path_ignores_stale_watch40_tags_on_a_fresh_buy(desk, monkeypatch, caplog):
    """ChatGPT #8 7649149254: leftover _src.watch40/watch35 from an earlier look put fresh AI BUYs in the watch40 cohort."""
    import logging
    from desk import tradebrain as tb
    monkeypatch.setattr(tb, "read", _low_read("upper"))
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "crowd"}])
    ai.cfg["final_check"] = {"on": False}
    caplog.set_level(logging.INFO, logger="desk.aitrader")
    ai._entry(dict(TOK, _src={"signal": "scan_x", "watch40": 44, "watch35": 37}), {"coin": {}})
    ev = _gate_events(caplog)
    assert ev and ev[-1]["path"] == "ai_buy" and ev[-1]["ai_action"] == "BUY"
    assert ai.state["open"]["AIm1nt"]["src"]["grad_gate_path"] == "ai_buy"


def test_g1_path_marks_a_real_watch40_conversion(desk, monkeypatch, caplog):
    import logging
    from desk import tradebrain as tb
    monkeypatch.setattr(tb, "read", _low_read("upper"))
    ai = _ai(desk, monkeypatch, [{"action": "WATCH", "value": 45, "size_pct": 4, "reason": "close", "watch_for": "x"}])
    ai.cfg["final_check"] = {"on": False}
    ai.cfg["reasons_watch_gate"] = False
    caplog.set_level(logging.INFO, logger="desk.aitrader")
    src = {"signal": "scan_x"}
    ai._entry(dict(TOK, _src=src), {"coin": {}})   # a later low-conviction check may still stop the open
    ev = _gate_events(caplog)
    assert ev and ev[-1]["path"] == "watch40" and ev[-1]["ai_action"] == "WATCH" and ev[-1]["action_after"] == "BUY"
    assert src["grad_gate_path"] == "watch40"


def test_g1_half_is_decided_per_look_not_from_a_stale_flag(desk, monkeypatch):
    """ChatGPT #8 7654452560: a top-half re-look after a low-half look still sized at half."""
    from desk import tradebrain as tb

    n_ = [0]

    def look(rank, src, mode="half", on=True):
        n_[0] += 1
        mint = "AIm1nt%d" % n_[0]   # the desk keeps earlier opens; what carries over between looks is the src dict
        monkeypatch.setattr(tb, "read", _low_read(rank))
        ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "crowd"}])
        ai.cfg["final_check"] = {"on": False}
        ai.cfg["grad_brain_gate_mode"] = mode
        ai.cfg["grad_brain_gate"] = on
        ai._entry(dict(TOK, mint=mint, _src=src), {"coin": {}})
        return ai.state["open"].get(mint)

    src = {"signal": "scan_x"}
    p = look("bottom30", src)
    assert p["src"]["grad_gate_half"] is True and p["size_pct"] == 2
    p = look("upper", src)   # same coin re-looked, now top half: flag cleared, no half size
    assert "grad_gate_half" not in p["src"] and p["src"].get("tbrain_size", [4, 4])[1] != 2
    for mode, on in (("watch", True), ("half", False)):   # watch mode / gate off never halve, stale flag cleared
        src = {"signal": "scan_x", "grad_gate_half": True}
        p = look("bottom30", src, mode, on)
        assert "grad_gate_half" not in src
        if p is not None:
            assert "grad_gate_half" not in p["src"]
