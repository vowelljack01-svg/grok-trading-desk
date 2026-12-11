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
    assert h["sentence"].startswith("Down $3.50 since 8 AM counting open trades (-$3.50 banked on 4 closed, +$0.00 open now).") and "doing better" in h["sentence"] and "1 trade open" in h["sentence"]


def test_watchlist_ranked_best_first():
    import threading, types
    W = {"A": {"symbol": "LOW", "t0": time.time() - 300, "value0": 40, "now": {"b5": 2, "s5": 9, "act": "asleep", "mcap": 9000}},
         "B": {"symbol": "TOP", "t0": time.time() - 600, "value0": 55, "now": {"b5": 30, "s5": 10, "act": "busy", "mcap": 60000, "age": 25},
               "watch_for": "floor holds and buyers return", "x_authors0": 4},
         "C": {"symbol": "MID", "t0": time.time(), "src": {"call_score": 50}}}
    desk = types.SimpleNamespace(aitrader=types.SimpleNamespace(lock=threading.RLock(), state={"watch": W}))
    r = brief.watchlist(desk)
    assert [x["symbol"] for x in r] == ["TOP", "MID", "LOW"]
    assert r[0]["x"] == "4 accounts posting" and r[0]["age_min"] == 25 and r[0]["watch_for"].startswith("floor")


def test_headline_counts_open_perps_and_ai():
    b = {"total": {"today_pnl_usd": -12.5, "today_trades": 6, "parts": []},
         "ai": {"open": [{"pnl_usd": -1.5}]}, "perps": {"open": [{"upnl_usd": 60.0}, {"upnl_usd": 22.0}]}}
    h = brief.headline(b)
    assert h["pnl_usd"] == 68.0 and h["closed_usd"] == -12.5 and h["open_usd"] == 80.5
    assert h["sentence"].startswith("Up $68.00 since 8 AM counting open trades (-$12.50 banked on 6 closed, +$80.50 open now).")
