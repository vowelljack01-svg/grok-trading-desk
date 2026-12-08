"""Rolling-edge sizing, paper only: a bounded fractional-Kelly size multiplier from the last N closed trades.

  r_i  = net return of each of the last `window` closed pump trades (pnl_pct / 100)
  mult = clip(1 + k * mean(r) / var(r), lo, hi)      (k = 0.25 -> "quarter Kelly" step around 1x)
Per playbook once that playbook has `per_playbook_min_n` closed trades in the window history, else the whole desk.
It only resizes inside RISK's existing caps; it never pauses trading (owner: no loss-streak pause).
Replay (R3+R4, 168 trades, N=30, k=0.25): -$31.53 -> -$20.23 (-$0.188 -> -$0.120/trade). That gain is the smaller average size
(0.63x) during a losing stretch -- a flat 0.63x would have done about the same (-$20.02) -- so it is a risk brake that scales
back up automatically once the rolling edge turns positive, not a timing edge (yet).
Dec 7 (owner): floor raised 0.5x -> 0.8x (it sat pinned at 0.5x), and with the learned conviction tiers live it no longer
shrinks top-tier holds at all; middle-tier trades are floored at the $5 minimum anyway (desk/convrun.py tier_size)."""
import statistics

DEFAULTS = {"enabled": True, "window": 30, "k": 0.25, "lo": 0.8, "hi": 1.5, "min_n": 10, "per_playbook": True,
            "per_playbook_min_n": 20, "var_floor": 0.01, "cache_s": 30}


def kelly_mult(returns, cfg):
    if len(returns) < cfg["min_n"]:
        return 1.0, None
    mu = statistics.mean(returns)
    var = max(statistics.pvariance(returns), cfg["var_floor"])
    return round(max(cfg["lo"], min(cfg["hi"], 1 + cfg["k"] * mu / var)), 3), round(mu * 100, 2)


class EdgeSizer:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("edge") or {})}
        self._cache = (0, None)

    def _recent(self):
        import time
        at, rows = self._cache
        if rows is None or time.time() - at > self.cfg["cache_s"]:
            rows = [t for t in self.db.trades("status='closed'", order="closed_at DESC", limit=300)
                    if (t.get("strategy") or "pump") == "pump" and t.get("pnl_pct") is not None]
            self._cache = (time.time(), rows)
        return rows

    def mult(self, playbook=None):
        """(multiplier, info) for a new entry."""
        if not self.cfg["enabled"]:
            return 1.0, {"scope": "off"}
        rows = self._recent()
        w = self.cfg["window"]
        if self.cfg["per_playbook"] and playbook:
            pb = [t for t in rows if t.get("playbook") == playbook]
            if len(pb) >= self.cfg["per_playbook_min_n"]:
                m, mu = kelly_mult([t["pnl_pct"] / 100 for t in pb[:w]], self.cfg)
                return m, {"scope": playbook, "n": min(len(pb), w), "mean_pct": mu}
        m, mu = kelly_mult([t["pnl_pct"] / 100 for t in rows[:w]], self.cfg)
        return m, {"scope": "desk", "n": min(len(rows), w), "mean_pct": mu}

    def summary(self):
        m, info = self.mult()
        by = {}
        for pb in ("post_migration", "graduated_trend", "curve_dip", "curve_momentum", "fresh_launch"):
            pm, pi = self.mult(pb)
            if pi.get("scope") == pb:
                by[pb] = {"mult": pm, **pi}
        return {"desk": {"mult": m, **info}, "by_playbook": by, "bounds": [self.cfg["lo"], self.cfg["hi"]], "k": self.cfg["k"]}
