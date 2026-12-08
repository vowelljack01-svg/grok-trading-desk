"""After-exit watch (Jack, Dec 8 9:38 AM CT: "I think you sold Shitcoin early"). Paper only, records only.

For every closed trade, keep following the coin's price for 30 minutes after we sold, using the prices the desk already
fetches each scan (plus one small batched lookup every few scans for coins that left the scan). Logs one POST_EXIT line
per trade: how high and how low it went after our exit (vs our exit price) and where it was at 5/15/30 minutes. This is
the 'sold too early' score per exit reason, the evidence for a conviction-hold mode (hold strong coins through dips)."""
import json, logging, threading, time

from . import clock

log = logging.getLogger("desk.postexit")

DEFAULTS = {"enabled": True, "minutes": 30, "max_active": 80, "keep": 600}
META = "postexit_state"


class PostExit:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("postexit") or {})}
        self.lock = threading.RLock()
        st = self._load()
        self.active = st.get("active") or {}          # trade id -> watch state (persisted: deploys are frequent)
        self.since = st.get("since") or clock.iso()   # only trades closed after the watch started
        self.done = st.get("done") or []              # finished rows (newest last)

    def _load(self):
        try:
            return self.db.get_meta(META) or {}
        except Exception:
            return {}

    def _save(self):
        try:
            self.db.set_meta(META, {"active": self.active, "since": self.since, "done": self.done[-self.cfg["keep"]:]})
        except Exception as e:
            log.debug("postexit save failed: %s", e)

    def _pick_up(self):
        rows = self.db.trades("status='closed' AND closed_at > ?", (self.since,), order="closed_at ASC", limit=200)
        for t in rows:
            self.since = max(self.since, t["closed_at"])
            if t["id"] in self.active or not t.get("exit_price") or len(self.active) >= self.cfg["max_active"]:
                continue
            self.active[t["id"]] = {"id": t["id"], "symbol": t.get("symbol"), "mint": t["mint"], "playbook": t.get("playbook"),
                                    "exit_reason": t.get("exit_reason"), "pnl_pct": t.get("pnl_pct"), "mfe_pct": t.get("mfe_pct"),
                                    "exit_px": float(t["exit_price"]), "t0": clock.parse(t["closed_at"]).timestamp(),
                                    "hi": 1.0, "lo": 1.0, "at": {}, "entry_vol5": t.get("entry_vol_5m"),
                                    "liq": t.get("last_liq") or t.get("liq_at_entry")}

    def update(self, toks, allow_lookup=True):
        if not self.cfg["enabled"]:
            return
        with self.lock:
            self._pick_up()
            if not self.active:
                self._save()
                return
            need = [w["mint"] for w in self.active.values() if w["mint"] not in toks]
            if need and allow_lookup:
                try:
                    toks = {**toks, **self.desk.md.lookup(list(dict.fromkeys(need))[:30])}
                except Exception as e:
                    log.debug("postexit lookup failed: %s", e)
            now = clock.now().timestamp()
            for tid, w in list(self.active.items()):
                t_min = (now - w["t0"]) / 60
                tok = toks.get(w["mint"])
                if tok and "exit_vol5" not in w:   # conditions at the moment we sold (Grok's hold test, PR #8)
                    w["exit_vol5"], w["exit_liq"] = tok.get("vol_5m"), tok.get("liq_usd")
                if tok and tok.get("price_usd") and w["exit_px"] > 0:
                    r = tok["price_usd"] / w["exit_px"]
                    if r < 20 and r > 0.01:   # ignore broken quotes
                        w["hi"], w["lo"] = max(w["hi"], r), min(w["lo"], r)
                        for mark in (5, 15, 30):
                            if t_min >= mark and str(mark) not in w["at"]:
                                w["at"][str(mark)] = round((r - 1) * 100, 1)
                if t_min >= self.cfg["minutes"]:
                    self._finish(tid, w)
            self._save()

    def _finish(self, tid, w):
        self.active.pop(tid, None)
        row = {"id": tid, "symbol": w["symbol"], "mint": w["mint"], "playbook": w["playbook"], "exit_reason": w["exit_reason"],
               "pnl_pct": w["pnl_pct"], "mfe_pct": w["mfe_pct"], "max_after_pct": round((w["hi"] - 1) * 100, 1),
               "min_after_pct": round((w["lo"] - 1) * 100, 1), "after_5m": w["at"].get("5"), "after_15m": w["at"].get("15"),
               "after_30m": w["at"].get("30")}
        row["sold_early"] = row["max_after_pct"] >= 20   # ran 20%+ more after we sold
        # Grok's conviction-hold test (Tookie dips: liq >= $16k and 5m volume holding -> 54% new highs vs 34%): would a
        # 'still strong' hold have been on at our exit? Graded in net $ against max/min after exit at day end.
        liq, v0, v1 = w.get("exit_liq") or w.get("liq"), w.get("entry_vol5"), w.get("exit_vol5")
        row.update(exit_liq=liq, exit_vol5=v1, entry_vol5=v0,
                   hold_ok=bool(liq and liq >= 16000 and v0 and v1 is not None and v1 >= v0))
        self.done.append(row)
        log.info("POST_EXIT %s", json.dumps(row, separators=(",", ":"), default=str))

    def summary(self):
        """By exit reason: n, how often the coin ran 20%+ after we sold, median max after exit."""
        out = {}
        for r in self.done:
            k = (r.get("exit_reason") or "?").split(" (")[0].split(" -")[0]
            out.setdefault(k, []).append(r)
        res = {}
        for k, rows in out.items():
            ms = sorted(r["max_after_pct"] for r in rows)
            res[k] = {"n": len(rows), "sold_early": sum(1 for r in rows if r["sold_early"]), "median_max_after": ms[len(ms) // 2]}
        return res
