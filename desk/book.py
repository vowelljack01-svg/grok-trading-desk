"""Paper book: cash, open positions, daily P&L, daily-loss lock. State lives in the DB, so a restart recovers it."""
import os, threading
from . import clock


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
            self.cash = float(self.db.get_meta("cash", start))
            self.open = {t["id"]: t for t in self.db.trades("status='open'", order="opened_at")}

    def save_cash(self):
        self.db.set_meta("cash", self.cash)

    # ---------------------------------------------------------------- valuation
    def liq_value(self, t, mid=None):
        mid = mid if mid is not None else (t.get("last_mark") or t["entry_ref"])
        return t["qty"] * mid * (1 - t["slippage_pct"] / 100) * (1 - t["fee_pct"] / 100)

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
        if os.environ.get("DESK_PAUSED", "").lower() in ("1", "true", "yes"):
            return True, "paused by operator (DESK_PAUSED)"
        lk = self.db.get_meta("lock")
        if lk and lk.get("day") == clock.local_day(self.cfg):
            return True, lk["reason"]
        return False, None

    def enforce_daily_loss(self):
        pnl, start = self.daily_pnl()
        limit = start * self.cfg["risk"]["daily_loss_limit_pct"] / 100
        locked, _ = self.lock_state()
        if not locked and start > 0 and pnl <= -limit:
            reason = (f"daily loss limit hit: {pnl:+.2f} today (limit -{self.cfg['risk']['daily_loss_limit_pct']}% = "
                      f"-${limit:.2f}); no new trades until tomorrow ({self.cfg['timezone']})")
            self.db.set_meta("lock", {"day": clock.local_day(self.cfg), "reason": reason, "at": clock.iso()})
            self.audit.append("RISK", "DESK_LOCK", None, {"reason": reason, "equity": self.equity()})
            self.alerts.send("desk_lock", {"reason": reason, "equity": round(self.equity(), 2)})
            return True
        return locked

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
        paused = bool(ls.get("pause_enabled")) and n >= ls["pause_after"] and last and clock.minutes_since(last) < ls["cooldown_minutes"]
        return {"streak": n, "paused": bool(paused), "enabled": bool(ls.get("pause_enabled"))}

    # ---------------------------------------------------------------- mutations (executor only)
    def _open(self, t):
        with self.lock:
            self.cash -= t["size_usd"] + t["entry_fee"]
            self.open[t["id"]] = t
            self.db.upsert_trade(t)
            self.save_cash()

    def _close(self, t, exit_fill, reason):
        with self.lock:
            proceeds = t["qty"] * exit_fill
            exit_fee = proceeds * t["fee_pct"] / 100
            self.cash += proceeds - exit_fee
            t.update(status="closed", closed_at=clock.iso(), exit_price=exit_fill, exit_fee=exit_fee,
                     fees_usd=t["entry_fee"] + exit_fee, exit_reason=reason,
                     pnl_usd=round(proceeds - exit_fee - t["size_usd"] - t["entry_fee"], 6))
            t["pnl_pct"] = round(t["pnl_usd"] / t["size_usd"] * 100, 2)
            self.open.pop(t["id"], None)
            self.db.upsert_trade(t)
            self.save_cash()
            return t

    def record_equity(self, source="mark"):
        self.db.insert("equity", {"ts": clock.iso(), "equity": round(self.equity(), 6), "cash": round(self.cash, 6),
                                  "exposure": round(self.exposure(), 6), "open_positions": len(self.open), "source": source})
