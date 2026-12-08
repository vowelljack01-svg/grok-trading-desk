"""One-time operator actions that run once on boot (guarded by a db meta flag)."""
import logging
from . import clock

log = logging.getLogger("desk.ops")

# Jack, Dec 8 9:08 AM CT: "close out all those old trades ... get that crap out of here". Every paper trade opened
# before the ride-winners exits went live (PR 15, ~15:04Z) is closed once at its last mark.
CLOSE_BEFORE = "2026-12-08T15:05:00+00:00"
FLAG = "ops_close_old_trades_dec8"


def close_old_once(desk, before=CLOSE_BEFORE, flag=FLAG):
    try:
        if desk.db.get_meta(flag):
            return 0
        cut = clock.parse(before)
        n = 0
        with desk.book.lock:
            for t in list(desk.book.open.values()):
                if clock.parse(t["opened_at"]) < cut:
                    px = t.get("last_mark") or t.get("entry_ref")
                    desk.executor.close(t, px, "manual close (Jack: clear old trades before the new exits)")
                    n += 1
        desk.db.set_meta(flag, {"closed": n, "at": clock.iso()})
        log.info("OPS closed %d old open trade(s) opened before %s", n, before)
        return n
    except Exception as e:
        log.warning("OPS close_old_once failed: %s", e)
        return 0


# Jack, Dec 8 9:10 AM CT: "reset everything, reset the dollar amounts, all the negatives ... start back over at 0. Going
# forward, hopefully the dashboard will start trending positive because of good decisions." The wallet restarts at the
# round's start balance, the all-rounds total and the simple dashboard count only from this moment (meta
# scoreboard_since). Trade history is kept in the database for learning; nothing is deleted.
RESET_FLAG = "ops_scoreboard_reset_dec8"


def scoreboard_since(desk):
    v = desk.db.get_meta("scoreboard_since")
    return v.get("at") if isinstance(v, dict) else v


def reset_scoreboard_once(desk, flag=RESET_FLAG):
    try:
        if desk.db.get_meta(flag):
            return None
        rec = desk.rounds.switch_capital()
        now = clock.iso()
        with desk.book.lock:
            d = desk.db.get_meta("day")
            if d:
                d["start_equity"] = round(desk.book.equity(), 6)   # today's P&L restarts at $0 too
                desk.db.set_meta("day", d)
        desk.db.set_meta("scoreboard_since", {"at": now, "why": "Jack Dec 8 9:10 AM CT: start back over at 0"})
        desk.db.set_meta(flag, {"at": now, "round_closed": (rec or {}).get("round")})
        log.info("OPS scoreboard reset to $0 at %s (wallet %.2f)", now, desk.book.equity())
        return now
    except Exception as e:
        log.warning("OPS reset_scoreboard_once failed: %s", e)
        return None
