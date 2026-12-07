"""Price-path recording for open paper positions, so alternative exits can be replayed honestly later.

Every mark tick (~4 s) each open position gets a row in `price_path` (trade_id, ts, minutes since open, mid price,
optional 1m-candle low). To bound storage, ticks are kept at full 4 s resolution for the first `full_res_minutes`
(default 10) and then downsampled to one tick per `downsample_s` (default 20 s). Points where the trade closes, and
points that set a new high or low, are always kept. Per trade we also keep, with timestamps:
  mfe_pct / mfe_at_min (max favourable excursion), mae_pct / mae_at_min (max adverse excursion),
  first_green_min (time to first tick above the entry reference).
"""
import logging, time

from . import clock

log = logging.getLogger("desk.paths")
DEFAULTS = {"enabled": True, "full_res_minutes": 10, "downsample_s": 20, "max_points_per_trade": 1500}


class PathRecorder:
    def __init__(self, db, cfg):
        self.db = db
        self.cfg = {**DEFAULTS, **(cfg.get("path_recording") or {})}
        self.last_saved = {}    # trade_id -> wall time
        self.counts = {}
        self.ext = {}           # trade_id -> dict(hw, lw, mfe_at_min, mae_at_min, first_green_min, opened_epoch)

    def _state(self, t):
        st = self.ext.get(t["id"])
        if st is None:
            e = t["entry_ref"]
            st = {"hw": e, "lw": e, "mfe_at_min": None, "mae_at_min": None, "first_green_min": None}
            self.ext[t["id"]] = st
        return st

    def record(self, t, mid, low=None, event=None, bs=None, v5=None):
        if not self.cfg["enabled"] or not mid:
            return
        try:
            t_min = max(0.0, clock.minutes_since(t["opened_at"]))
            st = self._state(t)
            probe = min(mid, low) if low is not None else mid
            new_ext = False
            if mid > st["hw"]:
                st["hw"], st["mfe_at_min"], new_ext = mid, round(t_min, 3), True
            if probe < st["lw"]:
                st["lw"], st["mae_at_min"], new_ext = probe, round(t_min, 3), True
            if st["first_green_min"] is None and mid > t["entry_ref"]:
                st["first_green_min"] = round(t_min, 3)
            now = time.time()
            keep = event is not None or new_ext or t["id"] not in self.last_saved
            if not keep and t_min > self.cfg["full_res_minutes"]:
                keep = now - self.last_saved[t["id"]] >= self.cfg["downsample_s"]
            elif not keep:
                keep = True
            if not keep or self.counts.get(t["id"], 0) >= self.cfg["max_points_per_trade"]:
                return
            self.db.insert("price_path", {"trade_id": t["id"], "ts": clock.iso(), "t_min": round(t_min, 3),
                                          "mid": mid, "low": low, "event": event, "bs": bs, "v5": v5})
            self.last_saved[t["id"]] = now
            self.counts[t["id"]] = self.counts.get(t["id"], 0) + 1
        except Exception as e:  # recording must never break exits
            log.warning("path record failed: %s", e)

    def finish(self, t):
        """Attach excursion timestamps to the trade dict (persisted by the caller) and free memory."""
        st = self.ext.pop(t["id"], None)
        self.last_saved.pop(t["id"], None)
        self.counts.pop(t["id"], None)
        if st:
            t["mfe_at_min"], t["mae_at_min"] = st["mfe_at_min"], st["mae_at_min"]
            t["first_green_min"] = st["first_green_min"]

    def path(self, trade_id):
        return self.db.query("SELECT t_min, mid, low, event, bs, v5 FROM price_path WHERE trade_id=? ORDER BY id", (trade_id,))
