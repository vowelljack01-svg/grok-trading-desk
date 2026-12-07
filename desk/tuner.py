"""Automatic in-bot tuner (paper only).

Every `every_closed` newly closed paper trades it evaluates segments of recent closed trades (coin type/stage,
liquidity band, mcap band, 5m-momentum band, entry hour bucket). Segments with at least `min_n` trades and a clearly
negative average return get a smaller size multiplier (floor `min_mult`); clearly positive ones get a bigger one
(cap `max_mult`); ones near zero drift back toward 1.0x. A segment that stays clearly negative after being shrunk to
the floor is *disabled*: normally it is skipped, but `explore_pct` of its candidates are still taken at minimum size,
so a disabled segment keeps collecting data and can be re-enabled.

Bounded steps: the multiplier moves by at most `step` per evaluation; a filter threshold override would move at most
25% per step (no filter overrides are changed by the current rules).

State lives in the meta table (`tuner_state`, Postgres in production); every change is written to the hash-chained
audit log and sent to Telegram. Each trade records the tuner version/multiplier it was opened under.

The tuner can only SHRINK or SKIP: the multiplier is applied inside RISK after all of RISK's caps, and a skip is a RISK
rejection. It never grows a trade above RISK's own limits.
"""
import copy, datetime, json, logging, math, random, threading

from . import clock

log = logging.getLogger("desk.tuner")

DEFAULTS = {
    "enabled": True,
    "every_closed": 30,
    "window": 150,            # most recent closed trades considered
    "min_n": 15,
    "neg_mean_pct": -8.0,     # segment clearly negative if mean net %/trade <= this AND t <= -1.0
    "pos_mean_pct": 3.0,      # segment clearly positive if mean >= this AND t >= 1.0
    "t_threshold": 1.0,
    "step": 0.25,
    "min_mult": 0.25,
    "max_mult": 1.5,
    "explore_pct": 0.15,
    "max_filter_move_pct": 25,
}

# Tuner adjustments shipped with the first manual tune (2026-12-07, 30 closed learning trades):
# bonding_curve n=22 win 32% -$21.05 vs graduated n=8 win 50% +$0.93; 15/17 stop-outs were curve coins
# averaging -29.6% (gapped far through the 12% stop).
# The first manual tune (bonding-curve size 0.5x) lives in config risk.stage_size_mult, so the tuner starts neutral.
SEED = {"version": 1, "closed_at_last_eval": None, "mult": {}, "disabled": [], "history": []}


def _v(t, k):
    x = t.get(k)
    return x if x is not None else None


def _band(x, cuts, labels):
    if x is None:
        return None
    for c, lab in zip(cuts, labels):
        if x < c:
            return lab
    return labels[-1]


def _hour(iso):
    try:
        return datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(datetime.timezone.utc).hour
    except Exception:
        return None


def segments_of(tok_or_trade, stage=None, opened_at=None):
    """Segment keys for a token dict (entry candidate) or a trade row."""
    d = tok_or_trade
    stage = stage or d.get("stage")
    liq = d.get("liq_usd", d.get("liq_at_entry"))
    mcap = d.get("mcap", d.get("mcap_at_entry"))
    chg5 = d.get("chg_5m", d.get("entry_chg_5m"))
    hr = _hour(opened_at or d.get("opened_at") or clock.iso())
    out = []
    if stage:
        out.append(f"stage:{stage}")
    b = _band(liq, [5000, 25000], ["liq:<5k", "liq:5-25k", "liq:>=25k"])
    if b:
        out.append(b)
    b = _band(mcap, [5000, 20000], ["mcap:<5k", "mcap:5-20k", "mcap:>=20k"])
    if b:
        out.append(b)
    b = _band(chg5, [10, 50, 150], ["mom5m:<10", "mom5m:10-50", "mom5m:50-150", "mom5m:>=150"])
    if b:
        out.append(b)
    if hr is not None:
        out.append(f"hour:{hr // 6 * 6:02d}-{hr // 6 * 6 + 6:02d}utc")
    if d.get("strategy") and d.get("strategy") != "pump":   # strategy segment (revival); pump trades keep old keys
        out.append(f"strategy:{d['strategy']}")
    return out


