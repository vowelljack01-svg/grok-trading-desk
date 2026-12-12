"""X LEARNING LOOP (Jack Dec 11 9:28 PM CT: "You should be looking at X, all over X, at top crypto influencers and traders,
and learning all this stuff and building a database of ideas and thought processes. That's the point of the brain. You
need to be growing the brain every day.")

Once a day (cfg xlearn.hour_utc, default 11 = 5 AM CT) the bot:
  1. reads recent posts from the accounts it follows: the curated list (desk/x_learn_accounts.json), the X source board's
     best accounts (desk/xsources.py), and accounts it discovered on earlier days;
  2. searches X for high-engagement trader talk (entries, exits, rugs, narratives, lessons) to find new accounts and posts;
  3. asks Claude Haiku to pull out the IDEAS: the claim, the trader's reasoning, a testable rule in our data terms, what
     data it needs, and the source posts. It also returns today's meta/narrative read and a one-line "what I learned";
  4. stores the ideas (state key x_ideas, status "new") with dedupe against earlier idea titles, and logs XLEARN_IDEA
     lines plus XLEARN_DONE. GET /api/ideas serves them.
Ideas are never used to trade as they come in. A daily Claude task copies new ideas into docs/IDEAS.md, sends the
testable ones to the research loop (docs/EXPERIMENTS.md) and has them graded on both halves; only ideas marked PROVEN in
docs/IDEAS.md reach the AI trader's context (proven_block()).
The first run happens ~5 min after the first deploy, then daily. Spend: X reads go through the xread monthly cap
(~$0.15 per 1k posts, ~1-2k posts/day = ~$0.15-0.30/day); one Haiku call per day (a few cents).
"""
import calendar
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("desk.xlearn")

HERE = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS_PATH = os.path.join(HERE, "x_learn_accounts.json")
IDEAS_DOC = os.path.join(os.path.dirname(HERE), "docs", "IDEAS.md")

DEFAULTS = {"on": True, "hour_utc": 11, "lookback_h": 26, "accounts_max": 80, "discover_keep": 80, "min_faves": 50,
            "model": "claude-haiku-5-5", "max_tokens": 6000, "in_usd_per_m": 1.0, "out_usd_per_m": 5.0,
            "posts_per_call": 120, "store_max": 2000,
            "queries": [
                '(pumpfun OR "pump.fun" OR memecoin OR memecoins OR trenches) (entry OR entries OR exit OR "take profit" OR '
                'initials OR lesson OR lessons OR rule OR rules OR strategy OR "how i") lang:en -filter:replies',
                '(memecoin OR memecoins OR "meme coin" OR solana) (narrative OR meta OR rotation OR "next run" OR cabal OR '
                'bundle OR rug) lang:en -filter:replies',
                '(trenches OR memecoin OR pumpfun) ("i bought" OR "my entry" OR "sold at" OR "the setup" OR "what i look for" '
                'OR checklist) lang:en -filter:replies']}

TOPICS = ["coin_pick", "meme_quality", "early_signal", "entry", "exit", "rug_tell", "sizing", "meta", "mindset", "other"]
IDEA_SCHEMA = {"type": "object", "properties": {
    "ideas": {"type": "array", "items": {"type": "object", "properties": {
        "title": {"type": "string", "description": "the idea in under 12 words"},
        "claim": {"type": "string", "description": "what the trader says works or fails, in one plain sentence"},
        "reasoning": {"type": "string", "description": "their thought process: why they think it works, one or two sentences"},
        "testable_rule": {"type": "string", "description": "a rule we could grade on our data (pump.fun trades with wallet/side/SOL/"
                          "time, holders, dev, curve SOL, mcap, X post counts/authors, price candles), or 'not testable'"},
        "data": {"type": "string", "enum": ["have", "lack", "not_testable"]},
        "topic": {"type": "string", "enum": TOPICS},
        "handles": {"type": "array", "items": {"type": "string"}},
        "post_ids": {"type": "array", "items": {"type": "string"}},
        "strength": {"type": "integer", "description": "1-5: how specific and credible (5 = concrete numbers, shown trades, "
                     "several independent traders agree; 1 = vague or a shill)"}},
        "required": ["title", "claim", "reasoning", "testable_rule", "data", "topic", "handles", "post_ids", "strength"],
        "additionalProperties": False}},
    "meta_today": {"type": "string", "description": "what coin types / narratives traders say are running or rotating now, one line"},
    "learned": {"type": "string", "description": "one plain line: the most useful new thing learned today"},
    "accounts_worth_following": {"type": "array", "items": {"type": "string"},
                                 "description": "handles that posted real, specific trading thinking (not shills)"}},
    "required": ["ideas", "meta_today", "learned", "accounts_worth_following"], "additionalProperties": False}

SYSTEM = ("You study what experienced Solana / pump.fun meme-coin traders write on X, for a paper-trading bot that buys "
          "young pump.fun coins. Pull out only real trading IDEAS and THOUGHT PROCESSES: how they pick coins, judge a meme, "
          "spot early signals, time entries, size, exit, and read rugs, bundles, devs and narratives. Ignore shills, "
          "'CA: ... 100x' calls, giveaways, engagement bait and price brags without reasoning. Merge the same idea from "
          "several posts into one idea and list all their handles (agreement across traders makes an idea stronger). "
          "Skip ideas already in KNOWN unless the posts add something new (then title it as a refinement). Be concrete: "
          "keep numbers, times and thresholds the traders give. Write plain English.")


