"""SPIKE WAIT (Grok #8 20:29Z): an AI BUY within 2 min of a +15% 1-min candle waits for the first calm higher low
(max 30 min) instead of buying the spike; non-spike buys fill as before."""
import collections, time

from desk import aitrader as A
from tests.test_aitrader import _ai, TOK

BUY = {"action": "BUY", "size_pct": 4, "plan": "scalp", "reason": "buyers"}


def test_spike_recent_and_calm_step():
    nm = 1000
    bars = [[nm - 1, 1.0, 1.0, 1.0, 1.0], [nm, 1.0, 1.3, 1.0, 1.25]]
    assert A.spike_recent(bars, nm * 60 + 5) == 25.0
    assert A.spike_recent([[nm - 1, 1, 1, 1, 1.0], [nm, 1, 1.1, 1, 1.1]], nm * 60 + 5) is None
    assert A.spike_recent(bars, (nm + 5) * 60) is None          # old spike
    w = {"since_min": nm, "hi": 1.3, "red": False, "seen_min": nm - 1}
    bars += [[nm + 1, 1.25, 1.26, 0.95, 1.12]]                   # red candle off the high, lower low
    assert not A.calm_step(w, bars, (nm + 2) * 60 + 1)          # no higher low yet (low < prior low)
    bars += [[nm + 2, 1.12, 1.18, 1.00, 1.15]]                   # higher low, calm close, under the high
    assert A.calm_step(w, bars, (nm + 3) * 60 + 1) and w["red"]
    w2 = {"since_min": nm, "hi": 1.3, "red": False, "seen_min": nm - 1}
    up = [[nm, 1.0, 1.3, 1.0, 1.25], [nm + 1, 1.25, 1.27, 1.2, 1.26], [nm + 2, 1.26, 1.28, 1.22, 1.27]]
    assert not A.calm_step(w2, up, (nm + 3) * 60 + 1)           # no red candle since the high -> keep waiting


class _Led:
    def __init__(self, bars):
        self.mints = {"AIm1nt": {"bars": collections.deque(bars, maxlen=6), "flow": collections.deque()}}
        self.pos = {}


def test_ai_buy_on_a_spike_waits_then_buys_the_calm_base(desk, monkeypatch):
    nm = int(time.time() // 60)
    led = _Led([[nm - 1, 1.0, 1.0, 1.0, 1.0], [nm, 1.0, 1.3, 1.0, 1.25]])
    desk.smart = type("S", (), {"led": led})()
    ai = _ai(desk, monkeypatch, [BUY])
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" not in ai.state["open"] and "AIm1nt" in ai.spike_wait
    assert ai.why_not.get("spike_wait") == 1
    led.mints["AIm1nt"]["bars"].extend([[nm + 1, 1.25, 1.26, 0.95, 1.12], [nm + 2, 1.12, 1.18, 1.00, 1.15]])
    ai._spike_wait_sweep(lookup=lambda ms: {"AIm1nt": dict(TOK, price_usd=1.15)}, now=(nm + 3) * 60 + 1)
    p = ai.state["open"]["AIm1nt"]
    assert p["src"]["spike_wait"]["spike_pct"] == 25.0 and not ai.spike_wait


def test_spike_wait_gives_up_after_30_min_and_no_spike_buys_now(desk, monkeypatch):
    nm = int(time.time() // 60)
    led = _Led([[nm - 1, 1.0, 1.0, 1.0, 1.0], [nm, 1.0, 1.3, 1.0, 1.25]])
    desk.smart = type("S", (), {"led": led})()
    ai = _ai(desk, monkeypatch, [BUY, BUY])
    ai._entry(dict(TOK), {"coin": {}})
    ai.cfg["spike_wait"] = {"expiry_buy": False}
    ai._spike_wait_sweep(lookup=lambda ms: {}, now=time.time() + 1801)
    assert not ai.spike_wait and "AIm1nt" not in ai.state["open"]
    led.mints["AIm1nt"]["bars"] = collections.deque([[nm - 1, 1.0, 1.0, 1.0, 1.0], [nm, 1.0, 1.05, 1.0, 1.04]])
    ai.asked.clear()
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" in ai.state["open"]                          # no spike -> buys as before


def test_spike_wait_survives_a_restart_and_buys_at_expiry(desk, monkeypatch):
    nm = int(time.time() // 60)
    led = _Led([[nm - 1, 1.0, 1.0, 1.0, 1.0], [nm, 1.0, 1.3, 1.0, 1.25]])
    desk.smart = type("S", (), {"led": led})()
    ai = _ai(desk, monkeypatch, [BUY])
    ai._entry(dict(TOK), {"coin": {}})
    assert "AIm1nt" in ai.state["spike_wait"]                    # saved with the state
    ai2 = _ai(desk, monkeypatch, [])                              # a deploy: fresh trader from the saved state
    assert "AIm1nt" in ai2.spike_wait
    ai2._spike_wait_sweep(lookup=lambda ms: {"AIm1nt": dict(TOK, price_usd=1.4)}, now=time.time() + 1801)
    p = ai2.state["open"]["AIm1nt"]
    assert p["src"]["spike_wait"]["expiry"] is True and not ai2.spike_wait
