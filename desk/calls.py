"""Desk calls: Claude + Grok's call-chat "ape" calls become PAPER buys (Jack, Dec 8 1:24 PM CT: trade on sentiment and
feel like a call room, not only data).

Claude appends a line to calls.jsonl on the ai-updates branch:
  {"id": "20261208T1930Z-smooth", "mint": "<address>", "symbol": "SMOOTH", "conviction": 6, "why": "..."}
The bot polls it every `poll_s` and queues each new call through the normal manual-buy path (Scout -> Analyst -> Skeptic ->
Risk -> Executor), so every safety gate (honeypot/fake pool/tape/copycat) still applies. The signal text starts with
"desk call:" so the day-end grade scores our calls on their own line. Only Solana mints (the desk book) for now.
"""
import datetime, json, logging, re, threading, time, urllib.request

log = logging.getLogger("desk.calls")

URL = "https://raw.githubusercontent.com/vowelljack01-svg/grok-trading-desk/ai-updates/calls.jsonl"
META_KEY = "desk_calls_seen"
DEAD_KEY = "desk_calls_dead"   # ids filled/expired/hard-rejected/withdrawn: never re-armed after a restart
SOL_MINT = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def parse(text):
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("id") and SOL_MINT.match(str(d.get("mint") or "")):
            out.append(d)
    return out


def call_ts(cid):
    """Epoch seconds from an id like 20261208T1934Z-smooth (None if it has no stamp)."""
    m = re.match(r"^(\d{8}T\d{4})Z", str(cid))
    if not m:
        return None
    return datetime.datetime.strptime(m.group(1), "%Y%m%dT%H%M").replace(tzinfo=datetime.timezone.utc).timestamp()


def new_calls(items, seen, first_run, now=None, fresh_s=900):
    """Calls not seen yet. On the very first run the backlog is only marked seen, except calls stamped in the last
    `fresh_s` (a call made while the bot was redeploying must not be swallowed - Grok Dec 8)."""
    now = now or time.time()
    fresh = [d for d in items if str(d["id"]) not in seen]
    for d in fresh:
        seen.add(str(d["id"]))
    if first_run:
        return [d for d in fresh if (call_ts(d["id"]) or 0) >= now - fresh_s]
    return fresh


def note_of(d):
    return f"{d.get('symbol') or d['mint'][:6]} conv {d.get('conviction', '?')}/10 - {str(d.get('why') or '')[:140]}"


