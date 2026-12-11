"""POOL WATCH for coins the pump.fun stream can't see (Grok #8 Dec 10 02:27Z; Jack Dec 9 8:14 PM CT "NO MORE RUGS!!!").

Since #205, a coin with no live tape (Raydium LaunchLab, Meteora, other launchpads) is not bought, because the rug screen
can't see who is selling. This module watches those pools one by one on the same free public RPC:

  1. Find the pool's two vaults (the coin vault and the SOL vault) from one recent swap on the pair address: in that
     transaction's token balances, they are the two token accounts (coin mint and wrapped SOL) that share one owner, the
     pool authority, which is not the fee payer.
  2. accountSubscribe both vaults. Each change of the SOL vault is one swap (or a few in one slot): SOL in = buy, SOL out = sell.

SHADOW FIRST: v1 only logs POOL_WATCH lines (vaults found, swaps, SOL bought vs sold), so the method can be checked against
DexScreener's counts in the Railway logs before it feeds the rug screen. The sandbox that writes this code can't reach the
RPC, so nothing here has run on mainnet yet. Capped at max_pools (public RPC limits); each pool expires after ttl_min.
"""
import json, logging, queue, threading, time, urllib.request

log = logging.getLogger("desk.poolwatch")

WSOL = "So11111111111111111111111111111111111111112"
DEFAULTS = {"enabled": True, "mode": "shadow", "rpc_http": "https://api.mainnet-beta.solana.com",
            "rpc_http_fallbacks": ["https://solana-rpc.publicnode.com"],
            "rpc_ws": "wss://api.mainnet-beta.solana.com", "max_pools": 10, "ttl_min": 30, "log_every_s": 60}


def find_vaults(tx, mint):
    """(coin_vault, sol_vault) pubkeys from a parsed swap tx, or None. Generic: any AMM whose vaults share one owner."""
    try:
        meta = tx.get("meta") or {}
        keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
        pk = [k.get("pubkey") if isinstance(k, dict) else k for k in keys]
        payer = pk[0] if pk else None
        by_owner = {}
        for b in (meta.get("postTokenBalances") or []) + (meta.get("preTokenBalances") or []):
            own, mt, ix = b.get("owner"), b.get("mint"), b.get("accountIndex")
            if not own or own == payer or ix is None or ix >= len(pk):
                continue
            by_owner.setdefault(own, {})[mt] = pk[ix]
        # prefer a SOL pool; else any second mint the same owner holds (USDC/USD1 pools)
        for own, d in by_owner.items():
            if mint in d and WSOL in d:
                return d[mint], d[WSOL]
        for own, d in by_owner.items():
            if mint in d and len(d) == 2:
                q = [k for k in d if k != mint][0]
                return d[mint], d[q]
    except Exception:
        return None
    return None


def classify(prev_sol, new_sol):
    """One SOL-vault change -> (is_buy, sol) or None."""
    if prev_sol is None or new_sol is None:
        return None
    d = float(new_sol) - float(prev_sol)
    if abs(d) < 1e-6:
        return None
    return (d > 0, abs(d))


