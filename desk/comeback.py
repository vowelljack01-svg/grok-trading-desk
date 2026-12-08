"""Comeback watchlist (Jack, Dec 8 1:16 PM CT: "some of these strong coins fall back, but then they recover really strong
after a couple of days, so I'd keep your eye on some of them").

Every Solana coin our scan sees that proves itself (peak mcap >= `min_peak_mcap` on a real pool) goes on a multi-day watchlist
with its peak. The revival strategy (desk/revival.py) then looks those coins up every scan alongside its discovery lists,
with relaxed age/mcap rules for watched coins, so a strong coin that pulled back and wakes up again (volume spike, 1h
breaking out, buyers leading) is bought through the normal Scout -> Analyst -> Skeptic -> Risk pipeline and tagged
`comeback` in its signal text. Paper only.

Logs:
  COMEBACK_WATCH  hourly: every watched coin with peak, low since peak, now, drawdown, bounce off the low, hours since peak
  COMEBACK_ADD    a coin joined the list
The hourly rows are the grade: how often do proven coins that fell 40-80% come back 2x off the low within 1-3 days, and
did our signal catch it.
"""
import json, logging, threading, time

log = logging.getLogger("desk.comeback")

META_KEY = "comeback_watch"
DEFAULTS = {"enabled": True, "min_peak_mcap": 250_000, "min_peak_liq": 16_000, "keep_days": 7, "max_coins": 300,
            "min_hours_since_peak": 6.0, "min_drawdown_pct": 35.0, "log_every_s": 3600,
            # relaxed revival universe for watched coins (they are younger/smaller than the 3-day, $500k revival floor)
            "min_age_days": 0.25, "min_mcap_usd": 60_000, "min_liquidity_usd": 15_000}


def cfg_of(cfg):
    return {**DEFAULTS, **((cfg or {}).get("comeback") or {})}


def _locked(fn):
    def run(self, *a, **kw):
        with self.lock:
            return fn(self, *a, **kw)
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


class Watch:
    def __init__(self, db=None, cfg=None, clock=time.time):
        self.db, self.cfg, self.clock = db, cfg_of(cfg), clock
        self.coins = {}
        self.last_log = 0.0
        self.lock = threading.RLock()   # scan thread adds, revival thread updates/reads
        if db is not None:
            try:
                raw = db.get_meta(META_KEY)
                self.coins = (json.loads(raw) if isinstance(raw, str) else raw) or {}
            except Exception:
                self.coins = {}

    def _save(self):
        if self.db is not None:
            try:
                self.db.set_meta(META_KEY, json.dumps(self.coins, separators=(",", ":")))
            except Exception:
                log.exception("comeback save failed")

    @_locked
    def observe(self, toks):
        """From the main scan: add proven coins, track peak/low/now for coins already watched."""
        if not self.cfg["enabled"]:
            return
        now, changed = self.clock(), False
        for m, t in (toks or {}).items():
            mc, liq = t.get("mcap") or 0, t.get("liq_usd") or 0
            w = self.coins.get(m)
            if w is None:
                if mc >= self.cfg["min_peak_mcap"] and liq >= self.cfg["min_peak_liq"] and t.get("stage") != "bonding_curve":
                    self.coins[m] = {"symbol": (t.get("symbol") or "").strip(), "added": now, "peak": mc, "peak_at": now,
                                     "low": mc, "low_at": now, "now": mc, "at": now}
                    log.info("COMEBACK_ADD %s", json.dumps({"mint": m, "symbol": t.get("symbol"), "mcap": mc, "liq": liq}))
                    changed = True
            elif mc:
                self.update(m, mc, now)
                changed = True
        self._prune(now)
        if changed:
            self._save()

    @_locked
    def update(self, m, mc, now=None):
        w = self.coins.get(m)
        if not w or not mc:
            return
        now = now or self.clock()
        if mc > w["peak"]:
            w.update(peak=mc, peak_at=now, low=mc, low_at=now)   # new high resets the pullback
        elif mc < w["low"]:
            w.update(low=mc, low_at=now)
        w.update(now=mc, at=now)

    def _prune(self, now):
        keep = self.cfg["keep_days"] * 86400
        for m in [m for m, w in self.coins.items() if now - w["peak_at"] > keep]:
            self.coins.pop(m, None)
        if len(self.coins) > self.cfg["max_coins"]:
            for m, _ in sorted(self.coins.items(), key=lambda kv: kv[1]["peak"])[: len(self.coins) - self.cfg["max_coins"]]:
                self.coins.pop(m, None)

    @_locked
    def stats(self, m, now=None):
        w = self.coins.get(m)
        if not w:
            return None
        now = now or self.clock()
        return {"symbol": w["symbol"], "peak": w["peak"], "low": w["low"], "now": w["now"],
                "drawdown_pct": round(100 * (1 - w["low"] / w["peak"]), 1) if w["peak"] else 0.0,
                "off_low_x": round(w["now"] / w["low"], 2) if w["low"] else None,
                "h_since_peak": round((now - w["peak_at"]) / 3600, 1)}

    @_locked
    def pulled_back(self, now=None):
        """Watched coins that pulled back enough, long enough ago, to be comeback candidates."""
        now = now or self.clock()
        out = []
        for m in self.coins:
            s = self.stats(m, now)
            if s["h_since_peak"] >= self.cfg["min_hours_since_peak"] and s["drawdown_pct"] >= self.cfg["min_drawdown_pct"]:
                out.append(m)
        return out

    @_locked
    def maybe_log(self, now=None):
        now = now or self.clock()
        if now - self.last_log < self.cfg["log_every_s"] or not self.coins:
            return
        self.last_log = now
        rows = sorted(({"mint": m, **self.stats(m, now)} for m in self.coins), key=lambda r: -r["peak"])
        log.info("COMEBACK_WATCH %s", json.dumps({"n": len(rows), "pulled_back": len(self.pulled_back(now)), "coins": rows[:60]}))
