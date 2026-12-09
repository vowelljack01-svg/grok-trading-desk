import json
import types

from desk import judge


class _DB:
    def __init__(self):
        self.m = {}

    def get_meta(self, k, d=None):
        return self.m.get(k, d)

    def set_meta(self, k, v):
        self.m[k] = v


class _Client:
    def __init__(self):
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        body = json.dumps({"verdict": "HOLD", "confidence": 7, "reason": "buyers still in, pool intact"})
        return types.SimpleNamespace(stop_reason="end_turn", usage=types.SimpleNamespace(input_tokens=3000, output_tokens=200),
                                     content=[types.SimpleNamespace(type="text", text=body)])


def _t():
    return {"id": "X-1", "symbol": "X", "entry_ref": 1.0, "high_water": 1.05, "thesis": {"base": {}, "reads": []}}


TOK = {"mcap": 80000, "liq_usd": 20000, "vol_5m": 9000, "buys_5m": 200, "sells_5m": 150}


def test_idle_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    j = judge.Judge(types.SimpleNamespace(db=_DB()), {})
    assert j.maybe_ask(_t(), TOK, 0.9, 1.0) is None


def test_moments_and_shadow_verdict(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    db = _DB()
    j = judge.Judge(types.SimpleNamespace(db=db), {})
    j._start = lambda: None   # run inline
    j.client = _Client()
    t = _t()
    assert j.maybe_ask(t, TOK, 1.0, 0.1) == "fill"
    assert j.maybe_ask(t, TOK, 0.98, 1.0) is None
    assert j.maybe_ask(t, TOK, 0.80, 2.0) == "first dip"
    assert j.maybe_ask(t, TOK, 0.80, 7.5) == "check-in"
    while not j.q.empty():
        j._ask(*j.q.get())
    assert [x["verdict"] for x in t["judge"]] == ["HOLD", "HOLD", "HOLD"]
    kw = j.client.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and kw["output_config"]["format"]["type"] == "json_schema"
    assert db.m["judge_spend"]["calls"] == 3 and 0 < db.m["judge_spend"]["usd"] < 0.01


def test_monthly_cap(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    j = judge.Judge(types.SimpleNamespace(db=_DB()), {"judge": {"monthly_usd": 0.0}})
    j.client = _Client()
    t = _t()
    slot = {"moment": "fill", "min": 0, "pct": 0}
    j._ask(t, {}, slot)
    assert slot["verdict"] == "CAPPED" and not j.client.calls


def test_daily_cap(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    j = judge.Judge(types.SimpleNamespace(db=_DB()), {"judge": {"daily_usd": 0.0005}})
    j.client = _Client()
    t = _t()
    a = {"moment": "fill", "min": 0, "pct": 0}
    j._ask(t, {}, a)          # first call spends ~$0.0004
    b = {"moment": "check-in", "min": 5, "pct": 0}
    j._ask(t, {}, b)          # second call still under
    c = {"moment": "check-in", "min": 10, "pct": 0}
    j._ask(t, {}, c)
    assert a["verdict"] == "HOLD" and c["verdict"] == "CAPPED" and j.spend["day_calls"] == 2


def test_db_reloaded_trade_with_judge_none(monkeypatch):
    # prod 14:57Z: a trade reloaded after the restart had judge=None -> 'judge queue failed' on every mark
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    j = judge.Judge(types.SimpleNamespace(db=_DB()), {})
    j._start = lambda: None
    t = dict(_t(), judge=None)
    assert j.maybe_ask(t, TOK, 1.0, 3.0) == "fill" and isinstance(t["judge"], list)


def test_schema_has_no_integer_bounds():
    """Dec 9 15:29Z prod: 400 'For integer type, properties maximum, minimum are not supported' on structured output."""
    from desk.judge import SCHEMA
    for v in SCHEMA["properties"].values():
        assert "minimum" not in v and "maximum" not in v
