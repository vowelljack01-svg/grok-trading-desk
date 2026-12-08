"""Trading rounds: every `trades_per_round` (100) closed paper trades ends a round.

At a round end (runs on the leader instance, under the book lock):
1. the round's summary is computed (P&L $ and % on the $100 round start, win rate, avg per trade),
2. the auto-tuner evaluates that round's trades (plus the previous round as context only for segments under min-n),
3. the paper balance is reset to the starting $100, and the next round starts.

Open-position rule: positions still open at the reset carry over. Each open position is re-based to its current
liquidation value (what it would fetch if sold now, after slippage and fees), so the new round starts at exactly
$100 and a carried position's P&L from that point counts in the new round. Trades are tagged with the round they
CLOSE in (open ones carry the current round), so every closed trade belongs to exactly one round. The full trade
history stays in Postgres; nothing is deleted.

Wallet size (owner, Dec 7 10:11 PM CT: "work off a 500 dollar wallet not a 100"): each round records its own start
balance (state["start_balance"]; rounds before the switch were $100). When config starting_balance_usd differs from the
current round's start, check() runs switch_capital(): the current round is closed early as a PARTIAL round (its trades
and stats kept, no tuner run), open positions are re-based exactly as at a normal round end, and the next round starts at
the new balance. Rounds are compared on % of their own start and avg %/trade, so $100-era and $500-era rounds line up.
"""
import json, logging

from . import clock

log = logging.getLogger("desk.rounds")


# One-off rollovers shipped with the code (owner, Dec 8 6:33 AM CT): end round 6 early as a partial round and start
# round 7 at $500. Runs once: switch_capital records it as done in meta round_rollover_request.
BUILTIN_ROLLOVERS = {6: {"from_round": 6, "to_balance": 500.0,
                         "why": "owner: end round 6 early (guard paused it at -53%); round 7 starts at $500"}}


