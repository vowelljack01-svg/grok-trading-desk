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
