"""Storage: Postgres via DATABASE_URL, SQLite fallback (DESK_SQLITE_PATH, default ./desk.sqlite3).

The audit_log table is append-only: this module exposes no update/delete for it."""
import json, logging, os, sqlite3, threading

LEADER_LOCK_KEY = 727001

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
    """CREATE TABLE IF NOT EXISTS price_path (
        id {pk}, trade_id TEXT NOT NULL, ts TEXT NOT NULL, t_min {real}, mid {real}, low {real}, event TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_path_trade ON price_path(trade_id, id)""",
    """CREATE TABLE IF NOT EXISTS equity (id {pk}, ts TEXT NOT NULL, equity {real}, cash {real}, exposure {real}, open_positions INTEGER, source TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_eq_ts ON equity(ts)""",
    """CREATE TABLE IF NOT EXISTS shadow (
        id {pk}, sid TEXT, mint TEXT, symbol TEXT, stage TEXT, ts TEXT, decision TEXT, rule TEXT, playbook TEXT, ev {real},
        ref_price {real}, inputs TEXT, plan TEXT, reasons TEXT, hi_pct {real}, lo_pct {real}, ret15 {real}, ret30 {real},
        sim_pnl {real}, sim_reason TEXT, done INTEGER, entered_later INTEGER, brain_version INTEGER)""",
    """CREATE INDEX IF NOT EXISTS ix_shadow_sid ON shadow(sid)""",
    """CREATE TABLE IF NOT EXISTS brain_obs (
        id {pk}, obs_key TEXT, kind TEXT, trade_id TEXT, mint TEXT, symbol TEXT, ts TEXT, playbook TEXT, decision TEXT,
        conviction {real}, level TEXT, style TEXT, features TEXT, outcome_pct {real}, win INTEGER,
        mfe_pct {real}, mae_pct {real}, cause TEXT, cause_factors TEXT, entry_conviction_top TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_brain_obs_key ON brain_obs(obs_key)""",
    """CREATE TABLE IF NOT EXISTS shadow_lab (
        id {pk}, oid TEXT, ts TEXT, mint TEXT, symbol TEXT, stage TEXT, playbook TEXT, variant TEXT, entered INTEGER,
        sim_pct {real}, sim_usd {real}, reason TEXT, points INTEGER)""",
    """CREATE INDEX IF NOT EXISTS ix_shadow_lab_ts ON shadow_lab(ts)""",
    """CREATE TABLE IF NOT EXISTS r5_rt (id {pk}, ts TEXT, trade_id TEXT, symbol TEXT, stage TEXT, rule TEXT, reason TEXT,
        at_min {real}, rt_pct {real}, actual_pct {real}, actual_reason TEXT)""",
    # CALL BOOK (Dec 11, call-bot dial-in): one row per followed call at its 2 h verdict, with the call-time features
    # (scan pair, stream flow, holders, score parts) next to the outcome, so the call score can be re-fit on real calls.
    """CREATE TABLE IF NOT EXISTS call_book (id {pk}, ts TEXT, mint TEXT, symbol TEXT, verdict TEXT, data TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_call_book_ts ON call_book(ts)""",
    # TRADE BRAIN (Dec 12): one row per labelled AI look with its decision-time facts (desk/tradebrain.py trains on these)
    """CREATE TABLE IF NOT EXISTS brain_rows (id {pk}, ts TEXT, mint TEXT, label TEXT, data TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_brain_rows_ts ON brain_rows(ts)""",
    """CREATE TABLE IF NOT EXISTS regime_obs (id {pk}, ts TEXT, heat {real}, mult {real}, paused TEXT, components TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_regime_obs_ts ON regime_obs(ts)""",
    """CREATE TABLE IF NOT EXISTS audit_log (
        seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, agent TEXT, event TEXT, trade_ref TEXT, detail TEXT,
        prev_hash TEXT, hash TEXT NOT NULL)""",
]

