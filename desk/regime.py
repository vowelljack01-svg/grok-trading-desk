"""Market regime ("heat") filter, paper only.

Every scan we score how hot the pump.fun / Solana memecoin market is from data the desk already has plus one cheap free
source, and turn it into a size multiplier:
  pump_share   share of scanned coins up >= 20% over 1h            (scan data, no extra calls)
  green_share  share of scanned coins green over 5m                 (scan data)
  vol_ratio    total 5m volume of the scan vs its rolling median    (scan data)
  migrations   pump.fun graduations in the last hour                 (PumpPortal feed already connected; skipped if down)
  sol_1h/24h   SOL/USD trend from Kraken's public OHLC (1 call / 5 min, no key; skipped if unreachable)
heat = 0..100 weighted mean of the available components. Size: x mult_cold below `cold`, x mult_hot above `hot`, x1 in between.
Calibration (Dec 7, 480 stored scans / 368 trades, heat recomputed from snapshots + Kraken SOL): heat ran 6..69 (median 44);
trade results by heat tercile were flat (-$0.35 / -$0.46 / -$0.35 per trade; round 4 hotter half was worse), so the bands start
nearly neutral (x0.9 / x1.1) and the learner (check_regime) moves mult_cold / mult_hot by 0.1 steps (0.6..1.4) only when 60+
trades with a recorded heat show the cold or hot side clearly beating/lagging the rest. The dead-market pause never fired on
that history (needs >= 20 coins scanned AND heat < 12).
New entries pause ONLY in clearly dead or crashing conditions (heat < `dead`, or SOL -4% in 1h / -12% in 24h).
Each scan's heat is stored in `regime_obs`; each trade carries regime_heat / regime_mult; the learner can tune the bands."""
import collections, json, logging, os, statistics, threading, time, urllib.request

from . import clock

log = logging.getLogger("desk.regime")

DEFAULTS = {"enabled": True, "pump_chg_1h": 20.0, "pump_share_full": 0.30, "vol_window": 80, "sol_refresh_s": 300,
            "weights": {"pump": 0.35, "green": 0.2, "vol": 0.2, "mig": 0.1, "sol": 0.15},
            "mig_full_per_h": 30.0, "cold": 35.0, "hot": 55.0, "dead": 12.0, "mult_cold": 0.9, "mult_hot": 1.1,
            "crash_sol_1h_pct": -4.0, "crash_sol_24h_pct": -12.0, "min_coins": 20, "store_every": 1}

KRAKEN = "https://api.kraken.com/0/public/OHLC?pair=SOLUSD&interval=60"


