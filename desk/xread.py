"""Early X read (Jack + Grok, Dec 9): the tell that showed BEFORE the talk took off was how many different X accounts posted
the coin's address (CA) from ~2 h before the pool opened up to our buy. Survivors Shitcoin 9 / LDR 16 vs dead pumps <= 3.
Paid callers count; what matters is other people showing up next to them.

Reads twitterapi.io advanced search (Jack's account; key in env TWITTERAPI_KEY, never in code or logs). Score input only, no
gate. Spend cap: xread.monthly_usd (default $50, Jack approved Dec 11 6:29 AM CT) at ~$0.15 per 1k tweets; cached per mint 10 min.
"""
import collections
import json
import logging
import os
import re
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

# X SOURCE LEDGER (Jack Dec 11 8:13 PM CT: "just research X really hard"): every author we read on a coin, with their first
# post time, followers and whether the post looks like a caller template. The call follow attaches it to the finished call
# (call_book x_src) and desk/xsources.py grades each author by what the coin did after the call.
SEEN = collections.OrderedDict()   # mint -> {handle: [first_ts, followers, template]}
SEEN_MAX = 5000
TEMPLATE = re.compile(r"\bCA\s*[:=]|\bcontract\b|\b\d{1,4}\s?x\b|incoming|join (my|our|the)\b|t\.me/|\bgem\b|\bape\b|"
                      r"send(ing)? it|\bcalled\b|\bmy call\b|\balpha\b|\bnfa\b|\bdyor\b|\blfg\b|🚀|💎", re.I)


def _remember(mint, tweets):
    """Merge the authors of one read into SEEN[mint]. Retweets credit the original author (raid waves aren't sources)."""
    try:
        with _LOCK:
            cur = SEEN.pop(mint, None) or {}
            for tw in tweets or []:
                o = tw.get("retweeted_tweet") or tw
                au = o.get("author") or {}
                a = au.get("userName") or au.get("id")
                ts = _ts(o.get("createdAt"))
                if not a or ts is None:
                    continue
                tpl = bool(TEMPLATE.search(str(o.get("text") or "")))
                old = cur.get(a)
                if old is None or ts < old[0]:
                    cur[a] = [ts, au.get("followers"), tpl if old is None or ts < old[0] else old[2]]
                elif old[1] is None and au.get("followers") is not None:
                    old[1] = au.get("followers")
            SEEN[mint] = cur
            while len(SEEN) > SEEN_MAX:
                SEEN.popitem(last=False)
    except Exception:
        log.exception("x source remember failed")


def sources_for(mint, t0, cap=25):
    """[[handle, minutes vs t0 (negative = before), followers, template], ...] oldest first, for the call book."""
    with _LOCK:
        cur = dict(SEEN.get(mint) or {})
    rows = sorted(cur.items(), key=lambda kv: kv[1][0])[:cap]
    return [[a, round((v[0] - t0) / 60, 1), v[1], bool(v[2])] for a, v in rows]



# SCAM LINKS (PINO Dec 11 14:31Z: X posts linked gmgncomactiv.top, pumq-live.pro, pumpfun-christmas-reward.onrender.com -
# wallet-drainer "check your reward" pages dressed as gmgn/pump.fun). Those were counted as NEWS links, which made the coin a
# "news coin" to the AI. A lookalike of a trading site or a reward/claim page is a scam promo, never news.
# Narrow on purpose (Grok #8 14:55Z: broad words like "solana-", "bonus", "jupiter" hit real sites): trading-site
# lookalikes plus reward/claim pages only.
_SCAM_BRANDS = ("gmgn", "pumpfun", "pump-fun", "pumq", "phantom-", "phantomwallet-", "raydium", "dexscreener", "dexscrener", "solscan",
                "bullx", "birdeye", "metamask", "rugcheck")
_SCAM_WORDS = ("reward", "airdrop", "giveaway", "checker", "eligib", "free-sol")


def scam_domain(dom):
    """True when a linked domain looks like a phishing/drainer page (brand lookalike or reward/claim page)."""
    d = str(dom or "").lower()
    if d in ("phantom.com", "phantom.app"):   # the real wallet site
        return False
    return bool(d) and (any(b in d for b in _SCAM_BRANDS) or any(w in d for w in _SCAM_WORDS))

def enabled():
    return bool(os.environ.get("TWITTERAPI_KEY"))


def _month():
    return time.strftime("%Y-%m", time.gmtime())


_STORE = {"db": None, "loaded": False, "day": None, "capped": None}