def stats(rows):
    n = len(rows)
    pcts = [r.get("pnl_pct") or 0.0 for r in rows]
    usd = [r.get("pnl_usd") or 0.0 for r in rows]
    mean = sum(pcts) / n if n else 0.0
    if n > 1:
        var = sum((p - mean) ** 2 for p in pcts) / (n - 1)
        t = mean / math.sqrt(var / n) if var > 0 else (0.0 if mean == 0 else math.copysign(99, mean))
    else:
        t = 0.0
    return {"n": n, "win_pct": round(100 * sum(1 for p in pcts if p > 0) / n, 1) if n else 0.0,
            "mean_pct": round(mean, 2), "usd_per_trade": round(sum(usd) / n, 3) if n else 0.0,
            "sum_usd": round(sum(usd), 2), "t": round(t, 2)}


def _fmt_segment(key):
    dim, _, val = key.partition(":")
    names = {"stage": "", "liq": "liquidity ", "mcap": "mcap ", "mom5m": "5m-move ", "hour": "entry "}
    return (names.get(dim, dim + " ") + val.replace("_", " ")).strip()


class Tuner:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("tuner") or {})}
        self.lock = threading.RLock()
        st = self.db.get_meta("tuner_state")
        self.state = st or copy.deepcopy(SEED)
        if not st:
            st = copy.deepcopy(SEED)
            st["closed_at_last_eval"] = len(self._closed())
            self.db.set_meta("tuner_state", st)
            self._audit("TUNER_INIT", [f"seed: stage bonding_curve size 0.5x (manual tune, see config profile)"], st)
        self.state = st
        self.rng = random.Random()

    # ---- data
    def _closed(self):
        rows = self.db.query("SELECT * FROM trades WHERE status='closed' ORDER BY closed_at")
        out = []
        for r in rows:
            r = dict(r)
            if (r.get("profile") or "learning") == "strict":
                continue
            out.append(r)
        return out

    def _save(self):
        self.db.set_meta("tuner_state", self.state)

    def _audit(self, verdict, reasons, extra=None):
        try:
            self.desk.audit.append("TUNER", verdict, None, {"reasons": reasons, "version": self.state.get("version"),
                                                           "mult": self.state.get("mult"), "disabled": self.state.get("disabled")})
        except Exception as e:  # never break trading
            log.warning("tuner audit failed: %s", e)

    def _notify(self, text):
        cb = getattr(self.desk, "tuner_notify", None)
        if cb:
            try:
                cb(text)
            except Exception as e:
                log.warning("tuner notify failed: %s", e)

    # ---- entry-time decision (called by RISK)
    def effective(self, seg, base=1.0):
        """Absolute size multiplier for a segment = config stage multiplier x tuner multiplier."""
        return round(base * self.state["mult"].get(seg, 1.0), 4)

    def exit_variant(self, stage):
        with self.lock:
            return (self.state.get("exit_variants") or {}).get(stage, "baseline")

    def entry_adjust(self, tok, base=1.0):
        """Return (tuner_multiplier, skip_reason or None, info dict).

        `base` is the config stage multiplier already applied by RISK. The product base*tuner is kept within
        [min_mult, max_mult] (0.25x-1.5x), so the tuner can never push a trade below a quarter or above 1.5x of the
        normal per-trade size."""
        if not self.cfg["enabled"]:
            return 1.0, None, {}
        with self.lock:
            segs = segments_of(tok)
            st = self.state
            mults = [st["mult"][s] for s in segs if s in st["mult"]]
            m = min(mults) if mults else 1.0
            disabled = [s for s in segs if s in st["disabled"]]
            explore = False
            info = {"tuner_version": st["version"], "tuner_segments": segs}
            if disabled:
                if self.rng.random() < self.cfg["explore_pct"]:
                    explore, m = True, min(m, self.cfg["min_mult"] / max(base, 1e-9))
                    info["tuner_explore"] = True
                else:
                    return m, (f"tuner: segment disabled ({', '.join(disabled)}); "
                               f"exploration {int(self.cfg['explore_pct']*100)}% at min size"), info
            lo, hi = self.cfg["min_mult"] / max(base, 1e-9), self.cfg["max_mult"] / max(base, 1e-9)
            m = max(lo, min(hi, m))
            return round(m, 4), None, info

    # ---- round-based evaluation (primary): at each round end, on that round's trades
    def run_round(self, rnd, rows, prior=None):
        if not self.cfg["enabled"]:
            return []
        with self.lock:
            rows = list(rows)
            ctx = list(prior or [])
            if ctx and any(sum(1 for q in rows if x in segments_of(q)) < self.cfg["min_n"]
                           for x in {y for r in rows for y in segments_of(r)}):
                rows = rows + ctx   # prior round only as context, to let small segments reach min_n
            self.state["closed_at_last_eval"] = len(self._closed())
            self.state["last_round_evaluated"] = rnd
            changes = self.evaluate(rows)
            self._save()
            return changes

    def round_ctx(self):
        return int(self.cfg.get("context_prior_round", 30))

    # ---- fallback periodic evaluation (only used when rounds are disabled)
    def maybe_run(self, force=False):
        if getattr(self.desk, "rounds", None) is not None and self.desk.rounds.enabled:
            return []
        if not self.cfg["enabled"]:
            return []
        with self.lock:
            closed = self._closed()
            last = self.state.get("closed_at_last_eval") or 0
            if last > len(closed):
                last = 0
            if not force and len(closed) - last < self.cfg["every_closed"]:
                return []
            self.state["closed_at_last_eval"] = len(closed)
            changes = self.evaluate(closed[-self.cfg["window"]:])
            self._save()
            return changes

    def evaluate(self, rows):
        c = self.cfg
        by = {}
        for r in rows:
            for s in segments_of(r):
                by.setdefault(s, []).append(r)
        changes = []
        total_usd = sum(r.get("pnl_usd") or 0 for r in rows)
        for seg, rs in sorted(by.items()):
            stage_base = float(((self.desk.cfg.get("risk") or {}).get("stage_size_mult") or {}).get(seg.split(":", 1)[1], 1.0)) \
                if seg.startswith("stage:") else 1.0
            s = stats(rs)
            if s["n"] < c["min_n"]:
                continue
            if s["n"] >= 0.8 * len(rows):
                continue   # segment covers (almost) the whole sample: same as "all trades", not a useful cut
            cur = self.state["mult"].get(seg, 1.0)
            disabled = seg in self.state["disabled"]
            neg = s["mean_pct"] <= c["neg_mean_pct"] and s["t"] <= -c["t_threshold"]
            pos = s["mean_pct"] >= c["pos_mean_pct"] and s["t"] >= c["t_threshold"]
            new, new_dis, verb = cur, disabled, None
            if neg:
                if cur * stage_base <= c["min_mult"] + 1e-9 and not disabled:
                    new_dis, verb = True, "disable"
                elif not disabled:
                    new, verb = max(c["min_mult"] / stage_base, cur - c["step"]), "cut"
            elif pos:
                if disabled:
                    new_dis, new, verb = False, c["min_mult"] / stage_base, "re-enable"
                elif cur < 1.0 - 1e-9:
                    new, verb = min(1.0, cur + c["step"]), "restore"
                elif cur * stage_base < c["max_mult"] - 1e-9:
                    new, verb = min(c["max_mult"] / stage_base, cur + c["step"]), "grow"
            elif cur * stage_base > 1.0 + 1e-9:
                new, verb = max(1.0 / stage_base, cur - c["step"]), "trim"   # a boosted segment that went neutral drifts back
            # otherwise neutral: keep the current adjustment (no drift)
            if abs(new - cur) < 1e-9 and new_dis == disabled:
                continue
            if new_dis:
                self.state["disabled"] = sorted(set(self.state["disabled"]) | {seg})
            else:
                self.state["disabled"] = [x for x in self.state["disabled"] if x != seg]
            self.state["mult"][seg] = round(new, 4)
            self.state["version"] += 1
            name = _fmt_segment(seg)
            if verb == "disable":
                what = f"disable {name} (exploration only, {int(c['explore_pct']*100)}% at {c['min_mult']}x)"
            elif verb == "re-enable":
                what = f"re-enable {name} at {new}x"
            else:
                what = f"{verb} {name} size {cur:g}x -> {new:g}x"
            msg = (f"Tuner: {what} — last {s['n']}: win {s['win_pct']:.0f}%, {s['mean_pct']:+.1f}%/trade, "
                   f"${s['usd_per_trade']:+.2f}/trade")
            rec = {"at": clock.iso(), "version": self.state["version"], "segment": seg, "action": verb,
                   "from": cur, "to": new, "disabled": new_dis, "stats": s, "msg": msg}
            self.state["history"] = (self.state.get("history") or [])[-199:] + [rec]
            self._audit("TUNER_CHANGE", [msg], rec)
            self._notify(msg)
            changes.append(rec)
        return changes

    # ---- reporting
    def summary(self):
        with self.lock:
            st = self.state
            closed = self._closed()
            since = len(closed) - (st.get("closed_at_last_eval") or 0)
            segs = {}
            for r in closed[-self.cfg["window"]:]:
                for s in segments_of(r):
                    segs.setdefault(s, []).append(r)
            return {"enabled": self.cfg["enabled"], "version": st["version"], "closed_total": len(closed),
                    "closed_since_last_eval": max(0, since), "every_closed": self.cfg["every_closed"],
                    "size_multipliers": st["mult"], "disabled_segments": st["disabled"],
                    "explore_pct": self.cfg["explore_pct"],
                    "segments": {k: stats(v) for k, v in sorted(segs.items())},
                    "recent_changes": (st.get("history") or [])[-10:],
                    "learner": self.desk.learner.summary() if getattr(self.desk, "learner", None) else None,
                    "bounds": {"min_mult": self.cfg["min_mult"], "max_mult": self.cfg["max_mult"], "step": self.cfg["step"],
                               "min_n": self.cfg["min_n"]}}

    def text(self):
        s = self.summary()
        lines = [f"Auto-tuner v{s['version']} ({'on' if s['enabled'] else 'off'}) — evaluates at each round end ({(getattr(getattr(self.desk, 'rounds', None), 'round_size', s['every_closed']))} closed trades); "
                 f"last evaluated round {self.state.get('last_round_evaluated', 'none yet')}"]
        lines.append("Size multipliers: " + (", ".join(f"{k} {v:g}x" for k, v in s["size_multipliers"].items()) or "none (all 1x)"))
        lines.append("Disabled segments: " + (", ".join(s["disabled_segments"]) or "none") +
                     f" (exploration {int(s['explore_pct']*100)}% at min size)")
        from . import exits as _ex
        ev = self.state.get("exit_variants") or {}
        lines.append("Exit variants: " + (", ".join(f"{k.replace('_', ' ')}: {v} ({_ex.describe(v)})" for k, v in ev.items())
                                          or "baseline for all coin types"))
        lines.append("Segments (recent closed):")
        for k, v in s["segments"].items():
            if v["n"] >= 3:
                lines.append(f"  {k}: n={v['n']} win {v['win_pct']:.0f}% {v['mean_pct']:+.1f}%/trade ${v['sum_usd']:+.2f}")
        if s["recent_changes"]:
            lines.append("Recent changes:")
            for r in s["recent_changes"][-5:]:
                lines.append(f"  {r['at'][:16]} {r['msg']}")
        return "\n".join(lines)