def _clip(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def components(toks, cfg, vol_hist=None):
    """Scan-data components from a list of token dicts (also used on stored snapshots for calibration)."""
    live = [t for t in toks if t.get("price_usd") or t.get("price")]
    n = len(live)
    if not n:
        return {"n": 0}
    pump = sum(1 for t in live if (t.get("chg_1h") or 0) >= cfg["pump_chg_1h"]) / n
    green = sum(1 for t in live if (t.get("chg_5m") or 0) > 0) / n
    vol5 = sum(float(t.get("vol_5m") or 0) for t in live)
    out = {"n": n, "pump_share": round(pump, 4), "green_share": round(green, 4), "vol5": round(vol5, 2)}
    if vol_hist:
        med = statistics.median(vol_hist)
        out["vol_ratio"] = round(vol5 / med, 3) if med > 0 else None
    return out


def heat_of(c, cfg):
    w, parts = cfg["weights"], {}
    if c.get("n"):
        parts["pump"] = _clip(c["pump_share"] / cfg["pump_share_full"])
        parts["green"] = _clip((c["green_share"] - 0.25) / 0.5)
        if c.get("vol_ratio") is not None:
            parts["vol"] = _clip((c["vol_ratio"] - 0.5) / 1.0)
    if c.get("migrations_1h") is not None:
        parts["mig"] = _clip(c["migrations_1h"] / cfg["mig_full_per_h"])
    if c.get("sol_1h") is not None:
        parts["sol"] = _clip(0.5 + c["sol_1h"] / 4.0 + (c.get("sol_24h") or 0) / 40.0)
    if not parts:
        return None, parts
    tw = sum(w[k] for k in parts)
    return round(100 * sum(w[k] * v for k, v in parts.items()) / tw, 1), {k: round(v, 3) for k, v in parts.items()}


class Regime:
    def __init__(self, desk, cfg, fetch=None):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("regime") or {})}
        self.fetch = fetch or self._kraken
        self.vol_hist = collections.deque(maxlen=self.cfg["vol_window"])
        self.sol = {"at": 0, "sol_1h": None, "sol_24h": None}
        self.lock = threading.RLock()
        self.state = {"heat": None, "mult": 1.0, "paused": None, "components": {}, "parts": {}, "ts": None}
        ov = (desk.db.get_meta("regime_overrides") or {}) if hasattr(desk.db, "get_meta") else {}
        self.cfg.update({k: v for k, v in (ov or {}).items() if k in DEFAULTS})   # learner-tuned bands

    # --- SOL trend (cheap, cached, never fatal)
    def _kraken(self):
        with urllib.request.urlopen(urllib.request.Request(KRAKEN, headers={"User-Agent": "paper-desk"}), timeout=8) as r:
            rows = json.loads(r.read())["result"]["SOLUSD"]
        closes = [float(x[4]) for x in rows]
        if len(closes) < 26:
            return None, None
        return (closes[-1] / closes[-2] - 1) * 100, (closes[-1] / closes[-25] - 1) * 100

    def _refresh_sol(self):
        """Background refresh (never blocks a scan); off under pytest unless a fake fetch was injected."""
        if time.time() - self.sol["at"] < self.cfg["sol_refresh_s"]:
            return
        self.sol["at"] = time.time()
        if self.fetch == self._kraken and os.environ.get("PYTEST_CURRENT_TEST"):
            return

        def run():
            try:
                h1, h24 = self.fetch()
                self.sol.update(sol_1h=None if h1 is None else round(h1, 2), sol_24h=None if h24 is None else round(h24, 2))
            except Exception as e:
                log.debug("SOL trend fetch failed: %s", e)
        if self.fetch == self._kraken:
            threading.Thread(target=run, name="sol-trend", daemon=True).start()
        else:
            run()

    def _migrations_1h(self):
        feed = getattr(self.desk, "feed", None)
        if feed is None or not getattr(feed, "connected", False):
            return None
        cut = time.time() - 3600
        return sum(1 for _, ts in list(feed.migrations) if ts >= cut)

    def update(self, toks):
        if not self.cfg["enabled"]:
            return self.state
        with self.lock:
            tl = list(toks.values()) if isinstance(toks, dict) else list(toks)
            c = components(tl, self.cfg, list(self.vol_hist))
            if c.get("n"):
                self.vol_hist.append(c["vol5"])
            self._refresh_sol()
            c.update(migrations_1h=self._migrations_1h(), sol_1h=self.sol["sol_1h"], sol_24h=self.sol["sol_24h"])
            heat, parts = heat_of(c, self.cfg)
            paused = None
            if c.get("sol_1h") is not None and c["sol_1h"] <= self.cfg["crash_sol_1h_pct"]:
                paused = f"SOL crashing ({c['sol_1h']:+.1f}% in 1h)"
            elif c.get("sol_24h") is not None and c["sol_24h"] <= self.cfg["crash_sol_24h_pct"]:
                paused = f"SOL crashing ({c['sol_24h']:+.1f}% in 24h)"
            elif heat is not None and heat < self.cfg["dead"] and c.get("n", 0) >= self.cfg["min_coins"]:
                paused = f"market dead (heat {heat:.0f})"
            self.state = {"heat": heat, "mult": self.mult_for(heat), "paused": paused, "components": c, "parts": parts,
                          "ts": clock.iso()}
            try:
                self.db.insert("regime_obs", {"ts": self.state["ts"], "heat": heat, "mult": self.state["mult"],
                                              "paused": paused, "components": json.dumps(c)})
            except Exception as e:
                log.debug("regime_obs insert failed: %s", e)
            return self.state

    def mult_for(self, heat):
        if heat is None:
            return 1.0
        if heat < self.cfg["cold"]:
            return self.cfg["mult_cold"]
        if heat > self.cfg["hot"]:
            return self.cfg["mult_hot"]
        return 1.0

    def entry(self):
        """(size multiplier, pause reason or None, heat) for a new entry right now."""
        s = self.state
        if not self.cfg["enabled"]:
            return 1.0, None, None
        paused = s["paused"]
        if paused and not self.cfg.get("pause_entries", False):   # paper: never stop entries; shrink instead
            return min(s["mult"], self.cfg["mult_cold"]), None, s["heat"]
        return s["mult"], paused, s["heat"]

    def summary(self):
        s = dict(self.state)
        s["bands"] = {k: self.cfg[k] for k in ("dead", "cold", "hot", "mult_cold", "mult_hot")}
        return s


def history_sql():
    """Per-scan aggregates from stored snapshots (calibration; read-only)."""
    return ("SELECT ts, COUNT(*) AS n, AVG(CASE WHEN chg_1h >= 20 THEN 1.0 ELSE 0.0 END) AS pump_share, "
            "AVG(CASE WHEN chg_5m > 0 THEN 1.0 ELSE 0.0 END) AS green_share, SUM(COALESCE(vol_5m, 0)) AS vol5 "
            "FROM snapshots WHERE price IS NOT NULL GROUP BY ts ORDER BY ts")
