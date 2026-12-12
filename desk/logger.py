"""LOGGER: append-only, hash-chained audit log. hash_n = sha256(prev_hash || canonical(entry_n))."""
import hashlib, json, threading, time
from . import clock

GENESIS = "0" * 64


def _digest(prev, seq, ts, agent, event, ref, detail):
    body = json.dumps({"seq": seq, "ts": ts, "agent": agent, "event": event, "ref": ref, "detail": detail},
                      sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256((prev + body).encode()).hexdigest()


def _is_dup(e):
    t = (type(e).__name__ + " " + str(e)).lower()
    return "uniqueviolation" in t or "unique constraint" in t or "duplicate key" in t


class AuditLog:
    def __init__(self, db):
        self.db = db
        self.lock = threading.Lock()

    def append(self, agent, event, trade_ref=None, detail=None):
        detail_s = json.dumps(detail, sort_keys=True, default=str) if not isinstance(detail, str) else detail
        # DEPLOY OVERLAP (05:05Z Dec 12: the new container crashed on SERVICE_START with a duplicate audit_log seq, the
        # old one had just appended): another process can take the same seq between our read and insert. Re-read the
        # chain head and retry; the chain stays intact because each try links to the real last row.
        for i in range(8):
            with self.lock, self.db.lock:
                last = self.db.one("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1")
                seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
                ts = clock.iso()
                h = _digest(prev, seq, ts, agent, event, trade_ref, detail_s)
                try:
                    self.db.execute("INSERT INTO audit_log (seq, ts, agent, event, trade_ref, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?)",
                                    (seq, ts, agent, event, trade_ref, detail_s, prev, h))
                    return h
                except Exception as e:
                    if i == 7 or not _is_dup(e):
                        raise
            time.sleep(0.05 * (i + 1))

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