class Rounds:
    def __init__(self, desk, cfg):
        self.desk, self.db, self.book = desk, desk.db, desk.book
        rc = cfg.get("rounds") or {}
        self.enabled = rc.get("enabled", True)
        self.round_size = int(rc.get("trades_per_round", rc.get("round_size", 100)))
        # "daily" (Jack, Dec 8 7:51 AM CT): one round = one trading day (midnight-midnight America/Chicago), trade as much
        # as the setups allow, learn once at the end of the day, compare day after day. "trades": every round_size trades.
        self.mode = rc.get("mode", "trades")
        self.cfg = cfg
        self.target_balance = float(cfg.get("starting_balance_usd", 100))
        st = self.db.get_meta("rounds_state")
        if not st:
            st = {"current": 1, "started_at": clock.iso(), "history": [], "start_balance": self.target_balance}
            self.db.set_meta("rounds_state", st)
            self.db.execute('UPDATE trades SET "round"=? WHERE "round" IS NULL', (1,))  # existing history = round 1
        self.state = st
        if "start_balance" not in st:   # rounds tracked before per-round start balances: the $100 era
            st["start_balance"] = 100.0
            self.db.set_meta("rounds_state", st)

    @property
    def start_balance(self):
        """The CURRENT round's start balance."""
        return float(self.state.get("start_balance") or 100.0)

    @staticmethod
    def start_of(rec):
        return float((rec or {}).get("start_balance") or 100.0)

    def current(self):
        return int(self.state["current"])

    def _tag_untagged(self):
        """Closed/open trades written without a round tag (direct DB writes, trades opened before tagging) get the
        current round, so the scorecard and the round counter agree."""
        try:
            self.db.execute('UPDATE trades SET "round"=? WHERE "round" IS NULL', (self.current(),))
        except Exception as e:
            log.warning("round tagging failed: %s", e)

    def _closed_in_round(self, rnd):
        if rnd == 1:  # include closed trades written without a round tag (they belong to the first round)
            return [dict(r) for r in self.db.query(
                'SELECT * FROM trades WHERE status=\'closed\' AND ("round"=? OR "round" IS NULL) ORDER BY closed_at', (rnd,))]
        return [dict(r) for r in self.db.query(
            'SELECT * FROM trades WHERE status=\'closed\' AND "round"=? ORDER BY closed_at', (rnd,))]

    def round_stats(self, rows, start=None):
        start = float(start or self.start_balance)
        n = len(rows)
        pnl = sum(r.get("pnl_usd") or 0 for r in rows)
        wins = sum(1 for r in rows if (r.get("pnl_usd") or 0) > 0)
        return {"closed": n, "pnl_usd": round(pnl, 2), "pnl_pct_on_start": round(pnl / start * 100, 2),
                "start_balance": start,
                "win_rate_pct": round(100 * wins / n, 1) if n else 0.0,
                "avg_usd_per_trade": round(pnl / n, 3) if n else 0.0,
                "avg_pct_per_trade": round(net_pct_on_size(rows), 2) if n else 0.0,
                "avg_pct_unweighted": round(sum(r.get("pnl_pct") or 0 for r in rows) / n, 2) if n else 0.0}

    def check(self):
        if not self.enabled:
            return None
        with self.book.lock:
            self._tag_untagged()
            req = self.db.get_meta("round_rollover_request")   # one-off: close the round early as partial, start the next
            built = BUILTIN_ROLLOVERS.get(self.current())
            if built and not req:
                req = dict(built)
            if req and not req.get("done") and req.get("from_round", self.current()) == self.current():
                return self.switch_capital(request=req)
            if abs(self.target_balance - self.start_balance) > 0.01:
                return self.switch_capital()
            if self.mode == "daily":
                return self.end_round() if self.day_over() else None
            rows = self._closed_in_round(self.current())
            if len(rows) >= self.round_size:
                return self.end_round(rows)
        return None

    def day_over(self):
        """Daily mode: the current round started on an earlier trading day than today."""
        started = self.state.get("started_at")
        return bool(started) and clock.local_day(self.cfg, clock.parse(started)) != clock.local_day(self.cfg)

    def on_close(self, trade):
        """Tag a just-closed trade with the current round, then end the round if it is full."""
        if not self.enabled:
            return None
        with self.book.lock:
            if trade.get("round") != self.current():
                trade["round"] = self.current()
                self.db.execute('UPDATE trades SET "round"=? WHERE id=?', (self.current(), trade["id"]))
            if self.mode == "daily":
                return self.end_round() if self.day_over() else None
            rows = self._closed_in_round(self.current())
            if len(rows) >= self.round_size:
                return self.end_round(rows)
        return None

    def _rebase_open_positions(self):
        """Re-base carried open positions to their current liquidation value."""
        out = []
        for t in list(self.book.open.values()):
            lv = self.book.liq_value(t)
            out.append({"id": t["id"], "symbol": t["symbol"], "old_cost": t["size_usd"] + (t.get("entry_fee") or 0),
                        "rebased_to": round(lv, 4)})
            t["size_usd"], t["entry_fee"] = round(lv, 6), 0.0
            t["round"] = self.current() + 1   # carried position now belongs to the new round
            self.db.upsert_trade(t)
        return out

    def end_round(self, rows=None):
        with self.book.lock:
            rnd = self.current()
            rows = rows if rows is not None else self._closed_in_round(rnd)
            stats = self.round_stats(rows)
            eq_before = self.book.equity()
            learner = getattr(self.desk, "learner", None)
            if learner is not None and self.mode == "daily":   # the one learning pass of the day
                try:
                    learner.maybe_run(force=True, day_end=True)
                except Exception as e:
                    log.exception("end-of-day learner failed: %s", e)
            tuner = getattr(self.desk, "tuner", None)
            changes = []
            if tuner is not None:
                try:
                    changes = tuner.run_round(rnd, rows, self._closed_in_round(rnd - 1) if rnd > 1 else [])
                except Exception as e:
                    log.exception("tuner failed at round end: %s", e)
                try:
                    from .tuner import ExitTuner
                    lb = int(tuner.cfg.get("exit_lookback_rounds", 2))
                    pool = list(rows)
                    for k in range(1, lb):
                        pool += self._closed_in_round(rnd - k) if rnd - k >= 1 else []
                    rep = ExitTuner(tuner).review(pool, apply=True, rnd=rnd)
                    changes = list(changes) + rep["changes"]
                    self.last_exit_review = rep
                except Exception as e:
                    log.exception("exit-variant review failed at round end: %s", e)
            carried = self._rebase_open_positions()
            open_val = sum(self.book.liq_value(t) for t in self.book.open.values())
            new = self.target_balance
            self.book.cash = new - open_val
            self.book.save_cash()
            d = self.db.get_meta("day")
            if d:  # keep "today" P&L continuous across the reset (shift the day's baseline by the reset amount)
                d["start_equity"] = round(d["start_equity"] + (new - eq_before), 6)
                self.db.set_meta("day", d)
            rec = {"round": rnd, "started_at": self.state.get("started_at"), "ended_at": clock.iso(), **stats,
                   "equity_before_reset": round(eq_before, 2), "reset_to": new,
                   "carried_open": carried, "tuner_changes": [c["msg"] for c in changes],
                   "tuner_version": tuner.state["version"] if tuner is not None else None}
            self.state["history"] = (self.state.get("history") or []) + [rec]
            self.state["current"] = rnd + 1
            self.state["started_at"] = clock.iso()
            self.state["start_balance"] = new
            self.db.set_meta("rounds_state", self.state)
            self.book.record_equity(source=f"round_{rnd}_reset")
            r5 = getattr(self.desk, "r5", None)
            if r5 is not None:   # round-5 upgrades: switch on the ones whose evidence is positive (learner revert watch)
                try:
                    r5.on_round_start(rnd + 1)
                except Exception as e:
                    log.warning("r5 round-start hook failed: %s", e)
            self._new_round_resets(rnd + 1)
            try:
                self.desk.audit.append("TUNER", "ROUND_END", None, rec)
            except Exception as e:
                log.warning("round audit failed: %s", e)
        msg = self.summary_text(rec)
        cb = getattr(self.desk, "tuner_notify", None)
        if cb:
            try:
                cb(msg)
            except Exception as e:
                log.warning("round notify failed: %s", e)
        log.info(msg.replace("\n", " | "))
        return rec

    def switch_capital(self, request=None):
        """Close the current round early as a partial round and start the next one at target_balance (history kept).
        request: a one-off rollover (meta round_rollover_request {"to_balance": 500, "why": ...}); same mechanics."""
        with self.book.lock:
            if request:
                req = self.db.get_meta("round_rollover_request") or {}
                if req.get("done"):
                    return None
                self.db.set_meta("round_rollover_request", {**request, "done": True, "done_at": clock.iso()})
            rnd, old = self.current(), self.start_balance
            new = float((request or {}).get("to_balance") or self.target_balance)
            rows = self._closed_in_round(rnd)
            stats = self.round_stats(rows, old)
            eq_before = self.book.equity()
            carried = self._rebase_open_positions()
            open_val = sum(self.book.liq_value(t) for t in self.book.open.values())
            self.book.cash = new - open_val
            self.book.save_cash()
            d = self.db.get_meta("day")
            if d:   # "today" P&L stays continuous across the deposit
                d["start_equity"] = round(d["start_equity"] + (new - eq_before), 6)
                self.db.set_meta("day", d)
            self.db.set_meta("starting_balance", new)
            self.book.starting_balance = new
            why = (f"owner: round ended early at {len(rows)} trades (partial); next round starts at ${new:.0f}" if request
                   else f"wallet switch ${old:.0f} -> ${new:.0f} (owner); round closed early at {len(rows)} trades")
            rec = {"round": rnd, "started_at": self.state.get("started_at"), "ended_at": clock.iso(), **stats,
                   "equity_before_reset": round(eq_before, 2), "reset_to": new, "partial": True, "end_reason": why,
                   "carried_open": carried, "tuner_changes": [], "tuner_version": None}
            self.state["history"] = (self.state.get("history") or []) + [rec]
            self.state["current"] = rnd + 1
            self.state["started_at"] = clock.iso()
            self.state["start_balance"] = new
            self.db.set_meta("rounds_state", self.state)
            self.book.record_equity(source=f"capital_switch_{int(new)}")
            try:
                self.desk.audit.append("RISK", "CAPITAL_SWITCH", None, rec)
            except Exception as e:
                log.warning("capital switch audit failed: %s", e)
            self._new_round_resets(rnd + 1)
        msg = (f"💵 Wallet now ${new:.0f} (was ${old:.0f}). Round {rnd} closed early as a partial round: {stats['closed']} trades, "
               f"P&L ${stats['pnl_usd']:+.2f} ({stats['pnl_pct_on_start']:+.1f}% of its ${old:.0f} start), avg "
               f"{stats['avg_pct_per_trade']:+.1f}% net on $ traded. Round {rnd + 1} starts now on ${new:.0f}; rounds compare in % of start.")
        cb = getattr(self.desk, "tuner_notify", None)
        if cb:
            try:
                cb(msg)
            except Exception as e:
                log.warning("capital switch notify failed: %s", e)
        log.info(msg)
        return rec

    def _new_round_resets(self, rnd):
        """Every round start: the round guard (peak, profit floor, pause) and the top-tier proof ladder start fresh."""
        g = getattr(self.desk, "guard", None)
        if g is not None:
            try:
                g.reset(rnd, self.start_balance)
            except Exception as e:
                log.warning("round guard reset failed: %s", e)
        cr = getattr(self.desk, "convrun", None)
        if cr is not None:
            try:
                cr.state["top_rung"], cr.state["rung_since"] = 0, clock.iso()
                cr._save()
            except Exception as e:
                log.warning("size ladder reset failed: %s", e)
        try:
            self.desk.audit.append("RISK", "ROUND_START_RESETS", None, {"round": rnd, "start_balance": self.start_balance})
        except Exception:
            pass

    def summary_text(self, rec):
        st = self.start_of(rec)
        lines = [f"🏁 Round {rec['round']} complete: {rec['closed']} closed trades",
                 f"P&L ${rec['pnl_usd']:+.2f} ({rec['pnl_pct_on_start']:+.1f}% on ${st:.0f}) · "
                 f"win {rec['win_rate_pct']:.0f}% · avg ${rec['avg_usd_per_trade']:+.2f}/trade ({rec['avg_pct_per_trade']:+.1f}%)",
                 f"Balance reset to ${rec['reset_to']:.0f} (was ${rec['equity_before_reset']:.2f})"
                 + (f"; {len(rec['carried_open'])} open position(s) carried over, re-based at current value"
                    if rec["carried_open"] else "")]
        if rec["tuner_changes"]:
            lines.append("Tuner changes:")
            lines += [f"• {m}" for m in rec["tuner_changes"]]
        else:
            lines.append("Tuner: no changes this round")
        lines.append(f"Round {rec['round'] + 1} starts now.")
        try:
            lines += ["", comparison_text(RoundComparison(self).build())]
        except Exception as e:
            log.warning("round comparison failed: %s", e)
        return "\n".join(lines)

    def headline(self):
        """Headline P&L = current balance vs the current round's start balance (resets to $0 at each round end)."""
        cur = self.current()
        eq = self.book.equity()
        n = len(self._closed_in_round(cur))
        pnl = round(eq - self.start_balance, 2)
        return {"round": cur, "label": f"Round {cur}", "start_balance": self.start_balance,
                "started_at": self.state.get("started_at"), "balance": round(eq, 2),
                "pnl_usd": pnl, "pnl_pct": round(pnl / self.start_balance * 100, 2) if self.start_balance else None,
                "closed": n, "size": self.round_size,
                "progress": f"{n} trades today" if self.mode == "daily" else f"{n}/{self.round_size}", "guard": self._guard(),
                "all_time_pnl_usd": self.all_time_pnl(eq)}

    def all_time_pnl(self, eq=None):
        """Every round's balance change added up (finished rounds at their end + the current round incl. open positions).
        Rounds reset the wallet, so this is the only number that shows the real running total."""
        eq = self.book.equity() if eq is None else eq
        since = None
        try:
            from .ops import scoreboard_since
            since = scoreboard_since(self.desk)
        except Exception:
            pass
        done = sum(float(h["equity_before_reset"]) - self.start_of(h) for h in (self.state.get("history") or [])
                   if h.get("equity_before_reset") is not None
                   and not (since and (h.get("ended_at") or "") <= since))   # scoreboard reset: count from then on
        return round(done + eq - self.start_balance, 2)

    def _guard(self):
        g = getattr(self.desk, "guard", None)
        if g is None:
            return None
        try:
            st = g.view()
            return {"mode": st.get("mode", "normal"), "dd_pct": st.get("dd_pct"), "floor": st.get("floor"), "text": g.text(st)}
        except Exception as e:
            return {"error": str(e)[:80]}

    def summary(self):
        cur = self.current()
        rows = self._closed_in_round(cur)
        eq = self.book.equity()
        return {"enabled": self.enabled, "current_round": cur, "round_size": self.round_size, "mode": self.mode,
                "start_balance": self.start_balance,
                "round_started_at": self.state.get("started_at"),
                "closed_in_round": len(rows), "remaining_in_round": max(0, self.round_size - len(rows)),
                "round_equity_now": round(eq, 2),
                "round_pnl_usd": round(eq - self.start_balance, 2),
                "round_pnl_pct": round((eq - self.start_balance) / self.start_balance * 100, 2),
                "round_closed_stats": self.round_stats(rows),
                "all_time_pnl_usd": self.all_time_pnl(eq),
                "history": (self.state.get("history") or [])[-20:]}


