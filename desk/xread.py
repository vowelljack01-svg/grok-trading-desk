"""Early X read (Jack + Grok, Dec 9): the tell that showed BEFORE the talk took off was how many different X accounts posted
the coin's address (CA) from ~2 h before the pool opened up to our buy. Survivors Shitcoin 9 / LDR 16 vs dead pumps <= 3.
Paid callers count; what matters is other people showing up next to them.

Reads twitterapi.io advanced search (Jack's account; key in env TWITTERAPI_KEY, never in code or logs). Score input only, no
gate. Spend cap: xread.monthly_usd (default $10) at ~$0.15 per 1k tweets; cached per mint 10 min.
"""
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("desk.xread")

URL = "https://api.twitterapi.io/twitter/tweet/advanced_search"
USD_PER_TWEET = 0.15 / 1000
_CACHE = {}
_LOCK = threading.Lock()
_SPEND = {"month": None, "tweets": 0}


def enabled():
    return bool(os.environ.get("TWITTERAPI_KEY"))


def _month():
    return time.strftime("%Y-%m", time.gmtime())


def _budget_ok(cap_usd):
    with _LOCK:
        if _SPEND["month"] != _month():
            _SPEND.update(month=_month(), tweets=0)
        return _SPEND["tweets"] * USD_PER_TWEET < cap_usd


def _charge(n):
    with _LOCK:
        _SPEND["tweets"] += max(int(n), 1)


def early_authors(mint, since_ts, cfg=None, fetch=None, now=None, until_ts=None):
    """{'authors': n distinct accounts, 'posts': n, 'sample': [handles]} for CA posts since since_ts, or None."""
    c = (cfg or {}).get("xread") or {}
    if not mint or (fetch is None and not enabled()):
        return None
    now = now or time.time()
    with _LOCK:
        hit = _CACHE.get(mint) if until_ts is None else None
        if hit and now - hit[0] < float(c.get("cache_s", 600)):
            return hit[1]
    if fetch is None and not _budget_ok(float(c.get("monthly_usd", 10.0))):
        return None
    q = f"{mint} since_time:{int(since_ts)}" + (f" until_time:{int(until_ts)}" if until_ts else "")
    try:
        if fetch is not None:
            d = fetch(q)
        else:
            req = urllib.request.Request(URL + "?" + urllib.parse.urlencode({"query": q, "queryType": "Latest"}),
                                         headers={"X-API-Key": os.environ["TWITTERAPI_KEY"], "accept": "application/json"})
            with urllib.request.urlopen(req, timeout=float(c.get("timeout_s", 4.0))) as r:
                d = json.load(r)
    except Exception as e:
        log.info("x read %s failed: %s", mint[:8], getattr(e, "code", e))
        return None
    tweets = (d or {}).get("tweets") or []
    if fetch is None:
        _charge(len(tweets))
    handles = []
    for tw in tweets:
        a = (tw.get("author") or {}).get("userName") or (tw.get("author") or {}).get("id")
        if a and a not in handles:
            handles.append(a)
    out = {"authors": len(handles), "posts": len(tweets), "more": bool(d.get("has_next_page")), "sample": handles[:8]}
    with _LOCK:
        _CACHE[mint] = (now, out)
    return out
