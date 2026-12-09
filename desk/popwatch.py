"""ABOUT TO POP (Jack Dec 9 4:59 PM CT): "look at X sentiment and then a chart and see opportunity... buy it right before it
pops off, and then sell into the pump. That can be done on old charts, new charts, anywhere."

A call type over the whole scan universe (old and new pairs), not only the rules pipeline's candidates:
  1. chart LOW: well off its 24h level (24h -25% or worse), or an older pair (6h+) that went nowhere for a day
  2. chart BASING: 1h between -15% and +25%, 5m between -3% and +15% (turning up, not spiking)
  3. WAKING: 5m volume $2k+ and 1.5x+ its own 1h pace, buys 55%+ of 5m trades
  4. REAL POOL: $10k+ pool, 5%+ of market cap, $30k+ cap
  5. X TALK BUILDING (free twitterapi.io reader, one page): 2+ new accounts posting the CA in 10 min, or 2+ posts in the last
     5 min at half or more of the busiest 5 min. X reads are budgeted (pop.x_daily_reads, ~$0.003 each) inside the $10/month
     cap; once the day's reads are used, only a stronger chart (pace 2x+, buys 60%+) fires, tagged x_unread.
Fires a call (signal source about_to_pop) that goes through the same rug-safety gates, call score and AI as every other call.
"""
import time

DEFAULTS = {"enabled": True, "x_daily_reads": 60, "x_cache_min": 30, "refire_min": 60, "max_per_cycle": 3,
            "chg24_max": -25.0, "old_age_min": 360, "h1_lo": -15.0, "h1_hi": 25.0, "m5_lo": -3.0, "m5_hi": 15.0,
            "vol5_min": 2000.0, "pace_min": 1.5, "share_min": 0.55, "liq_min": 10000.0, "depth_min": 0.05,
            "mcap_min": 30000.0, "x_new_min": 2, "x_last5_min": 2}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def chart_read(tok, c):
    """dict of the chart numbers if the coin is low + basing + waking on a real pool, else None (free, no API call)."""
    t = tok or {}
    liq, mc = _f(t.get("liq_usd")), _f(t.get("mcap"))
    if not liq or not mc or liq < c["liq_min"] or mc < c["mcap_min"] or liq / mc < c["depth_min"] or liq > mc:
        return None
    c24, c1, c5 = _f(t.get("chg_24h")), _f(t.get("chg_1h")), _f(t.get("chg_5m"))
    age = _f(t.get("pair_age_min"))
    low = (c24 is not None and c24 <= c["chg24_max"]) or (age is not None and age >= c["old_age_min"]
                                                          and c24 is not None and c24 <= 0)
    if not low or c1 is None or c5 is None or not (c["h1_lo"] <= c1 <= c["h1_hi"]) or not (c["m5_lo"] <= c5 <= c["m5_hi"]):
        return None
    v5, v1 = _f(t.get("vol_5m")), _f(t.get("vol_1h"))
    b5, s5 = _f(t.get("buys_5m")) or 0.0, _f(t.get("sells_5m")) or 0.0
    if not v5 or v5 < c["vol5_min"] or not v1 or b5 + s5 < 10:
        return None
    pace, share = v5 / (v1 / 12), b5 / (b5 + s5)
    if pace < c["pace_min"] or share < c["share_min"]:
        return None
    return {"chg_24h": c24, "chg_1h": c1, "chg_5m": c5, "pace": round(pace, 2), "buy_share": round(share, 2),
            "vol_5m": v5, "liq": liq, "mcap": mc, "age_h": round(age / 60, 1) if age is not None else None}


class PopWatch:
    def __init__(self, cfg=None, x_read=None):
        self.cfg = {**DEFAULTS, **((cfg or {}).get("pop") or {})}
        self.full_cfg = cfg or {}
        self.x_read = x_read          # test hook: fn(mint, since_ts) -> xread dict
        self.x_cache = {}             # mint -> (t, read)
        self.fired = {}               # mint -> t
        self.reads = {"day": None, "n": 0}
        self.stats = {"chart_ok": 0, "x_reads": 0, "fired": 0, "x_flat": 0}

    def _x(self, mint, now):
        hit = self.x_cache.get(mint)
        if hit and now - hit[0] < self.cfg["x_cache_min"] * 60:
            return hit[1], True
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.reads["day"] != day:
            self.reads = {"day": day, "n": 0}
        if self.reads["n"] >= int(self.cfg["x_daily_reads"]):
            return None, False
        self.reads["n"] += 1
        self.stats["x_reads"] += 1
        try:
            if self.x_read is not None:
                xr = self.x_read(mint, now - 3600)
            else:
                from . import xread
                if not xread.enabled():
                    return None, False
                xc = {**self.full_cfg, "xread": {**(self.full_cfg.get("xread") or {}), "max_pages": 1,
                                                 "timeout_s": 3.0, "deadline_s": 4.0}}
                xr = xread.early_authors(mint, now - 3600, xc)
        except Exception:
            xr = None
        self.x_cache[mint] = (now, xr)
        return xr, True

    def scan(self, toks, held=(), now=None):
        """[(tok, signal)] for coins about to pop this cycle."""
        c = self.cfg
        if not c.get("enabled"):
            return []
        now = now or time.time()
        reads = []
        for tok in (toks or {}).values():
            m = tok.get("mint")
            if not m or m in held or (m in self.fired and now - self.fired[m] < c["refire_min"] * 60):
                continue
            cr = chart_read(tok, c)
            if cr:
                reads.append((cr["pace"] * cr["buy_share"], tok, cr))
        self.stats["chart_ok"] += len(reads)
        out = []
        for _, tok, cr in sorted(reads, key=lambda r: -r[0]):
            if len(out) >= int(c["max_per_cycle"]):
                break
            xr, have = self._x(tok["mint"], now)
            if have and xr:
                building = (int(xr.get("new_10m") or 0) >= c["x_new_min"]
                            or (int(xr.get("last5") or 0) >= c["x_last5_min"]
                                and int(xr.get("last5") or 0) >= 0.5 * int(xr.get("peak5") or 0)))
                if not building:
                    self.stats["x_flat"] += 1
                    continue
                xtxt = f"X building: {xr.get('last5', 0)} posts last 5 min, {xr.get('new_10m', 0)} new accounts in 10 min"
                tag = "x_building"
            else:   # no X read left today (or reader off): only a stronger chart fires
                if cr["pace"] < 2.0 or cr["buy_share"] < 0.60:
                    continue
                xtxt, tag = "X not read (daily read budget used)", "x_unread"
            self.fired[tok["mint"]] = now
            self.stats["fired"] += 1
            txt = (f"about to pop: low (24h {cr['chg_24h']:+.0f}%), basing (1h {cr['chg_1h']:+.0f}%, 5m {cr['chg_5m']:+.0f}%), "
                   f"waking (5m vol {cr['pace']:.1f}x its 1h pace, buys {cr['buy_share'] * 100:.0f}%); {xtxt}")
            out.append((tok, {"strength": 0.5, "source": "about_to_pop", "text": txt, "pop": {**cr, "x": tag}}))
        if len(self.fired) > 5000:
            self.fired = {k: v for k, v in self.fired.items() if now - v < c["refire_min"] * 60}
        return out