def set_store(db):
    """Persist the monthly spend in the desk DB (meta xread_spend), so a deploy doesn't reset the cap (Grok #8, 11:36Z)."""
    _STORE.update(db=db, loaded=False)


def _load():
    if _STORE["loaded"] or _STORE["db"] is None:
        return
    _STORE["loaded"] = True
    try:
        m = _STORE["db"].get_meta("xread_spend") or {}
        if m.get("month") == _month():
            # add, not max: reads charged before the store was set (early scan after a deploy) are not in the DB yet
            pre = _SPEND["tweets"] if _SPEND["month"] == m["month"] else 0
            _SPEND.update(month=m["month"], tweets=int(m.get("tweets") or 0) + pre)
            if pre:
                _STORE["db"].set_meta("xread_spend", dict(_SPEND))
    except Exception as e:
        log.info("xread spend load failed: %s", e)


def _budget_ok(cap_usd):
    with _LOCK:
        _load()
        if _SPEND["month"] != _month():
            _SPEND.update(month=_month(), tweets=0)
        ok = _SPEND["tweets"] * USD_PER_TWEET < cap_usd
        if not ok and _STORE["capped"] != _month():
            _STORE["capped"] = _month()
            log.warning("XREAD_SPEND cap reached: %s", json.dumps({"month": _month(), "usd": round(_SPEND["tweets"] * USD_PER_TWEET, 2),
                                                                  "cap_usd": cap_usd, "note": "x_growth is off until next month"}))
        return ok


