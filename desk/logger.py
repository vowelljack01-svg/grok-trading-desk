"""LOGGER: append-only, hash-chained audit log. hash_n = sha256(prev_hash || canonical(entry_n))."""
import hashlib, json, threading
from . import clock

GENESIS = "0" * 64


def _digest(prev, seq, ts, agent, event, ref, detail):
    body = json.dumps({"seq": seq, "ts": ts, "agent": agent, "event": event, "ref": ref, "detail": detail},
                      sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256((prev + body).encode()).hexdigest()


class AuditLog:
    def __init__(self, db):
        self.db = db
        self.lock = threading.Lock()

    def append(self, agent, event, trade_ref=None, detail=None):
        detail_s = json.dumps(detail, sort_keys=True, default=str) if not isinstance(detail, str) else detail
        with self.lock, self.db.lock:
            last = self.db.one("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1")
            seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
            ts = clock.iso()
            h = _digest(prev, seq, ts, agent, event, trade_ref, detail_s)
            self.db.execute("INSERT INTO audit_log (seq, ts, agent, event, trade_ref, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?)",
                            (seq, ts, agent, event, trade_ref, detail_s, prev, h))
            return h

    def verify(self):
        prev, n = GENESIS, 0
        for r in self.db.query("SELECT * FROM audit_log ORDER BY seq"):
            n += 1
            if r["seq"] != n or r["prev_hash"] != prev:
                return False, f"chain broken at seq {r['seq']}"
            if _digest(prev, r["seq"], r["ts"], r["agent"], r["event"], r["trade_ref"], r["detail"]) != r["hash"]:
                return False, f"hash mismatch at seq {r['seq']}"
            prev = r["hash"]
        return True, f"{n} entries verified"
