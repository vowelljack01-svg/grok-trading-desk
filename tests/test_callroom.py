"""Call room reader (Jack Dec 10 4:30 PM CT): his Telegram call room's contract addresses become AI candidates."""
import time

import desk.aitrader as A
from desk import callroom as cr

from test_aitrader import TOK, _ai

MINT = "6RFLk2Qx43FzwgiLswGeVYB79k7ZFJ9xJmyXKDLepump"


def test_parse_code_and_mints():
    assert cr.parse_code("1 2 3 4 5") == "12345" and cr.parse_code("12345") == "12345" and cr.parse_code("hi 123") is None
    assert cr.mints_in(f"ape {MINT} now!! {MINT}") == [MINT]
    assert cr.mints_in("no address here") == []


def test_trusted_callers():
    assert cr.trusted("@arabmon3y") and cr.trusted("@ARABMON3Y") and cr.trusted("Klubber Calls")
    assert not cr.trusted("@randomguy") and not cr.trusted(None)


def test_room_calls_queue_once_and_keep_who_called():
    rc = cr.RoomCalls()
    now = time.time()
    assert rc.add(MINT, caller="@randomguy", chat="Revolutionary United Front", now=now) is True
    assert rc.add(MINT, caller="@tywild2", now=now + 60) is False          # second call of the same coin: no new candidate
    info = rc.info(MINT, now=now + 120)
    assert info["trusted"] and info["times_called"] == 2 and info["callers"] == ["@randomguy", "@tywild2"]
    assert rc.take() == [MINT] and rc.take() == []


class _DB:
    def __init__(self):
        self.m = {}

    def get_meta(self, k):
        return self.m.get(k)

    def set_meta(self, k, v):
        self.m[k] = v


def test_reader_handle_reads_each_message_once():
    rc = cr.RoomCalls()
    rd = cr.Reader(_DB(), lambda t: None, rc, env={})
    assert not rd.ready() and "off" in rd.status()
    rd.chats = {-100: "Revolutionary United Front"}
    assert rd.handle(-100, f"new gem {MINT}", msg_id=5, caller="@arabmon3y") == [MINT]
    assert rd.handle(-100, f"new gem {MINT}", msg_id=5, caller="@arabmon3y") == []   # delivered twice
    assert rc.info(MINT)["chat"] == "Revolutionary United Front" and rc.take() == [MINT]


def test_room_call_reaches_the_ai_with_the_caller(desk, monkeypatch):
    ai = _ai(desk, monkeypatch, [{"action": "BUY", "size_pct": 4, "plan": "flip", "reason": "room call"}])
    ai._x_heat = lambda tok: None
    ai.cfg["fresh_lane"] = dict(ai.cfg.get("fresh_lane") or {}, only=True, best_min=45)
    room = {"caller": "@arabmon3y", "trusted": True, "chat": "Revolutionary United Front", "min_ago": 1.0,
            "times_called": 1}
    ai._entry(dict(TOK, pair_age_min=15, _src={"signal": "room_call", "call_score": 20, "room": room}), {"coin": {}})
    assert ai.client.calls and "CALL ROOM: called by @arabmon3y (one of Jack trusted callers)" in str(ai.client.calls[0])


def test_room_call_becomes_a_candidate_and_carries_the_caller(desk, monkeypatch):
    import types
    from tests.conftest import MINT as CM
    seen = []
    desk.aitrader = types.SimpleNamespace(consider=lambda tok, **kw: seen.append(kw.get("src")) or True,
                                          watch_spike=lambda *a, **k: False, pace_ahead=lambda: False)
    desk.room = cr.RoomCalls()
    desk.room.add(CM, caller="@tywild2", chat="Revolutionary United Front")
    out = desk._room_candidates(set(), [])
    assert [c.mint for c in out] == [CM] and out[0].signal["source"] == "room_call" and "trusted" in out[0].signal["text"]
    sk = types.SimpleNamespace(hard=[], soft=[], holders={})
    a = types.SimpleNamespace(reasons=[], token=None)
    desk.cfg.setdefault("call_bot", {})["min_score"] = 99   # room calls skip the score floor (never the rug screen)
    c = out[0]
    c.token["chg_5m"] = 1.0
    desk._ai_call(c, a, sk)
    assert seen and seen[0]["room"]["caller"] == "@tywild2" and seen[0]["score_parts"].get("room_trusted") == 10


def test_login_code_and_callroom_commands_in_the_bot_chat(desk):
    from tests.test_telegram import mk, drain
    f = mk(desk)
    got = []
    rd = cr.Reader(_DB(), lambda t: None, cr.RoomCalls(), env={})
    rd.waiting, rd.submit_code = True, lambda c: got.append(c) or True
    f.room_reader = rd
    msg = lambda t: {"message": {"chat": {"id": 6804924517}, "text": t}}
    f._handle_update(msg("4 8 1 5 2"))
    assert got == ["48152"] and any("logging the call room" in m for m in drain(f))
    f._handle_update(msg("/callroom"))
    assert any("Call room" in m for m in drain(f))
    f._handle_update(msg("/callgroup United Front"))
    assert rd.names() == ["United Front"]