def _charge(n):
    with _LOCK:
        _load()
        if _SPEND["month"] != _month():
            _SPEND.update(month=_month(), tweets=0)
        _SPEND["tweets"] += max(int(n), 1)
        day = time.strftime("%Y-%m-%d", time.gmtime())
        if _STORE["day"] != day:   # one burn-rate line a day
            _STORE["day"] = day
            log.info("XREAD_SPEND %s", json.dumps({"month": _SPEND["month"], "tweets": _SPEND["tweets"],
                                                  "usd": round(_SPEND["tweets"] * USD_PER_TWEET, 3)}))
        if _STORE["db"] is not None:
            try:
                _STORE["db"].set_meta("xread_spend", dict(_SPEND))
            except Exception as e:
                log.info("xread spend save failed: %s", e)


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
        # an EMPTY read is re-checked after cache_empty_s (default 2 min), not 10: STRKFUN Dec 9 read 0 posts at the 3:48 PM CT
        # buy while two CA posts were up since 3:30/3:37 PM (Grok #8 22:01Z) = a stale 0 from an earlier read / provider lag.
        ttl = float(c.get("cache_empty_s", 120)) if hit and not (hit[1] or {}).get("posts") else float(c.get("cache_s", 600))
        if hit and now - hit[0] < ttl:
            return hit[1]
    if fetch is None and not _budget_ok(float(c.get("monthly_usd", 50.0))):
        return None
    q = f"{mint} since_time:{int(since_ts)}" + (f" until_time:{int(until_ts)}" if until_ts else "")
    end = until_ts or now

    t_start = time.time()
    deadline = c.get("deadline_s")   # one overall budget for all pages (live buy path); None = per-page timeouts only

    def _left():
        return None if deadline is None else float(deadline) - (time.time() - t_start)

    def _get(cursor=None):
        if fetch is not None:
            return fetch(q) if cursor is None else fetch(q, cursor)
        to = float(c.get("timeout_s", 4.0))
        if _left() is not None:
            to = max(0.5, min(to, _left()))
        p_ = {"query": q, "queryType": "Latest", **({"cursor": cursor} if cursor else {})}
        req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(p_),
                                     headers={"X-API-Key": os.environ["TWITTERAPI_KEY"], "accept": "application/json"})
        with urllib.request.urlopen(req, timeout=to) as r:
            return json.load(r)
    try:
        d = _get()
        tweets = list((d or {}).get("tweets") or [])
        # Grok #8 (11:30Z, 11:33Z): an author whose earlier post was not read looks new, so "new" is only known when the
        # read reaches the query start (since_ts). Page to the end, capped (max_pages); growth_ok only if it got there.
        pages = 1
        while (d or {}).get("has_next_page") and (d or {}).get("next_cursor") and pages < int(c.get("max_pages", 5)):
            if _left() is not None and _left() < 0.5:   # out of time: the read stays incomplete (growth_ok false)
                break
            try:
                d2 = _get(d["next_cursor"])
            except Exception as e:   # keep (and bill) what was read; the read stays incomplete -> growth_ok false
                log.info("x read %s page %d failed: %s", mint[:8], pages + 1, getattr(e, "code", e))
                pages += 1
                break
            d = d2
            tweets += (d or {}).get("tweets") or []
            pages += 1
    except Exception as e:
        log.info("x read %s failed: %s", mint[:8], getattr(e, "code", e))
        return None
    _remember(mint, tweets)
    if fetch is None:
        _charge(max(len(tweets), pages))   # at least one unit per page requested
    window_covered = not (d or {}).get("has_next_page")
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
    # X HEAT (Grok #8 11:53Z, 557 desk trades, both halves): "hot" = >= 3 CA posts in the last 5 min and >= 50% of the
    # busiest 5 min before it (-$0.09/trade vs -$0.63 ordinary); "past_half_life" = peak 5 min had >= 4 posts and the last
    # 5 min < 25% of it (-$1.21/trade). Retweets excluded. SHADOW tag only: graded on Dec 10+ before any hold change.
    pts = sorted(x for x in (_ts(tw.get("createdAt")) for tw in tweets if not tw.get("retweeted_tweet")) if x is not None and x <= end)
    last5 = sum(1 for x in pts if x > end - 300)
    peak5 = 0
    for i, x in enumerate(pts):
        peak5 = max(peak5, sum(1 for y in pts[i:] if y < x + 300))
    heat = "hot" if last5 >= 3 and last5 >= 0.5 * peak5 else \
        "past_half_life" if peak5 >= 4 and last5 < 0.25 * peak5 else ("none" if not pts else "ordinary")
    if heat == "hot" and not window_covered:   # truncated newest-first read: the real peak may be older and bigger (Grok 11:55Z)
        heat = "hot_unverified"
    # STORY TEXT (Jack Dec 10 7:53 AM CT "find the sentiment and look at it on X ... what's funny ... the news of it"): the
    # newest original posts, one per author, so the AI can read the meme/narrative itself, not just counts.
    texts, seen_ = [], set()
    for tw in tweets:
        if tw.get("retweeted_tweet"):
            continue
        a = (tw.get("author") or {}).get("userName") or "?"
        t = " ".join(str(tw.get("text") or "").split())
        if not t or a in seen_:
            continue
        seen_.add(a)
        texts.append(f"@{a}: {t[:160]}")
        if len(texts) >= int(c.get("texts_max", 6)):
            break
    # NEWS TELL (Grok #8 14:31Z): links in the coin's posts to non-crypto domains (news, YouTube, TikTok, gov) = riding news.
    # whole-domain or dot-suffix match (Grok #8 14:35Z: a substring 't.co' dropped nypost.com, washingtonpost.com, reddit.com)
    skip_ = ("dexscreener.com", "pump.fun", "t.me", "x.com", "twitter.com", "birdeye.so", "solscan.io", "gmgn.ai",
             "photon-sol.tinyastro.io", "axiom.trade", "bullx.io", "jup.ag", "raydium.io", "t.co", "dextools.io",
             "geckoterminal.com", "coingecko.com", "telegram.org", "telegram.me", "coinmarketcap.com", "rugcheck.xyz",
             "linktr.ee", "pump.fun", "solana.com", "phantom.app", "bonk.fun", "letsbonk.fun")
    news, scam = set(), set()
    for tw in tweets:
        for u in ((tw.get("entities") or {}).get("urls") or []):
            url = str(u.get("expanded_url") or u.get("url") or "").lower()
            dom = url.split("//", 1)[-1].split("/", 1)[0].removeprefix("www.")
            if dom and not any(dom == k or dom.endswith("." + k) for k in skip_):
                (scam if scam_domain(dom) else news).add(dom)
    first_ts = min(first.values()) if first else None
    out = {"texts": texts, "news_domains": sorted(news)[:5], "scam_domains": sorted(scam)[:5],
           "first_post_min_ago": round((end - first_ts) / 60, 1) if first_ts else None, "heat": heat, "heat_complete": bool(window_covered), "last5": last5, "peak5": peak5, "authors": len(handles), "posts": len(tweets), "more": bool(d.get("has_next_page")), "sample": handles[:8],
           "new_10m": new10, "retweets": sum(1 for tw in tweets if tw.get("retweeted_tweet")), "rt_origs": len(orig - {None}), "growth_ok": bool(window_covered), "pages": pages}
    with _LOCK:
        _CACHE[mint] = (now, out)
    return out
