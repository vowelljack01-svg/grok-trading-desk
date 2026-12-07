"""Storage: Postgres via DATABASE_URL, SQLite fallback (DESK_SQLITE_PATH, default ./desk.sqlite3).

The audit_log table is append-only: this module exposes no update/delete for it."""
import json, os, sqlite3, threading

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)""",
    """CREATE TABLE IF NOT EXISTS snapshots (
        id {pk}, ts TEXT NOT NULL, cycle INTEGER, mint TEXT NOT NULL, symbol TEXT, stage TEXT, pair TEXT, url TEXT,
        price {real}, mcap {real}, liq {real}, vol_5m {real}, vol_1h {real}, chg_5m {real}, chg_1h {real},
        buys_5m INTEGER, sells_5m INTEGER, buys_1h INTEGER, sells_1h INTEGER, pair_age_min {real},
        verdict TEXT, reasons TEXT, signal_strength {real})""",
    """CREATE INDEX IF NOT EXISTS ix_snap_ts ON snapshots(ts)""",
    """CREATE INDEX IF NOT EXISTS ix_snap_mint_ts ON snapshots(mint, ts)""",
    """CREATE TABLE IF NOT EXISTS signals (
        id {pk}, ts TEXT NOT NULL, cycle INTEGER, trade_ref TEXT, mint TEXT, symbol TEXT, agent TEXT, verdict TEXT,
        reasons TEXT, data TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_sig_ts ON signals(ts)""",
    """CREATE TABLE IF NOT EXISTS trades (
        id TEXT PRIMARY KEY, mint TEXT, symbol TEXT, stage TEXT, pair TEXT, url TEXT, status TEXT,
        opened_at TEXT, closed_at TEXT, entry_ref {real}, fill_price {real}, qty {real}, size_usd {real},
        slippage_pct {real}, fee_pct {real}, entry_fee {real}, exit_fee {real}, fees_usd {real}, exit_price {real},
        stop {real}, activation_price {real}, trail_pct {real}, trail_armed INTEGER, trail_stop {real},
        high_water {real}, low_water {real}, last_mark {real}, last_mark_at TEXT, last_liq {real},
        exit_reason TEXT, pnl_usd {real}, pnl_pct {real}, mfe_pct {real}, mae_pct {real},
        liq_at_entry {real}, mcap_at_entry {real}, signal TEXT, ticket TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_trades_status ON trades(status)""",
    """CREATE TABLE IF NOT EXISTS equity (id {pk}, ts TEXT NOT NULL, equity {real}, cash {real}, exposure {real}, open_positions INTEGER, source TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_eq_ts ON equity(ts)""",
    """CREATE TABLE IF NOT EXISTS audit_log (
        seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, agent TEXT, event TEXT, trade_ref TEXT, detail TEXT,
        prev_hash TEXT, hash TEXT NOT NULL)""",
]

TRADE_COLS = ["id", "mint", "symbol", "stage", "pair", "url", "status", "opened_at", "closed_at", "entry_ref", "fill_price", "qty",
              "size_usd", "slippage_pct", "fee_pct", "entry_fee", "exit_fee", "fees_usd", "exit_price", "stop", "activation_price",
              "trail_pct", "trail_armed", "trail_stop", "high_water", "low_water", "last_mark", "last_mark_at", "last_liq",
              "exit_reason", "pnl_usd", "pnl_pct", "mfe_pct", "mae_pct", "liq_at_entry", "mcap_at_entry", "signal", "ticket"]


class DB:
    def __init__(self, url=None, sqlite_path=None):
        url = url if url is not None else os.environ.get("DATABASE_URL", "")
        self.lock = threading.RLock()
        if url.startswith("postgres"):
            import psycopg
            self.kind, self.url = "postgres", url
            self._pg = psycopg
            self.conn = psycopg.connect(url, autocommit=True)
            pk, real = "BIGSERIAL PRIMARY KEY", "DOUBLE PRECISION"
        else:
            self.kind = "sqlite"
            path = sqlite_path or os.environ.get("DESK_SQLITE_PATH", "desk.sqlite3")
            self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.row_factory = sqlite3.Row
            pk, real = "INTEGER PRIMARY KEY AUTOINCREMENT", "REAL"
        for s in SCHEMA:
            self.execute(s.format(pk=pk, real=real))

    def _sql(self, q):
        return q.replace("?", "%s") if self.kind == "postgres" else q

    def _reconnect(self):
        if self.kind == "postgres":
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = self._pg.connect(self.url, autocommit=True)

    def execute(self, q, args=()):
        with self.lock:
            try:
                return self._exec(q, args)
            except Exception as e:
                if self.kind == "postgres" and ("closed" in str(e).lower() or "connection" in str(e).lower()):
                    self._reconnect()
                    return self._exec(q, args)
                raise

    def _exec(self, q, args):
        cur = self.conn.cursor()
        cur.execute(self._sql(q), tuple(args))
        return cur

    def query(self, q, args=()):
        with self.lock:
            cur = self.execute(q, args)
            if cur.description is None:
                return []
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def one(self, q, args=()):
        r = self.query(q, args)
        return r[0] if r else None

    # ---- meta
    def get_meta(self, k, default=None):
        r = self.one("SELECT v FROM meta WHERE k=?", (k,))
        return json.loads(r["v"]) if r else default

    def set_meta(self, k, v):
        with self.lock:
            self.execute("DELETE FROM meta WHERE k=?", (k,))
            self.execute("INSERT INTO meta (k, v) VALUES (?, ?)", (k, json.dumps(v)))

    # ---- trades
    def upsert_trade(self, t):
        row = {c: t.get(c) for c in TRADE_COLS}
        for c in ("signal", "ticket"):
            if row[c] is not None and not isinstance(row[c], str):
                row[c] = json.dumps(row[c], default=str)
        row["trail_armed"] = int(bool(row["trail_armed"]))
        with self.lock:
            if self.one("SELECT id FROM trades WHERE id=?", (row["id"],)):
                sets = ", ".join(f"{c}=?" for c in TRADE_COLS[1:])
                self.execute(f"UPDATE trades SET {sets} WHERE id=?", [row[c] for c in TRADE_COLS[1:]] + [row["id"]])
            else:
                self.execute(f"INSERT INTO trades ({', '.join(TRADE_COLS)}) VALUES ({', '.join('?' * len(TRADE_COLS))})",
                             [row[c] for c in TRADE_COLS])

    def trades(self, where="1=1", args=(), order="opened_at DESC", limit=None):
        q = f"SELECT * FROM trades WHERE {where} ORDER BY {order}" + (f" LIMIT {int(limit)}" if limit else "")
        out = self.query(q, args)
        for t in out:
            t["trail_armed"] = bool(t.get("trail_armed"))
            for c in ("signal", "ticket"):
                if isinstance(t.get(c), str):
                    try:
                        t[c] = json.loads(t[c])
                    except ValueError:
                        pass
        return out

    # ---- inserts
    def insert(self, table, row):
        cols = list(row)
        vals = [json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in row.values()]
        self.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)

    def insert_many(self, table, rows):
        if not rows:
            return
        cols = list(rows[0])
        q = self._sql(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})")
        data = [tuple(json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in (r.get(c) for c in cols)) for r in rows]
        with self.lock:
            cur = self.conn.cursor()
            cur.executemany(q, data)

    def prune_snapshots(self, before_iso):
        self.execute("DELETE FROM snapshots WHERE ts < ?", (before_iso,))
