"""AI trader (Dec 9, Jack: 'why can't you or Grok trade for me'): Haiku's own $500 paper wallet, call-channel style."""
import json
import time

from desk.aitrader import AITrader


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
    ai = AITrader(desk, {"ai_trader": {"every_min": 0.0}})
    ai.client = _Client(bodies)
    ai._start = lambda: None   # run jobs inline in tests
    return ai


def test_ai_buys_and_sells_on_its_own_wallet(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "day_hold", "reason": "buyers stepping in"},
                                 {"verdict": "SELL", "reason": "buyers gone"}])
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
    ai.spend = {"month": time.strftime("%Y-%m", time.gmtime()), "usd": 0.7, "day": time.strftime("%Y-%m-%d", time.gmtime()),
                "day_usd": 0.61}
    assert ai.over_cap() and ai.consider(dict(TOK)) is False
