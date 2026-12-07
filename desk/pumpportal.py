"""Optional PumpPortal free websocket data feed (no key): new pump.fun launches + migrations (graduations).

Data only - this module never sends a trade. Migrations feed the scout universe; new launches are only counted/logged."""
import collections, json, logging, threading, time

log = logging.getLogger("desk.pumpportal")
URL = "wss://pumpportal.fun/api/data"


class PumpPortalFeed:
    def __init__(self, keep=60):
        self.migrations = collections.deque(maxlen=keep)
        self.new_tokens = collections.deque(maxlen=200)
        self.connected = False
        self.last_msg = None
        self.error = None
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, name="pumpportal", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def recent_migrations(self):
        return [m for m, _ in list(self.migrations)]

    def _run(self):
        try:
            from websockets.sync.client import connect
        except ImportError:
            self.error = "websockets not installed"
            return
        backoff = 5
        while not self._stop.is_set():
            try:
                with connect(URL, open_timeout=15, close_timeout=5) as ws:
                    ws.send(json.dumps({"method": "subscribeMigration"}))
                    ws.send(json.dumps({"method": "subscribeNewToken"}))
                    self.connected, self.error, backoff = True, None, 5
                    while not self._stop.is_set():
                        msg = json.loads(ws.recv(timeout=120))
                        self.last_msg = time.time()
                        mint, tx = msg.get("mint"), msg.get("txType")
                        if mint and tx == "migrate":
                            self.migrations.appendleft((mint, time.time()))
                        elif mint and tx == "create":
                            self.new_tokens.appendleft((mint, time.time()))
            except Exception as e:
                self.connected, self.error = False, str(e)[:120]
                log.warning("pumpportal feed down (%s); retry in %ss", self.error, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 300)

    def status(self):
        return {"connected": self.connected, "migrations_seen": len(self.migrations), "launches_seen": len(self.new_tokens),
                "last_msg_age_s": round(time.time() - self.last_msg) if self.last_msg else None, "error": self.error}
