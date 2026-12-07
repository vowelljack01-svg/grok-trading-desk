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
import threading

from . import clock, exits
from .brain import PLAYBOOKS
from .tuner import _paired_stats

log = logging.getLogger("desk.learner")

DEFAULTS = {"enabled": True, "every_n": 30, "revert_gap_pct": 3.0, "exit_min_n": 30, "exit_train_gain": 3.0,
            "exit_holdout_gain": 1.5, "holdout_frac": 0.3, "max_decisions_kept": 200}

# bounded candidate exit plans, expressed as changes to a playbook's plan
EXIT_GRID = [
    {}, {"stop_pct": 10}, {"stop_pct": 15}, {"activation_pct": 20}, {"activation_pct": 40}, {"trail_pct": 15},
    {"time_stop_minutes": 15}, {"time_stop_minutes": 45}, {"no_green_minutes": 3}, {"no_green_minutes": 5},
    {"no_green_minutes": None}, {"partial_tp_pct": None, "partial_frac": None}, {"partial_tp_pct": 40, "partial_frac": 0.5},
    {"partial_tp_pct": 100, "partial_frac": 0.5},   # "take initials out at 2x"
    {"sell_spike_ratio": None}, {"vol_fade_frac": None}, {"vol_fade_frac": 0.5}, {"activation_pct": 20, "trail_pct": 8},
]


def is_pump(t):
    return (t.get("strategy") or "pump") == "pump"


def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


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

    def maybe_run(self, force=False):
        if not self.cfg["enabled"]:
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
            except Exception:
                log.exception("learner run failed")
            st["last_run_at"] = clock.iso()
            st["last_run_n"] = n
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
            after = [t["pnl_pct"] for t in trades[p["n_at"]:p["n_at"] + w]]
            m = mean(after)
            if m <= p["baseline_mean"] - self.cfg["revert_gap_pct"]:
                self._restore(p)
                out.append(self._decide(p["kind"], "revert",
                                        f"reverted {p['kind']} {p['key']}: next {len(after)} trades {m:+.1f}%/trade vs "
                                        f"{p['baseline_mean']:+.1f}% before", {"key": p["key"]}))
            else:
                out.append(self._decide(p["kind"], "confirm",
                                        f"kept {p['kind']} {p['key']}: next {len(after)} trades {m:+.1f}%/trade vs "
                                        f"{p['baseline_mean']:+.1f}% before", {"key": p["key"]}, notify=False))
        st["pending"] = keep
        return out

    def _restore(self, p):
        b = self.desk.brain
        if p["kind"] == "brain_weights":
            b.state["weights"] = copy.deepcopy(p["before"])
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
        new, rep = b.fit_candidate(trades, self.cfg["holdout_frac"])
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
        base = mean([t["pnl_pct"] for t in trades[-self.cfg["every_n"]:]])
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
            self._pending("exit_plan", pb, before, newov, len(trades), mean([t["pnl_pct"] for t in ts[-self.cfg["every_n"]:]]))
            chg = ", ".join(f"{k}={v}" for k, v in g.items())
            out.append(self._decide("exit_plan", "adopt", f"{pb} exits -> {chg} (replay {g1:+.1f} pts on older trades, "
                                    f"{g2:+.1f} pts on newest {len(ho)} held out)", {"key": pb, "plan": newov}))
        return out

    def summary(self):
        st = self.lstate()
        b = self.desk.brain
        return {"brain_version": b.state.get("version"), "weights": b.state.get("weights"),
                "exit_overrides": b.state.get("exit_overrides"), "pending": [{k: p[k] for k in ("kind", "key", "n_at", "baseline_mean")}
                                                                           for p in st["pending"]],
                "last_run_at": st.get("last_run_at"), "next_after_n": (st.get("last_n") or 0) + self.cfg["every_n"],
                "decisions": self.tstate.get("decisions", [])[-10:], "waiting": len(b.waitlist)}