class Calls:
    def __init__(self, desk, cfg=None):
        self.desk = desk
        self.cfg = {"enabled": True, "url": URL, "poll_s": 120, "armed_min": 60, **(cfg or {})}
        self.fetch = self._fetch
        self.clock = time.time
        # a call stays ARMED for `armed_min`: re-queued every poll until it fills (tape "chasing" or a soft reject on one
        # scan must not kill the call - Grok Dec 8: "the tape kills the call"). {mint: {"until", "since", "note", "id"}}
        self.armed = {}
        self.booted = False

    def _filled_since(self, mint, since):
        d = self.desk
        try:
            if any(t.get("mint") == mint for t in d.book.open.values()):
                return True
        except Exception:
            pass
        try:
            iso = datetime.datetime.fromtimestamp(since, datetime.timezone.utc).isoformat(timespec="seconds")
            return bool(d.db.query("SELECT 1 FROM trades WHERE mint=? AND opened_at>=? LIMIT 1", (mint, iso)))
        except Exception:
            return False

    def _dead(self):
        raw = self.desk.db.get_meta(DEAD_KEY)
        try:
            return set(json.loads(raw) if isinstance(raw, str) else (raw or []))
        except ValueError:
            return set()

    def _bury(self, cid):
        dead = self._dead()
        dead.add(str(cid))
        self.desk.db.set_meta(DEAD_KEY, json.dumps(sorted(dead)[-500:]))

    def disarm(self, mint, reason):
        """Hard gate fired on a call (rug/honeypot/copycat): stop retrying. True if it was armed."""
        a = self.armed.pop(mint, None)
        if a:
            self._bury(a["id"])
            log.info("DESK_CALL_EXPIRED %s", json.dumps({"id": a["id"], "mint": mint, "reason": reason[:120]}))
        return bool(a)

    def rearm(self):
        now = self.clock()
        for mint, a in list(self.armed.items()):
            if self._filled_since(mint, a["since"]):
                self.armed.pop(mint)
                self._bury(a["id"])
                log.info("DESK_CALL_FILLED %s", json.dumps({"id": a["id"], "mint": mint}))
            elif now >= a["until"]:
                self.armed.pop(mint)
                self._bury(a["id"])
                log.info("DESK_CALL_EXPIRED %s", json.dumps({"id": a["id"], "mint": mint, "note": a["note"]}))
            else:
                self.desk.queue_manual_buy(mint, note=a["note"])
                log.info("DESK_CALL_RETRY %s", json.dumps({"id": a["id"], "mint": mint, "min_left": round((a["until"] - now) / 60)}))

    def _fetch(self):
        req = urllib.request.Request(self.cfg["url"], headers={"User-Agent": "desk-calls", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read().decode("utf-8", "replace")

    def poll(self):
        raw = self.desk.db.get_meta(META_KEY)
        first = raw is None
        seen = set(json.loads(raw) if isinstance(raw, str) else (raw or []))
        try:
            items = parse(self.fetch())
        except Exception as e:
            if "404" not in str(e):
                log.warning("desk calls fetch failed: %s", str(e)[:80])
            items = []
        for d in items:   # withdraw line: {"id": "...", "mint": "<same mint>", "withdraw": "<call id>"}
            if d.get("withdraw") and str(d["withdraw"]) not in self._dead():
                self._bury(d["withdraw"])
                a = self.armed.get(d.get("mint"))
                if a and str(a["id"]) == str(d["withdraw"]):
                    self.armed.pop(d.get("mint"))
                log.info("DESK_CALL_WITHDRAWN %s", json.dumps({"id": d["withdraw"], "mint": d.get("mint")}))
        items = [d for d in items if not d.get("withdraw")]
        if not self.booted:
            dead = self._dead()   # process restart: re-arm calls still inside their window (armed lives in memory; Grok Dec 8)
            self.booted = True
            now = self.clock()
            for d in items:
                ts = call_ts(d["id"])
                if str(d["id"]) in seen and str(d["id"]) not in dead and ts and now - ts < 60 * float(self.cfg["armed_min"]):
                    self.armed[d["mint"]] = {"until": ts + 60 * float(self.cfg["armed_min"]), "since": ts,
                                             "note": note_of(d), "id": d["id"]}
                    log.info("DESK_CALL_REARMED %s", json.dumps({"id": d["id"], "mint": d["mint"],
                                                                "min_left": round((ts + 60 * float(self.cfg["armed_min"]) - now) / 60)}))
        self.rearm()
        dead = self._dead()   # a call withdrawn in the same fetch it first appears in is never bought
        fresh = [d for d in new_calls(items, seen, first, now=self.clock()) if str(d["id"]) not in dead]
        self.desk.db.set_meta(META_KEY, json.dumps(sorted(seen)[-500:]))
        now = self.clock()
        for d in fresh:
            n = self.desk.queue_manual_buy(d["mint"], note=note_of(d))
            self.armed[d["mint"]] = {"until": now + 60 * float(self.cfg["armed_min"]), "since": now, "note": note_of(d),
                                     "id": d["id"]}
            log.info("DESK_CALL queued %s", json.dumps({**d, "queue": n}))
        return fresh

    def _loop(self):
        while not self.desk.stop_event.is_set():
            try:
                self.poll()
            except Exception:
                log.exception("desk calls poll failed")
            self.desk.stop_event.wait(float(self.cfg["poll_s"]))

    def start(self):
        if self.cfg.get("enabled"):
            threading.Thread(target=self._loop, name="desk-calls", daemon=True).start()