FEATURE_COLS = {  # per-trade learning features (added by migration on existing DBs)
    "entry_chg_5m": "{real}", "entry_chg_1h": "{real}", "entry_vol_1h": "{real}", "entry_pair_age_min": "{real}",
    "entry_buys_5m": "INTEGER", "entry_sells_5m": "INTEGER", "signal_strength": "{real}", "entry_reason": "TEXT",
    "rugcheck_status": "TEXT", "rugcheck_flags": "TEXT", "hold_minutes": "{real}", "profile": "TEXT",
    "config_version": "TEXT",  # progress scorecard: settings hash + git sha active when the trade opened
    "tuner_version": "INTEGER", "tuner_mult": "{real}", "tuner_explore": "INTEGER",  # auto-tuner tag at entry
    "round": "INTEGER",  # trading round the trade was opened in
    "mfe_at_min": "{real}", "mae_at_min": "{real}", "first_green_min": "{real}",  # excursion timestamps (minutes after open)
    "exit_variant": "TEXT",  # exit-rule variant active for this trade's coin type
    "no_green_minutes": "{real}", "went_green": "INTEGER",
    "strategy": "TEXT",  # trading strategy: pump (default, pump.fun momentum) | revival
    "time_stop_minutes": "{real}",  # per-trade time stop (revival uses its own)
    # entry brain: playbook + decision + why, per-trade exit plan, partial take-profit
    "playbook": "TEXT", "decision": "TEXT", "entry_score": "{real}", "decision_reasons": "TEXT", "entry_dist_high": "{real}",
    "brain_version": "INTEGER", "confirmed": "INTEGER", "partial_tp_pct": "{real}", "partial_frac": "{real}",
    "partial_taken": "INTEGER", "spike_half_taken": "INTEGER", "realized_usd": "{real}", "sell_spike_ratio": "{real}",
    "entry_vol_5m": "{real}", "vol_fade_frac": "{real}", "entry_candles": "TEXT", "entry_flow": "TEXT",
    "conviction": "{real}", "conviction_level": "TEXT", "conviction_top": "TEXT", "conviction_features": "TEXT",
    "trade_style": "TEXT", "hold_state": "TEXT", "exit_buys_5m": "INTEGER", "exit_sells_5m": "INTEGER", "outcome_cause": "TEXT",
    "outcome_factors": "TEXT", "obs_key": "TEXT", "deep_hold": "INTEGER", "deep_floor_pct": "{real}",
    # consistency upgrades (Dec 7): market heat at entry, rolling-edge multiplier, rug hard-skip version
    "regime_heat": "{real}", "regime_mult": "{real}", "edge_mult": "{real}",
    # round-5 upgrades (desk/r5.py): narrative tags + entry-model prediction at entry
    "narrative": "TEXT", "ml_pred": "{real}",
    # learned conviction (desk/convrun.py): P(runner) at entry, tier, runner target for top-tier holds
    "p_runner": "{real}", "conv_tier": "TEXT", "runner_tp_pct": "{real}",
    # flat per-transaction Solana cost (desk/costs.py), charged on the buy and on every sell
    "fixed_fee_usd": "{real}",
    # round-6 fix (Dec 8): profit locks on conviction holds ([[arm_pct, lock_pct], ...]) + the level the stop sits at;
    # size governor note (proof ladder rung, pool depth, drawdown brake) at entry
    "profit_locks": "TEXT", "lock_level_pct": "{real}", "size_note": "TEXT",
    # volume brain (Dec 8): volume exit rules on a conviction hold (JSON; set when the shadow lab promotes one)
    "vol_exit": "TEXT",
    # tape check (Dec 8): live on-chain price/flow verdict at the buy (desk/tape.py)
    "entry_tape": "TEXT",
    # reason to hold (Dec 8, desk/holdreason.py): evidence at the stop, held or not, first-hit pnl
    "hold_reason": "TEXT",
    "rt_cov": "TEXT",   # r5 ticks by live-price outcome for this trade (live / stale / unseen / mismatch ...)
    "exit_tells": "TEXT", "pullback": "TEXT", "holders_out": "TEXT",   # Grok's exit tells at each live high (shadow): peaks + first two-tell price
    "sf_pool_ratio": "REAL",   # SOL sold in the sell-flow window per $1k of pool at the flow trigger (shadow rug tell)
    "plan": "TEXT", "plan_start": "TEXT", "plan_score": "{real}", "plan_score_now": "{real}", "plan_path": "TEXT",
    "spike_pct": "{real}", "spike_frac": "{real}", "room": "INTEGER", "thesis": "TEXT", "judge": "TEXT",   # conviction plans (desk/plans.py)
    "flow_held": "INTEGER",   # times the reason-to-hold kept the trade through a live sell-flow exit (#55)
}