def cfg_of(desk):
    c = dict(DEFAULTS)
    c.update((getattr(desk, "cfg", None) or {}).get("xlearn") or {})
    return c


def _accounts_file():
    try:
        with open(ACCOUNTS_PATH) as f:
            return [str(r.get("handle") if isinstance(r, dict) else r).lstrip("@") for r in json.load(f) if r]
    except Exception:
        return []


def _search(q, cursor=None, timeout=8.0):
    from . import xread
    p = {"query": q, "queryType": "Top" if "min_faves" in q else "Latest", **({"cursor": cursor} if cursor else {})}
    req = urllib.request.Request(xread.URL + "?" + urllib.parse.urlencode(p),
                                 headers={"X-API-Key": os.environ["TWITTERAPI_KEY"], "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    xread._charge(max(1, len(d.get("tweets") or [])))
    return d


def _post(tw):
    au = tw.get("author") or {}
    t = " ".join(str(tw.get("text") or "").split())
    return {"id": str(tw.get("id") or ""), "handle": au.get("userName") or "?", "followers": au.get("followers"),
            "likes": tw.get("likeCount") or 0, "text": t}


CA_ONLY = re.compile(r"^\W*(ca\s*[:=]?\s*)?[1-9A-HJ-NP-Za-km-z]{32,44}\W*$", re.I)
# PROMO (Grok #8 03:34Z: top search authors were mostly promo): multiplier boasts, "bot turned $75 into", TG/referral links
PROMO = re.compile(r"\b\d{1,4}(\.\d)?\s?x\b.{0,25}\b(call|calls|up|from)\b|\bfrom my call|turned \$?\d+ into|t\.me/|"
                   r"\bref(erral)?\b.{0,20}(link|code)|use my (link|code)|join (my|our) (tg|telegram|discord)|\bairdrop\b|giveaway",
                   re.I)


def keep_post(p):
    t = p.get("text") or ""
    return len(t) >= 80 and not CA_ONLY.match(t) and t.count("$") <= 6 and not PROMO.search(t)


def gather(desk, now=None, search=None, pages=2):
    """Posts from followed accounts + discovery searches in the lookback window. Returns (posts, followed list)."""
    from . import xread
    c = cfg_of(desk)
    now = now or time.time()
    since = int(now - float(c["lookback_h"]) * 3600)
    search = search or _search
    st = desk.db.get_meta("xlearn") or {}
    follow = []
    for h in _accounts_file() + list(st.get("discovered") or []) + _board_handles(desk):
        if h and h.lower() not in {x.lower() for x in follow}:
            follow.append(h)
    follow = follow[: int(c["accounts_max"])]
    posts, seen = [], set()

    def add(d):
        for tw in (d or {}).get("tweets") or []:
            if tw.get("retweeted_tweet"):
                continue
            p = _post(tw)
            if p["id"] and p["id"] not in seen and keep_post(p):
                seen.add(p["id"])
                posts.append(p)
    for i in range(0, len(follow), 8):   # one search per 8 accounts: (from:a OR from:b ...)
        if not xread._budget_ok(float(((desk.cfg or {}).get("xread") or {}).get("monthly_usd", 50.0))):
            break
        grp = " OR ".join(f"from:{h}" for h in follow[i:i + 8])
        try:
            add(search(f"({grp}) since_time:{since} -filter:replies"))
        except Exception as e:
            log.info("xlearn follow read failed: %s", getattr(e, "code", e))
        time.sleep(0.3)
    for q in c["queries"]:
        cur = None
        for _ in range(pages):
            try:
                d = search(f"{q} min_faves:{int(c['min_faves'])} since_time:{since}", cur)
            except Exception as e:
                log.info("xlearn discover failed: %s", getattr(e, "code", e))
                break
            add(d)
            cur = d.get("next_cursor") if d.get("has_next_page") else None
            if not cur:
                break
            time.sleep(0.3)
    posts.sort(key=lambda p: -int(p.get("likes") or 0))
    return posts, follow


def _board_handles(desk, n=20):
    try:
        from . import xsources
        bd = xsources.board(desk.db, days=7, min_n=3, top=n)
        good = [r["handle"] for r in bd.get("top") or [] if (r.get("lift") or 0) > 1.2 and (r.get("template_share") or 0) < 0.5]
        return list(bd.get("proven") or []) + good
    except Exception:
        return []


def _norm(s):
    return " ".join(re.findall(r"[a-z0-9]+", str(s).lower()))


def extract(desk, posts, known, call=None):
    c = cfg_of(desk)
    chunk = posts[: int(c["posts_per_call"])]
    if not chunk:
        return None
    lines = [f"[{p['id']}] @{p['handle']} ({p.get('followers') or '?'} followers, {p.get('likes')} likes): {p['text'][:420]}"
             for p in chunk]
    msg = ("KNOWN (ideas we already have, titles):\n" + "\n".join(f"- {k}" for k in known[-80:]) +
           "\n\nPOSTS (last day):\n" + "\n".join(lines))
    if call is not None:
        return call(msg)
    import anthropic
    cl = anthropic.Anthropic(timeout=60.0, max_retries=1)
    r = cl.messages.create(model=c["model"], max_tokens=int(c["max_tokens"]), system=SYSTEM,
                           output_config={"format": {"type": "json_schema", "schema": IDEA_SCHEMA}},
                           messages=[{"role": "user", "content": msg}])
    u = r.usage
    usd = (getattr(u, "input_tokens", 0) * float(c["in_usd_per_m"]) + getattr(u, "output_tokens", 0) * float(c["out_usd_per_m"])) / 1e6
    if r.stop_reason == "refusal":
        return None
    out = json.loads(next((b.text for b in r.content if b.type == "text"), "{}"))
    out["_usd"] = round(usd, 4)
    return out


def run(desk, now=None, search=None, call=None):
    c = cfg_of(desk)
    now = now or time.time()
    st = desk.db.get_meta("xlearn") or {}
    ideas = list(st.get("ideas") or [])
    posts, follow = gather(desk, now=now, search=search)
    known = [i.get("title") for i in ideas]
    res = extract(desk, posts, known, call=call) or {"ideas": [], "meta_today": "", "learned": "", "accounts_worth_following": []}
    seen_t = {_norm(t) for t in known}
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    new = []
    for k, i in enumerate(res.get("ideas") or []):
        if _norm(i.get("title")) in seen_t:
            continue
        seen_t.add(_norm(i.get("title")))
        i = dict(i, id=f"X{day.replace('-', '')}-{k + 1}", date=day, status="new")
        new.append(i)
        log.info("XLEARN_IDEA %s", json.dumps(i, default=str))
    ideas = (ideas + new)[-int(c["store_max"]):]
    disc = list(st.get("discovered") or [])
    for h in res.get("accounts_worth_following") or []:
        h = str(h).lstrip("@")
        if h and h.lower() not in {x.lower() for x in disc}:
            disc.append(h)
    disc = disc[-int(c["discover_keep"]):]
    days = list(st.get("days") or [])
    days.append({"date": day, "posts": len(posts), "followed": len(follow), "new_ideas": len(new),
                 "meta": res.get("meta_today"), "learned": res.get("learned"), "usd": res.get("_usd")})
    st.update(ideas=ideas, discovered=disc, days=days[-60:], last_run=now)
    desk.db.set_meta("xlearn", st)
    log.info("XLEARN_DONE %s", json.dumps(days[-1], default=str))
    return days[-1]


def api(desk, since=None, status=None, limit=300):
    st = desk.db.get_meta("xlearn") or {}
    ideas = [i for i in st.get("ideas") or [] if (not since or i.get("date", "") >= since) and (not status or i.get("status") == status)]
    return {"ideas": ideas[-limit:], "days": (st.get("days") or [])[-14:], "discovered": st.get("discovered") or [],
            "followed_file": _accounts_file()}


def proven_block(path=None, cap=15):
    """Lines under '## PROVEN' in docs/IDEAS.md (graded on both halves) for the AI trader's context; '' when none."""
    try:
        with open(path or IDEAS_DOC) as f:
            txt = f.read()
    except Exception:
        return ""
    m = re.search(r"^## PROVEN[^\n]*\n(.*?)(?=^## |\Z)", txt, re.S | re.M)
    if not m:
        return ""
    lines = [ln.strip()[2:].strip() for ln in m.group(1).splitlines() if ln.strip().startswith("- ")][:cap]
    return ("\nOUTSIDE IDEAS THAT HELD ON OUR DATA (from traders on X, graded on both halves). They can only add score, size or "
            "hold time; a warning one can only shrink size or shorten the hold. None is ever a reason to skip, and no X talk is "
            "never a minus:\n" +
            "\n".join(f"- {x}" for x in lines)) if lines else ""


def is_due(last_run, now, hour_utc=11):
    """Due once per day at hour_utc. Keyed on the latest hour_utc mark, not the UTC date: a boot run at 03:46Z used to
    use up that day's 11Z read (Dec 12, so the 36 followed accounts were never read that day)."""
    if not last_run:
        return True
    g = time.gmtime(now)
    mark = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, int(hour_utc), 0, 0))
    if now < mark:
        mark -= 86400
    return float(last_run) < mark


def start(desk):
    c = cfg_of(desk)
    if not c.get("on"):
        return None

    def loop():
        time.sleep(300)
        while True:
            try:
                st = desk.db.get_meta("xlearn") or {}
                now = time.time()
                due = is_due(st.get("last_run"), now, int(c["hour_utc"]))
                from . import xread
                if due and xread.enabled() and os.environ.get("ANTHROPIC_API_KEY"):
                    run(desk)
            except Exception as e:
                log.warning("xlearn failed: %s", e)
            time.sleep(900)
    th = threading.Thread(target=loop, name="xlearn", daemon=True)
    th.start()
    return th
