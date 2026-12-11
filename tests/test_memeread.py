"""MEME READ (Jack Dec 11 2:20 PM CT): the AI sees the token picture + description; input only, never a gate."""
import base64, json

from desk import memeread
from desk.smartmoney import parse_event
from tests.test_aitrader import _ai, TOK

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40


def test_create_event_keeps_the_metadata_uri():
    import struct
    from desk import smartmoney as S
    disc = next(k for k, v in S._D.items() if v == "CreateEvent")

    def bs(x):
        b = x.encode()
        return struct.pack("<I", len(b)) + b
    raw = disc + bs("Funny Dog") + bs("FDOG") + bs("https://ipfs.io/ipfs/QmX") + b"\1" * 32 + b"\2" * 32 + b"\3" * 32
    ev = parse_event(raw)
    assert ev["ev"] == "create" and ev["uri"] == "https://ipfs.io/ipfs/QmX" and ev["symbol"] == "FDOG"
    led = S.Ledger(S.DEFAULTS) if hasattr(S, "Ledger") else None
    if led is not None:
        led.on_create(ev, 1.0)
        assert led.mints[ev["mint"]]["uri"] == "https://ipfs.io/ipfs/QmX"


def test_read_gets_picture_and_description_and_caches(desk):
    calls = []
    meta = {"image": "ipfs://QmImg", "description": "a dog that is funny"}
    fj = lambda u: calls.append(u) or meta
    fi = lambda u: {"media_type": memeread._media_type(PNG), "data": base64.b64encode(PNG).decode()}
    r = memeread.read(desk, {"mint": "AbcPUMPmintpump"}, fetch_json=fj, fetch_image=fi)
    assert r["image"]["media_type"] == "image/png" and r["description"] == "a dog that is funny"
    assert calls and "pump.fun" in calls[0]          # no stream uri -> pump.fun API
    memeread.read(desk, {"mint": "AbcPUMPmintpump"}, fetch_json=fj, fetch_image=fi)
    assert len(calls) == 1                            # cached


def test_read_with_nothing_available_is_empty_not_an_error(desk):
    r = memeread.read(desk, {"mint": "Nothing1"})
    assert r["image"] is None and r["description"] == ""


def test_media_type_sniffs_only_real_images():
    assert memeread._media_type(PNG) == "image/png"
    assert memeread._media_type(b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert memeread._media_type(b"<html>") is None
    assert memeread._urls("ipfs://Qm1")[0] == "https://ipfs.io/ipfs/Qm1"


def _buy_body():
    return {"action": "SKIP", "size_pct": 0, "watch_for": "", "rules_used": [], "value": 20, "exit_plan": "",
            "story_score": 40, "meme_score": 30, "meme_why": "lazy picture", "mode": "flip", "story_why": "",
            "setup": "", "reason": "no"}


def test_entry_ask_sends_the_picture_to_the_ai(desk, monkeypatch):
    monkeypatch.setattr(memeread, "_get_image", lambda *a, **k: {"media_type": "image/png",
                                                                  "data": base64.b64encode(PNG).decode()})
    monkeypatch.setattr(memeread, "_get_json", lambda *a, **k: {"image": "https://x/img.png", "description": "lol"})
    ai = _ai(desk, monkeypatch, [_buy_body()])
    ai._entry(dict(TOK, mint="PicMintpump"), {"coin": {}})
    c = ai.client.calls[0]["messages"][0]["content"]
    assert isinstance(c, list) and c[0]["type"] == "image" and c[0]["source"]["media_type"] == "image/png"
    assert '"description": "lol"' in c[1]["text"] and '"picture": "attached above"' in c[1]["text"]
    assert "meme_score" in json.dumps(ai.client.calls[0]["output_config"])


def test_rejected_picture_retries_on_text_alone(desk, monkeypatch):
    monkeypatch.setattr(memeread, "_get_image", lambda *a, **k: {"media_type": "image/png",
                                                                  "data": base64.b64encode(PNG).decode()})
    ai = _ai(desk, monkeypatch, [_buy_body()])
    real = ai.client.create

    def create(**kw):
        if isinstance(kw["messages"][0]["content"], list):
            raise ValueError("400 could not process image")
        return real(**kw)
    ai.client.create = create
    ai._entry(dict(TOK, mint="BadPicpump"), {"coin": {}})
    assert ai.client.calls and isinstance(ai.client.calls[0]["messages"][0]["content"], str)
