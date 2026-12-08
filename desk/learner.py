"""Self-learning loop for the pump strategy (paper only).

Every `every_n` (default 30) newly closed pump trades it:
  1. checks changes it made earlier: if the trades since a change average >= `revert_gap_pct` worse than the trades
     before it, the change is reverted (old weights / old exit plan restored);
  2. refits the entry brain (ridge toward the prior); the new weights are adopted only if they beat the current ones on
     the newest 30% of trades held out from the fit;
  3. re-picks each playbook's exit plan (stop, trail arm/give-back, time stop, no-green, partial TP) by replaying
     recorded price paths; a new plan is adopted only if it beats the current plan on the older 70% AND on the newest
     30% held out;
Every decision (adopt, keep, revert) is appended to tuner_state["decisions"], written to the audit log as
LEARNER_DECISION and announced in one short Telegram line. Entry-segment size cuts/boosts and disaster disables stay with
the segment tuner (desk/tuner.py), which already needs n>=15 and t-stat evidence and keeps 15% exploration."""
import copy
import logging
import time
import threading

from . import clock, exits
from .brain import PLAYBOOKS
from .tuner import _paired_stats

log = logging.getLogger("desk.learner")

DEFAULTS = {"playbook_off_min_n": 30, "starve_per_hour": 10, "starve_window_h": 2, "starve_step": 0.05,
            "top_band_min": 0.55, "cell_min_n": 20, "cell_window": 120, "cell_step": 0.25, "cell_min": 0.25, "cell_max": 1.5,
            "strict_min_n": 30, "strict_gap_pct": 5.0, "enabled": True, "every_n": 30, "revert_gap_pct": 3.0, "exit_min_n": 30, "exit_train_gain": 3.0,
            "exit_holdout_gain": 1.5, "holdout_frac": 0.3, "max_decisions_kept": 200}

# bounded candidate exit plans, expressed as changes to a playbook's plan
EXIT_GRID = [
    {}, {"stop_pct": 10}, {"stop_pct": 15}, {"activation_pct": 20}, {"activation_pct": 40}, {"trail_pct": 15},
    {"time_stop_minutes": 15}, {"time_stop_minutes": 45}, {"no_green_minutes": 3}, {"no_green_minutes": 5},
    {"no_green_minutes": None}, {"partial_tp_pct": None, "partial_frac": None}, {"partial_tp_pct": 40, "partial_frac": 0.5},
    {"partial_tp_pct": 100, "partial_frac": 0.5},   # "take initials out at 2x"
    {"partial_tp_pct": 10, "partial_frac": 1.0}, {"partial_tp_pct": 15, "partial_frac": 1.0},   # scalp take-profit (sell all)
    {"partial_tp_pct": 25, "partial_frac": 0.5},
    {"sell_spike_ratio": None}, {"vol_fade_frac": None}, {"vol_fade_frac": 0.5}, {"activation_pct": 20, "trail_pct": 8},
]


def is_pump(t):
    return (t.get("strategy") or "pump") == "pump"


def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def wpct(trades):
    """Dollar-weighted net return of a set of closed trades: total P&L $ / total $ put in, in %.
    A plain mean of per-trade % counts a $2 trade the same as a $100 one, so it can read +48%/trade while the wallet
    loses half (round 6, Dec 8). Every learner keep/revert decision is judged on this number instead."""
    size = sum(float(t.get("size_usd") or 0) for t in trades)
    if size <= 0:
        return mean([t.get("pnl_pct") or 0 for t in trades])
    return sum(float(t.get("pnl_usd") or 0) for t in trades) / size * 100