# ------------------------------------------------------------------ round-by-round comparison
def net_pct_on_size(rows):
    """Net return on the dollars actually traded: total P&L $ / total size $ x 100 (costs included).
    This is what 'avg %/trade' means everywhere now. The old plain mean of per-trade % is kept as avg_pct_unweighted
    only for reference: round 6 (Dec 8) showed +6.2%/trade on it while losing $265 of $500."""
    size = sum(float(r.get("size_usd") or 0) for r in rows)
    if size <= 0:
        return _avg([r.get("pnl_pct") for r in rows]) or 0.0
    return sum(float(r.get("pnl_usd") or 0) for r in rows) / size * 100


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _r2(x, n=2):
    return None if x is None else round(x, n)


def _exit_kind(reason):
    r = (reason or "").lower()
    if r.startswith("profit lock"):
        return "lock"
    if "trailing" in r:
        return "trailing"
    if "time stop" in r:
        return "time"
    if "stop" in r:
        return "stop"
    return "other"


class RoundComparison:
    """Round-by-round scorecard: each completed round + the current round, and an overall trend verdict."""

    def __init__(self, rounds):
        self.rounds = rounds
        self.desk, self.db = rounds.desk, rounds.db

    def _row(self, rnd, rows, finished, rec=None):
        start = self.rounds.start_of(rec) if finished else self.rounds.start_balance
        pn = [float(r.get("pnl_usd") or 0) for r in rows]
        wins = [p for p in pn if p > 0]
        losses = [p for p in pn if p <= 0]
        gw, gl = sum(wins), -sum(losses)
        stops = [float(r.get("pnl_usd") or 0) for r in rows if _exit_kind(r.get("exit_reason")) == "stop"]
        by_strategy = {}
        for r in rows:
            by_strategy.setdefault(r.get("strategy") or "pump", []).append(float(r.get("pnl_usd") or 0))
        strat = {k: {"trades": len(v), "pnl_usd": round(sum(v), 2), "avg_usd": round(sum(v) / len(v), 3),
                     "win_rate": round(100 * sum(1 for p in v if p > 0) / len(v), 1)} for k, v in by_strategy.items()}
        best = worst = None
        if len(strat) >= 2:
            ranked = sorted(strat, key=lambda k: strat[k]["avg_usd"])
            worst, best = ranked[0], ranked[-1]
        elif strat:
            best = next(iter(strat))
        if finished:
            eq_before = (rec or {}).get("equity_before_reset")
            pnl = round(eq_before - start, 2) if eq_before is not None else round(sum(pn), 2)
            basis = f"balance at round end vs ${start:.0f} start" if eq_before is not None else "closed trades"
        else:
            pnl = round(self.desk.book.equity() - start, 2)
            basis = f"current balance (incl. open positions) vs ${start:.0f} start"
        started = (rec or {}).get("started_at") if finished else self.rounds.state.get("started_at")
        return {
            "round": rnd, "label": f"R{rnd}", "finished": finished, "in_progress": not finished,
            "closed": len(rows), "size": self.rounds.round_size, "progress": f"{len(rows)}/{self.rounds.round_size}",
            "pnl_usd": pnl, "pnl_pct": round(pnl / start * 100, 2) if start else None, "pnl_basis": basis,
            "closed_pnl_usd": round(sum(pn), 2),
            "win_rate": round(100 * len(wins) / len(rows), 1) if rows else None,
            "avg_win_usd": _r2(gw / len(wins)) if wins else None,
            "avg_loss_usd": _r2(-gl / len(losses)) if losses else None,
            "profit_factor": _r2(gw / gl) if gl > 0 else (None if not wins else "inf"),
            "avg_usd_per_trade": _r2(sum(pn) / len(pn), 3) if pn else None,
            "avg_pct_per_trade": _r2(net_pct_on_size(rows)) if rows else None,
            "avg_pct_unweighted": _r2(_avg([r.get("pnl_pct") for r in rows])) if rows else None,
            "start_balance": start, "partial": bool((rec or {}).get("partial")), "end_reason": (rec or {}).get("end_reason"),
            "stop_loss_trades": len(stops), "stop_loss_avg_usd": _r2(sum(stops) / len(stops)) if stops else None,
            "by_strategy": strat, "best_strategy": best, "worst_strategy": worst,
            "tuner_changes": list((rec or {}).get("tuner_changes") or []),
            "started_at": started, "ended_at": (rec or {}).get("ended_at") if finished else None,
            "baseline_note": ("Round 1 began before round tracking existed; its baseline is the $100 starting balance."
                              if rnd == 1 else None),
        }

    def build(self):
        cur = self.rounds.current()
        hist = {int(h["round"]): h for h in (self.rounds.state.get("history") or [])}
        out = []
        for rnd in range(1, cur):
            out.append(self._row(rnd, self.rounds._closed_in_round(rnd), True, hist.get(rnd)))
        out.append(self._row(cur, self.rounds._closed_in_round(cur), False))
        finished = [r for r in out if r["finished"]]
        return {"start_balance": self.rounds.start_balance, "rounds": out, "current": out[-1],
                "finished_count": len(finished), "trend": self.trend(finished, out[-1]), "all_time": self.all_time(out)}

    def all_time(self, rows=None):
        """Running total across every round. Each round resets the wallet, so without this the total loss never shows."""
        rows = rows if rows is not None else self.build()["rounds"]
        closed = [dict(r) for r in self.db.query("SELECT size_usd, pnl_usd, pnl_pct FROM trades WHERE status='closed'")]
        return {"pnl_usd": round(sum(float(r.get("pnl_usd") or 0) for r in rows), 2),
                "rounds": len(rows), "closed_trades": len(closed),
                "net_pct_on_size": _r2(net_pct_on_size(closed)) if closed else None,
                "basis": "sum of every round's balance change (finished rounds at their end, current round incl. open positions)"}

    @staticmethod
    def trend(finished, current=None):
        """Latest round vs previous round and vs the average of earlier rounds.

        Uses the latest COMPLETED round when there is one (a round in progress is shown but not judged until it
        ends), otherwise says not enough rounds yet."""
        partial = [r["label"] for r in finished if r.get("partial")]
        finished = [r for r in finished if not r.get("partial")]   # partial rounds (closed early at a wallet switch) are
        if len(finished) < 2:                                        # shown but never judged
            return {"verdict": "not enough rounds yet", "excluded_partial": partial,
                    "detail": f"need 2+ completed full rounds to compare; have {len(finished)}"
                              + (f" (partial rounds not judged: {', '.join(partial)})" if partial else "")}
        last, prev_one, earlier = finished[-1], finished[-2], finished[:-1]

        def d(a, b):
            return None if a is None or b is None else round(a - b, 2)
        avg_prev_pnl = _avg([r["pnl_usd"] for r in earlier])
        avg_prev_win = _avg([r["win_rate"] for r in earlier])
        avg_prev_exp = _avg([r["avg_usd_per_trade"] for r in earlier])
        avg_prev_pct = _avg([r.get("pnl_pct") for r in earlier])
        avg_prev_tpct = _avg([r.get("avg_pct_per_trade") for r in earlier])
        vs_prev = {"round": prev_one["label"], "pnl_usd": d(last["pnl_usd"], prev_one["pnl_usd"]),
                   "pnl_pct_pts": d(last.get("pnl_pct"), prev_one.get("pnl_pct")),
                   "win_rate_pts": d(last["win_rate"], prev_one["win_rate"]),
                   "avg_usd_per_trade": d(last["avg_usd_per_trade"], prev_one["avg_usd_per_trade"]),
                   "avg_pct_per_trade": d(last.get("avg_pct_per_trade"), prev_one.get("avg_pct_per_trade"))}
        vs_avg = {"rounds": [r["label"] for r in earlier], "pnl_usd": d(last["pnl_usd"], avg_prev_pnl),
                  "pnl_pct_pts": d(last.get("pnl_pct"), avg_prev_pct),
                  "win_rate_pts": d(last["win_rate"], avg_prev_win),
                  "avg_usd_per_trade": d(last["avg_usd_per_trade"], avg_prev_exp),
                  "avg_pct_per_trade": d(last.get("avg_pct_per_trade"), avg_prev_tpct)}
        # verdict on avg %/trade (comparable across rounds AND wallet sizes) with a band of max(1 pt, 20% of |reference|)
        ref = avg_prev_tpct if avg_prev_tpct is not None else prev_one.get("avg_pct_per_trade")
        delta = d(last.get("avg_pct_per_trade"), ref)
        band = max(1.0, 0.20 * abs(ref or 0))
        verdict = "not enough rounds yet" if delta is None else (
            "improving" if delta > band else "lagging" if delta < -band else "flat")
        return {"verdict": verdict, "latest_round": last["label"], "vs_previous": vs_prev, "vs_earlier_avg": vs_avg,
                "band_pct_per_trade": round(band, 2), "excluded_partial": partial}


