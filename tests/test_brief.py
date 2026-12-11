import json, time
from desk import brief, simple


def test_brief_builds_from_live_desk_offline(desk, monkeypatch):
    monkeypatch.setattr(brief, "_fetch", lambda url, ttl, parse, timeout=4.0: None)   # no network in tests
    out = brief.build(desk)
    json.dumps(out, default=str)
    assert out["headline"]["sentence"] and isinstance(out["open"], list) and isinstance(out["health"], list)
    assert out["fixes"] == {"fixing": [], "shipped": [], "source": "commits"}


def test_fixes_prefers_status_and_drops_shipped_fixing():
    st = [{"kind": "fixing", "text": "a", "pr": 5}, {"kind": "fixing", "text": "b"},
          {"kind": "shipped", "text": "c", "pr": 5, "effect": "+$1", "ts": "2026-12-11T14:00:00+00:00"}]
    f = brief.fixes(st, [{"text": "commit"}])
    assert [x["text"] for x in f["fixing"]] == ["b"] and f["shipped"][0]["effect"] == "+$1" and f["source"] == "status"
    assert brief.fixes([], [{"text": "commit"}])["shipped"][0]["text"] == "commit"


def test_headline_sentence_today_first():
    b = {"total": {"today_pnl_usd": -3.5, "today_trades": 4, "parts": []},
         "ai": {"open": [{}], "last_hour": {"trades": 2, "wins": 1, "pnl_usd": 1.2},
                "last10": {"trades": 10, "pnl_usd": 4.0}, "prev10": {"trades": 10, "pnl_usd": -6.0}}, "perps": {"open": []}}
    h = brief.headline(b)
    assert h["sentence"].startswith("Down $3.50 since 8 AM on 4 trades.") and "doing better" in h["sentence"] and "1 trade open" in h["sentence"]
