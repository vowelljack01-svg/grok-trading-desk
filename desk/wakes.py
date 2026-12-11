"""WAKES: losing trades, big missed runners and impossible numbers wake the build thread at once (Jack Dec 11 9:46 AM CT).

The bot queues an event for every losing AI close, every quarantined/voided close, every big callable runner the call
bot never called, and every pipe alert. Events go out batched, at most one GitHub comment per `every_s` (5 min), on the
wake PR the Claude build thread is subscribed to, so each batch starts a review-and-fix round instead of waiting for the
:21/:51 loop.

Two ways out:
  * direct: env GH_WAKE_TOKEN (fine-grained token, this repo only, Pull requests: read/write) -> the bot posts itself.
  * poll:   GET /api/wakes?after=<ts> serves the queue; .github/workflows/wakes.yml (cron) posts it with the built-in
            Actions token and keeps its cursor in the comment. It skips when the bot says it posts directly.
"""
import json
import logging
import os
import threading
import time
import urllib.request
from collections import deque

log = logging.getLogger("desk.wakes")

REPO = "vowelljack01-svg/grok-trading-desk"
CFG = {"on": True, "every_s": 120, "pr": int(os.environ.get("GH_WAKE_PR") or 370), "keep": 400,
       "miss_run_pct": 100, "miss_min_to_peak": 5}

_lock = threading.Lock()
_events = deque(maxlen=CFG["keep"])
_seen = set()
_state = {"last_post": 0.0, "posted_ts": 0.0, "thread": None}


def configure(cfg=None):
    if cfg:
        CFG.update({k: v for k, v in cfg.items() if k in CFG})


def direct():
    return bool(os.environ.get("GH_WAKE_TOKEN")) and bool(CFG.get("pr"))


def push(kind, key, text, ts=None):
    """Queue one wake event. key dedupes (one event per trade id / runner mint / alert per hour)."""
    if not CFG.get("on"):
        return False
    with _lock:
        if key in _seen:
            return False
        _seen.add(key)
        if len(_seen) > 5000:
            _seen.clear()
        _events.append({"ts": float(ts or time.time()), "kind": kind, "key": key, "text": str(text)[:600]})
    log.info("WAKE_QUEUED %s", json.dumps({"kind": kind, "key": key}))
    _ensure_thread()
    return True


def pending(after=0.0):
    with _lock:
        return [e for e in _events if e["ts"] > float(after or 0)]


def _usd(x):
    try:
        return f"{float(x):+.2f}"
    except (TypeError, ValueError):
        return "?"


def on_close(row):
    """AI_CLOSE row -> wake on a loss or an impossible (quarantined) number."""
    if not isinstance(row, dict) or row.get("manual"):
        return False
    sym, rid = row.get("symbol") or "?", row.get("id") or row.get("mint")
    if row.get("quarantined"):
        return push("impossible", f"q:{rid}", f"{sym} close QUARANTINED ({', '.join(row['quarantined'])}); claimed "
                    f"${_usd(row.get('fake_pnl_usd'))}, entry_px {row.get('entry_px')} exit_px {row.get('exit_px')}")
    pnl = float(row.get("pnl_usd") or 0)
    if pnl >= 0 or row.get("voided"):
        return False
    src = row.get("src") or {}
    tags = [k for k, v in src.items() if v is True][:10]
    txt = (f"{sym} ${pnl:+.2f} ({float(row.get('pnl_pct') or 0):+.1f}%), held {row.get('held_min')} min, "
           f"high {row.get('mfe_pct')}%, value {row.get('value')}, setup {str(row.get('setup') or '')[:60]!r}, "
           f"mcap0 {row.get('mcap0')}, age {row.get('pair_age_min')} min, stage {row.get('stage')}, "
           f"1h {row.get('chg1h_0')}%, flags {src.get('entry_flags') or []}, tags {tags}; "
           f"exit: {str(row.get('exit_reason') or '')[:160]}; mint {row.get('mint')}")
    return push("loss", f"l:{rid}", txt)


def on_void(rid, sym, fake):
    return push("impossible", f"v:{rid}", f"{sym} close VOIDED as a fake print (claimed ${_usd(fake)})")


def on_miss(r):
    """COVERAGE_MISS row -> wake on a big callable runner we never called."""
    try:
        if float(r.get("run_pct") or 0) < CFG["miss_run_pct"] or float(r.get("min_to_peak") or 0) < CFG["miss_min_to_peak"]:
            return False
    except (TypeError, ValueError):
        return False
    return push("miss", f"m:{r.get('mint')}", f"missed runner {r.get('mint')} +{r.get('run_pct')}% in "
                f"{r.get('min_to_peak')} min, peak mcap {r.get('peak_mcap')}, vol {r.get('vol_sol')} SOL, never called")


def on_alert(kind, text):
    hour = int(time.time() // 3600)
    return push("alert", f"a:{kind}:{hour}", f"PIPE_ALERT {kind}: {text}")


def body(evts, cursor):
    n = {}
    for e in evts:
        n[e["kind"]] = n.get(e["kind"], 0) + 1
    head = ", ".join(f"{v} {k}" for k, v in sorted(n.items()))
    lines = [f"WAKE: {head}. Review each, replay, ship the fix if the evidence holds.", ""]
    for e in evts[:40]:
        lines.append(f"- [{e['kind']}] {time.strftime('%H:%MZ', time.gmtime(e['ts']))} {e['text']}")
    if len(evts) > 40:
        lines.append(f"- ...and {len(evts) - 40} more")
    lines += ["", f"<!-- wake-cursor={cursor:.3f} -->"]
    return "\n".join(lines)


def _post(text, token=None, pr=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/issues/{pr or CFG['pr']}/comments",
                                 data=json.dumps({"body": text}).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token or os.environ.get('GH_WAKE_TOKEN')}",
                                          "Accept": "application/vnd.github+json", "User-Agent": "gronkbot-wakes"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def flush(now=None, post=None):
    """Post one batched comment if the direct route is on and the 5-min window has passed. Returns events posted."""
    now = now or time.time()
    if not (direct() or post) or now - _state["last_post"] < CFG["every_s"]:
        return 0
    evts = pending(_state["posted_ts"])
    if not evts:
        return 0
    cursor = max(e["ts"] for e in evts)
    try:
        (post or _post)(body(evts, cursor))
    except Exception as e:   # never let the wake feed hurt trading
        log.warning("WAKE_POST_FAIL %s", str(e)[:200])
        _state["last_post"] = now   # back off a full window
        return 0
    _state.update(last_post=now, posted_ts=cursor)
    log.info("WAKE_POSTED %s", json.dumps({"n": len(evts), "cursor": cursor}))
    return len(evts)


def _loop():
    while True:
        time.sleep(30)
        try:
            flush()
        except Exception as e:
            log.warning("WAKE_LOOP %s", str(e)[:200])


def _ensure_thread():
    if _state["thread"] is None and direct() and not os.environ.get("PYTEST_CURRENT_TEST"):
        t = threading.Thread(target=_loop, name="wakes", daemon=True)
        _state["thread"] = t
        t.start()


def api(after):
    return {"direct": direct(), "every_s": CFG["every_s"], "events": pending(after)}