def comparison(desk):
    rounds = getattr(desk, "rounds", None)
    if rounds is None:
        return None
    return RoundComparison(rounds).build()


def _money(x, sign=True):
    if x is None:
        return "–"
    s = f"${abs(x):,.2f}"
    return (("-" if x < 0 else "+") if sign else ("-" if x < 0 else "")) + s


def _pf(x):
    return "–" if x is None else ("∞" if x == "inf" else f"{x:.2f}")


def _pts(x):
    return "–" if x is None else f"{x:+.1f} pts"


def trend_text(tr):
    if not tr or tr.get("verdict") == "not enough rounds yet":
        return "Trend: not enough rounds yet" + (f" ({tr['detail']})" if tr and tr.get("detail") else "")
    icon = {"improving": "📈 Improving", "lagging": "📉 Lagging", "flat": "➖ Flat"}.get(tr["verdict"], tr["verdict"])
    vp, va = tr["vs_previous"], tr["vs_earlier_avg"]
    parts = [f"{tr['latest_round']} vs {vp['round']}: win {_pts(vp['win_rate_pts'])}, P&L {_pts(vp.get('pnl_pct_pts'))} of start, "
             f"avg/trade {_pts(vp.get('avg_pct_per_trade'))}"]
    if len(va["rounds"]) >= 1 and va["rounds"] != [vp["round"]]:
        parts.append(f"{tr['latest_round']} vs avg of {', '.join(va['rounds'])}: win {_pts(va['win_rate_pts'])}, "
                     f"P&L {_pts(va.get('pnl_pct_pts'))}, avg/trade {_pts(va.get('avg_pct_per_trade'))}")
    elif len(va["rounds"]) >= 1:
        parts.append(f"{tr['latest_round']} vs earlier-rounds avg: win {_pts(va['win_rate_pts'])}, P&L {_pts(va.get('pnl_pct_pts'))}")
    return f"{icon}: " + " · ".join(parts)