class Learner:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("learner") or {})}
        self.lock = threading.RLock()

    # ---- state lives inside tuner_state so the scoreboard sees it
    @property
    def tstate(self):
        return self.desk.tuner.state

    def lstate(self):
        st = self.tstate.setdefault("learner", {})
        st.setdefault("last_n", None)
        st.setdefault("pending", [])
        self.tstate.setdefault("decisions", [])
        return st

    def closed_pump(self):
        return [t for t in self.desk.tuner._closed() if is_pump(t) and t.get("pnl_pct") is not None]

    def day_end_only(self):
        """learner.schedule "day_end" (Dec 8): no brain changes during the trading day; one pass at the day's end."""
        return self.cfg.get("schedule") == "day_end"

    def maybe_run(self, force=False, day_end=False):
        if not self.cfg["enabled"]:
            return None
        if self.day_end_only() and not day_end:
            return None
        with self.lock:
            trades = self.closed_pump()
            st = self.lstate()
            n = len(trades)
            first = st["last_n"] is None   # first boot: learn from the trades already closed, then every 30
            if not force and not first and n - st["last_n"] < self.cfg["every_n"]:
                return None
            st["last_n"] = n
            out = []
            try:
                out += self.check_reverts(trades)
                out += self.refit_brain(trades)
                out += self.repick_exits(trades)
                out += self.tune_cells(trades)
                out += self.check_strictness(trades)
                out += self.check_playbooks(trades)
                out += self.check_starvation()
                out += self.refit_conviction(trades)
                out += self.check_styles()
                out += self.check_shadow_lab()
                out += self.check_regime(trades)
                cr = getattr(self.desk, "convrun", None)
                if cr is not None:   # learned conviction: refit on new scans (traded + skipped), tune top-tier size
                    for kind, text in cr.learn():
                        out.append(self._decide(kind, "adopt", text, {}))
            except Exception:
                log.exception("learner run failed")
            st["last_run_at"] = clock.iso()
            st["last_run_n"] = n
            self.desk.tuner._save()
            return out

    def maybe_starvation_check(self):
        """Wall-clock check every 20 min (not tied to trade count, which picky mode itself slows down)."""
        if self.day_end_only():
            return None
        with self.lock:
            st = self.lstate()
            last = st.get("last_starve_check") or 0
            if time.time() - last < 20 * 60:
                return None
            st["last_starve_check"] = time.time()
            if st.get("starvation_since") is None:
                st["starvation_since"] = time.time()
            out = [] if time.time() - st["starvation_since"] < self.cfg["starve_window_h"] * 3600 else self.check_starvation()
            self.desk.tuner._save()
            return out

    # ---- decisions
    def _decide(self, kind, verdict, text, extra=None, notify=True):
        d = {"ts": clock.iso(), "kind": kind, "verdict": verdict, "text": text, **(extra or {})}
        dec = self.tstate.setdefault("decisions", [])
        dec.append(d)
        del dec[:-self.cfg["max_decisions_kept"]]
        try:
            self.desk.audit.append("LEARNER", "LEARNER_DECISION", None, d)
        except Exception as e:
            log.warning("learner audit failed: %s", e)
        if notify and verdict in ("adopt", "revert"):
            self.desk.tuner._notify(f"🧠 learner: {text}")
        log.info("learner %s %s: %s", kind, verdict, text)
        return d

    def _pending(self, kind, key, before, after, n_at, baseline):
        self.lstate()["pending"].append({"kind": kind, "key": key, "before": before, "after": after, "n_at": n_at,
                                         "baseline_mean": round(baseline, 2), "ts": clock.iso()})

    def check_reverts(self, trades):
        st, out, keep = self.lstate(), [], []
        n, w = len(trades), self.cfg["every_n"]
        for p in st["pending"]:
            if n - p["n_at"] < w:
                keep.append(p)
                continue
            after = trades[p["n_at"]:p["n_at"] + w]
            m = wpct(after)
            if m <= p["baseline_mean"] - self.cfg["revert_gap_pct"]:
                self._restore(p)
                out.append(self._decide(p["kind"], "revert",
                                        f"reverted {p['kind']} {p['key']}: next {len(after)} trades {m:+.1f}% net on $ in vs "
                                        f"{p['baseline_mean']:+.1f}% before", {"key": p["key"]}))
            else:
                out.append(self._decide(p["kind"], "confirm",
                                        f"kept {p['kind']} {p['key']}: next {len(after)} trades {m:+.1f}% net on $ in vs "
                                        f"{p['baseline_mean']:+.1f}% before", {"key": p["key"]}, notify=False))
        st["pending"] = keep
        return out

    def check_regime(self, trades):
        """Tune market-heat size multipliers from trades that carry the heat at entry (bounded 0.1 steps, 0.6..1.4)."""
        rg = getattr(self.desk, "regime", None)
        if rg is None:
            return []
        rows = [t for t in trades if t.get("regime_heat") is not None][-200:]
        if len(rows) < 60:
            return []
        c = rg.cfg
        cold = [t["pnl_pct"] for t in rows if t["regime_heat"] < c["cold"]]
        hot = [t["pnl_pct"] for t in rows if t["regime_heat"] > c["hot"]]
        mid = [t["pnl_pct"] for t in rows if c["cold"] <= t["regime_heat"] <= c["hot"]]
        if len(mid) < 20:
            return []
        ov, out, m = {}, [], mean(mid)
        for key, side in (("mult_cold", cold), ("mult_hot", hot)):
            if len(side) < 20:
                continue
            gap = mean(side) - m
            if abs(gap) < 3.0:
                continue
            new = round(min(1.4, max(0.6, c[key] + (0.1 if gap > 0 else -0.1))), 2)
            if new != c[key]:
                ov[key] = new
                out.append(self._decide("regime", "adopt", f"market heat: {key} {c[key]} -> {new} ({len(side)} trades "
                                        f"{mean(side):+.1f}%/trade vs {m:+.1f}% in normal heat)", {"key": key}))
        if ov:
            c.update(ov)
            cur = self.desk.db.get_meta("regime_overrides") or {}
            self.desk.db.set_meta("regime_overrides", {**cur, **ov})
        return out

    def check_shadow_lab(self):
        """Adopt a shadow-lab variant that beat the live setup (see desk/shadowlab.py); revert watch as for other changes."""
        lab = getattr(self.desk, "lab", None)
        if lab is None or not lab.cfg.get("auto_promote", True):
            return []
        rep = lab.report()
        if not rep["promotable"]:
            return [self._decide("shadow_lab", "keep", "no shadow variant beat the live setup yet", {"report": {
                k: {kk: v.get(kk) for kk in ("trades", "usd_per_obs", "usd_per_trade")} for k, v in rep["variants"].items()}},
                notify=False)]
        from .shadowlab import VARIANTS
        from .brain import PLAYBOOKS
        live = [k for k in rep["promotable"] if VARIANTS[k].get("gates") or VARIANTS[k].get("scalp_plan")]
        if not live:   # round-5 flag variants (desk/r5.py) are switched on at a round start instead
            return [self._decide("shadow_lab", "keep", f"promotable r5 variants wait for the next round start: "
                                 f"{', '.join(rep['promotable'])}", {}, notify=False)]
        name = live[0]
        v, b = VARIANTS[name], self.desk.brain
        base = wpct(self.closed_pump()[-self.cfg["every_n"]:])
        n = len(self.closed_pump())
        if v.get("gates"):
            before = copy.deepcopy(b.state.get("gate_overrides") or {})
            b.state["gate_overrides"] = {**before, **v["gates"]}
            self._pending("gate_override", name, before, b.state["gate_overrides"], n, base)
        if v.get("scalp_plan"):
            ov = b.state.setdefault("exit_overrides", {})
            for pb, plan in PLAYBOOKS.items():
                if (plan.get("partial_frac") or 0) >= 0.999:
                    before = copy.deepcopy(ov.get(pb) or {})
                    ov[pb] = {**before, **v["scalp_plan"]}
                    self._pending("exit_plan", pb, before, ov[pb], n, base)
        b.state["shadow_lab_since"] = clock.iso()   # compare afresh against the new live setup
        b.state["version"] += 1
        b.save()
        s, c = rep["variants"][name], rep["variants"]["current"]
        return [self._decide("shadow_lab", "adopt", f"shadow variant {name} promoted: ${s['usd_per_obs']:+.3f} vs "
                             f"${c['usd_per_obs']:+.3f} per candidate ({s['trades']} vs {c['trades']} shadow trades)",
                             {"key": name})]

    def _restore(self, p):
        b = self.desk.brain
        if p["kind"] == "convrun_live":   # conviction plan did worse live -> back to the current plan
            cr = getattr(self.desk, "convrun", None)
            if cr is not None:
                cr.set_live(False)
            return
        if p["kind"] == "r5_flag":   # round-5 upgrade switched on at a round start -> switch it back off
            r5 = getattr(self.desk, "r5", None)
            if r5 is not None:
                r5.set_flag(p["key"], bool(p["before"]))
            return
        if p["kind"] == "gate_override":
            b.state["gate_overrides"] = copy.deepcopy(p["before"] or {})
            b.state["version"] += 1
        if p["kind"] == "brain_weights":
            b.state["weights"] = copy.deepcopy(p["before"])
            b.state["version"] += 1
        elif p["kind"] == "conviction_weights":
            cm = self.desk.conviction
            cm.state["weights"] = copy.deepcopy(p["before"])
            cm.state["version"] += 1
            cm.save()
        elif p["kind"] == "style":
            cm = self.desk.conviction
            ov = cm.state.setdefault("style_overrides", {})
            if p["before"] is None:
                ov.pop(p["key"], None)
            else:
                ov[p["key"]] = p["before"]
            cm.save()
        elif p["kind"] == "playbook_off":
            dis = b.state.setdefault("disabled_playbooks", [])
            if p["key"] in dis:
                dis.remove(p["key"])
            b.state["version"] += 1
        elif p["kind"] in ("cell_mult", "bands"):
            key = "cell_mult" if p["kind"] == "cell_mult" else "bands"
            d = b.state.setdefault(key, {})
            name = p["key"] if p["kind"] == "cell_mult" else p["key"]
            if p["before"] is None:
                d.pop(name, None)
            else:
                d[name] = p["before"]
            b.state["version"] += 1
        elif p["kind"] == "exit_plan":
            ov = b.state.setdefault("exit_overrides", {})
            if p["before"]:
                ov[p["key"]] = p["before"]
            else:
                ov.pop(p["key"], None)
            b.state["version"] += 1
        b.save()

    def refit_brain(self, trades):
        b = self.desk.brain
        shadows = self.desk.shadow.done_rows() if getattr(self.desk, "shadow", None) else []
        new, rep = b.fit_candidate(trades, self.cfg["holdout_frac"], shadows=shadows)
        b.state.setdefault("fits", []).append({"ts": clock.iso(), **rep, "adopted": bool(new)})
        b.state["fits"] = b.state["fits"][-30:]
        if not new:
            b.save()
            return [self._decide("brain_weights", "keep", f"entry model kept ({rep.get('note', '')}; n={rep['n']})",
                                 {"report": rep}, notify=False)]
        before = copy.deepcopy(b.state["weights"])
        moved = sorted(((k, new[k] - before.get(k, 0.0)) for k in new), key=lambda kv: -abs(kv[1]))[:3]
        b.state["weights"] = new
        b.state["version"] += 1
        b.state["n_trained"] = rep["n"]
        b.save()
        base = wpct(trades[-self.cfg["every_n"]:])
        self._pending("brain_weights", "entry_model", before, new, len(trades), base)
        mv = ", ".join(f"{k} {d:+.1f}" for k, d in moved)
        return [self._decide("brain_weights", "adopt",
                             f"entry model v{b.state['version']} adopted (holdout MSE {rep['mse_new']} vs {rep['mse_current']}, "
                             f"score spread {rep['spread_new']:+.1f} pts); biggest moves: {mv}", {"report": rep})]

    def repick_exits(self, trades):
        b, out = self.desk.brain, []
        by_pb = {}
        for t in trades:
            if t.get("playbook") in PLAYBOOKS and t.get("entry_ref"):
                by_pb.setdefault(t["playbook"], []).append(t)
        paths_of = self.desk.tuner.exit_tuner._paths if hasattr(self.desk.tuner, "exit_tuner") else None
        if paths_of is None:
            from .tuner import ExitTuner
            paths_of = ExitTuner(self.desk.tuner)._paths
        for pb, ts in by_pb.items():
            paths = paths_of([t["id"] for t in ts])
            ts = [t for t in ts if len(paths.get(t["id"], [])) >= 2]
            if len(ts) < self.cfg["exit_min_n"]:
                continue
            ov = (b.state.get("exit_overrides") or {}).get(pb, {})
            cur = {**PLAYBOOKS[pb], **ov}
            h = max(10, int(len(ts) * self.cfg["holdout_frac"]))
            tr, ho = ts[:-h], ts[-h:]

            def score(plan, rows):
                return [exits.replay(t, paths[t["id"]], plan)["pnl_pct"] for t in rows]
            cur_tr, cur_ho = score(cur, tr), score(cur, ho)
            best = None
            for g in EXIT_GRID[1:]:
                cand = {**cur, **g}
                if cand == cur:
                    continue
                n1, g1, t1 = _paired_stats([a - c for a, c in zip(score(cand, tr), cur_tr)])
                if g1 < self.cfg["exit_train_gain"] or t1 < 1.0:
                    continue
                n2, g2, _ = _paired_stats([a - c for a, c in zip(score(cand, ho), cur_ho)])
                if g2 >= self.cfg["exit_holdout_gain"] and (best is None or g1 + g2 > best[1] + best[2]):
                    best = (g, g1, g2, cand)
            if not best:
                out.append(self._decide("exit_plan", "keep", f"{pb}: no exit plan beat the current one in and out of sample "
                                        f"(n={len(ts)})", {"key": pb}, notify=False))
                continue
            g, g1, g2, cand = best
            newov = {k: v for k, v in cand.items() if PLAYBOOKS[pb].get(k) != v}
            ov_all = b.state.setdefault("exit_overrides", {})
            before = copy.deepcopy(ov_all.get(pb) or {})
            ov_all[pb] = newov
            b.state["version"] += 1
            b.save()
            self._pending("exit_plan", pb, before, newov, len(trades), wpct(ts[-self.cfg["every_n"]:]))
            chg = ", ".join(f"{k}={v}" for k, v in g.items())
            out.append(self._decide("exit_plan", "adopt", f"{pb} exits -> {chg} (replay {g1:+.1f} pts on older trades, "
                                    f"{g2:+.1f} pts on newest {len(ho)} held out)", {"key": pb, "plan": newov}))
        return out

    # ---- per-playbook / entry-kind sizing ("cells"), with a time holdout and auto-revert
    @staticmethod
    def cell_of(t):
        if not t.get("playbook"):
            return None
        return f"{t['playbook']}|{'confirmed' if t.get('confirmed') else 'direct'}"

    def tune_cells(self, trades):
        b, c, out = self.desk.brain, self.cfg, []
        cells = {}
        for t in trades[-c["cell_window"]:]:
            k = self.cell_of(t)
            if k and t.get("decision") != "explore":
                cells.setdefault(k, []).append(t["pnl_pct"])
        cm = b.state.setdefault("cell_mult", {})
        for k, v in cells.items():
            if len(v) < c["cell_min_n"]:
                continue
            h = int(len(v) * 0.6)
            old, new = v[:h], v[h:]
            n, m, tstat = _paired_stats(v)
            mo, mn = mean(old), mean(new)
            cur = float(cm.get(k, 1.0))
            nxt, why = cur, None
            if m <= -8 and tstat <= -1.5 and mo <= -5 and mn <= -5 and cur > c["cell_min"]:
                nxt, why = max(c["cell_min"], cur - c["cell_step"]), "keeps losing"
            elif m >= 3 and tstat >= 1.5 and mo >= 1 and mn >= 1 and cur < c["cell_max"]:
                nxt, why = min(c["cell_max"], cur + c["cell_step"]), "keeps working"
            if why:
                before = cm.get(k)
                cm[k] = nxt
                b.state["version"] += 1
                b.save()
                self._pending("cell_mult", k, before, nxt, len(trades), mean(v[-self.cfg["every_n"]:]))
                out.append(self._decide("cell_mult", "adopt",
                                        f"{k.replace('|', ' / ')} size {cur:g}x -> {nxt:g}x ({why}: n={n}, {m:+.1f}%/trade, "
                                        f"t={tstat:.1f}; older {mo:+.1f}%, newer {mn:+.1f}%)", {"key": k, "mult": nxt}))
        return out

    # ---- are the wait/skip filters too strict or too loose? (shadow results vs trades actually taken)
    def check_strictness(self, trades):
        sh = getattr(self.desk, "shadow", None)
        if sh is None:
            return []
        b, c = self.desk.brain, self.cfg
        rows = sh.done_rows(400)
        if not rows:
            return []
        since = rows[0]["ts"]
        taken = [t["pnl_pct"] for t in trades if (t.get("opened_at") or "") >= since and t.get("playbook")]
        waits = [r["sim_pnl"] for r in rows if r["decision"] in ("wait_confirm",) and not r.get("rule")]
        r1 = [r["sim_pnl"] for r in rows if r.get("rule") == "R1"]
        out = []
        if r1:
            out.append(self._decide("filters", "report", f"R1 (core rule, never auto-loosened): {len(r1)} skipped tops would have "
                                    f"made {mean(r1):+.1f}%/trade vs {mean(taken):+.1f}% on trades taken (n={len(taken)})",
                                    {"r1_n": len(r1), "r1_avg": round(mean(r1), 2)}, notify=False))
        if len(waits) < c["strict_min_n"] or len(taken) < c["strict_min_n"]:
            return out
        bands = b.state.setdefault("bands", {})
        qs = b.q("q_small")
        gap = mean(waits) - mean(taken)
        _, _, tw = _paired_stats([w - mean(taken) for w in waits])
        if gap >= c["strict_gap_pct"] and tw >= 2 and qs > 0.10:
            nq = round(max(0.10, qs - 0.05), 2)
            change = ("too strict", nq)
        elif gap <= -c["strict_gap_pct"] and tw <= -2 and mean(taken) < 0 and qs < 0.45:
            nq = round(min(0.45, qs + 0.05), 2)   # waits were right and entries lose: be choosier
            change = ("earning their keep; entries still lose -> choosier", nq)
        else:
            return out
        before = bands.get("q_small")
        bands["q_small"] = change[1]
        b.state["version"] += 1
        b.save()
        self._pending("bands", "q_small", before, change[1], len(trades), mean(taken[-c["every_n"]:]))
        out.append(self._decide("bands", "adopt", f"wait-for-confirmation filter {change[0]}: waited setups {mean(waits):+.1f}% "
                                f"(n={len(waits)}) vs taken {mean(taken):+.1f}% -> small-size band quantile {qs:.2f} -> {change[1]:.2f}",
                                {"key": "q_small", "value": change[1]}))
        return out

    # ---- drop playbooks that keep losing (old half and new half both clearly negative), auto-revert
    def check_playbooks(self, trades):
        b, c, out = self.desk.brain, self.cfg, []
        dis = b.state.setdefault("disabled_playbooks", [])
        by = {}
        for t in trades[-c["cell_window"]:]:
            if t.get("playbook") and t.get("decision") != "explore":
                by.setdefault(t["playbook"], []).append(t["pnl_pct"])
        for pb, v in by.items():
            if pb in dis or len(v) < c["playbook_off_min_n"]:
                continue
            h = int(len(v) * 0.6)
            _, m, tstat = _paired_stats(v)
            if m <= -8 and tstat <= -2 and mean(v[:h]) <= -5 and mean(v[h:]) <= -5:
                dis.append(pb)
                b.state["version"] += 1
                b.save()
                self._pending("playbook_off", pb, None, pb, len(trades), m)
                out.append(self._decide("playbook_off", "adopt", f"playbook {pb} switched off: n={len(v)}, {m:+.1f}%/trade "
                                        f"(t={tstat:.1f}); older half {mean(v[:h]):+.1f}%, newer {mean(v[h:]):+.1f}% -> only "
                                        f"confirmed pullbacks can enter", {"key": pb}))
        return out

    # ---- picky mode starving trades? loosen the top-score bar one step (never below 55%), auto-revert
    def check_starvation(self):
        import datetime
        b, c = self.desk.brain, self.cfg
        if not b.picky():
            return []
        since = clock.now() - datetime.timedelta(hours=c["starve_window_h"])
        rows = self.db.query("SELECT opened_at FROM trades WHERE opened_at >= ?", (clock.iso(since),))
        rate = len(rows) / c["starve_window_h"]
        if rate >= c["starve_per_hour"]:
            return []
        bands = b.state.setdefault("bands", {})
        qf = b.q("q_full")
        if qf <= c["top_band_min"]:
            return []
        nq = round(max(c["top_band_min"], qf - c["starve_step"]), 2)
        before = bands.get("q_full")
        bands["q_full"] = nq
        b.state["version"] += 1
        b.save()
        trades = self.closed_pump()
        self._pending("bands", "q_full", before, nq, len(trades), wpct(trades[-c["every_n"]:]))
        return [self._decide("bands", "adopt", f"pickiness loosened: only {rate:.1f} trades/hour over the last "
                             f"{c['starve_window_h']}h (target >= {c['starve_per_hour']}) -> top-score bar quantile {qf:.2f} -> {nq:.2f}",
                             {"key": "q_full", "value": nq})]

    def refit_conviction(self, trades):
        cm = getattr(self.desk, "conviction", None)
        if cm is None:
            return []
        new, rep = cm.fit_candidate(self.cfg["holdout_frac"])
        cm.state.setdefault("fits", []).append({"ts": clock.iso(), **rep, "adopted": bool(new)})
        cm.state["fits"] = cm.state["fits"][-30:]
        # high-conviction bucket proved itself? (n >= 30 closed, mean > 0, both halves >= 0) -> allow 15% size
        rows = [dict(r) for r in self.db.query("SELECT outcome_pct FROM brain_obs WHERE kind='closed' AND level='high' ORDER BY id")]
        v = [r["outcome_pct"] for r in rows if r["outcome_pct"] is not None]
        proven = len(v) >= cm.cfg["proven_min_n"] and mean(v) > 0 and mean(v[:len(v) // 2]) >= 0 and mean(v[len(v) // 2:]) >= 0
        cm.state["proven_high"] = bool(proven)
        if not new:
            cm.save()
            return [self._decide("conviction_weights", "keep", f"conviction model kept ({rep.get('note', '')}; n={rep['n']})",
                                 {"report": rep}, notify=False)]
        before = copy.deepcopy(cm.state["weights"])
        cm.state["weights"] = new
        cm.state["version"] += 1
        cm.save()
        self._pending("conviction_weights", "conviction_model", before, new, len(trades),
                      wpct(trades[-self.cfg["every_n"]:]))
        return [self._decide("conviction_weights", "adopt", f"conviction model v{cm.state['version']} adopted (holdout MSE "
                             f"{rep['mse_new']} vs {rep['mse_current']}, spread {rep['spread_new']:+.1f} pts)", {"report": rep})]

    def check_styles(self):
        """Scalp vs hold: per playbook x conviction level, look at trades that reached +15%. If most of them ran on to
        +50%, treat that profile as HOLD; if most faded into a loss, treat it as SCALP. Needs >= 10 such trades."""
        cm = getattr(self.desk, "conviction", None)
        if cm is None:
            return []
        rows = [dict(r) for r in self.db.query("SELECT playbook, level, mfe_pct, outcome_pct FROM brain_obs WHERE kind='closed'")]
        grp = {}
        for r in rows:
            if r.get("playbook") and r.get("level") and (r.get("mfe_pct") or 0) >= 15:
                grp.setdefault(f"{r['playbook']}|{r['level']}", []).append(r)
        ov = cm.state.setdefault("style_overrides", {})
        out = []
        for k, rs in grp.items():
            if len(rs) < 10:
                continue
            ran = sum(1 for r in rs if (r["mfe_pct"] or 0) >= 50) / len(rs)
            faded = sum(1 for r in rs if (r["outcome_pct"] or 0) < 0) / len(rs)
            cur = ov.get(k)
            want = "hold" if ran >= 0.4 else ("scalp" if faded >= 0.6 else None)
            if want and want != cur:
                ov[k] = want
                cm.save()
                trades = self.closed_pump()
                self._pending("style", k, cur, want, len(trades), wpct(trades[-self.cfg["every_n"]:]))
                out.append(self._decide("style", "adopt", f"{k.replace('|', ' / ')} -> {want.upper()}: of {len(rs)} trades that "
                                        f"reached +15%, {ran:.0%} ran to +50%, {faded:.0%} ended negative", {"key": k}))
        return out

    def summary(self):
        st = self.lstate()
        b = self.desk.brain
        return {"brain_version": b.state.get("version"), "weights": b.state.get("weights"),
                "exit_overrides": b.state.get("exit_overrides"), "cell_mult": b.state.get("cell_mult"),
                "bands": b.state.get("bands"), "pending": [{k: p[k] for k in ("kind", "key", "n_at", "baseline_mean")}
                                                                           for p in st["pending"]],
                "last_run_at": st.get("last_run_at"), "next_after_n": (st.get("last_n") or 0) + self.cfg["every_n"],
                "decisions": self.tstate.get("decisions", [])[-10:], "waiting": len(b.waitlist)}
