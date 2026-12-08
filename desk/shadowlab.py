"""Shadow lab: candidate rule variants run as no-money shadow strategies on every coin the entry brain evaluates (paper only).

For each brain decision we ask every variant "would you enter?" (same brain score, the variant's own R5/R6 gates) and with
which exit plan. If any variant enters, the coin's price is followed for `minutes` using the prices each scan already has
(+ one batched lookup of <= 30 missing coins every 4th scan), then each variant's exit plan is replayed on that path with
the stage's slippage/fees. One row per (observation, variant) goes to Postgres `shadow_lab` -- entered or not -- so variants
are compared on expected $ per OBSERVED candidate at a fixed reference size (a stricter filter that trades less is not
penalised or flattered by its trade count) as well as $/trade. The "current" variant is the live setup, shadowed the same
way, so the comparison is like for like.

Promotion check (surfaced in /api/summary, /brain and to the learner): a variant needs >= min_trades shadow trades, beats
"current" on $/observed candidate by > margin overall AND in the newer half of the window. The learner then adopts it
(gate_overrides / exit_overrides on the brain) with its usual revert watch."""
import json, logging, math, threading, time

from . import clock, exits

log = logging.getLogger("desk.shadowlab")

DEFAULTS = {"enabled": True, "minutes": 45, "max_active": 80, "dedupe_minutes": 30, "ref_usd": 5.0, "min_trades": 30,
            "margin_usd": 0.02, "window_rows": 4000, "auto_promote": True}

# Seed candidates. gates: overrides on the live R5/R6 gates. plan: overrides on the exit plan (only where the plan sells all
# at its scalp target, i.e. partial_frac >= 1).
VARIANTS = {
    "current": {},
    "r6_buyers_1.0x": {"gates": {"min_bsp_5m": 0.0}},
    "r6_buyers_1.2x": {"gates": {"min_bsp_5m": round(math.log(1.2), 4)}},
    "scalp_tp_15": {"scalp_plan": {"partial_tp_pct": 15}},
}


def variant_enters(v, d, gates):
    """Would variant v enter on brain decision d, given the live gates?"""
    if d.get("pre_gate") not in ("enter", "enter_small"):
        return False
    if v.get("require") and not v["require"](d):   # round-5 candidates (desk/r5.py): extra condition on the decision
        return False
    g = {**gates, **(v.get("gates") or {})}
    if d.get("confirmed") and (d.get("inputs") or {}).get("stage") == "bonding_curve" and g.get("skip_curve_confirmed"):
        return False
    if g.get("min_bsp_5m") is not None and (d.get("bsp") if d.get("bsp") is not None else 0.0) < g["min_bsp_5m"]:
        return False
    return True


def variant_plan(v, plan, d=None):
    if v.get("plan_fn"):   # per-decision plan (e.g. the conviction plan: top tier holds)
        return v["plan_fn"](d or {}, dict(plan or {}))
    p = dict(plan or {})
    if v.get("scalp_plan") and (p.get("partial_frac") or 0) >= 0.999:
        p.update(v["scalp_plan"])
    return p


