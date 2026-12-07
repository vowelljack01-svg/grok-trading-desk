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
"""
import json, logging

from . import clock

log = logging.getLogger("desk.rounds")


class Rounds:
    def __init__(self, desk, cfg):
        self.desk, self.db, self.book = desk, desk.db, desk.book
        rc = cfg.get("rounds") or {}
        self.enabled = rc.get("enabled", True)
        self.round_size = int(rc.get("trades_per_round", rc.get("round_size", 100)))
        self.start_balance = float(cfg.get("starting_balance_usd", 100))
        st = self.db.get_meta("rounds_state")
        if not st:
            st = {"current": 1, "started_at": clock.iso(), "history": []}
            self.db.set_meta("rounds_state", st)
            self.db.execute('UPDATE trades SET "round"=? WHERE "round" IS NULL', (1,))  # existing history = round 1
        self.state = st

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

    def round_stats(self, rows):
        n = len(rows)
        pnl = sum(r.get("pnl_usd") or 0 for r in rows)
        wins = sum(1 for r in rows if (r.get("pnl_usd") or 0) > 0)
        return {"closed": n, "pnl_usd": round(pnl, 2), "pnl_pct_on_start": round(pnl / self.start_balance * 100, 2),
                "win_rate_pct": round(100 * wins / n, 1) if n else 0.0,
                "avg_usd_per_trade": round(pnl / n, 3) if n else 0.0,
                "avg_pct_per_trade": round(sum(r.get("pnl_pct") or 0 for r in rows) / n, 2) if n else 0.0}

    def check(self):
        if not self.enabled:
            return None
        with self.book.lock:
            self._tag_untagged()
            rows = self._closed_in_round(self.current())
            if len(rows) >= self.round_size:
                return self.end_round(rows)
        return None

    def on_close(self, trade):
        """Tag a just-closed trade with the current round, then end the round if it is full."""
        if not self.enabled:
            return None
        with self.book.lock:
            if trade.get("round") != self.current():
                trade["round"] = self.current()
                self.db.execute('UPDATE trades SET "round"=? WHERE id=?', (self.current(), trade["id"]))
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
            self.book.cash = self.start_balance - open_val
            self.book.save_cash()
            d = self.db.get_meta("day")
            if d:  # keep "today" P&L continuous across the reset (shift the day's baseline by the reset amount)
                d["start_equity"] = round(d["start_equity"] + (self.start_balance - eq_before), 6)
                self.db.set_meta("day", d)
            rec = {"round": rnd, "started_at": self.state.get("started_at"), "ended_at": clock.iso(), **stats,
                   "equity_before_reset": round(eq_before, 2), "reset_to": self.start_balance,
                   "carried_open": carried, "tuner_changes": [c["msg"] for c in changes],
                   "tuner_version": tuner.state["version"] if tuner is not None else None}
            self.state["history"] = (self.state.get("history") or []) + [rec]
            self.state["current"] = rnd + 1
            self.state["started_at"] = clock.iso()
            self.db.set_meta("rounds_state", self.state)
            self.book.record_equity(source=f"round_{rnd}_reset")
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

    def summary_text(self, rec):
        lines = [f"🏁 Round {rec['round']} complete: {rec['closed']} closed trades",
                 f"P&L ${rec['pnl_usd']:+.2f} ({rec['pnl_pct_on_start']:+.1f}% on ${self.start_balance:.0f}) · "
                 f"win {rec['win_rate_pct']:.0f}% · avg ${rec['avg_usd_per_trade']:+.2f}/trade ({rec['avg_pct_per_trade']:+.1f}%)",
                 f"Balance reset to ${self.start_balance:.0f} (was ${rec['equity_before_reset']:.2f})"
                 + (f"; {len(rec['carried_open'])} open position(s) carried over, re-based at current value"
                    if rec["carried_open"] else "")]
        if rec["tuner_changes"]:
            lines.append("Tuner changes:")
            lines += [f"• {m}" for m in rec["tuner_changes"]]
        else:
            lines.append("Tuner: no changes this round")
        lines.append(f"Round {rec['round'] + 1} starts now.")
        return "\n".join(lines)

    def summary(self):
        cur = self.current()
        rows = self._closed_in_round(cur)
        eq = self.book.equity()
        return {"enabled": self.enabled, "current_round": cur, "round_size": self.round_size,
                "round_started_at": self.state.get("started_at"),
                "closed_in_round": len(rows), "remaining_in_round": max(0, self.round_size - len(rows)),
                "round_equity_now": round(eq, 2),
                "round_pnl_usd": round(eq - self.start_balance, 2),
                "round_pnl_pct": round((eq - self.start_balance) / self.start_balance * 100, 2),
                "round_closed_stats": self.round_stats(rows),
                "history": (self.state.get("history") or [])[-20:]}