def comparison_text(comp, html_escape=True):
    """Plain-text round-by-round table + trend (Telegram /rounds, round-end message, nightly review)."""
    import html as _html
    if not comp:
        return "Rounds not available."
    lines = [f"<b>Round-by-round</b> (each round = {comp['rounds'][0]['size'] if comp['rounds'] else 100} closed trades; "
             f"now ${comp['start_balance']:.0f} start; compare P&L% and Avg% across wallet sizes)"]
    table = ["Rnd  Start Trades   P&L       P&L%   Win  Avg%   Avg$   PF"]
    for r in comp["rounds"]:
        mark = "" if r["finished"] else "*"
        mark = "p" if r.get("partial") else mark
        pp, ap = r.get("pnl_pct"), r.get("avg_pct_per_trade")
        table.append(f"{(r['label'] + mark):<4} ${r.get('start_balance', 100):<4.0f} {r['progress']:<8} {_money(r['pnl_usd']):<9} "
                     f"{('–' if pp is None else f'{pp:+.1f}%'):<6} "
                     f"{('–' if r['win_rate'] is None else str(round(r['win_rate'])) + '%'):<4} "
                     f"{('–' if ap is None else f'{ap:+.1f}%'):<6} {_money(r['avg_usd_per_trade']):<6} {_pf(r['profit_factor'])}")
    body = "\n".join(table)
    lines.append("<pre>" + (_html.escape(body) if html_escape else body) + "</pre>")
    if any(not r["finished"] for r in comp["rounds"]):
        lines.append("<i>* = round in progress</i>")
    if any(r.get("partial") for r in comp["rounds"]):
        lines.append("<i>p = partial round (closed early at the wallet switch)</i>")
    for r in comp["rounds"]:
        bits = []
        if r["best_strategy"] and r["worst_strategy"] and r["best_strategy"] != r["worst_strategy"]:
            bs, ws = r["by_strategy"][r["best_strategy"]], r["by_strategy"][r["worst_strategy"]]
            bits.append(f"best strategy {r['best_strategy']} ({_money(bs['avg_usd'])}/trade) · worst {r['worst_strategy']} "
                        f"({_money(ws['avg_usd'])}/trade)")
        elif r["best_strategy"]:
            bits.append(f"strategy {r['best_strategy']} only")
        if r["finished"]:
            bits.append(f"tuner changes at round end: {len(r['tuner_changes'])}")
        if bits:
            lines.append(f"{r['label']}: " + " · ".join(bits))
        for m in r["tuner_changes"][:4]:
            lines.append(f"   • {_html.escape(m) if html_escape else m}")
    lines.append(trend_text(comp["trend"]))
    notes = [r["baseline_note"] for r in comp["rounds"] if r.get("baseline_note")]
    if notes:
        lines.append(f"<i>{notes[0]}</i>")
    return "\n".join(lines)