class ShadowLab:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("shadow_lab") or {})}
        self.root_cfg = cfg
        self.active, self.last_by_mint = {}, {}
        self.lock = threading.RLock()
        self._last_save = 0.0
        self.restored = 0

    def observe(self, tok, d):
        if not self.cfg["enabled"] or not d or not tok.get("price_usd"):
            return None
        brain = getattr(self.desk, "brain", None)
        gates = brain.gates() if brain is not None else {}
        m = tok["mint"]
        with self.lock:
            if time.time() - self.last_by_mint.get(m, 0) < self.cfg["dedupe_minutes"] * 60 or len(self.active) >= self.cfg["max_active"]:
                return None
            only = d.get("only")   # tagged observations (e.g. r5 second_wave) are shadowed by their own variant only
            entries = {name: variant_plan(v, d.get("plan"), d) for name, v in VARIANTS.items()
                       if ((name in only) if only else not v.get("only_tagged")) and variant_enters(v, d, gates)}
            if not entries:
                return None
            self.last_by_mint[m] = time.time()
            oid = f"{m[:6]}-{int(time.time() * 1000)}"
            self.active[oid] = {"oid": oid, "mint": m, "symbol": tok.get("symbol"), "stage": tok.get("stage"),
                                "playbook": d.get("playbook"), "ts": clock.iso(), "t0": time.time(), "ref": tok["price_usd"],
                                "liq": tok.get("liq_usd"), "mcap": tok.get("mcap"),
                                "vol5": tok.get("vol_5m"), "entries": entries, "pre_gate": d.get("pre_gate"), "only": only,
                                "path": [{"t_min": 0.0, "mid": tok["price_usd"], "low": None, "event": "open", "bs": None}]}
            return oid

    def update(self, toks, allow_lookup=False):
        self.maybe_save()
        if not self.active:
            return
        need = [o["mint"] for o in self.active.values() if o["mint"] not in toks]
        if need and allow_lookup:
            try:
                toks = {**toks, **self.desk.md.lookup(list(dict.fromkeys(need))[:30])}
            except Exception as e:
                log.debug("shadow lab lookup failed: %s", e)
        now = time.time()
        with self.lock:
            for oid, o in list(self.active.items()):
                t_min = (now - o["t0"]) / 60
                tok = toks.get(o["mint"])
                if tok and tok.get("price_usd"):
                    b, s = tok.get("buys_5m"), tok.get("sells_5m")
                    o["path"].append({"t_min": t_min, "mid": tok["price_usd"], "low": None, "event": None,
                                      "bs": ((b or 0) + 1) / ((s or 0) + 1) if b is not None else None, "v5": tok.get("vol_5m")})
                if t_min >= self.cfg["minutes"]:
                    self._finish(oid, o)

    def _finish(self, oid, o):
        fcfg = (self.root_cfg.get("filters") or {}).get(o["stage"]) or {}
        slip, fee = fcfg.get("slippage_pct", 3.0), fcfg.get("fee_pct", 1.0)
        # same costs as a live fill (round-6 fix): price impact of the reference size against the pool depth on top of the
        # stage slippage (per side), and the fixed Solana tx cost on the buy and the sell (charged after the replay)
        from . import costs
        ref_usd = self.cfg["ref_usd"]
        try:
            slip += costs.impact_pct({"stage": o["stage"], "liq_usd": o.get("liq"), "mcap": o.get("mcap")}, ref_usd, self.desk, self.root_cfg)
            fixed_pct = 2 * costs.fixed_fee_usd(self.desk, self.root_cfg) / ref_usd * 100
        except Exception:
            fixed_pct = 0.0
        fill = o["ref"] * (1 + slip / 100)
        last = o["path"][-1]["mid"]
        trade = {"entry_ref": o["ref"], "fill_price": fill, "slippage_pct": slip, "fee_pct": fee, "entry_vol_5m": o.get("vol5"),
                 "pnl_pct": exits.net_pnl_pct({"fill_price": fill, "slippage_pct": slip, "fee_pct": fee}, last)}
        rows = []
        for name, v in VARIANTS.items():
            if (name not in o["only"]) if o.get("only") else v.get("only_tagged"):
                continue
            plan = o["entries"].get(name)
            pct, reason = None, None
            if plan is not None:
                try:
                    sim = exits.replay(trade, o["path"], plan)
                    pct, reason = round(sim["pnl_pct"] - fixed_pct, 3), sim.get("reason")
                except Exception as e:
                    reason = f"error {e}"[:60]
            rows.append({"oid": oid, "ts": o["ts"], "mint": o["mint"], "symbol": o["symbol"], "stage": o["stage"],
                         "playbook": o["playbook"], "variant": name, "entered": 1 if plan is not None else 0,
                         "sim_pct": pct, "sim_usd": round(self.cfg["ref_usd"] * pct / 100, 4) if pct is not None else 0.0,
                         "reason": reason, "points": len(o["path"])})
        try:
            self.db.insert_many("shadow_lab", rows)
        except Exception as e:
            log.warning("shadow_lab insert failed: %s", e)
        self.active.pop(oid, None)

    # ---- in-flight observations across restarts
    # Rows are only written when an observation reaches `minutes` (45). Every push to main redeploys the desk (7 deploys
    # between 7:12 and 8:37 PM CT on Dec 7), so in-memory observations kept dying before they finished: shadow_lab stayed
    # empty. The old leader saves in-flight observations on SIGTERM (and every save_every_s as a crash fallback); the new
    # leader restores them. Wall-clock t0 is kept, so time spent down still counts toward the 45 minutes.
    def save_state(self):
        try:
            with self.lock:
                data = {"saved": time.time(), "active": list(self.active.values()),
                        "last_by_mint": {m: ts for m, ts in self.last_by_mint.items() if time.time() - ts < 3600}}
            self.db.set_meta("shadow_lab_state", data)
            self._last_save = time.time()
        except Exception as e:
            log.warning("shadow lab state save failed: %s", e)

    def load_state(self):
        try:
            st = self.db.get_meta("shadow_lab_state")
            if not st or time.time() - st.get("saved", 0) > 3 * 3600:
                return 0
            with self.lock:
                for o in st.get("active") or []:
                    self.active.setdefault(o["oid"], o)
                for m, ts in (st.get("last_by_mint") or {}).items():
                    self.last_by_mint.setdefault(m, ts)
                self.restored = len(st.get("active") or [])
            log.info("shadow lab restored %d in-flight observations", self.restored)
            return self.restored
        except Exception as e:
            log.warning("shadow lab state restore failed: %s", e)
            return 0

    def maybe_save(self):
        if time.time() - self._last_save >= self.cfg.get("save_every_s", 300):
            self.save_state()

    # ---- comparison
    def _rows(self, since=None):
        q = "SELECT oid, ts, variant, entered, sim_pct, sim_usd FROM shadow_lab"
        args = ()
        if since:
            q += " WHERE ts >= ?"
            args = (since,)
        return [dict(r) for r in self.db.query(q + " ORDER BY id DESC LIMIT ?", args + (self.cfg["window_rows"],))][::-1]

    @staticmethod
    def _stats(rows):
        tr = [r for r in rows if r["entered"] and r["sim_pct"] is not None]
        n_obs = len({r["oid"] for r in rows})
        tot = sum(r["sim_usd"] or 0 for r in tr)
        return {"obs": n_obs, "trades": len(tr), "win_rate": round(100 * sum(1 for r in tr if r["sim_pct"] > 0) / len(tr), 1) if tr else None,
                "avg_pct": round(sum(r["sim_pct"] for r in tr) / len(tr), 2) if tr else None,
                "usd_per_trade": round(tot / len(tr), 4) if tr else None, "usd_per_obs": round(tot / n_obs, 4) if n_obs else None,
                "total_usd": round(tot, 3)}

    def report(self):
        brain = getattr(self.desk, "brain", None)
        since = (brain.state.get("shadow_lab_since") if brain is not None else None)
        rows = self._rows(since)
        oids = sorted({r["oid"] for r in rows}, key=lambda k: next(r["ts"] for r in rows if r["oid"] == k))
        newer = set(oids[len(oids) // 2:])
        out = {}
        for name in VARIANTS:
            vr = [r for r in rows if r["variant"] == name]
            out[name] = {**self._stats(vr), "newer_half": self._stats([r for r in vr if r["oid"] in newer])}
        cur = out.get("current") or {}
        promotable = []
        for name, s in out.items():
            if name == "current" or not cur.get("trades") or VARIANTS[name].get("only_tagged"):
                continue
            ok = (s["trades"] >= self.cfg["min_trades"] and cur["trades"] >= self.cfg["min_trades"]
                  and (s["usd_per_obs"] or 0) > (cur["usd_per_obs"] or 0) + self.cfg["margin_usd"]
                  and (s["newer_half"]["usd_per_obs"] or 0) > (cur["newer_half"]["usd_per_obs"] or 0))
            s["promotable"] = ok
            if ok:
                promotable.append(name)
        promotable.sort(key=lambda k: -(out[k]["usd_per_obs"] or 0))
        return {"variants": out, "promotable": promotable, "active": len(self.active), "since": since,
                "rule": f">= {self.cfg['min_trades']} shadow trades, beats current on $/observed candidate by > ${self.cfg['margin_usd']} "
                        f"overall and in the newer half (ref size ${self.cfg['ref_usd']:.0f})"}

    def summary(self):
        try:
            return self.report()
        except Exception as e:
            return {"error": str(e)[:120]}
