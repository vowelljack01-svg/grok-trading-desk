"""Wins pass (Dec 7): scalp take-profit (sell all at +10% on post_migration / curve_momentum) and curve_momentum direct entries off."""
import json, os

from desk import brain, exits
from desk.conviction import Conviction


def test_scalp_tp_plans():
    for name, pb in brain.PLAYBOOKS.items():   # ride winners (Dec 8): bank half at +10%, trail the rest, ratchet the stop
        frac = 1.0 if name == "second_wave" else 0.5   # second_wave sells all at +10 (Grok's Tookie replay, #26)
        assert pb["partial_tp_pct"] == 10 and pb["partial_frac"] == frac and pb["profit_locks"][0] == [15.0, 5.0]
    assert Conviction.HOLD_PLAN["partial_frac"] < 1   # hold-style trades still let runners run


def test_live_scalp_tp_closes_whole_position(desk):
    t = {"id": "x", "entry_ref": 1.0, "partial_tp_pct": 10, "partial_frac": 1.0, "partial_taken": False}
    tok = {"buys_5m": 5, "sells_5m": 5, "vol_5m": 1000}
    assert desk._playbook_actions(dict(t), tok, 1.05, 2.0) == (None, None)
    reason, px = desk._playbook_actions(dict(t), tok, 1.11, 2.0)
    assert reason.startswith("scalp take-profit") and px == 1.11


def test_scan_tp_needs_confirmed_price(desk):
    # Grok #8 Dec 9 (after #132): a one-mark phantom (+32% on the mark, +14% on the stream) must not book the take-profit
    t = {"id": "x", "entry_ref": 1.0, "partial_tp_pct": 10, "partial_frac": 1.0, "partial_taken": False}
    tok = {"buys_5m": 5, "sells_5m": 5, "vol_5m": 1000}
    assert desk._playbook_actions(dict(t, last_mark=1.05), tok, 1.32, 2.0) == (None, None)   # +5 then +32: no TP
    assert desk._playbook_actions(dict(t, last_mark=1.32), tok, 1.02, 2.0) == (None, None)   # back to +2
    reason, px = desk._playbook_actions(dict(t, last_mark=1.12), tok, 1.13, 2.0)            # +12 then +13: real move
    assert reason.startswith("scalp take-profit") and abs(px - 1.12) < 1e-9


def test_replay_scalp_tp_banks_everything():
    trade = {"entry_ref": 1.0, "fill_price": 1.0, "slippage_pct": 0, "fee_pct": 0, "pnl_pct": -20.0}
    path = [{"t_min": 0.1, "mid": 1.05}, {"t_min": 0.5, "mid": 1.12}, {"t_min": 1.0, "mid": 0.7}, {"t_min": 1.2, "mid": 0.7, "event": "close"}]
    plan = {**brain.PLAYBOOKS["post_migration"], "vol_fade_frac": None, "partial_frac": 1.0}
    r = exits.replay(trade, path, plan)
    assert abs(r["pnl_pct"] - 12.0) < 1e-6          # sold all at +12%, the later dump costs nothing
    half = exits.replay(trade, path, {**plan, "partial_tp_pct": 25, "partial_frac": 0.5})
    assert half["pnl_pct"] < 0                       # old plan: never hit +25%, rode it down to the stop


def test_curve_momentum_direct_entries_off_in_config():
    cfg = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config.json")))
    assert "curve_momentum" in cfg["brain"]["disabled_playbooks"] and "fresh_launch" in cfg["brain"]["disabled_playbooks"]


def test_medium_hold_on_scalp_playbook_takes_scalp_tp_high_keeps_runner():
    pm = brain.PLAYBOOKS["post_migration"]
    med = Conviction.hold_exits(pm, "medium")
    assert med["partial_tp_pct"] == 10 and med["partial_frac"] == 0.5 and med["trail_pct"] == Conviction.HOLD_PLAN["trail_pct"]
    high = Conviction.hold_exits(pm, "high")
    assert high["partial_tp_pct"] == 100 and high["partial_frac"] < 1
    gt = Conviction.hold_exits({**brain.PLAYBOOKS["graduated_trend"], "partial_tp_pct": 100}, "medium")   # no early bank: hold plan
    assert gt["partial_tp_pct"] == 100


def _picky_brain(desk, score):
    b = desk.brain
    b.rng.random = lambda: 0.99
    b.cfg["picky"] = True
    b.recent_scores = list(range(-30, 30))
    b.predict = lambda x, weights=None: score
    m = list(desk.md.toks)[0]
    return b, desk.md.lookup([m])[m]


def test_r6_needs_buyers_ahead(desk):
    b, base = _picky_brain(desk, 20.0)
    ok = b.decide({**base, "stage": "graduated", "pair_age_min": 300.0, "chg_5m": 3.0, "buys_5m": 60, "sells_5m": 40}, {})
    assert ok["action"] == "enter"
    weak = b.decide({**base, "mint": "W" * 40, "stage": "graduated", "pair_age_min": 300.0, "chg_5m": 3.0,
                     "buys_5m": 40, "sells_5m": 42}, {})
    assert weak["action"] == "wait_confirm" and weak["rule"] == "R6" and weak["size_mult"] == 0
    assert "sellers in control" in weak["reasons"][0]
    conf = b.decide({**base, "stage": "graduated", "pair_age_min": 300.0, "chg_5m": 3.0, "buys_5m": 40, "sells_5m": 42},
                    {"source": "waitlist"})
    assert conf["action"] == "skip" and conf["rule"] == "R6"


def test_r5_skips_confirmed_curve_entries_only(desk):
    b, base = _picky_brain(desk, 20.0)
    tok_ = {**base, "stage": "bonding_curve", "pair_age_min": 30.0, "chg_5m": 5.0, "buys_5m": 60, "sells_5m": 30}
    d_ = b.decide(tok_, {"source": "waitlist"})
    assert d_["rule"] == "R5_small" and 0 < d_["size_mult"] <= 0.5   # Dec 9: half-size try instead of a skip
    b.cfg["curve_confirmed_mult"] = 0
    assert b.decide(tok_, {"source": "waitlist"})["rule"] == "R5"   # 0 = the old skip
    g = b.decide({**tok_, "stage": "graduated", "pair_age_min": 300.0}, {"source": "waitlist"})
    assert g["size_mult"] > 0


def test_core_pool_shrink_ignores_price_only_drop(desk):
    """Dec 8 (HOE 12:37 CT): USD pool value falls ~sqrt(price) on a price dip alone; that is not liquidity pulled."""
    t = {"id": "c", "entry_ref": 1.0, "trade_style": "core_hold", "liq_at_entry": 25000.0, "mint": "M"}
    tok = {"buys_5m": 5, "sells_5m": 5, "vol_5m": 1000, "liq_usd": 21767.0}
    reason, _ = desk._playbook_actions(dict(t), tok, 0.75, 1.0)        # -25% price, pool -13% = what price explains
    assert not (reason or "").startswith("core broke")
    reason, _ = desk._playbook_actions(dict(t), dict(tok, liq_usd=15000.0), 0.75, 1.0)   # pool pulled beyond price
    assert reason.startswith("core broke: pool shrinking")
