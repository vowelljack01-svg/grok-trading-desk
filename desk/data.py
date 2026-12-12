"""Market data: free, keyless public sources only (DexScreener, GeckoTerminal, RugCheck).

Every host has its own client-side rate limiter so the service stays inside the free tiers:
  DexScreener  ~300 req/min on pair/token endpoints, ~60/min on profiles/boosts -> we pace at <=150/min
  GeckoTerminal ~30 req/min                                                       -> we pace at <=24/min
  RugCheck      undocumented free tier                                            -> we pace at <=20/min, and cache 10 min
"""
import json, threading, time, urllib.error, urllib.parse, urllib.request

UA = "grok-trading-desk-paper/2.0"
CURVE_DEX = {"pumpfun"}
GRAD_DEX = {"pumpswap", "raydium", "meteora", "orca", "raydium-cp", "fluxbeam"}
DEX = "https://api.dexscreener.com"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana"
RUGCHECK = "https://api.rugcheck.xyz/v1/tokens"


class RateLimiter:
    def __init__(self, min_interval_s):
        self.min_interval = min_interval_s
        self.base_interval = min_interval_s
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self):
        with self.lock:
            t = time.monotonic()
            if t < self.next_at:
                time.sleep(self.next_at - t)
            self.next_at = max(t, self.next_at) + self.min_interval

    def penalize(self):
        """Got a 429: slow this host down (up to 4x) and pause briefly."""
        with self.lock:
            self.min_interval = min(self.min_interval * 1.5, self.base_interval * 4)
            self.next_at = max(self.next_at, time.monotonic() + 10)

    def relax(self):
        with self.lock:
            self.min_interval = max(self.base_interval, self.min_interval * 0.95)


LIMITS = {"api.dexscreener.com": RateLimiter(0.4), "api.geckoterminal.com": RateLimiter(3.0), "api.rugcheck.xyz": RateLimiter(3.0)}
STATS = {"calls": {}, "errors": {}, "last_ok": {}, "rate_limited": {}, "stale_served": {}}

# DexScreener limits are per client IP and per endpoint group: ~60 req/min shared by the profile/boost/CTO lists,
# ~300 req/min shared by search + token/pair lookups. Railway egress IPs can be shared with other tenants, so we
# stay well under both, back off hard on 429, and serve the last good response instead of failing.
DEX_LIST_TTL_S = 240        # profile/boost/CTO lists change slowly
DEX_BACKOFF_BASE_S = 30     # first 429 -> pause this endpoint group 30s, then 60s, 120s (cap)
DEX_BACKOFF_MAX_S = 120
DEX_STALE_MAX_S = 900       # serve a cached response for up to 15 min while the group is backed off / failing

_RESP_CACHE = {}            # url -> (fetched_at, payload)
_RESP_LOCK = threading.Lock()
_BACKOFF = {}               # group -> {"until": ts, "strikes": n, "since": ts, "count": n}


def dex_group(url):
    """Rate-limit group for a DexScreener URL: 'dex-lists' (60/min) or 'dex-data' (300/min)."""
    path = urllib.parse.urlparse(url).path
    if any(k in path for k in ("token-profiles", "token-boosts", "community-takeovers", "/orders/", "/ads/")):
        return "dex-lists"
    return "dex-data"


def _group_of(url):
    host = urllib.parse.urlparse(url).netloc
    return dex_group(url) if host == "api.dexscreener.com" else host


# ---- request priority (DexScreener 'dex-data' group): open-position marks first.
# A client-side token bucket keeps total DexScreener data calls well under the published ~300/min, and keeps a reserve
# that only the mark loop may spend; after a 429 back-off ends, marks get the first calls (others wait a little longer).
_PRIO = threading.local()
DEX_BUCKET = {"cap": 40.0, "rate": 100.0 / 60, "tokens": 40.0, "at": time.monotonic(), "reserve": 15.0,
              "low_wait_s": 1.0, "low_after_backoff_s": 15.0}
_BUCKET_LOCK = threading.Lock()
STATS.setdefault("budget_denied", 0)


class priority:
    """with data.priority("mark"): ... -> requests in this thread are open-position marks (top priority)."""
    def __init__(self, level):
        self.level = level

    def __enter__(self):
        self.prev = getattr(_PRIO, "level", None)
        _PRIO.level = self.level

    def __exit__(self, *a):
        _PRIO.level = self.prev


