import io
import json
import time
import urllib.error

import pytest

from desk import data, telegram


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    data._RESP_CACHE.clear()
    data._BACKOFF.clear()
    data._PAIR_CACHE.clear()
    monkeypatch.setattr(data.LIMITS["api.dexscreener.com"], "wait", lambda: None)
    yield
    data._RESP_CACHE.clear()
    data._BACKOFF.clear()
    data._PAIR_CACHE.clear()


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def patch_net(monkeypatch, responses):
    calls = []

    def fake(req, timeout=12):
        calls.append(req.full_url)
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return FakeResp(json.dumps(r).encode())
    monkeypatch.setattr(data.urllib.request, "urlopen", fake)
    return calls


def err429(url="https://api.dexscreener.com/x"):
    return urllib.error.HTTPError(url, 429, "Too Many Requests", None, None)


def test_dex_lists_cached_and_shared(monkeypatch):
    calls = patch_net(monkeypatch, [[{"a": 1}]])
    u = "https://api.dexscreener.com/token-boosts/latest/v1"
    assert data.get_json(u) == [{"a": 1}]
    assert data.get_json(u) == [{"a": 1}]      # served from cache, no second request
    assert len(calls) == 1


def test_429_backs_off_and_serves_stale(monkeypatch):
    u = "https://api.dexscreener.com/latest/dex/search?q=pumpfun"
    calls = patch_net(monkeypatch, [[{"p": 1}], err429(u)])
    assert data.get_json(u) == [{"p": 1}]
    assert data.get_json(u) == [{"p": 1}]      # 429 -> stale cached response
    assert data.backoff_state("dex-data")["active"]
    n = len(calls)
    assert data.get_json(u) == [{"p": 1}]      # during backoff: no network call at all
    assert len(calls) == n


def test_429_without_cache_raises_then_backoff(monkeypatch):
    u = "https://api.dexscreener.com/tokens/v1/solana/AAA"
    calls = patch_net(monkeypatch, [err429(u)])
    with pytest.raises(urllib.error.HTTPError):
        data.get_json(u)
    with pytest.raises(urllib.error.HTTPError):
        data.get_json(u)
    assert len(calls) == 1                     # second attempt skipped while backing off


def test_pair_cache_reuses_recent_and_stale(monkeypatch):
    mint = "MMMMpump"
    pairs = [{"chainId": "solana", "baseToken": {"address": mint}}]
    calls = patch_net(monkeypatch, [pairs, err429()])
    assert data.token_pairs([mint])[mint] == pairs
    assert data.token_pairs([mint])[mint] == pairs          # within ttl
    assert len(calls) == 1
    data._PAIR_CACHE[mint] = (time.time() - 30, pairs)      # older than ttl, younger than stale max
    assert data.token_pairs([mint])[mint] == pairs          # 429 -> stale pairs


def test_health_alerts_debounced_for_source_errors(desk):
    from test_telegram import mk, drain
    f = mk(desk)
    desk.last_scan = __import__("desk.clock", fromlist=["x"]).iso()
    desk.scan_errors = ["dexscreener search 'pumpfun': HTTP Error 429: Too Many Requests",
                        "dexscreener token-boosts/latest/v1: HTTP Error 429: Too Many Requests"]
    f._check_health()
    assert drain(f) == []                                   # brief hiccup: no alert
    desk.scan_errors = []
    f._check_health()
    assert drain(f) == []                                   # cleared quickly: no recovered spam
    desk.scan_errors = ["dexscreener lookup: HTTP Error 429: Too Many Requests"]
    f._check_health()
    for e in f.health_state.values():
        e["first_bad"] -= telegram.HEALTH_CONFIRM_S + 1
    f._check_health()
    assert drain(f) == []                                   # 3 min is no longer enough (Dec 9: 30 min)
    for e in f.health_state.values():
        e["first_bad"] -= telegram.HEALTH_SRC_CONFIRM_S
    f._check_health()
    msgs = drain(f)
    assert len(msgs) == 1 and "Alert" in msgs[0]            # persisted -> one alert
    f._check_health()
    assert drain(f) == []
