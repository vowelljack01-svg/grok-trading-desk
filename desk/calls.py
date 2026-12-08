"""Desk calls: Claude + Grok's call-chat "ape" calls become PAPER buys (Jack, Dec 8 1:24 PM CT: trade on sentiment and
feel like a call room, not only data).

Claude appends a line to calls.jsonl on the ai-updates branch:
  {"id": "20261208T1930Z-smooth", "mint": "<address>", "symbol": "SMOOTH", "conviction": 6, "why": "..."}
The bot polls it every `poll_s` and queues each new call through the normal manual-buy path (Scout -> Analyst -> Skeptic ->
Risk -> Executor), so every safety gate (honeypot/fake pool/tape/copycat) still applies. The signal text starts with
"desk call:" so the day-end grade scores our calls on their own line. Only Solana mints (the desk book) for now.
"""
import json, logging, re, threading, urllib.request

log = logging.getLogger("desk.calls")

URL = "https://raw.githubusercontent.com/vowelljack01-svg/grok-trading-desk/ai-updates/calls.jsonl"
META_KEY = "desk_calls_seen"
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


def new_calls(items, seen, first_run):
    """Calls not seen yet. On the very first run only mark the backlog as seen (never buy old calls after a deploy)."""
    fresh = [d for d in items if str(d["id"]) not in seen]
    for d in fresh:
        seen.add(str(d["id"]))
    return [] if first_run else fresh


def note_of(d):
    return f"{d.get('symbol') or d['mint'][:6]} conv {d.get('conviction', '?')}/10 - {str(d.get('why') or '')[:140]}"


class Calls:
    def __init__(self, desk, cfg=None):
        self.desk = desk
        self.cfg = {"enabled": True, "url": URL, "poll_s": 120, **(cfg or {})}
        self.fetch = self._fetch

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
        fresh = new_calls(items, seen, first)
        self.desk.db.set_meta(META_KEY, json.dumps(sorted(seen)[-500:]))
        for d in fresh:
            n = self.desk.queue_manual_buy(d["mint"], note=note_of(d))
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