def is_mark():
    return getattr(_PRIO, "level", None) == "mark"


def _take_dex_token(url):
    """Spend one bucket token for a dex-data call; low-priority calls keep the reserve for marks. Raises a 429-style
    error (no network call made) when a low-priority call can't get a token within low_wait_s."""
    b = DEX_BUCKET
    deadline = time.monotonic() + (0 if is_mark() else b["low_wait_s"])
    while True:
        with _BUCKET_LOCK:
            t = time.monotonic()
            b["tokens"] = min(b["cap"], b["tokens"] + (t - b["at"]) * b["rate"])
            b["at"] = t
            floor = 1.0 if is_mark() else 1.0 + b["reserve"]
            ended = _BACKOFF_ENDED.get("dex-data", 0)
            if not is_mark() and time.time() - ended < b["low_after_backoff_s"]:
                floor = 1e9            # just out of a back-off: marks go first
            if b["tokens"] >= floor:
                b["tokens"] -= 1
                return
        if time.monotonic() >= deadline:
            STATS["budget_denied"] += 1
            raise urllib.error.HTTPError(url, 429, "Too Many Requests (budget reserved for marks)", None, None)
        time.sleep(0.25)


_BACKOFF_ENDED = {}


def is_rate_limited(e):
    return isinstance(e, urllib.error.HTTPError) and e.code == 429


def backoff_state(group):
    b = _BACKOFF.get(group)
    if not b:
        return None
    return {"active": time.time() < b["until"], "remaining_s": max(0, round(b["until"] - time.time())),
            "since": b["since"], "count": b["count"]}


def _cached_response(url, max_age):
    with _RESP_LOCK:
        hit = _RESP_CACHE.get(url)
    if hit and time.time() - hit[0] <= max_age:
        return hit
    return None


def get_json(url, headers=None, timeout=12, ttl=0, stale_ok=True):
    """GET JSON with optional caching (ttl), 429 back-off per endpoint group and stale-while-failing fallback."""
    group = _group_of(url)
    if not ttl and group == "dex-lists":
        ttl = DEX_LIST_TTL_S      # shared by the pump.fun discovery and the revival discovery
    if ttl:
        hit = _cached_response(url, ttl)
        if hit:
            return hit[1]
    b = _BACKOFF.get(group)
    if b and time.time() >= b["until"] and not b.get("ended_noted"):
        _BACKOFF_ENDED[group] = time.time()
        b["ended_noted"] = True
    if b and time.time() < b["until"]:
        hit = _cached_response(url, DEX_STALE_MAX_S) if stale_ok else None
        if hit:
            STATS["stale_served"][group] = STATS["stale_served"].get(group, 0) + 1
            return hit[1]
        raise urllib.error.HTTPError(url, 429, "Too Many Requests (backing off)", None, None)
    host = urllib.parse.urlparse(url).netloc
    if group == "dex-data":
        _take_dex_token(url)
    lim = LIMITS.get(host)
    if lim:
        lim.wait()
    h = {"User-Agent": UA, "accept": "application/json"}
    if host == "api.geckoterminal.com":
        h["accept"] = "application/json;version=20230302"
    h.update(headers or {})
    STATS["calls"][host] = STATS["calls"].get(host, 0) + 1
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
            out = json.load(r)
        STATS["last_ok"][host] = time.time()
        with _RESP_LOCK:
            _RESP_CACHE[url] = (time.time(), out)
            if len(_RESP_CACHE) > 500:
                for k in sorted(_RESP_CACHE, key=lambda k: _RESP_CACHE[k][0])[:100]:
                    _RESP_CACHE.pop(k, None)
        if b:
            _BACKOFF.pop(group, None)
        return out
    except urllib.error.HTTPError as e:
        STATS["errors"][host] = STATS["errors"].get(host, 0) + 1
        if e.code == 429:
            STATS["rate_limited"][group] = STATS["rate_limited"].get(group, 0) + 1
            prev = _BACKOFF.get(group) or {"strikes": 0, "since": time.time(), "count": 0}
            strikes = prev["strikes"] + 1
            _BACKOFF[group] = {"until": time.time() + min(DEX_BACKOFF_BASE_S * 2 ** (strikes - 1), DEX_BACKOFF_MAX_S),
                               "strikes": strikes, "since": prev["since"], "count": prev["count"] + 1}
            hit = _cached_response(url, DEX_STALE_MAX_S) if stale_ok else None
            if hit:
                STATS["stale_served"][group] = STATS["stale_served"].get(group, 0) + 1
                return hit[1]
        raise
    except Exception:
        STATS["errors"][host] = STATS["errors"].get(host, 0) + 1
        hit = _cached_response(url, DEX_STALE_MAX_S) if stale_ok else None
        if hit:
            return hit[1]
        raise


