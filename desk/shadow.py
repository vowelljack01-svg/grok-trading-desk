"""Counterfactual ("shadow") tracking for setups the entry brain did NOT take (waits and skips), paper only.

For each waited/skipped setup we follow the coin's price for 30 minutes using prices the desk already fetches each scan
(plus one batched DexScreener lookup for the rest; no extra GeckoTerminal calls), record its high/low and its return at
15 and 30 minutes, and replay the playbook's exit plan on that path to get the net % the trade WOULD have made (with the
same slippage/fees). The learner compares these with the trades actually taken: if skipped setups would have made more
than entered ones, the filters are too strict; if far less, the filters are earning their keep. Shadow rows also become
(half-weight) training rows for the brain, so it learns from what it skipped, not only from what it bought."""
import json
import logging
import threading
import time

from . import clock, exits

log = logging.getLogger("desk.shadow")

DEFAULTS = {"enabled": True, "minutes": 30, "max_active": 60, "dedupe_minutes": 30}


class ShadowTracker:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("shadow") or {})}
        self.root_cfg = cfg
        self.active = {}     # shadow id -> state (in memory; a restart drops in-flight shadows)
        self.last_by_mint = {}
        self.lock = threading.RLock()

    def add(self, tok, decision):
        if not self.cfg["enabled"] or not tok.get("price_usd"):
            return None
        m = tok["mint"]
        with self.lock:
            if time.time() - self.last_by_mint.get(m, 0) < self.cfg["dedupe_minutes"] * 60 or len(self.active) >= self.cfg["max_active"]:
                return None
            self.last_by_mint[m] = time.time()
            sid = f"{m[:6]}-{int(time.time() * 1000)}"
            row = {"sid": sid, "mint": m, "symbol": tok.get("symbol"), "stage": tok.get("stage"), "ts": clock.iso(),
                   "decision": decision["action"], "rule": decision.get("rule"), "playbook": decision["playbook"],
                   "ev": decision["ev"], "ref_price": tok["price_usd"], "inputs": json.dumps(decision.get("inputs"), default=str),
                   "plan": json.dumps(decision["plan"]), "reasons": json.dumps(decision.get("reasons")), "done": 0,
                   "entered_later": 0, "brain_version": decision.get("version")}
            self.db.insert("shadow", row)
            self.active[sid] = {"row": row, "t0": time.time(), "path": [{"t_min": 0.0, "mid": tok["price_usd"], "low": None,
                                                                         "event": "open", "bs": None}], "hi": 1.0, "lo": 1.0}
            return sid

    def mark_entered(self, mint):
        with self.lock:
            for sid, st in self.active.items():
                if st["row"]["mint"] == mint:
                    st["entered"] = True

    def update(self, toks, allow_lookup=True):
        """Feed fresh prices (dict mint -> tok). Optionally looks up missing mints in one batched (<=30) call."""
        if not self.active:
            return
        need = [st["row"]["mint"] for st in self.active.values() if st["row"]["mint"] not in toks]
        if need and allow_lookup:
            try:
                toks = {**toks, **self.desk.md.lookup(list(dict.fromkeys(need))[:30])}
            except Exception as e:
                log.debug("shadow lookup failed: %s", e)
        now = time.time()
        with self.lock:
            for sid, st in list(self.active.items()):
                row = st["row"]
                t_min = (now - st["t0"]) / 60
                tok = toks.get(row["mint"])
                if tok and tok.get("price_usd"):
                    px = tok["price_usd"]
                    b, s = tok.get("buys_5m"), tok.get("sells_5m")
                    st["path"].append({"t_min": t_min, "mid": px, "low": None, "event": None,
                                       "bs": ((b or 0) + 1) / ((s or 0) + 1) if b is not None else None, "v5": tok.get("vol_5m")})
                    r = px / row["ref_price"]
                    st["hi"], st["lo"] = max(st["hi"], r), min(st["lo"], r)
                    if t_min >= 15 and st.get("ret15") is None:
                        st["ret15"] = (r - 1) * 100
                if t_min >= self.cfg["minutes"]:
                    self._finish(sid, st)

    def _finish(self, sid, st):
        row = st["row"]
        fcfg = (self.root_cfg.get("filters") or {}).get(row["stage"]) or {}
        slip, fee = fcfg.get("slippage_pct", 3.0), fcfg.get("fee_pct", 1.0)
        last = st["path"][-1]["mid"]
        trade = {"entry_ref": row["ref_price"], "fill_price": row["ref_price"] * (1 + slip / 100), "slippage_pct": slip,
                 "fee_pct": fee, "pnl_pct": exits.net_pnl_pct({"fill_price": row["ref_price"] * (1 + slip / 100),
                                                               "slippage_pct": slip, "fee_pct": fee}, last),
                 "vol_5m_at_entry": (json.loads(row["inputs"] or "{}") or {}).get("vol_5m")}
        try:
            sim = exits.replay(trade, st["path"], json.loads(row["plan"]))
        except Exception as e:
            sim = {"pnl_pct": None, "reason": f"error {e}"[:60]}
        self.db.execute("UPDATE shadow SET hi_pct=?, lo_pct=?, ret15=?, ret30=?, sim_pnl=?, sim_reason=?, done=1, entered_later=? WHERE sid=?",
                        (round((st["hi"] - 1) * 100, 2), round((st["lo"] - 1) * 100, 2), st.get("ret15"),
                         round((last / row["ref_price"] - 1) * 100, 2), sim.get("pnl_pct"), sim.get("reason"),
                         1 if st.get("entered") else 0, sid))
        self.active.pop(sid, None)
        cm = getattr(self.desk, "conviction", None)
        if cm is not None and not st.get("entered"):
            cm.record_shadow({**row, "sid": sid, "sim_pnl": sim.get("pnl_pct")})

    def done_rows(self, limit=2000):
        rows = self.db.query("SELECT * FROM shadow WHERE done=1 AND sim_pnl IS NOT NULL ORDER BY id DESC LIMIT ?", (limit,))
        out = []
        for r in rows:
            r = dict(r)
            for k in ("inputs", "plan", "reasons"):
                try:
                    r[k] = json.loads(r[k]) if isinstance(r.get(k), str) else r.get(k)
                except Exception:
                    pass
            out.append(r)
        return list(reversed(out))

    def summary(self):
        rows = self.done_rows(500)
        by = {}
        for r in rows:
            k = r["rule"] or r["decision"]
            by.setdefault(k, []).append(r["sim_pnl"])
        recent = self.db.query("SELECT ts, symbol, stage, decision, rule, playbook, ev, reasons, ret15, ret30, sim_pnl, done "
                               "FROM shadow ORDER BY id DESC LIMIT 25")
        rec = []
        for r in recent:
            r = dict(r)
            try:
                r["reasons"] = json.loads(r["reasons"]) if r.get("reasons") else None
            except Exception:
                pass
            rec.append(r)
        return {"active": len(self.active),
                "would_have_made": {k: {"n": len(v), "avg_sim_pnl_pct": round(sum(v) / len(v), 2)} for k, v in by.items()},
                "recent": rec}
