"""X SOURCE BACKFILL (Jack Dec 11 8:13 PM CT: "Just research X really hard, it's gonna take a lot of research").

The X source board (desk/xsources.py) only fills as new calls finish. This one-time job fills it from the past: for
finished calls already in `call_book` (no x_src yet, priced, mcap at call $3-60k, Jack's $5-20k band with margin), it
reads the coin's X posts from 30 min before launch up to 5 min after the call (the same window the live board calls
"early"), and writes the authors onto the row as x_src. All runners (+100% within 2 h) are read, plus up to the same
number of non-runners as controls, newest first, capped at `cap` coins. Cost: about 20-60 tweets per coin at
$0.15 per 1k, so ~$2-5 for 250 coins, inside the xread monthly cap (xread enforces it). Logs XSRC_BACKFILL_DONE and an
XSRC_BOARD line. Runs once per FLAG on a background thread; the live desk never waits.
"""
import json
import logging
import threading
import time

log = logging.getLogger("desk.xbackfill")

FLAG = "xsrc_backfill_dec12_v1"


def pick(rows, cap=250, lo=3000.0, hi=60000.0):
    """rows: [(id, data dict)] oldest first -> the rows to read (runners first, then as many controls, newest first)."""
    ok = []
    for rid, d in rows:
        if d.get("x_src") or d.get("verdict") == "unseen" or not d.get("t0"):
            continue
        try:
            mc = float(d.get("mcap0") or 0)
        except (TypeError, ValueError):
            continue
        if lo <= mc <= hi:
            ok.append((rid, d))
    ok.reverse()
    run = [x for x in ok if float(x[1].get("peak_pct") or 0) >= 100]
    ctl = [x for x in ok if float(x[1].get("peak_pct") or 0) < 100]
    run = run[: cap // 2]
    ctl = ctl[: min(cap - len(run), max(len(run), 25))]
    return run + ctl


def run(desk, cap=250, pause_s=0.6, read=None):
    from . import xread, xsources
    db = desk.db
    rows = []
    for r in db.query("SELECT id, data FROM call_book ORDER BY id ASC"):
        try:
            rows.append((r["id"], json.loads(r.get("data") or "{}")))
        except Exception:
            continue
    todo = pick(rows, cap=cap)
    cfg = dict(desk.cfg or {})
    cfg["xread"] = dict(cfg.get("xread") or {}, max_pages=3, deadline_s=None)
    n_read = n_auth = n_run = 0
    for rid, d in todo:
        t0, m = float(d["t0"]), d.get("mint")
        age = float(d.get("age0") or 0)
        try:
            if read is not None:
                read(m, t0 - (age + 30) * 60, t0 + 300)
            else:   # a past-window read must not replace the live 10-min cache entry for this coin
                with xread._LOCK:
                    prev = xread._CACHE.get(m)
                xread.early_authors(m, t0 - (age + 30) * 60, cfg, until_ts=t0 + 300)
                with xread._LOCK:
                    if prev is None:
                        xread._CACHE.pop(m, None)
                    else:
                        xread._CACHE[m] = prev
        except Exception as e:
            log.info("x backfill %s failed: %s", str(m)[:8], e)
            continue
        xs = xread.sources_for(m, t0)
        n_read += 1
        if xs:
            d["x_src"] = xs
            n_auth += 1
            n_run += 1 if float(d.get("peak_pct") or 0) >= 100 else 0
            try:
                db.execute("UPDATE call_book SET data = ? WHERE id = ?", (json.dumps(d, default=str), rid))
            except Exception:
                log.exception("x backfill update failed")
        if pause_s:
            time.sleep(pause_s)
    log.info("XSRC_BACKFILL_DONE %s", json.dumps({"picked": len(todo), "read": n_read, "with_authors": n_auth,
                                                   "runners_with_authors": n_run}))
    try:
        db.set_meta(FLAG, {"t": time.time(), "picked": len(todo), "with_authors": n_auth})
    except Exception:
        pass
    try:
        return xsources.log_board(db)
    except Exception:
        log.exception("x source board failed")


def start_once(desk, delay_s=240.0):
    try:
        if desk.db.get_meta(FLAG):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        try:
            run(desk)
        except Exception as e:
            log.warning("x source backfill failed: %s", e)

    th = threading.Thread(target=go, name="xbackfill", daemon=True)
    th.start()
    return th