TRADE_COLS = ["id", "mint", "symbol", "stage", "pair", "url", "status", "opened_at", "closed_at", "entry_ref", "fill_price", "qty",
              "size_usd", "slippage_pct", "fee_pct", "entry_fee", "exit_fee", "fees_usd", "exit_price", "stop", "activation_price",
              "trail_pct", "trail_armed", "trail_stop", "high_water", "low_water", "last_mark", "last_mark_at", "last_liq",
              "exit_reason", "pnl_usd", "pnl_pct", "mfe_pct", "mae_pct", "liq_at_entry", "mcap_at_entry", "signal", "ticket"] + list(FEATURE_COLS)


class DB:
    def __init__(self, url=None, sqlite_path=None):
        url = url if url is not None else os.environ.get("DATABASE_URL", "")
        self.lock = threading.RLock()
        if url.startswith("postgres"):
            import psycopg
            self.kind, self.url = "postgres", url
            self._pg = psycopg
            self.conn = psycopg.connect(url, autocommit=True, prepare_threshold=None)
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
        self._migrate(real)

    def _migrate(self, real):
        # price_path: buy/sell ratio per tick (lets replay test sell-pressure exits)
        if self.kind == "postgres":
            self.execute(f"ALTER TABLE price_path ADD COLUMN IF NOT EXISTS bs {real}")
            self.execute(f"ALTER TABLE price_path ADD COLUMN IF NOT EXISTS v5 {real}")
        else:
            have = {r["name"] for r in self.query("PRAGMA table_info(price_path)")}
            for col in ("bs", "v5"):
                if col not in have:
                    self.execute(f"ALTER TABLE price_path ADD COLUMN {col} {real}")
        # volume brain (Dec 8): per-scan smart-money / on-chain flow / holder inputs + the model's P(runner), so the conviction
        # model can train on them (desk/convrun.py SCAN_EXTRA_COLS)
        snap_cols = {"sm_n": real, "sm_q": real, "sm_out": real, "flow_buy_sol": real, "flow_sell_sol": real, "flow_n": real,
                     "flow_buyers": real, "top1_pct": real, "top10_pct": real, "holders": real, "p_runner": real,
                     # research tells (Dec 12, desk/smartmoney.Ledger.tells) for the call brain
                     **{c: real for c in ("dev_launches", "pace_sol", "early10_hold", "early20_hold", "micro_share",
                                          "dup_share", "dev_sold_frac")}}
        if self.kind == "postgres":
            for col, t in snap_cols.items():
                self.execute(f"ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS {col} {t}")
        else:
            have = {r["name"] for r in self.query("PRAGMA table_info(snapshots)")}
            for col, t in snap_cols.items():
                if col not in have:
                    self.execute(f"ALTER TABLE snapshots ADD COLUMN {col} {t}")
        for bcol in ("regime_heat", "p_runner"):
            if self.kind == "postgres":
                self.execute(f"ALTER TABLE brain_obs ADD COLUMN IF NOT EXISTS {bcol} {real}")
            elif bcol not in {r["name"] for r in self.query("PRAGMA table_info(brain_obs)")}:
                self.execute(f"ALTER TABLE brain_obs ADD COLUMN {bcol} {real}")
        for col, typ in FEATURE_COLS.items():
            t = typ.format(real=real)
            if self.kind == "postgres":
                self.execute(f"ALTER TABLE trades ADD COLUMN IF NOT EXISTS {col} {t}")
            else:
                have = {r["name"] for r in self.query("PRAGMA table_info(trades)")}
                if col not in have:
                    self.execute(f"ALTER TABLE trades ADD COLUMN {col} {t}")

    def _sql(self, q):
        return q.replace("?", "%s") if self.kind == "postgres" else q

    def _reconnect(self):
        if self.kind == "postgres":
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = self._pg.connect(self.url, autocommit=True, prepare_threshold=None)

    def execute(self, q, args=()):
        with self.lock:
            try:
                return self._exec(q, args)
            except Exception as e:
                if self._is_conn_error(e):
                    self._reconnect()
                    return self._exec(q, args)
                raise

    def _is_conn_error(self, e):
        if self.kind != "postgres":
            return False
        errs = tuple(x for x in (getattr(self._pg, "OperationalError", None), getattr(self._pg, "InterfaceError", None)) if x)
        return (bool(errs) and isinstance(e, errs)) or bool(getattr(self.conn, "closed", False))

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
        for c in ("signal", "ticket", "rugcheck_flags"):
            if row[c] is not None and not isinstance(row[c], str):
                row[c] = json.dumps(row[c], default=str)
        row["trail_armed"] = int(bool(row["trail_armed"]))
        for bcol in ("confirmed", "partial_taken"):
            if row.get(bcol) is not None:
                row[bcol] = int(bool(row[bcol]))
        for jcol in ("decision_reasons", "entry_candles", "entry_flow", "conviction_top", "conviction_features", "outcome_factors",
                     "profit_locks", "vol_exit", "entry_tape", "hold_reason", "rt_cov", "exit_tells", "pullback", "holders_out", "plan_path", "thesis", "judge"):
            if isinstance(row.get(jcol), (list, dict)):
                row[jcol] = json.dumps(row[jcol], default=str)
        if row.get("went_green") is not None:
            row["went_green"] = int(bool(row["went_green"]))
        if row.get("tuner_explore") is not None:
            row["tuner_explore"] = int(bool(row["tuner_explore"]))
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
            for c in ("signal", "ticket", "rugcheck_flags", "decision_reasons", "entry_candles", "entry_flow",
                      "conviction_top", "conviction_features", "outcome_factors", "profit_locks", "vol_exit", "hold_reason", "rt_cov", "exit_tells", "pullback", "holders_out", "plan_path", "thesis", "judge"):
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

    def try_leader_lock(self):
        """Postgres session-level advisory lock on a dedicated connection, held until this process exits/disconnects.
        SQLite (local, single process) always succeeds."""
        if self.kind != "postgres":
            return True
        lc = getattr(self, "_leader_conn", None)
        if lc is not None and not lc.closed:
            return True
        try:
            conn = self._pg.connect(self.url, autocommit=True, prepare_threshold=None)
            ok = conn.execute("SELECT pg_try_advisory_lock(%s)", (LEADER_LOCK_KEY,)).fetchone()[0]
            if ok:
                self._leader_conn = conn
                return True
            conn.close()
        except Exception as e:
            logging.getLogger("desk.db").warning("leader lock check failed: %s", e)
        return False

    def leader_lost(self):
        """True if we held the Postgres leader lock and its connection dropped (another instance may now lead)."""
        lc = getattr(self, "_leader_conn", None)
        return self.kind == "postgres" and lc is not None and lc.closed

    def close(self):
        for c in (getattr(self, "_leader_conn", None), self.conn):
            try:
                if c is not None:
                    c.close()
            except Exception:
                pass

    def prune_snapshots(self, before_iso):
        self.execute("DELETE FROM snapshots WHERE ts < ?", (before_iso,))
