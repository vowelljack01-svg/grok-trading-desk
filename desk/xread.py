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


def _ts(v):
    """twitterapi.io createdAt ('Tue Dec 10 07:00:30 +0000 2024') -> unix seconds, or None."""
    import datetime
    if not v:
        return None
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.datetime.strptime(str(v).replace("Z", "+0000"), fmt).timestamp()
        except ValueError:
            continue
    return None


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
    end = until_ts or now

    def _get(cursor=None):
        if fetch is not None:
            return fetch(q) if cursor is None else fetch(q, cursor)
        p_ = {"query": q, "queryType": "Latest", **({"cursor": cursor} if cursor else {})}
        req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(p_),
                                     headers={"X-API-Key": os.environ["TWITTERAPI_KEY"], "accept": "application/json"})
        with urllib.request.urlopen(req, timeout=float(c.get("timeout_s", 4.0))) as r:
            return json.load(r)
    try:
        d = _get()
        tweets = list((d or {}).get("tweets") or [])
        # Grok #8 (11:30Z): with only the newest page, an author whose earlier post fell off looks new. Page back (max 3)
        # while the oldest post read is still inside the 10-min growth window.
        pages = 1
        while (d or {}).get("has_next_page") and (d or {}).get("next_cursor") and pages < int(c.get("max_pages", 3)):
            olds = [x for x in (_ts(tw.get("createdAt")) for tw in tweets) if x is not None]
            if olds and min(olds) < end - 600:
                break
            d = _get(d["next_cursor"])
            tweets += (d or {}).get("tweets") or []
            pages += 1
    except Exception as e:
        log.info("x read %s failed: %s", mint[:8], getattr(e, "code", e))
        return None
    if fetch is None:
        _charge(len(tweets))
    olds = [x for x in (_ts(tw.get("createdAt")) for tw in tweets) if x is not None]
    window_covered = not (d or {}).get("has_next_page") or (bool(olds) and min(olds) < end - 600)
    handles, first = [], {}
    for tw in tweets:
        a = (tw.get("author") or {}).get("userName") or (tw.get("author") or {}).get("id")
        if a and a not in handles:
            handles.append(a)
        ts = _ts(tw.get("createdAt"))
        rt = tw.get("retweeted_tweet")
        if rt:   # a retweet counts once, as its ORIGINAL author (raid retweet waves are not new people talking)
            a = ((rt.get("author") or {}).get("userName") or (rt.get("author") or {}).get("id") or f"rt:{rt.get('id')}")
            ts = _ts(rt.get("createdAt")) or ts
        if a and ts is not None:
            first[a] = min(first.get(a, ts), ts)
    # X GROWTH (Grok #8, Dec 9 11:27Z): on 23 Nov-Dec coins the early author COUNT didn't separate runners from duds
    # (raid retweets / sniper-bot templates fill it), but >= 10 NEW distinct authors in 10 min did (7/16 runners, 0/7 duds).
    # Retweets count once per original post. Lower bound when the page is full (newest 20 posts).
    new10 = sum(1 for a, ts in first.items() if end - 600 <= ts <= end)
    orig = {(tw.get("retweeted_tweet") or {}).get("id") for tw in tweets if tw.get("retweeted_tweet")}
    out = {"authors": len(handles), "posts": len(tweets), "more": bool(d.get("has_next_page")), "sample": handles[:8],
           "new_10m": new10, "retweets": sum(1 for tw in tweets if tw.get("retweeted_tweet")), "rt_origs": len(orig - {None}), "growth_ok": bool(window_covered), "pages": pages}
    with _LOCK:
        _CACHE[mint] = (now, out)
    return out