def _f(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def origin_evidence(mint, pairs):
    why = []
    if mint.endswith("pump"):
        why.append("mint suffix 'pump'")
    if any(p.get("dexId") == "pumpfun" for p in pairs):
        why.append("dexId=pumpfun (bonding curve)")
    if any(p.get("dexId") == "pumpswap" for p in pairs):
        why.append("dexId=pumpswap (pump.fun AMM)")
    return why


# Mints allowed to build without pump.fun origin evidence (revival strategy: older non-pump memecoins).
ANY_ORIGIN_MINTS = set()


def allow_any_origin(mint):
    if mint:
        ANY_ORIGIN_MINTS.add(mint)


def build_token(mint, pairs, now_ms=None):
    """Normalise DexScreener pairs of one mint into a token record with a stage tag."""
    now_ms = now_ms or time.time() * 1000
    pairs = [p for p in pairs if p.get("chainId") == "solana" and (p.get("baseToken") or {}).get("address") == mint]
    if not pairs:
        return None
    ev = origin_evidence(mint, pairs)
    relaxed = not ev and mint in ANY_ORIGIN_MINTS
    if not ev and not relaxed:
        return None
    if relaxed:
        ev = ["non-pump (revival universe)"]
    liq = lambda p: _f((p.get("liquidity") or {}).get("usd"), 0)
    grad = [p for p in pairs if p.get("dexId") in GRAD_DEX and liq(p) >= 1000]
    curve = [p for p in pairs if p.get("dexId") in CURVE_DEX]
    if grad:
        stage, best = "graduated", max(grad, key=liq)
    elif curve:
        stage, best = "bonding_curve", max(curve, key=lambda p: p.get("pairCreatedAt") or 0)
    elif relaxed and max(map(liq, pairs)) >= 1000:
        stage, best = "graduated", max(pairs, key=liq)   # other Solana AMM (revival universe only)
    else:
        return None
    # PUMPSWAP POOL FOR THE TAPE (Dec 11 audit, Jack "more trades"): the best pool can be a bigger Raydium/Meteora pool added
    # after graduation; the pump.fun stream only sees PumpSwap swaps, so mapping the best pair left these coins with "no live
    # tape" forever (SHRINCS, POF, CallPool: 191 rug-screen blocks in 40 min). The SOL-quoted PumpSwap pair is kept for the
    # stream's pool -> mint map; marks and quotes still come from the best pair.
    ps = [p for p in pairs if p.get("dexId") == "pumpswap" and (p.get("quoteToken") or {}).get("symbol") == "SOL"]
    ps_pair = max(ps, key=liq).get("pairAddress") if ps else None
    pc = lambda k: _f((best.get("priceChange") or {}).get(k))
    vol = lambda k: _f((best.get("volume") or {}).get(k), 0.0)
    tx = lambda w, s: int(((best.get("txns") or {}).get(w) or {}).get(s, 0) or 0)
    return {
        "mint": mint, "symbol": (best["baseToken"].get("symbol") or "?")[:12], "name": (best["baseToken"].get("name") or "?")[:30],
        "stage": stage, "dex": best.get("dexId"), "pair": best.get("pairAddress"), "pumpswap_pair": ps_pair,
        "quote_mint": (best.get("quoteToken") or {}).get("address"), "quote_sym": (best.get("quoteToken") or {}).get("symbol"),
        "url": best.get("url") or f"https://dexscreener.com/solana/{best.get('pairAddress')}",
        "origin": ev, "price_usd": _f(best.get("priceUsd")), "mcap": _f(best.get("marketCap")) or _f(best.get("fdv")),
        "liq_usd": _f((best.get("liquidity") or {}).get("usd")),
        "vol_5m": vol("m5"), "vol_1h": vol("h1"), "vol_24h": vol("h24"),
        "chg_5m": pc("m5"), "chg_1h": pc("h1"), "chg_24h": pc("h24"),
        "buys_5m": tx("m5", "buys"), "sells_5m": tx("m5", "sells"), "buys_1h": tx("h1", "buys"), "sells_1h": tx("h1", "sells"),
        "pair_age_min": (now_ms - best["pairCreatedAt"]) / 60000 if best.get("pairCreatedAt") else None,
        # social/meme signals already in the pair payload (no extra API call)
        "socials": len((best.get("info") or {}).get("socials") or []),
        "website": bool((best.get("info") or {}).get("websites")),
        "boosts": int(((best.get("boosts") or {}).get("active")) or 0),
        # DEX PAID: the pair's 'info' block (image/header/links) only exists once someone paid for the DexScreener profile
        "image_url": (best.get("info") or {}).get("imageUrl"),   # paid-profile picture (meme read fallback)
        "dex_paid": bool((best.get("info") or {}).get("imageUrl") or (best.get("info") or {}).get("header")
                         or (best.get("info") or {}).get("socials") or (best.get("info") or {}).get("websites")),
    }


PAIR_TTL_S = 3.0            # reuse raw pairs fetched this recently (marks every 4s, scans, revival, analyst/risk re-checks)
PAIR_STALE_MAX_S = 120.0    # if DexScreener fails, reuse pairs up to 2 min old rather than losing the price
_PAIR_CACHE = {}            # mint -> (fetched_at, [pairs])


def token_pairs(mints, ttl=PAIR_TTL_S):
    """Raw DexScreener pairs per mint, batched <=30 mints/call, cached per mint. {mint: [pairs]}.
    Raises only if a batch fails and no cached pairs exist for its mints."""
    out, mints = {}, list(dict.fromkeys(m for m in mints if m))
    now = time.time()
    todo = []
    for m in mints:
        hit = _PAIR_CACHE.get(m)
        if hit and now - hit[0] < ttl:
            out[m] = hit[1]
        else:
            todo.append(m)
    err = None
    for i in range(0, len(todo), 30):
        chunk = todo[i:i + 30]
        try:
            data = get_json(f"{DEX}/tokens/v1/solana/" + ",".join(chunk), stale_ok=False)
        except Exception as e:
            err = e
            miss = []
            for m in chunk:
                hit = _PAIR_CACHE.get(m)
                if hit and time.time() - hit[0] <= PAIR_STALE_MAX_S:
                    out[m] = hit[1]
                else:
                    miss.append(m)
            # GECKO FALLBACK (Dec 9 2:17 PM CT: DexScreener timed out for 45+ min, 0 coins priced, the AI got no calls)
            gp = gecko_pairs(miss) if miss and not is_mark() else {}
            if gp:
                STATS["gecko_fallback"] = STATS.get("gecko_fallback", 0) + len(gp)
                t = time.time()
                for m, ps in gp.items():
                    out[m] = ps
                    _PAIR_CACHE[m] = (t, ps)
            continue
        by = {}
        for p in data if isinstance(data, list) else []:
            by.setdefault((p.get("baseToken") or {}).get("address"), []).append(p)
        t = time.time()
        for m in chunk:
            out[m] = by.get(m, [])
            _PAIR_CACHE[m] = (t, out[m])
    if err is not None and not out:
        raise err
    if len(_PAIR_CACHE) > 3000:
        for k in sorted(_PAIR_CACHE, key=lambda k: _PAIR_CACHE[k][0])[:1000]:
            _PAIR_CACHE.pop(k, None)
    return out


PIPELINE_PAIR_TTL_S = 15.0  # scan/pipeline/waitlist re-checks reuse pairs this fresh (the scan's own batch lookup)


def lookup(mints, ttl=None):
    """DexScreener batch lookup (<=30 mints/call). {mint: token}. Raises on total failure.
    Marks (data.priority("mark")) use the short pair cache; everything else reuses pairs up to PIPELINE_PAIR_TTL_S old."""
    out = {}
    now = time.time() * 1000
    if ttl is None:
        ttl = PAIR_TTL_S if is_mark() else PIPELINE_PAIR_TTL_S
    for m, pairs in token_pairs(mints, ttl=ttl).items():
        t = build_token(m, pairs, now)
        if t:
            out[m] = t
    return out


_GECKO_DEX = {"pump-fun": "pumpfun", "pumpswap": "pumpswap", "raydium": "raydium", "raydium-clmm": "raydium",
              "raydium-cp": "raydium-cp", "meteora": "meteora", "meteora-damm-v2": "meteora", "meteora-dbc": "meteora",
              "orca": "orca", "fluxbeam": "fluxbeam"}


def _gecko_pair(mint, pool, tok_attr=None):
    """One GeckoTerminal pool as a DexScreener-shaped pair (only the fields build_token reads)."""
    a = pool.get("attributes") or {}
    rel = pool.get("relationships") or {}
    dex = ((rel.get("dex") or {}).get("data") or {}).get("id") or ""
    tx = a.get("transactions") or {}
    created = a.get("pool_created_at")
    try:
        import datetime as _dt
        created_ms = _dt.datetime.fromisoformat(str(created).replace("Z", "+00:00")).timestamp() * 1000 if created else None
    except Exception:
        created_ms = None
    ta = tok_attr or {}
    return {"chainId": "solana", "dexId": _GECKO_DEX.get(dex, dex), "pairAddress": a.get("address"),
            "url": f"https://www.geckoterminal.com/solana/pools/{a.get('address')}",
            "baseToken": {"address": mint, "symbol": ta.get("symbol") or (a.get("name") or "?").split(" / ")[0],
                          "name": ta.get("name") or a.get("name")},
            "priceUsd": a.get("base_token_price_usd"), "marketCap": a.get("market_cap_usd"), "fdv": a.get("fdv_usd"),
            "liquidity": {"usd": _f(a.get("reserve_in_usd"))},
            "volume": {k: _f((a.get("volume_usd") or {}).get(g), 0.0) for k, g in (("m5", "m5"), ("h1", "h1"), ("h24", "h24"))},
            "priceChange": {k: _f((a.get("price_change_percentage") or {}).get(k)) for k in ("m5", "h1", "h24")},
            "txns": {k: {"buys": (tx.get(k) or {}).get("buys", 0), "sells": (tx.get(k) or {}).get("sells", 0)} for k in ("m5", "h1")},
            "pairCreatedAt": created_ms, "source": "gecko",
            "quoteToken": {"address": (((rel.get("quote_token") or {}).get("data") or {}).get("id") or "").replace("solana_", "") or None}}


def gecko_pairs(mints):
    """Fallback pairs from GeckoTerminal tokens/multi + top pools when DexScreener fails. {mint: [pairs]}.
    One call per 30 mints, at most 3 calls (Gecko free tier ~30 req/min, shared with candles and discovery)."""
    out = {}
    mints = list(dict.fromkeys(m for m in mints if m))[:90]
    for i in range(0, len(mints), 30):
        chunk = mints[i:i + 30]
        try:
            d = get_json(f"{GECKO}/tokens/multi/" + ",".join(chunk) + "?include=top_pools", timeout=10)
        except Exception:
            break
        pools = {p.get("id"): p for p in (d or {}).get("included") or [] if p.get("type") == "pool"}
        for t in (d or {}).get("data") or []:
            ta = t.get("attributes") or {}
            m = ta.get("address")
            ids = [x.get("id") for x in (((t.get("relationships") or {}).get("top_pools") or {}).get("data") or [])]
            ps = [_gecko_pair(m, pools[x], ta) for x in ids if x in pools]
            if m and ps:
                out[m] = ps
    return out


def gecko_prices(mints):
    """Fallback prices from GeckoTerminal simple token price (one call, up to 30 mints). {mint: price}."""
    mints = list(dict.fromkeys(m for m in mints if m))[:30]
    if not mints:
        return {}
    try:
        d = get_json(f"{GECKO.replace('/networks/solana', '')}/simple/networks/solana/token_price/" + ",".join(mints))
        tp = ((d or {}).get("data") or {}).get("attributes", {}).get("token_prices") or {}
        return {m: _f(tp.get(m)) for m in mints if _f(tp.get(m))}
    except Exception:
        return {}


def _pumpish(m, dexid=None):
    return bool(m) and (m.endswith("pump") or dexid in ("pumpfun", "pumpswap"))


QUOTE_MINTS = {"So11111111111111111111111111111111111111112", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
               "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}


def _wanted(ucfg, m, dexid=None):
    """WIDER UNIVERSE (Jack Dec 9 6:18 PM CT "trade way more", "need more good calls"): with universe.pump_only false,
    any Solana token (Raydium, Meteora, LaunchLab, older pairs) is a candidate, not only pump.fun ones. Quote tokens skipped."""
    if not m or m in QUOTE_MINTS:
        return False
    return _pumpish(m, dexid) or not ucfg.get("pump_only", True)


LAST_SRC = {}   # mint -> the discovery source that found it this cycle (Grok #8 16:41Z: tag every AI call with src)


def discover(ucfg, extra_mints=()):
    """Candidate mints from DexScreener + GeckoTerminal (+ PumpPortal migrations passed in). (mints, by_source, errors)

    extra_mints: a list (all tagged pumpportal:migration, the old shape) or a dict mint -> source label. STREAM COINS ARE NOT
    MIGRATIONS (Dec 11 04:30Z, Jack "can the call bot feed more coins?"): the stream's hot list and smart-wallet coins used
    to be passed in the same list as PumpPortal migrations, so every busy pump.fun CURVE coin was tagged
    'pumpportal:migration' and launch_block refused it as "migrated coin priced off its finished bonding curve" (38 coins
    in one hour: Motion, NOVA, BRUV...), and young ones were called "just graduated"."""
    mints, src, errs = {}, {}, []

    def add(m, s):
        if m and m not in mints:
            mints[m] = s
            src[s] = src.get(s, 0) + 1

    if isinstance(extra_mints, dict):
        for m, lab in extra_mints.items():
            add(m, lab or "pumpportal:migration")
    else:
        for m in extra_mints:
            add(m, "pumpportal:migration")
    for q in ucfg.get("search_queries", []):
        try:
            for p in get_json(f"{DEX}/latest/dex/search?q=" + urllib.parse.quote(q), ttl=90).get("pairs", []) or []:
                m = (p.get("baseToken") or {}).get("address")
                if p.get("chainId") == "solana" and _wanted(ucfg, m, p.get("dexId")):
                    add(m, "dexscreener:search")
        except Exception as e:
            errs.append(f"dexscreener search '{q}': {str(e)[:60]}")
    for path in ("token-profiles/latest/v1", "token-boosts/latest/v1", "token-boosts/top/v1",
                 *ucfg.get("dex_lists_extra", ("community-takeovers/latest/v1", "ads/latest/v1"))):
        try:
            for x in get_json(f"{DEX}/{path}") or []:
                if x.get("chainId") == "solana" and _wanted(ucfg, x.get("tokenAddress")):
                    add(x["tokenAddress"], "dexscreener:" + path.split("/")[0])
        except Exception as e:
            errs.append(f"dexscreener {path}: {str(e)[:60]}")
    # GeckoTerminal: at most `gecko_calls_per_cycle` calls per scan, rotating through the configured sources, and each
    # source's mints are cached for gecko_cache_s. (4 calls/cycle used to hit its ~30 req/min free limit -> 429s.)
    srcs = ucfg.get("gecko_sources") or ["dexes/pumpswap/pools?page=1", "dexes/pump-fun/pools?page=1&sort=h24_volume_usd_desc",
                                         "trending_pools?page=1"]
    per = int(ucfg.get("gecko_calls_per_cycle", 1))
    ttl = float(ucfg.get("gecko_cache_s", 180))
    now = time.time()
    for _ in range(min(per, len(srcs))):
        path = srcs[_GECKO_ROT["i"] % len(srcs)]
        _GECKO_ROT["i"] += 1
        label = "gecko:" + path.split("?")[0].split("/")[-2 if "/" in path else 0]
        hit = _GECKO_CACHE.get(path)
        if hit and now - hit[0] < ttl:
            for m in hit[1]:
                add(m, label + "-cached")
            continue
        got = []
        try:
            for p in get_json(f"{GECKO}/{path}").get("data", []):
                rel = p.get("relationships") or {}
                dexid = ((rel.get("dex") or {}).get("data") or {}).get("id")
                for side in ("base_token", "quote_token"):
                    m = ((rel.get(side) or {}).get("data") or {}).get("id", "").split("_", 1)[-1]
                    if _wanted(ucfg, m, "pumpfun" if dexid == "pump-fun" else dexid) and m not in got:
                        got.append(m)
            _GECKO_CACHE[path] = (now, got)
        except Exception as e:
            errs.append(f"{label}: {str(e)[:60]}")
            if hit:
                got = hit[1]
        for m in got:
            add(m, label)
    # every other gecko source still fresh in cache joins too (no extra calls): the rotation used to drop them
    for path, hit in list(_GECKO_CACHE.items()):
        if path in srcs and now - hit[0] < ttl:
            for m in hit[1]:
                add(m, "gecko:" + path.split("?")[0].split("/")[-2 if "/" in path else 0] + "-cached")
    if len(LAST_SRC) > 20000:
        LAST_SRC.clear()
    LAST_SRC.update(mints)
    # MOVERS FIRST (Jack Dec 9 6:45 PM CT "missing tons of opportunities"): the universe cap used to cut the gecko
    # trending/gainer lists, which were added last. Migrations and trending pools now go first, then the rest.
    order = sorted(mints, key=lambda m: 0 if mints[m] in ("pumpportal:migration", "stream:hot", "stream:smart")
                   else 1 if "trending" in mints[m] else 2)
    return order[: ucfg.get("max_universe", 90)], src, errs


CANDLE_TTL_S = 50          # one 1m-candle fetch per pool serves the entry brain, waitlist and open-position wick checks


def candles(pair, limit=30, max_wait_s=None, ttl=CANDLE_TTL_S):
    """Recent 1-minute OHLCV candles for a pool (GeckoTerminal), oldest first: [ts, open, high, low, close, volume].

    Cached per pool for CANDLE_TTL_S. With max_wait_s set (the entry path), the call is skipped -- returns None -- when
    the GeckoTerminal limiter would make us wait longer than that or the endpoint is backing off, so a busy API never
    stalls a scan. None on any failure."""
    if not pair:
        return None
    url = f"{GECKO}/pools/{pair}/ohlcv/minute?aggregate=1&limit={limit}"
    try:
        hit = _cached_response(url, ttl)
        if hit is None and max_wait_s is not None:
            lim = LIMITS["api.geckoterminal.com"]
            if lim.next_at - time.monotonic() > max_wait_s or (backoff_state(_group_of(url)) or {}).get("active"):
                return None
        d = hit[1] if hit is not None else get_json(url, ttl=ttl)
        rows = [[float(x) for x in r[:6]] for r in d["data"]["attributes"]["ohlcv_list"]]
        return sorted(rows, key=lambda r: r[0])
    except Exception:
        return None


def candle_low(pair, since_epoch=0, minutes=3):
    """Lowest low of recent 1-minute candles that started at/after since_epoch (GeckoTerminal). None if none/failure."""
    rows = candles(pair)
    if not rows:
        return None
    rows = [r for r in rows[-minutes:] if r[0] >= since_epoch]
    return min(r[3] for r in rows) if rows else None


_RC_CACHE = {}
_GECKO_CACHE = {}
_GECKO_ROT = {"i": 0}


def holder_check(mint, ttl_s=600):
    """RugCheck report -> compact authority/holder/creator facts. available=False if the free source fails."""
    hit = _RC_CACHE.get(mint)
    if hit and time.time() - hit[0] < ttl_s:
        return hit[1]
    try:
        d = get_json(f"{RUGCHECK}/{mint}/report", timeout=15)
    except Exception as e:
        return {"available": False, "error": str(e)[:80]}
    pool = set()
    for m in d.get("markets") or []:
        pool.update(x for x in (m.get("pubkey"), m.get("liquidityA"), m.get("liquidityB")) if x)
    for a, info in (d.get("knownAccounts") or {}).items():
        if (info or {}).get("type") in ("AMM", "LOCKER"):
            pool.add(a)
    holders = [h for h in d.get("topHolders") or [] if h.get("address") not in pool and h.get("owner") not in pool]
    pcts = sorted((h.get("pct", 0) or 0 for h in holders), reverse=True)
    cb, supply = d.get("creatorBalance") or 0, (d.get("token") or {}).get("supply") or 0
    ct = d.get("creatorTokens") or []
    out = {"available": True, "mint_authority": d.get("mintAuthority"), "freeze_authority": d.get("freezeAuthority"),
           "top1_pct": round(pcts[0], 2) if pcts else None, "top10_pct": round(sum(pcts[:10]), 2),
           "insider_holders": sum(1 for h in holders if h.get("insider")), "total_holders": d.get("totalHolders"),
           "rugged": bool(d.get("rugged")), "launchpad": (d.get("launchpad") or {}).get("platform"),
           "danger_risks": [r.get("name") for r in d.get("risks") or [] if r.get("level") == "danger"],
           "warn_risks": [r.get("name") for r in d.get("risks") or [] if r.get("level") == "warn"],
           "creator": d.get("creator"), "creator_pct": round(cb / supply * 100, 2) if supply else None,
           "creator_tokens": len(ct) if isinstance(ct, list) else 0, "rc_score": d.get("score_normalised")}
    _RC_CACHE[mint] = (time.time(), out)
    return out