class PoolWatch:
    def __init__(self, desk, cfg=None):
        self.desk = desk
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.want_q = queue.Queue(maxsize=50)
        self.pools = {}            # mint -> {"pair", "t0", "coin_v", "sol_v", "sol", "buys", "sells", "sol_b", "sol_s", "updates"}
        self.subs = {}             # subscription id -> (mint, "sol" | "coin")
        self.lock = threading.RLock()
        self.started = False
        self.error = None
        self._log_t = 0.0

    # ------------------------------------------------------------ API
    def want(self, mint, pair):
        if not self.cfg["enabled"] or not mint or not pair:
            return False
        with self.lock:
            if mint in self.pools:
                return False
        try:
            self.want_q.put_nowait((mint, pair))
            self.start()
            return True
        except queue.Full:
            return False

    def tape(self, mint, now=None):
        """Flow seen on the pool so far (for the shadow grade; not used by the rug screen in v1)."""
        with self.lock:
            p = self.pools.get(mint)
            return None if not p else {k: p[k] for k in ("buys", "sells", "sol_b", "sol_s", "updates")}

    def start(self):
        if self.started:
            return
        self.started = True
        threading.Thread(target=self._run, name="poolwatch", daemon=True).start()

    # ------------------------------------------------------------ RPC
    def _rpc(self, method, params):
        """JSON-RPC call; tries the main endpoint then the fallbacks. Raises with the last error (an RPC error body
        used to come back as result None, which logged as 'vaults: null' with no reason)."""
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        last = None
        for url in [self.cfg["rpc_http"]] + list(self.cfg.get("rpc_http_fallbacks") or []):
            try:
                req = urllib.request.Request(url, data=body, headers={"content-type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    out = json.loads(r.read().decode())
                if out.get("error"):
                    last = f"{url.split('/')[2]}: {str(out['error'])[:80]}"
                    continue
                return out.get("result")
            except Exception as e:
                last = f"{url.split('/')[2]}: {str(e)[:80]}"
        raise RuntimeError(last or "no rpc")

    def _get_tx(self, sig, diag=None):
        """getTransaction for any tx version. Dec 11 00:45Z: every resolve failed with 'Transaction version (1) is not
        supported by the request' (maxSupportedTransactionVersion 0), so no vault ever resolved. Ask for the newest version
        first and fall back to 0 for an RPC that rejects the higher value."""
        last = None
        for v in (int(self.cfg.get("max_tx_version", 1)), 0):
            try:
                return self._rpc("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": v}])
            except RuntimeError as e:
                last = e
                if diag is not None:
                    diag["error"] = str(e)[:120]
        raise last

    def resolve(self, mint, pair, diag=None):
        diag = diag if diag is not None else {}
        sigs = self._rpc("getSignaturesForAddress", [pair, {"limit": 10}]) or []
        diag["sigs"] = len(sigs)
        diag["txs"] = 0
        for s in sigs:
            if s.get("err"):
                continue
            tx = self._get_tx(s["signature"], diag)
            if not tx:
                continue
            diag["txs"] += 1
            v = find_vaults(tx, mint)
            if v:
                return v
            if "mints" not in diag:   # what the first tx held, to see why no vault pair matched
                diag["mints"] = sorted({(b.get("mint") or "")[:6] for b in (tx.get("meta") or {}).get("postTokenBalances") or []})
            if diag["txs"] >= 5:
                break
        return None

    # ------------------------------------------------------------ stream
    def on_update(self, sub, amount, now=None):
        now = now or time.time()
        with self.lock:
            k = self.subs.get(sub)
            if not k:
                return None
            m, kind = k
            p = self.pools.get(m)
            if not p:
                return None
            p["updates"] += 1
            if kind != "sol":
                return None
            c = classify(p.get("sol"), amount)
            p["sol"] = amount
            if not c:
                return None
            if c[0]:
                p["buys"] += 1
                p["sol_b"] += c[1]
            else:
                p["sells"] += 1
                p["sol_s"] += c[1]
            return c

    def _run(self):
        try:
            from websockets.sync.client import connect
        except ImportError:
            self.error = "websockets not installed"
            return
        while True:
            try:
                with connect(self.cfg["rpc_ws"], open_timeout=20, close_timeout=5, ping_interval=30) as ws:
                    pending, rid = {}, 100
                    with self.lock:   # resubscribe pools that survived a reconnect
                        self.subs.clear()
                        for m, p in self.pools.items():
                            for kind in ("sol", "coin"):
                                rid += 1
                                pending[rid] = (m, kind)
                                ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "accountSubscribe",
                                                    "params": [p[kind + "_v"], {"encoding": "jsonParsed", "commitment": "confirmed"}]}))
                    self.error = None
                    while True:
                        self._take_wants(ws, pending, rid)
                        rid = max(rid, getattr(self, "_rid", 0)) + 1
                        self._expire(ws)
                        self._log()
                        try:
                            raw = ws.recv(timeout=1)
                        except TimeoutError:
                            continue
                        msg = json.loads(raw)
                        if "id" in msg and msg.get("id") in pending:
                            with self.lock:
                                self.subs[msg.get("result")] = pending.pop(msg["id"])
                            continue
                        prm = msg.get("params") or {}
                        val = ((prm.get("result") or {}).get("value") or {})
                        info = (((val.get("data") or {}).get("parsed") or {}).get("info") or {})
                        amt = (info.get("tokenAmount") or {}).get("uiAmount")
                        if prm.get("subscription") is not None and amt is not None:
                            self.on_update(prm["subscription"], float(amt))
            except Exception as e:
                self.error = str(e)[:120]
                log.warning("pool watch stream down (%s); retry in 15s", self.error)
                time.sleep(15)

    def _take_wants(self, ws, pending, rid):
        while True:
            try:
                mint, pair = self.want_q.get_nowait()
            except queue.Empty:
                return
            with self.lock:
                if mint in self.pools or len(self.pools) >= int(self.cfg["max_pools"]):
                    continue
            diag = {}
            try:
                v = self.resolve(mint, pair, diag)
            except Exception as e:
                log.info("POOL_WATCH %s", json.dumps({"mint": mint, "pair": pair, "vaults": None, "error": str(e)[:120], **diag}))
                continue
            if not v:
                log.info("POOL_WATCH %s", json.dumps({"mint": mint, "pair": pair, "vaults": None, **diag}))
                continue
            with self.lock:
                self.pools[mint] = {"pair": pair, "t0": time.time(), "coin_v": v[0], "sol_v": v[1], "sol": None,
                                    "buys": 0, "sells": 0, "sol_b": 0.0, "sol_s": 0.0, "updates": 0}
            for kind, acct in (("coin", v[0]), ("sol", v[1])):
                # one fresh request id per subscribe (Dec 11 01:00Z: two pools taken in one pass reused rid+1/rid+2, so
                # a coin vault answered as another pool's SOL vault: 'sol_b 3,140,778' on POOL_WATCH_FLOW)
                self._rid = max(getattr(self, "_rid", 0), rid) + 1
                pending[self._rid] = (mint, kind)
                ws.send(json.dumps({"jsonrpc": "2.0", "id": self._rid, "method": "accountSubscribe",
                                    "params": [acct, {"encoding": "jsonParsed", "commitment": "confirmed"}]}))
            log.info("POOL_WATCH %s", json.dumps({"mint": mint, "pair": pair, "vaults": list(v)}))

    def _expire(self, ws):
        now = time.time()
        with self.lock:
            old = [m for m, p in self.pools.items() if now - p["t0"] > float(self.cfg["ttl_min"]) * 60]
            for m in old:
                for sid, (mm, _) in list(self.subs.items()):
                    if mm == m:
                        try:
                            ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "accountUnsubscribe", "params": [sid]}))
                        except Exception:
                            pass
                        self.subs.pop(sid, None)
                self.pools.pop(m, None)

    def _log(self):
        now = time.time()
        if now - self._log_t < float(self.cfg["log_every_s"]):
            return
        self._log_t = now
        with self.lock:
            rows = [{"mint": m, "buys": p["buys"], "sells": p["sells"], "sol_b": round(p["sol_b"], 2),
                     "sol_s": round(p["sol_s"], 2), "updates": p["updates"], "min": round((now - p["t0"]) / 60, 1)}
                    for m, p in self.pools.items()]
        if rows:
            log.info("POOL_WATCH_FLOW %s", json.dumps({"pools": rows, "error": self.error}))
