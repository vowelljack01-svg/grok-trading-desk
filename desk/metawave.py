"""Strong meta comeback (Jack, Dec 8 3:24 PM CT: "Come on! That was an easy one" - 401K9, up ~$800 on one trade).

401K9 (4yEyTEr6...xKA) was a same-day news-meta coin (DOL opens 401(k)s to crypto). The bot saw it twice on the curve
(12:58 and 1:03 PM CT: chasing, then sellers) and never again: after migration it dumped -66% to a ~$9k low, then climbed
on a thin pool where nobody sold (liq $6.3k -> $9.2k, 5m lows 12.3 -> 14.3 -> 14.6 -> 18.3 -> 20.0 -> 25.0k) to $150k+.
Our checklist saw "bundled, tiny pool" and stopped. A trader saw: hot theme + holds above its post-migration low + pool
GROWING + buyers leading. That is the setup this module watches for.

How it works (all on data the bot already has, one extra DexScreener batch per scan at most):
  1. themes: words in the names/symbols of coins seen in the last `theme_hours` (graduated or curve). A word is HOT when
     `theme_min_coins`+ different coins carry it (401K9, 401k, "Buy and retire" ... -> "401k", "retire").
  2. watch: graduated coins with a hot-theme word, up to `max_age_h` old, are watched every scan (looked up even after they
     drop out of the scan universe). We track the post-migration low price, the pool at that low, and 5-min bucket lows.
  3. signal (all must hold):
       - price >= `min_off_low` x the post-migration low (it bounced),
       - the last `higher_lows` completed 5-min lows are each higher than the one before,
       - pool >= `liq_mult` x the pool at the low (money coming IN, not a thin-pool wick),
       - 1h buys/sells >= `min_bs_1h`.
     -> a paper buy through the normal pipeline (safety, tape check, sizing caps) at `size_mult` x the normal size, held
        as a core position (hold while the reasons hold: core exits break on pool pulled / key holders out / deep dump,
        early lock rungs bank the run). Bundle / small-pool flags shrink the size (`small_pool_mult`), they don't veto.
Every signal is logged as META_COMEBACK so it is graded on its own line."""
import collections, json, logging, re, time

log = logging.getLogger("desk.metawave")

DEFAULTS = {"enabled": True, "theme_hours": 6.0, "theme_min_coins": 2, "max_age_h": 24.0, "max_watch": 30,
            "min_off_low": 1.15, "higher_lows": 3, "bucket_s": 300, "liq_mult": 1.3, "min_bs_1h": 1.2,
            "size_mult": 3.0, "small_pool_usd": 15000.0, "small_pool_mult": 0.67, "resignal_min": 30.0}

STOP = {"the", "coin", "token", "sol", "solana", "pump", "fun", "official", "real", "inu", "cat", "dog", "meme", "doge",
        "pepe", "baby", "new", "ai", "on", "of", "and", "for", "to", "a", "in", "is", "my", "it", "by", "v2", "ca", "x",
        "buy", "sell", "money", "world", "million", "billion", "lives", "matter", "secrets", "just", "get", "you",
        "all", "one", "big", "man", "guy", "life", "day", "time", "first", "last", "best", "king", "this", "that"}


def words(tok):
    """Theme words of a coin: lowercase alnum runs of 3+ chars from symbol and name, plus their digit+letter cores
    ("401K9" -> {"401k9", "401k"}), minus generic words."""
    text = f"{tok.get('symbol') or ''} {tok.get('name') or ''}".lower()
    out = set()
    for w in re.findall(r"[a-z0-9]+", text):
        if len(w) >= 3 and w not in STOP:
            out.add(w)
            m = re.match(r"^(\d+[a-z]+)", w)   # 401k9 -> 401k
            if m and len(m.group(1)) >= 3:
                out.add(m.group(1))
    return out


