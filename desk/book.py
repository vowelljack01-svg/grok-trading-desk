"""Paper book: cash, open positions, daily P&L, daily-loss lock. State lives in the DB, so a restart recovers it."""
import os, threading
from . import clock, tradelog


class Book:
    def __init__(self, cfg, db, audit, alerts):
        self.cfg, self.db, self.audit, self.alerts = cfg, db, audit, alerts
        self.lock = threading.RLock()
        self.recover()

    # ---------------------------------------------------------------- state
    def recover(self):
        with self.lock:
            start = self.db.get_meta("starting_balance")
            if start is None:
                start = float(self.cfg["starting_balance_usd"])
                self.db.set_meta("starting_balance", start)
                self.db.set_meta("cash", start)
                self.audit.append("LOGGER", "BOOK_INIT", None, {"starting_balance": start, "paper": True})
            self.starting_balance = float(start)
            self._breach_day = None
            self.cash = float(self.db.get_meta("cash", start))
            self.open = {t["id"]: t for t in self.db.trades("status='open'", order="opened_at")}

    def save_cash(self):
        self.db.set_meta("cash", self.cash)

    # ---------------------------------------------------------------- valuation
    def liq_value(self, t, mid=None):
        mid = mid if mid is not None else (t.get("last_mark") or t["entry_ref"])
        return t["qty"] * mid * (1 - t["slippage_pct"] / 100) * (1 - t["fee_pct"] / 100) - (t.get("fixed_fee_usd") or 0.0)

    def exposure(self):
        return sum(t["size_usd"] for t in self.open.values())

    def equity(self):
        return self.cash + sum(self.liq_value(t) for t in self.open.values())

    # ---------------------------------------------------------------- day + lock
    def day_state(self):
        today = clock.local_day(self.cfg)
        d = self.db.get_meta("day")
        if not d or d.get("day") != today:
            d = {"day": today, "start_equity": round(self.equity(), 6)}
            self.db.set_meta("day", d)
            self.audit.append("RISK", "NEW_TRADING_DAY", None, d)
        return d

    def daily_pnl(self):
        d = self.day_state()
        return self.equity() - d["start_equity"], d["start_equity"]

    def lock_state(self):
        """(locked, reason). Daily-loss lock holds until the next America/Chicago day."""
        if os.environ.get("DESK_PAUSED", "").lower() in ("1", "true", "yes") and self.pauses_allowed():
            return True, "paused by operator (DESK_PAUSED)"
        lk = self.db.get_meta("lock")
        if self.loss_lock_enabled() and lk and lk.get("day") == clock.local_day(self.cfg):
            return True, lk["reason"]
        return False, None

    def loss_lock_enabled(self):
        """Owner change: in paper mode the daily loss limit does NOT lock the desk unless explicitly enabled."""
        return bool(self.cfg["risk"].get("daily_loss_lock_enabled", False)) and self.pauses_allowed()

    def pauses_allowed(self):
        """Owner, Dec 8: in paper mode the desk never stops trading. Entry halts (operator pause, daily-loss lock,
        loss-streak pause) only exist for a future live mode behind risk.allow_entry_pauses (default false)."""
        return bool(self.cfg["risk"].get("allow_entry_pauses", False))

    def daily_loss_budget(self):
        """Today's P&L vs the daily loss budget (for the dashboard, whether or not the lock is enabled)."""
        pnl, start = self.daily_pnl()
        limit = start * self.cfg["risk"]["daily_loss_limit_pct"] / 100
        used = max(0.0, -pnl)
        breached = start > 0 and pnl <= -limit
        return {"today_pnl": round(pnl, 2), "limit_usd": round(limit, 2), "limit_pct": self.cfg["risk"]["daily_loss_limit_pct"],
                "used_usd": round(used, 2), "used_pct_of_budget": round(used / limit * 100, 1) if limit else 0.0,
                "breached": breached, "lock_enabled": self.loss_lock_enabled()}

    def enforce_daily_loss(self):
        """Returns True if NEW entries are blocked by the daily-loss lock.

        Owner change: in paper mode the daily loss limit does not lock the desk (risk.daily_loss_lock_enabled, default
        false). The breach is still logged once per Chicago day and shown on the dashboard."""
        pnl, start = self.daily_pnl()
        limit = start * self.cfg["risk"]["daily_loss_limit_pct"] / 100
        if not (start > 0 and pnl <= -limit):
            return self.lock_state()[0]
        if not self.loss_lock_enabled():
            today = clock.local_day(self.cfg)
            if self._breach_day != today:
                self._breach_day = today
                self.audit.append("RISK", "DAILY_LOSS_BREACH", None,
                                  {"today_pnl": round(pnl, 2), "limit_usd": round(limit, 2),
                                   "note": "daily_loss_lock_enabled=false (paper): keep trading"})
            return False
        if not self.lock_state()[0]:
            reason = (f"daily loss limit hit: {pnl:+.2f} today (limit -{self.cfg['risk']['daily_loss_limit_pct']}% = "
                      f"-${limit:.2f}); no new trades until tomorrow ({self.cfg['timezone']})")
            self.db.set_meta("lock", {"day": clock.local_day(self.cfg), "reason": reason, "at": clock.iso()})
            self.audit.append("RISK", "DESK_LOCK", None, {"reason": reason, "equity": self.equity()})
            self.alerts.send("desk_lock", {"reason": reason, "equity": round(self.equity(), 2)})
            return True
        return self.lock_state()[0]

    def loss_streak(self):
        ls = self.cfg["risk"]["loss_streak"]
        n = 0
        last = None
        for t in self.db.trades("status='closed'", order="closed_at DESC", limit=50):
            if (t["pnl_usd"] or 0) < 0:
                n += 1
                last = last or t["closed_at"]
            else:
                break
        paused = (bool(ls.get("pause_enabled")) and self.pauses_allowed() and n >= ls["pause_after"] and last
                  and clock.minutes_since(last) < ls["cooldown_minutes"])
        return {"streak": n, "paused": bool(paused), "enabled": bool(ls.get("pause_enabled")) and self.pauses_allowed()}

    # ---------------------------------------------------------------- mutations (executor only)
    def _open(self, t):
        with self.lock:
            self.cash -= t["size_usd"] + t["entry_fee"]
            self.open[t["id"]] = t
            self.db.upsert_trade(t)
            self.save_cash()

    def _partial(self, t, exit_fill, frac):
        """Sell `frac` of the position's quantity. Proceeds go to cash and to t['realized_usd'] (net of the exit fee)."""
        with self.lock:
            q = t["qty"] * frac
            proceeds = q * exit_fill
            fee = proceeds * t["fee_pct"] / 100 + (t.get("fixed_fee_usd") or 0.0)   # + flat Solana tx cost
            self.cash += proceeds - fee
            t["qty"] -= q
            t["realized_usd"] = (t.get("realized_usd") or 0.0) + proceeds - fee
            t["partial_fees"] = (t.get("partial_fees") or 0.0) + fee
            t["partial_taken"] = True
            self.db.upsert_trade(t)
            self.save_cash()
            return proceeds - fee

    def _close(self, t, exit_fill, reason):
        with self.lock:
            proceeds = t["qty"] * exit_fill
            exit_fee = proceeds * t["fee_pct"] / 100 + (t.get("fixed_fee_usd") or 0.0)   # + flat Solana tx cost
            self.cash += proceeds - exit_fee
            t.update(status="closed", closed_at=clock.iso(), exit_price=exit_fill, exit_fee=exit_fee,
                     fees_usd=t["entry_fee"] + exit_fee + (t.get("partial_fees") or 0.0), exit_reason=reason,
                     pnl_usd=round((t.get("realized_usd") or 0.0) + proceeds - exit_fee - t["size_usd"] - t["entry_fee"], 6))
            t["pnl_pct"] = round(t["pnl_usd"] / t["size_usd"] * 100, 2)
            self.open.pop(t["id"], None)
            self.db.upsert_trade(t)
            self.save_cash()
            tradelog.closed(t)
            return t

    def record_equity(self, source="mark"):
        self.db.insert("equity", {"ts": clock.iso(), "equity": round(self.equity(), 6), "cash": round(self.cash, 6),
                                  "exposure": round(self.exposure(), 6), "open_positions": len(self.open), "source": source})
