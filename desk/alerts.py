"""Optional ALERT_WEBHOOK_URL: POST JSON on trade_open, trade_close, desk_lock. Fire-and-forget, never blocks trading."""
import json, logging, os, threading, urllib.request

log = logging.getLogger("desk.alerts")


class Alerts:
    def __init__(self, url=None):
        self.url = url if url is not None else os.environ.get("ALERT_WEBHOOK_URL", "")
        self.sent, self.failed = 0, 0

    def send(self, event, payload):
        if not self.url:
            return
        body = json.dumps({"event": event, "paper": True, **payload}, default=str).encode()
        threading.Thread(target=self._post, args=(body,), daemon=True).start()

    def _post(self, body):
        try:
            req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json", "User-Agent": "grok-trading-desk"})
            urllib.request.urlopen(req, timeout=10).read()
            self.sent += 1
        except Exception as e:
            self.failed += 1
            log.warning("alert webhook failed: %s", e)