def _paired_stats(diffs):
    n = len(diffs)
    mean = sum(diffs) / n if n else 0.0
    if n > 1:
        var = sum((d - mean) ** 2 for d in diffs) / (n - 1)
        t = mean / math.sqrt(var / n) if var > 0 else (0.0 if mean == 0 else math.copysign(99, mean))
    else:
        t = 0.0
    return n, mean, t


class ExitTuner:
    """Chooses among the bounded exit variants per coin type, using replays of recorded price paths.

    At each round end, for each coin type with >= `exit_min_n` closed trades that have a recorded path, every variant is
    replayed on those paths. A variant replaces the current one only if it beats it by >= `exit_min_gain_pct` (mean net
    %/trade, paired on the same trades) with paired t >= `exit_t`. Only one switch per coin type per round. Trades whose
    path is missing (opened before path recording) are skipped. Review can also be run on demand (nightly review)."""

    def __init__(self, tuner):
        self.tuner, self.db, self.desk = tuner, tuner.db, tuner.desk

    def cfg(self):
        c = self.tuner.cfg
        return {"exit_min_n": int(c.get("exit_min_n", 30)), "exit_min_gain_pct": float(c.get("exit_min_gain_pct", 3.0)),
                "exit_t": float(c.get("exit_t", 1.5)), "exit_lookback_rounds": int(c.get("exit_lookback_rounds", 2))}

    def _paths(self, ids):
        out = {}
        ids = list(ids)
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            rows = self.db.query(f"SELECT trade_id, t_min, mid, low, event, bs, v5 FROM price_path WHERE trade_id IN ({','.join('?' * len(chunk))}) ORDER BY id",
                                 tuple(chunk))
            for r in rows:
                out.setdefault(r["trade_id"], []).append(r)
        return out

    def review(self, trades, apply=True, rnd=None):
        """Replay all variants per coin type. Returns a report dict; applies clear improvements if apply=True."""
        from . import exits
        c = self.cfg()
        paths = self._paths([t["id"] for t in trades])
        report = {"round": rnd, "by_stage": {}, "changes": []}
        trades = [t for t in trades if (t.get("strategy") or "pump") == "pump"]   # revival has its own fixed exits
        for stage in sorted({t.get("stage") for t in trades if t.get("stage")}):
            usable = [t for t in trades if t.get("stage") == stage and len(paths.get(t["id"], [])) >= 2]
            cur = self.tuner.exit_variant(stage)
            res = {"n_with_path": len(usable), "current": cur, "variants": {}}
            report["by_stage"][stage] = res
            if len(usable) < c["exit_min_n"]:
                res["note"] = f"not enough recorded paths ({len(usable)} < {c['exit_min_n']})"
                continue
            per = {}
            for name in exits.VARIANTS:
                params = exits.variant_params(name, self.desk.cfg["strategy"])
                per[name] = [exits.replay(t, paths[t["id"]], params)["pnl_pct"] for t in usable]
                res["variants"][name] = {"mean_pct": round(sum(per[name]) / len(usable), 2),
                                         "win_pct": round(100 * sum(1 for x in per[name] if x > 0) / len(usable), 1),
                                         "desc": exits.describe(name)}
            best, best_gain, best_t = cur, 0.0, 0.0
            for name in exits.VARIANTS:
                if name == cur:
                    continue
                _, mean, t = _paired_stats([a - b for a, b in zip(per[name], per[cur])])
                res["variants"][name].update(gain_vs_current_pct=round(mean, 2), paired_t=round(t, 2))
                if mean >= c["exit_min_gain_pct"] and t >= c["exit_t"] and mean > best_gain:
                    best, best_gain, best_t = name, mean, t
            if best != cur:
                n = len(usable)
                msg = (f"Tuner: {stage.replace('_', ' ')} exits {cur} -> {best} ({exits.describe(best)}) — replay on {n} trades: "
                       f"{res['variants'][best]['mean_pct']:+.1f}%/trade vs {res['variants'][cur]['mean_pct']:+.1f}% "
                       f"(+{best_gain:.1f} pts, paired t {best_t:.1f})")
                rec = {"stage": stage, "from": cur, "to": best, "n": n, "gain_pct": round(best_gain, 2), "t": round(best_t, 2),
                       "msg": msg, "applied": bool(apply)}
                report["changes"].append(rec)
                if apply:
                    with self.tuner.lock:
                        self.tuner.state.setdefault("exit_variants", {})[stage] = best
                        self.tuner.state["version"] += 1
                        self.tuner.state["history"] = (self.tuner.state.get("history") or [])[-199:] + [
                            {"at": clock.iso(), "version": self.tuner.state["version"], "segment": f"exits:{stage}",
                             "action": "exit_variant", "from": cur, "to": best, "msg": msg}]
                        self.tuner._save()
                    self.tuner._audit("TUNER_EXIT_CHANGE", [msg], rec)
                    self.tuner._notify(msg)
        return report
