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
STATS = {"calls": {}, "errors": {}, "last_ok": {}}


def get_json(url, headers=None, timeout=12):
    host = urllib.parse.urlparse(url).netloc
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
        if lim:
            lim.relax()
        return out
    except urllib.error.HTTPError as e:
        STATS["errors"][host] = STATS["errors"].get(host, 0) + 1
        if e.code == 429 and lim:
            lim.penalize()
        raise
    except Exception:
        STATS["errors"][host] = STATS["errors"].get(host, 0) + 1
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
    pc = lambda k: _f((best.get("priceChange") or {}).get(k))
    vol = lambda k: _f((best.get("volume") or {}).get(k), 0.0)
    tx = lambda w, s: int(((best.get("txns") or {}).get(w) or {}).get(s, 0) or 0)
    return {
        "mint": mint, "symbol": (best["baseToken"].get("symbol") or "?")[:12], "name": (best["baseToken"].get("name") or "?")[:30],
        "stage": stage, "dex": best.get("dexId"), "pair": best.get("pairAddress"),
        "url": best.get("url") or f"https://dexscreener.com/solana/{best.get('pairAddress')}",
        "origin": ev, "price_usd": _f(best.get("priceUsd")), "mcap": _f(best.get("marketCap")) or _f(best.get("fdv")),
        "liq_usd": _f((best.get("liquidity") or {}).get("usd")),
        "vol_5m": vol("m5"), "vol_1h": vol("h1"), "vol_24h": vol("h24"),
        "chg_5m": pc("m5"), "chg_1h": pc("h1"), "chg_24h": pc("h24"),
        "buys_5m": tx("m5", "buys"), "sells_5m": tx("m5", "sells"), "buys_1h": tx("h1", "buys"), "sells_1h": tx("h1", "sells"),
        "pair_age_min": (now_ms - best["pairCreatedAt"]) / 60000 if best.get("pairCreatedAt") else None,
    }


def lookup(mints):
    """DexScreener batch lookup (<=30 mints/call). {mint: token}. Raises on total failure."""
    out, mints = {}, list(dict.fromkeys(m for m in mints if m))
    now = time.time() * 1000
    for i in range(0, len(mints), 30):
        chunk = mints[i:i + 30]
        data = get_json(f"{DEX}/tokens/v1/solana/" + ",".join(chunk))
        by = {}
        for p in data if isinstance(data, list) else []:
            by.setdefault((p.get("baseToken") or {}).get("address"), []).append(p)
        for m in chunk:
            t = build_token(m, by.get(m, []), now)
            if t:
                out[m] = t
    return out


def _pumpish(m, dexid=None):
    return bool(m) and (m.endswith("pump") or dexid in ("pumpfun", "pumpswap"))


def discover(ucfg, extra_mints=()):
    """Candidate mints from DexScreener + GeckoTerminal (+ PumpPortal migrations passed in). (mints, by_source, errors)"""
    mints, src, errs = {}, {}, []

    def add(m, s):
        if m and m not in mints:
            mints[m] = s
            src[s] = src.get(s, 0) + 1

    for m in extra_mints:
        add(m, "pumpportal:migration")
    for q in ucfg.get("search_queries", []):
        try:
            for p in get_json(f"{DEX}/latest/dex/search?q=" + urllib.parse.quote(q)).get("pairs", []) or []:
                m = (p.get("baseToken") or {}).get("address")
                if p.get("chainId") == "solana" and _pumpish(m, p.get("dexId")):
                    add(m, "dexscreener:search")
        except Exception as e:
            errs.append(f"dexscreener search '{q}': {str(e)[:60]}")
    for path in ("token-profiles/latest/v1", "token-boosts/latest/v1", "token-boosts/top/v1"):
        try:
            for x in get_json(f"{DEX}/{path}") or []:
                if x.get("chainId") == "solana" and _pumpish(x.get("tokenAddress")):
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
                    if _pumpish(m, "pumpfun" if dexid == "pump-fun" else dexid) and m not in got:
                        got.append(m)
            _GECKO_CACHE[path] = (now, got)
        except Exception as e:
            errs.append(f"{label}: {str(e)[:60]}")
            if hit:
                got = hit[1]
        for m in got:
            add(m, label)
    return list(mints)[: ucfg.get("max_universe", 90)], src, errs


def candle_low(pair, since_epoch=0, minutes=3):
    """Lowest low of recent 1-minute candles that started at/after since_epoch (GeckoTerminal). None if none/failure."""
    try:
        d = get_json(f"{GECKO}/pools/{pair}/ohlcv/minute?aggregate=1&limit={minutes}")
        rows = [r for r in d["data"]["attributes"]["ohlcv_list"] if r[0] >= since_epoch]
        return min(float(r[3]) for r in rows) if rows else None
    except Exception:
        return None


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