class MetaWave:
    def __init__(self, desk, cfg=None):
        self.desk = desk
        self.c = {**DEFAULTS, **((cfg or {}).get("meta_comeback") or {})}
        self.seen = {}                 # word -> {mint: last_seen_ts}
        self.w = {}                    # mint -> watch state
        self.last_signal = {}          # mint -> ts

    # ---- themes ----
    def observe(self, toks, now=None):
        now = now or time.time()
        cut = now - self.c["theme_hours"] * 3600
        for m, t in (toks or {}).items():
            for w in words(t):
                self.seen.setdefault(w, {})[m] = now
        for w in list(self.seen):
            d = {m: ts for m, ts in self.seen[w].items() if ts >= cut}
            if d:
                self.seen[w] = d
            else:
                del self.seen[w]

    def hot(self, tok):
        """Hot theme words this coin carries (each on theme_min_coins+ coins in the window)."""
        return sorted(w for w in words(tok) if len(self.seen.get(w) or {}) >= self.c["theme_min_coins"])

    # ---- watch ----
    def update(self, tok, now=None):
        """Feed one fresh graduated-coin read. Returns the signal dict when the comeback setup is complete, else None."""
        now = now or time.time()
        m, px, liq = tok.get("mint"), float(tok.get("price_usd") or 0), float(tok.get("liq_usd") or 0)
        if not m or px <= 0:
            return None
        st = self.w.get(m)
        if st is None:
            st = self.w[m] = {"low": px, "liq_low": liq, "buckets": collections.OrderedDict(), "first": now}
        if px < st["low"]:
            st["low"], st["liq_low"] = px, liq
        b = int(now // self.c["bucket_s"])
        bk = st["buckets"]
        bk[b] = min(bk.get(b, px), px)
        while len(bk) > 12:
            bk.popitem(last=False)
        st["last"] = {"px": px, "liq": liq, "at": now}
        return self._signal(tok, st, b, now)

    def _signal(self, tok, st, cur_bucket, now):
        c = self.c
        done = [v for k, v in st["buckets"].items() if k < cur_bucket]   # completed 5-min buckets only
        n = int(c["higher_lows"])
        if len(done) < n:
            return None
        lows = done[-n:]
        if not all(b > a for a, b in zip(lows, lows[1:])):
            return None
        px, liq = st["last"]["px"], st["last"]["liq"]
        if px < st["low"] * c["min_off_low"]:
            return None
        if not st["liq_low"] or liq < st["liq_low"] * c["liq_mult"]:
            return None
        b1, s1 = float(tok.get("buys_1h") or 0), float(tok.get("sells_1h") or 0)
        if s1 <= 0 or b1 / s1 < c["min_bs_1h"]:
            return None
        if now - self.last_signal.get(tok["mint"], 0) < c["resignal_min"] * 60:
            return None
        self.last_signal[tok["mint"]] = now
        size_mult = c["size_mult"] * (c["small_pool_mult"] if liq < c["small_pool_usd"] else 1.0)
        return {"mint": tok["mint"], "symbol": tok.get("symbol"), "themes": self.hot(tok), "low": st["low"], "px": px,
                "off_low_x": round(px / st["low"], 2), "liq": round(liq), "liq_low": round(st["liq_low"]),
                "liq_x": round(liq / st["liq_low"], 2), "lows": [float(f"{x:.4g}") for x in lows],
                "bs_1h": round(b1 / s1, 2), "size_mult": round(size_mult, 2)}

    def scan(self, toks, lookup=None, now=None):
        """Per scan: learn themes, refresh watched coins (lookup for ones outside the universe), return signals."""
        if not self.c["enabled"]:
            return []
        now = now or time.time()
        self.observe(toks, now)
        for m, t in (toks or {}).items():
            if (t.get("stage") == "graduated" and m not in self.w and len(self.w) < self.c["max_watch"]
                    and float(t.get("pair_age_min") or 0) <= self.c["max_age_h"] * 60 and self.hot(t)):
                self.w[m] = {"low": float(t.get("price_usd") or 0) or float("inf"), "liq_low": float(t.get("liq_usd") or 0),
                             "buckets": collections.OrderedDict(), "first": now}
                log.info("META_WATCH %s %s themes=%s", t.get("symbol"), m, self.hot(t))
        for m in [m for m, s in self.w.items() if now - s["first"] > self.c["max_age_h"] * 3600]:
            del self.w[m]
        fresh = {m: toks[m] for m in self.w if m in (toks or {})}
        need = [m for m in self.w if m not in fresh]
        if need and lookup is not None:
            try:
                fresh.update(lookup(need[:30]) or {})
            except Exception as e:
                log.warning("meta watch lookup failed: %s", e)
        out = []
        for m, t in fresh.items():
            if t.get("stage") != "graduated":
                continue
            s = self.update(t, now)
            if s:
                log.info("META_COMEBACK %s", json.dumps(s))
                out.append(s)
        return out


def note(s):
    return (f"[meta comeback] {s['symbol']}: theme {'/'.join(s['themes'][:3]) or '?'}, {s['off_low_x']}x off the "
            f"post-migration low, pool {s['liq_x']}x its low (${s['liq']:,}), higher 5m lows, 1h buys/sells {s['bs_1h']}")
