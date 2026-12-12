"""Smart-money tracker (PAPER ONLY: reads PUBLIC on-chain trade events; never signs, holds or imports a key, never trades).

Data source (free, no key): the public Solana RPC websocket (`logsSubscribe` mentioning the pump.fun bonding-curve program
and the PumpSwap AMM program). Every pump.fun / PumpSwap trade emits an Anchor event in its logs ("Program data: ..."):
  pump.fun TradeEvent  -> mint, SOL amount, token amount, buy/sell, trader wallet, timestamp, curve reserves
  pump.fun CreateEvent -> mint + creator (dev) wallet
  PumpSwap Buy/SellEvent -> pool, trader, amounts, pool reserves (pool -> mint mapped from the desk's own DexScreener scan)
(PumpPortal's per-token / per-account trade streams need a funded API key -> not used.)

1. DISCOVERY: a rolling ledger of every wallet's position per coin (buys >= min_buy_sol). After `horizon_min` minutes a
   position is scored: return = (SOL received + remaining tokens at the coin's last price) / SOL spent - 1. Wallet stats
   decay with a half-life (recency). Hit = return >= hit_ret. Filtered: dev wallets (creator of the coin), bundle/sniper
   buys (within bundle_s of creation), bots (>= bot_trades_per_coin trades on one coin, or flips in < fast_flip_s), wash
   (round trip within 30s at ~the same SOL). Score = shrunk hit rate, average return, early entries, recency.
   Top wallets are TRACKED and persisted in `sm_wallets` (Postgres).
2. LIVE SIGNAL: the same stream shows tracked wallets' buys/sells within seconds. Buys surface the coin to SCOUT and feed
   the conviction features (smart_in = quality-weighted count of tracked wallets in, smart_out = tracked wallets selling);
   every signal row (`sm_signals`) records the pool liquidity at that moment (to check later which signals hold up at
   $100+ position sizes). Smart-wallet selling after our entry is an exit hint.
3. FLOW: trade-by-trade buy vs sell SOL for the last `flow_window_s` seconds per coin (free from the same stream)."""
import base64, collections, hashlib, json, logging, math, random, struct, threading, time

WSOL_MINT = "So11111111111111111111111111111111111111112"
log = logging.getLogger("desk.smartmoney")

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
AMM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
_D = {hashlib.sha256(f"event:{n}".encode()).digest()[:8]: n for n in ("TradeEvent", "CreateEvent", "BuyEvent", "SellEvent")}
_A = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
# QUOTED CURVES (Grok #8 21:24Z): pump.fun curves can be quoted in another token (ECASH/QBADGER: Wormhole WBTC on
# Token-2022 vanity mints). Same TradeEvent discriminator, 399 bytes, sol fields 0; quote mint at 303, quote_amount at
# 335, virtual/real quote reserves at 343/351. mint -> (decimals, ticker for its USD price; "USD" = 1.0)
QUOTES = {"3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh": (8, "BTC"),     # WBTC (Wormhole)
          "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": (6, "USD"),     # USDC
          "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": (6, "USD"),     # USDT
          "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB": (6, "USD")}      # USD1

DEFAULTS = {"enabled": True, "rpc_ws": "wss://api.mainnet-beta.solana.com", "rpc_ws_fallbacks": ["wss://solana-rpc.publicnode.com"], "min_buy_sol": 0.05, "horizon_min": 30,
            "hit_ret": 0.30, "min_n": 3.0, "min_hit": 0.45, "min_avg": 0.15, "max_tracked": 60, "half_life_days": 3.0,
            "flow_window_s": 180, "in_window_min": 30, "out_window_min": 15, "exit_min_sellers": 2, "scout_max": 10,
            "bundle_s": 2, "bot_trades_per_coin": 15, "fast_flip_s": 10, "big_sol": 0.5, "scout_min_liq_usd": 15000,
            "max_mints": 5000, "max_wallets": 60000}


def b58(b):
    n = int.from_bytes(b, "big")
    s = ""
    while n:
        n, r = divmod(n, 58)
        s = _A[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s


def _bstr(raw, o):
    n = struct.unpack_from("<I", raw, o)[0]
    return raw[o + 4:o + 4 + n].decode("utf-8", "replace"), o + 4 + n


def parse_event(raw):
    """Decode one Anchor event payload (bytes) -> dict or None."""
    name = _D.get(raw[:8])
    try:
        if name == "TradeEvent" and len(raw) >= 129:
            sol, tok = struct.unpack_from("<QQ", raw, 40)
            ts, vsr, vtr, rsr = struct.unpack_from("<qQQQ", raw, 89)
            if sol == 0 and len(raw) >= 359 and raw[303:335] != bytes(32):
                qm = b58(raw[303:335])
                if qm != WSOL_MINT:
                    qa, vq, rq = struct.unpack_from("<QQQ", raw, 335)
                    return {"ev": "trade", "venue": "curve", "mint": b58(raw[8:40]), "sol": 0.0, "tok": tok / 1e6,
                            "buy": bool(raw[56]), "user": b58(raw[57:89]), "ts": float(ts), "liq_sol": None, "px": None,
                            "quote_mint": qm, "q_amt": qa, "vq": vq, "rq": rq, "vtr": vtr}
            return {"ev": "trade", "venue": "curve", "mint": b58(raw[8:40]), "sol": sol / 1e9, "tok": tok / 1e6,
                    "buy": bool(raw[56]), "user": b58(raw[57:89]), "ts": float(ts), "liq_sol": rsr / 1e9,
                    "px": (vsr / 1e9) / (vtr / 1e6) if vtr else None}
        if name == "CreateEvent":
            o, strs = 8, []
            for _ in range(3):
                v, o = _bstr(raw, o)
                strs.append(v)
            # name, symbol, metadata uri (the uri carries the token picture + description for the AI's meme read)
            return {"ev": "create", "mint": b58(raw[o:o + 32]), "user": b58(raw[o + 64:o + 96]),
                    "name": strs[0][:64], "symbol": strs[1][:24], "uri": strs[2][:300]}
        if name in ("BuyEvent", "SellEvent") and len(raw) >= 184:
            u = struct.unpack_from("<q13Q", raw, 8)
            base, quote = u[1] / 1e6, u[7] / 1e9    # base_amount_out/in (token, 6 dp), quote_amount_in/out (SOL)
            return {"ev": "trade", "venue": "amm", "pool": b58(raw[120:152]), "user": b58(raw[152:184]), "sol": quote,
                    "tok": base, "buy": name == "BuyEvent", "ts": float(u[0]), "liq_sol": u[6] / 1e9,
                    "px": (u[6] / 1e9) / (u[5] / 1e6) if u[5] else None}
    except Exception:
        return None
    return None


def parse_logs(logs):
    out = []
    for line in logs or ():
        if line.startswith("Program data: "):
            try:
                ev = parse_event(base64.b64decode(line[14:]))
            except Exception:
                ev = None
            if ev:
                out.append(ev)
    return out


class Ledger:
    """Pure in-memory wallet/coin ledger (no I/O) so it can be unit-tested with synthetic events."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.mints = collections.OrderedDict()   # mint -> state
        self.pos = {}                              # (wallet, mint) -> position
        self.wallets = {}                          # wallet -> decayed stats
        self.tracked = {}                          # wallet -> score
        self.devs = set()
        self.dev_n = collections.Counter()        # creator wallet -> launches seen (research: serial devs graduate less)
        self.dev_launches = {}   # dev wallet -> pump.fun creates seen since start (shadow field, research thread #397)
        self.events = 0

    def mint(self, m, ts):
        st = self.mints.get(m)
        if st is None:
            st = self.mints[m] = {"seen": ts, "create": None, "dev": None, "px": None, "last": ts, "liq_sol": None,
                                  "flow": collections.deque(maxlen=150)}
            if len(self.mints) > self.cfg["max_mints"]:
                old, _ = self.mints.popitem(last=False)
        else:
            self.mints.move_to_end(m)
        return st

    def brain_fields(self, m, now=None, supply=1e9):
        """SHADOW FIELDS (research thread docs/BRAIN_RESEARCH.md, Grok #8 00:44Z: can't grade without them):
        bot_share_30s = share of the last 30 s trades from bot-looking wallets (bought and sold inside 30 s, repeated the
        same size 3+ times, or dust < 0.01 SOL); first20_hold_pct = % of supply the first 20 buyers still hold (from the
        trades we saw); dev_launches = creates by this dev since the process started. Logged only, graded at day end."""
        st = self.mints.get(m)
        if not st:
            return {}
        now = now or time.time()
        fl = [x for x in st["flow"] if now - x[0] <= 30]
        out = {}
        if fl:
            by_w = {}
            for ts, buy, sol, w in st["flow"]:
                by_w.setdefault(w, []).append((ts, buy, round(float(sol or 0), 3)))
            bots = set()
            for w, ev in by_w.items():
                buys = [e for e in ev if e[1]]
                sells = [e for e in ev if not e[1]]
                if any(abs(s_[0] - b_[0]) <= 30 for b_ in buys for s_ in sells):
                    bots.add(w)
                sizes = [e[2] for e in buys]
                if sizes and max(sizes.count(x) for x in sizes) >= 3:
                    bots.add(w)
                if ev and all(e[2] < 0.01 for e in ev):
                    bots.add(w)
            out["bot_share_30s"] = round(sum(1 for x in fl if x[3] in bots) / len(fl) * 100)
        bag = st.get("f20_bag") or {}
        if st.get("first20"):
            out["first20_hold_pct"] = round(max(sum(max(v, 0.0) for v in bag.values()), 0.0) / supply * 100, 1)
            out["first20_n"] = len(st["first20"])
        if st.get("dev"):
            out["dev_launches"] = self.dev_launches.get(st["dev"])
        return out

    def on_create(self, ev, ts):
        st = self.mint(ev["mint"], ts)
        st["create"], st["dev"] = ts, ev["user"]
        self.dev_n[ev["user"]] += 1
        st["dev_launches"] = self.dev_n[ev["user"]]
        if len(self.dev_n) > 200000:
            self.dev_n.clear()
        if ev.get("uri"):
            st["uri"] = ev["uri"]
        self.devs.add(ev["user"])
        self.dev_launches[ev["user"]] = self.dev_launches.get(ev["user"], 0) + 1
        if len(self.dev_launches) > 200000:
            self.dev_launches.clear()
        if len(self.devs) > 200000:
            self.devs.clear()

    def on_trade(self, ev):
        """ev needs mint, user, buy, sol, tok, ts, px. Returns the tracked wallet's score if the trader is tracked."""
        self.events += 1
        m, w, ts = ev["mint"], ev["user"], ev["ts"]
        st = self.mint(m, ts)
        if ev.get("quote_sym"):
            st["quote"] = ev["quote_sym"]   # curve quoted in another token (graded on its own)
        if ev.get("px"):
            st["px"] = ev["px"]
            # 1-MIN BARS (spike wait, Grok #8 20:29Z): last 6 minutes of [minute, open, high, low, close] per coin
            mn_, bars_ = int(ts // 60), st.get("bars")
            if bars_ is None:
                bars_ = st["bars"] = collections.deque(maxlen=6)
            if bars_ and bars_[-1][0] == mn_:
                b_ = bars_[-1]
                b_[2], b_[3], b_[4] = max(b_[2], ev["px"]), min(b_[3], ev["px"]), ev["px"]
            elif not bars_ or mn_ > bars_[-1][0]:
                bars_.append([mn_, ev["px"], ev["px"], ev["px"], ev["px"]])
            if ev.get("venue", "curve") == "curve":
                # COVERAGE (Jack Dec 10 6:39 PM CT "Are we seeing everything?"): running low, best run off that low and
                # when it peaked, on the pump.fun curve where the stream sees every trade.
                px_ = ev["px"]
                if st.get("lo") is None or px_ < st["lo"]:
                    st["lo"], st["lo_t"] = px_, ts
                elif st["lo"] > 0 and px_ / st["lo"] > st.get("run", 1.0):
                    st["run"], st["run_t"], st["run_px"], st["run_lo_t"] = px_ / st["lo"], ts, px_, st["lo_t"]
        st["vol_sol"] = st.get("vol_sol", 0.0) + float(ev.get("sol") or 0)
        if ev.get("liq_sol") is not None:
            st["liq_sol"] = ev["liq_sol"]
        st["last"] = ts
        st["n_tr"] = st.get("n_tr", 0) + 1
        st["flow"].append((ts, ev["buy"], ev["sol"], w))
        # EARLY BUYERS STILL HOLDING (research thread Dec 12: early10/20 holding > ~25-35% of supply = risk): net tokens of
        # the first 20 distinct buyers we saw since the launch (only when the stream saw the create)
        if st.get("create") is not None:
            eb = st.get("early")
            if eb is None:
                eb = st["early"] = {}
            if w in eb:
                eb[w] += ev["tok"] if ev["buy"] else -ev["tok"]
            elif ev["buy"] and len(eb) < 20 and w != st.get("dev"):
                eb[w] = ev["tok"]
        if ev["buy"]:   # first 20 distinct buyers (early-buyer bag, shadow field)
            f20 = st.setdefault("first20", [])
            if len(f20) < 20 and w not in f20 and w != st.get("dev"):
                f20.append(w)
        if ev.get("tok"):
            hb = st.setdefault("f20_bag", {})
            if w in (st.get("first20") or ()):
                hb[w] = hb.get(w, 0.0) + (float(ev["tok"]) if ev["buy"] else -float(ev["tok"]))
        wt = st.get("watch")
        if wt is not None and ev["buy"]:   # crowd arriving (Grok, Dec 8 X study: runners keep drawing NEW buyers, rugs stop)
            cr = st.setdefault("crowd", {"seen": set(), "new": collections.deque(maxlen=5000)})
            if w not in cr["seen"]:
                cr["seen"].add(w)
                cr["new"].append(ts)
        if wt and w in wt:   # key holders (our entry's top buyers): sells counted for the whole trade, later buys add to the bag
            if ev["buy"]:
                if len(wt[w]) > 2:
                    wt[w][2] += ev["sol"]
            else:
                wt[w][0] += 1
                wt[w][1] += ev["sol"]
        k = (w, m)
        p = self.pos.get(k)
        if ev["buy"]:
            if ev["sol"] >= self.cfg["min_buy_sol"] or p is not None:
                if p is None:
                    p = self.pos[k] = {"bs": 0.0, "bt": 0.0, "ss": 0.0, "st": 0.0, "t0": ts, "n": 0, "first_sell": None,
                                       "flags": set(), "early": bool(st["create"] and ts - st["create"] <= 900)}
                    if st["dev"] == w:
                        p["flags"].add("dev")
                    if st["create"] and ts - st["create"] <= self.cfg["bundle_s"]:
                        p["flags"].add("bundle")
                p["bs"] += ev["sol"]
                p["bt"] += ev["tok"]
                p["n"] += 1
        elif p is not None:
            p["ss"] += ev["sol"]
            p["st"] += ev["tok"]
            p["n"] += 1
            p["last_sell"] = ts
            if p["first_sell"] is None:
                p["first_sell"] = ts
                if ts - p["t0"] < self.cfg["fast_flip_s"]:
                    p["flags"].add("bot")
                if ts - p["t0"] < 30 and p["bs"] > 0 and abs(p["ss"] / p["bs"] - 1) < 0.03:
                    p["flags"].add("wash")
        if p is not None and p["n"] >= self.cfg["bot_trades_per_coin"]:
            p["flags"].add("bot")
        return self.tracked.get(w)

    def runners(self, since, min_run=2.0, min_vol_sol=20.0):
        """Curve coins whose best run off their low reached min_run (2.0 = +100%) at or after `since`, with real volume.
        Returns [(mint, run, run_t, run_px, lo_t, vol_sol, seen)]."""
        out = []
        for m, st in self.mints.items():
            if (st.get("run", 1.0) >= min_run and float(st.get("run_t") or 0) >= since
                    and float(st.get("vol_sol") or 0) >= min_vol_sol):
                out.append((m, st["run"], st["run_t"], st.get("run_px"), st.get("run_lo_t"), st.get("vol_sol"),
                            st.get("seen")))
        return out

    def flow(self, m, now):
        st = self.mints.get(m)
        if not st:
            return None
        cut = now - self.cfg["flow_window_s"]
        b = s = 0.0
        n = 0
        buyers = set()
        for ts, buy, sol, w in st["flow"]:
            if ts >= cut:
                n += 1
                if buy:
                    b += sol
                    buyers.add(w)
                else:
                    s += sol
        return {"buy_sol": round(b, 3), "sell_sol": round(s, 3), "n": n, "buyers": len(buyers)}

    def tells(self, m):
        """Research rug/quality tells per coin (Dec 12, docs/BRAIN_RESEARCH.md A): dev launches seen, average SOL per trade
        since we first saw it, % of supply the first 10/20 buyers still hold, share of tiny (<0.05 SOL) and repeated-size
        trades in the recent tape, and how much of the dev's bag is sold. Missing = not seen."""
        st = self.mints.get(m)
        if not st:
            return {}
        out = {}
        if st.get("dev_launches"):
            out["dev_launches"] = st["dev_launches"]
        if st.get("n_tr"):
            out["pace_sol"] = round(float(st.get("vol_sol") or 0) / st["n_tr"], 4)
        eb = st.get("early")
        if eb:
            vals = list(eb.values())
            out["early10_hold"] = round(100 * max(0.0, sum(vals[:10])) / 1e9, 2)
            out["early20_hold"] = round(100 * max(0.0, sum(vals[:20])) / 1e9, 2)
        fl = list(st["flow"])
        if len(fl) >= 10:
            out["micro_share"] = round(sum(1 for x in fl if x[2] < 0.05) / len(fl), 3)
            sizes = collections.Counter(round(x[2], 3) for x in fl if x[2] >= 0.05)
            out["dup_share"] = round(sum(c for c in sizes.values() if c >= 3) / len(fl), 3)
        dv = st.get("dev")
        p = self.pos.get((dv, m)) if dv else None
        if p and p.get("bt"):
            out["dev_sold_frac"] = round(min(1.0, p["st"] / p["bt"]), 3)
        return out

    def _decay(self, ws, now):
        hl = self.cfg["half_life_days"] * 86400
        f = 0.5 ** (max(0.0, now - ws["t"]) / hl)
        for k in ("n", "hits", "ret", "early", "big", "exits"):
            ws[k] *= f
        ws["t"] = now

    def finalize(self, now):
        """Score positions older than the horizon into their wallet's decayed stats. Returns #finalized."""
        hz = self.cfg["horizon_min"] * 60
        done = 0
        for k in [k for k, p in self.pos.items() if now - p["t0"] >= hz]:
            p = self.pos.pop(k)
            w, m = k
            ws = self.wallets.get(w)
            if ws is None:
                ws = self.wallets[w] = {"n": 0.0, "hits": 0.0, "ret": 0.0, "early": 0.0, "big": 0.0, "exits": 0.0,
                                        "bot": 0, "dev": 0, "bundle": 0, "wash": 0, "t": now, "last": p["t0"], "coins": 0}
            self._decay(ws, now)
            ws["last"] = max(ws["last"], p["t0"])
            ws["coins"] += 1
            if w in self.devs:
                ws["dev"] += 1
            for f in p["flags"]:
                ws[f] += 1
            done += 1
            if p["flags"] or p["bs"] <= 0:
                continue
            px = (self.mints.get(m) or {}).get("px") or 0.0
            r = (p["ss"] + max(0.0, p["bt"] - p["st"]) * px) / p["bs"] - 1
            r = max(-1.0, min(r, 5.0))
            ws["n"] += 1
            ws["hits"] += 1 if r >= self.cfg["hit_ret"] else 0
            ws["ret"] += r
            ws["early"] += 1 if p["early"] else 0
            ws["big"] += 1 if p["bs"] >= self.cfg["big_sol"] else 0
            ws["exits"] += 1 if p["st"] >= 0.5 * p["bt"] and p["ss"] > p["bs"] else 0
        return done

    @staticmethod
    def flagged(ws):
        return ws["dev"] >= 1 or ws["bot"] >= 2 or ws["bundle"] >= 2 or ws["wash"] >= 2

    def score(self, ws, now):
        n = ws["n"]
        if n <= 0:
            return 0.0
        hit = (ws["hits"] + 1) / (n + 3)
        avg = ws["ret"] / n
        rec = 0.5 ** (max(0.0, now - ws["last"]) / (self.cfg["half_life_days"] * 86400))
        return round(100 * rec * (0.55 * hit + 0.30 * max(-0.5, min(avg, 1.5)) / 1.5 + 0.10 * ws["early"] / n
                                  + 0.05 * ws["exits"] / n), 1)

    def rescore(self, now):
        cands = []
        for w, ws in self.wallets.items():
            if ws["n"] < self.cfg["min_n"] or self.flagged(ws):
                continue
            hit, avg = ws["hits"] / ws["n"], ws["ret"] / ws["n"]
            if hit >= self.cfg["min_hit"] and avg >= self.cfg["min_avg"]:
                cands.append((self.score(ws, now), w))
        cands.sort(reverse=True)
        self.tracked = {w: s for s, w in cands[: self.cfg["max_tracked"]]}
        return self.tracked

    def prune(self, now):
        """Bound memory: drop the weakest/oldest untracked wallets above max_wallets, and coins idle for 3h."""
        extra = len(self.wallets) - self.cfg["max_wallets"]
        if extra > 0:
            cut = sorted((ws["n"] + ws["hits"], ws["last"], w) for w, ws in self.wallets.items() if w not in self.tracked)
            for _, _, w in cut[: extra + self.cfg["max_wallets"] // 10]:
                self.wallets.pop(w, None)
        stale = now - 3 * 3600
        for m in [m for m, st in self.mints.items() if st["last"] < stale][:5000]:
            self.mints.pop(m, None)


class SmartMoney:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = {**DEFAULTS, **(cfg.get("smart_money") or {})}
        self.led = Ledger(self.cfg)
        self.lock = threading.RLock()
        self.pool_mint, self.liq_usd, self.sol_usd, self._px = {}, {}, None, {}
        # coins whose pump/pumpswap pair is quoted in another token (PUMP etc.): the event decoder reads the quote side
        # as SOL, so their stream price/flow is wrong by the quote's price (Grok #8 19:35Z: 'call'/PUMP = ~24x too high)
        self.non_sol = set()
        self._sol_est = collections.deque(maxlen=301)
        self.signals = collections.deque(maxlen=5000)     # (ts, wallet, mint, buy, sol, score, liq_usd)
        self.pending = []
        self.connected, self.error, self.last_msg, self.msgs = False, None, None, 0
        self.reconnects, self.endpoint = 0, self.cfg["rpc_ws"]
        self.started = False
        self._stop = threading.Event()
        self.today = {"day": None, "buys": 0, "sells": 0, "coins": set()}
        real = "DOUBLE PRECISION" if self.db.kind == "postgres" else "REAL"
        pk = "BIGSERIAL PRIMARY KEY" if self.db.kind == "postgres" else "INTEGER PRIMARY KEY AUTOINCREMENT"
        self.db.execute(f"""CREATE TABLE IF NOT EXISTS sm_wallets (wallet TEXT PRIMARY KEY, n {real}, hits {real}, ret {real},
            early {real}, big {real}, exits {real}, bot INTEGER, dev INTEGER, bundle INTEGER, wash INTEGER, t {real}, last {real},
            coins INTEGER, score {real}, tracked INTEGER, updated_at TEXT)""")
        self.db.execute(f"""CREATE TABLE IF NOT EXISTS sm_signals (id {pk}, ts TEXT, wallet TEXT, mint TEXT, side TEXT, sol {real},
            score {real}, liq_usd {real}, liq_sol {real}, venue TEXT)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_sm_signals_ts ON sm_signals(ts)")
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self):
        try:
            for r in self.db.query("SELECT * FROM sm_wallets ORDER BY tracked DESC, score DESC LIMIT ?", (self.cfg["max_wallets"],)):
                r = dict(r)
                self.led.wallets[r["wallet"]] = {k: (r.get(k) or 0) for k in ("n", "hits", "ret", "early", "big", "exits", "bot",
                                                                              "dev", "bundle", "wash", "t", "last", "coins")}
                if r.get("tracked"):
                    self.led.tracked[r["wallet"]] = r.get("score") or 0.0
        except Exception as e:
            log.warning("sm_wallets load failed: %s", e)

    def _persist(self, now):
        from . import clock
        # wallets with >= 2 scored positions, or at least one hit, survive restarts (every deploy restarts the desk)
        rows = [(w, ws) for w, ws in self.led.wallets.items()
                if ws["n"] >= 1.5 or ws["hits"] >= 0.9 or ws["coins"] >= 2 or w in self.led.tracked]
        rows.sort(key=lambda x: -(x[1]["n"] + x[1]["hits"]))
        q = ("INSERT INTO sm_wallets (wallet, n, hits, ret, early, big, exits, bot, dev, bundle, wash, t, last, coins, score, tracked, "
             "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (wallet) DO UPDATE SET n=excluded.n, hits=excluded.hits, "
             "ret=excluded.ret, early=excluded.early, big=excluded.big, exits=excluded.exits, bot=excluded.bot, dev=excluded.dev, "
             "bundle=excluded.bundle, wash=excluded.wash, t=excluded.t, last=excluded.last, coins=excluded.coins, score=excluded.score, "
             "tracked=excluded.tracked, updated_at=excluded.updated_at")
        iso = clock.iso()
        data = [(w, ws["n"], ws["hits"], ws["ret"], ws["early"], ws["big"], ws["exits"], int(ws["bot"]), int(ws["dev"]),
                 int(ws["bundle"]), int(ws["wash"]), ws["t"], ws["last"], int(ws["coins"]), self.led.score(ws, now),
                 1 if w in self.led.tracked else 0, iso) for w, ws in rows[:20000] if ws.get("_saved") != (ws["n"], ws["coins"], w in self.led.tracked)]
        if data:
            with self.db.lock:
                self.db.conn.cursor().executemany(self.db._sql(q), data)
            for w, ws in rows[:20000]:
                ws["_saved"] = (ws["n"], ws["coins"], w in self.led.tracked)
        self.db.execute("DELETE FROM sm_wallets WHERE tracked=0 AND n < 1.5 AND last < ?", (now - 2 * 86400,))

    def _flush_signals(self):
        with self.lock:
            rows, self.pending = self.pending, []
        if rows:
            try:
                self.db.insert_many("sm_signals", rows)
            except Exception as e:
                log.warning("sm_signals insert failed: %s", e)

    # ------------------------------------------------------------------ in-flight state across restarts
    # Every push to main redeploys the desk; positions still inside the scoring horizon would be lost each time. The old
    # leader saves them on SIGTERM (and every 10 min as a crash fallback); the new leader restores them in start().
    def save_state(self):
        try:
            with self.lock:
                self.led.finalize(time.time())   # score what is due first so nothing is counted twice after restore
                pos = [[w, m, round(p["bs"], 6), p["bt"], round(p["ss"], 6), p["st"], p["t0"], p["n"], p["first_sell"],
                        sorted(p["flags"]), p["early"]] for (w, m), p in self.led.pos.items()]
                need = {m for _, m in self.led.pos}
                mints = {m: [st["px"], st["create"], st["dev"], st["liq_sol"], st["last"], st["seen"]]
                         for m, st in self.led.mints.items() if m in need or (st["create"] and time.time() - st["create"] < 1800)}
            self.db.set_meta("smartmoney_state", {"saved": time.time(), "pos": pos, "mints": mints, "today": {
                "day": self.today["day"], "buys": self.today["buys"], "sells": self.today["sells"], "coins": sorted(self.today["coins"])}})
            self._persist(time.time())
            self._flush_signals()
            log.info("smart money state saved: %d positions, %d coins", len(pos), len(mints))
        except Exception as e:
            log.warning("smart money state save failed: %s", e)

    def load_state(self):
        try:
            st = self.db.get_meta("smartmoney_state")
            now = time.time()
            if st and now - st.get("saved", 0) < 3 * 3600:
                with self.lock:
                    for m, (px, create, dev, liq, last, seen) in (st.get("mints") or {}).items():
                        ms = self.led.mint(m, seen or now)
                        ms.update(px=px, create=create, dev=dev, liq_sol=liq, last=last or now)
                        if dev:
                            self.led.devs.add(dev)
                    for w, m, bs, bt, ss, st_, t0, n, fs, flags, early in st.get("pos") or []:
                        self.led.pos.setdefault((w, m), {"bs": bs, "bt": bt, "ss": ss, "st": st_, "t0": t0, "n": n,
                                                         "first_sell": fs, "flags": set(flags), "early": early})
                    td = st.get("today") or {}
                    if td.get("day") == time.strftime("%Y-%m-%d"):
                        self.today = {"day": td["day"], "buys": td.get("buys", 0), "sells": td.get("sells", 0),
                                      "coins": set(td.get("coins") or [])}
                log.info("smart money state restored: %d positions, %d coins (saved %.0fs ago)", len(st.get("pos") or []),
                         len(st.get("mints") or {}), now - st.get("saved", now))
            from . import clock
            import datetime
            since = clock.iso(clock.now() - datetime.timedelta(minutes=self.cfg["in_window_min"]))
            rows = self.db.query("SELECT ts, wallet, mint, side, sol, score, liq_usd FROM sm_signals WHERE ts >= ? ORDER BY id", (since,))
            with self.lock:
                for r in rows:
                    self.signals.append((clock.parse(r["ts"]).timestamp(), r["wallet"], r["mint"], r["side"] == "buy",
                                         r["sol"] or 0.0, r["score"] or 0.0, r["liq_usd"]))
        except Exception as e:
            log.warning("smart money state restore failed: %s", e)

    # ------------------------------------------------------------------ stream
    def start(self):
        if self.started or not self.cfg["enabled"]:
            return self
        self.started = True
        self.load_state()
        threading.Thread(target=self._run, name="smartmoney-ws", daemon=True).start()
        threading.Thread(target=self._maint, name="smartmoney", daemon=True).start()
        return self

    def _run(self):
        try:
            from websockets.sync.client import connect
        except ImportError:
            self.error = "websockets not installed"
            return
        backoff, fails = 5, 0
        urls = [self.cfg["rpc_ws"]] + list(self.cfg.get("rpc_ws_fallbacks") or [])
        while not self._stop.is_set():
            # rotate to a fallback public endpoint after 3 consecutive failed connects; retry the primary after that
            url = urls[(fails // 3) % len(urls)]
            self.endpoint = url
            try:
                with connect(url, open_timeout=20, close_timeout=5, max_size=2 ** 22, ping_interval=30) as ws:
                    for i, prog in enumerate((PUMP, AMM)):
                        ws.send(json.dumps({"jsonrpc": "2.0", "id": i + 1, "method": "logsSubscribe",
                                            "params": [{"mentions": [prog]}, {"commitment": "confirmed"}]}))
                    self.connected, self.error, backoff, fails = True, None, 5, 0
                    self.reconnects += 1
                    while not self._stop.is_set():
                        raw = ws.recv(timeout=45)   # watchdog: a silent socket (busy stream normally sends many/s) is reconnected
                        self.last_msg = time.time()
                        self.msgs += 1
                        # CPU saver: most notifications are failed txs or carry no event -> skip before JSON parsing
                        if '"err":null' not in raw or "Program data: " not in raw:
                            continue
                        msg = json.loads(raw)
                        v = ((msg.get("params") or {}).get("result") or {}).get("value")
                        if v and not v.get("err"):
                            self.handle(parse_logs(v.get("logs")))
            except Exception as e:
                self.connected, self.error = False, str(e)[:120]
                fails += 1
                wait = backoff * (0.8 + 0.4 * random.random())
                log.warning("smart-money stream down (%s); retry in %.0fs (%s)", self.error, wait, url.split("//")[1])
                self._stop.wait(wait)
                backoff = min(backoff * 2, 60) if fails > 1 else 5

    def handle(self, events, now=None):
        now = now or time.time()
        with self.lock:
            for ev in events:
                if ev["ev"] == "create":
                    self.led.on_create(ev, now)
                    continue
                if ev.get("quote_mint") and not self._quoted_to_sol(ev):
                    continue
                if ev["sol"] <= 0 or ev["tok"] <= 0:
                    continue
                ev["ts"] = now    # receive time (block time is seconds-precision anyway)
                if ev["venue"] == "amm":
                    m = self.pool_mint.get(ev["pool"])
                    if not m:
                        continue
                    ev["mint"] = m
                    if ev["pool"] in getattr(self, "_tape_pools", ()) and ev.get("px"):
                        # SECOND POOL PRICES ONLY NEAR THE QUOTE (TAPPR/QGUY Dec 11 08:40Z: the stream sat 0.6x the quote
                        # from the first second on a flat pool; the catastrophe floor fired on it). A coin's extra
                        # PumpSwap pool (mapped when its best pool is Raydium/Meteora, #327) always gives flow, but its
                        # price only within 0.8-1.25x of the main pool's quote.
                        tq = self.desk_price(m)
                        r_ = (ev["px"] * self.sol_usd / tq) if (tq and self.sol_usd) else None
                        if r_ is None or not (0.8 <= r_ <= 1.25):
                            ev = dict(ev, px=None)
                    tp = self.desk_price(m)
                    if tp and ev.get("px"):
                        est = tp / ev["px"]
                        if 20 < est < 2000:   # robust SOL/USD: median of recent pool-vs-DexScreener estimates
                            self._sol_est.append(est)
                            if len(self._sol_est) >= 5 and not self._sol_ext_fresh(now):
                                self.sol_usd = self._sol_fallback(sorted(self._sol_est)[len(self._sol_est) // 2], now)
                if ev.get("mint") in self.non_sol:
                    continue
                sc = self.led.on_trade(ev)
                if sc is not None:
                    self._signal(ev, sc, now)

    def desk_price(self, m):
        return self._px.get(m)

    def _liq_usd(self, m, liq_sol):
        if self.liq_usd.get(m):
            return self.liq_usd[m]
        if liq_sol and self.sol_usd:
            return round(2 * liq_sol * self.sol_usd, 0)
        return None

    def _signal(self, ev, score, now):
        from . import clock
        m = ev["mint"]
        liq = self._liq_usd(m, ev.get("liq_sol"))
        self.signals.append((now, ev["user"], m, ev["buy"], ev["sol"], score, liq))
        day = time.strftime("%Y-%m-%d")
        if self.today["day"] != day:
            self.today = {"day": day, "buys": 0, "sells": 0, "coins": set()}
        self.today["buys" if ev["buy"] else "sells"] += 1
        if ev["buy"]:
            self.today["coins"].add(m)
        self.pending.append({"ts": clock.iso(), "wallet": ev["user"], "mint": m, "side": "buy" if ev["buy"] else "sell",
                             "sol": round(ev["sol"], 4), "score": score, "liq_usd": liq,
                             "liq_sol": round(ev["liq_sol"], 3) if ev.get("liq_sol") is not None else None, "venue": ev["venue"]})

    # SOL/USD FROM AN EXCHANGE (Dec 11 08:56-09:16Z: the swap-vs-DexScreener median estimate read 59.7 -> 59.2 -> 68.4
    # in 20 min. Every stream price in USD = SOL px x sol_usd, so a 15% swing in the estimate moved every coin's live
    # price 15% at once: fake first takes, fake floors). Coinbase's public SOL-USD ticker (no key) anchors it; the
    # estimate is the fallback when the ticker is stale (> 5 min) or out of 20-2000.
    SOL_TICKER = "https://api.exchange.coinbase.com/products/SOL-USD/ticker"
    QUOTE_TICKERS = {"BTC": "https://api.exchange.coinbase.com/products/BTC-USD/ticker"}

    def _quoted_to_sol(self, ev):
        """A pump.fun curve trade quoted in WBTC/USDC/... -> SOL amounts and SOL price, so the tape, bars, flow and rug
        screen work on it like any curve coin. False (skip) when the quote or a price is unknown."""
        q = QUOTES.get(ev.get("quote_mint"))
        su = self.sol_usd
        if not q or not su:
            return False
        dec, tkr = q
        qusd = 1.0 if tkr == "USD" else (getattr(self, "_quote_usd", {}) or {}).get(tkr)
        if not qusd:
            return False
        k = qusd / su / (10 ** dec)          # raw quote units -> SOL
        vq_sol, rq_sol, amt_sol = ev["vq"] * k, ev["rq"] * k, ev["q_amt"] * k
        # SANITY (COVERAGE 23:01Z after #392: quoted 'runners' at $635M mcap / 3.17M SOL volume): a pump.fun curve holds
        # tens of SOL, not millions. A virtual reserve outside 5-600 SOL, real reserve over 600 SOL or a trade bigger than
        # the curve means the quote or layout is not what we think: skip it (never a fake price or fake flow).
        if not (5 <= vq_sol <= 600) or rq_sol > 600 or amt_sol > max(vq_sol, 1.0):
            bad = getattr(self, "_quoted_bad", None)
            if bad is None:
                bad = self._quoted_bad = set()
            if ev.get("mint") not in bad and len(bad) < 5000:
                bad.add(ev.get("mint"))
                log.info("QUOTED_CURVE_SKIP %s", json.dumps({"mint": ev.get("mint"), "quote": tkr, "vq_sol": round(vq_sol, 3),
                                                             "rq_sol": round(rq_sol, 3), "amt_sol": round(amt_sol, 4)}))
            return False
        ev["sol"] = amt_sol
        ev["liq_sol"] = rq_sol
        ev["px"] = vq_sol / (ev["vtr"] / 1e6) if ev.get("vtr") else None
        ev["quote_sym"] = tkr
        return True

    def _fetch_quote_usd(self, now=None):
        now = now or time.time()
        for tkr, url in self.QUOTE_TICKERS.items():
            try:
                import urllib.request
                req = urllib.request.Request(url, headers={"User-Agent": "paper-desk/1.0"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    v = float(json.loads(r.read().decode()).get("price") or 0)
                if v > 0:
                    with self.lock:
                        self._quote_usd = dict(getattr(self, "_quote_usd", {}) or {}, **{tkr: v})
            except Exception:
                pass

    def _sol_ext_fresh(self, now=None):
        now = now or time.time()
        return bool(getattr(self, "_sol_ext", None) and now - getattr(self, "_sol_ext_ts", 0) <= 300)

    def _sol_fallback(self, est, now=None):
        """SOL/USD CHECK (hardening pass Dec 11): when the ticker is briefly stale, the swap estimate may move the price at
        most +-5% from the last ticker seen within the hour (the estimate ran 5-19% high on Dec 10-11 and inflated every
        stream price). After an hour without the ticker the estimate is used as is."""
        now = now or time.time()
        last, ts = getattr(self, "_sol_ext", None), getattr(self, "_sol_ext_ts", 0)
        if last and now - ts <= 3600:
            return min(max(est, last * 0.95), last * 1.05)
        return est

    def _fetch_sol_usd(self, now=None):
        now = now or time.time()
        try:
            import urllib.request
            req = urllib.request.Request(self.SOL_TICKER, headers={"User-Agent": "paper-desk/1.0"})
            with urllib.request.urlopen(req, timeout=5) as r:
                v = float(json.loads(r.read().decode()).get("price") or 0)
        except Exception as e:
            if now - getattr(self, "_sol_ext_err_ts", 0) >= 3600:
                self._sol_ext_err_ts = now
                log.warning("SOL_USD ticker failed (%s); using the swap estimate", e)
            return None
        if 20 < v < 2000:
            with self.lock:
                self._sol_ext, self._sol_ext_ts = v, now
                self.sol_usd = v
            return v
        return None

    def _maint(self):
        last_score = 0.0
        while not self._stop.is_set():
            try:
                self._fetch_sol_usd()
            except Exception:
                pass
            try:
                self._fetch_quote_usd()
            except Exception:
                pass
            self._stop.wait(60)
            try:
                now = time.time()
                with self.lock:
                    self.led.finalize(now)
                    rescore = now - last_score >= 600
                    if rescore:
                        self.led.rescore(now)
                        self.led.prune(now)
                self._flush_signals()
                if rescore:
                    last_score = now
                    self._persist(now)
                    if now - getattr(self, "_last_save", 0) >= 600:
                        self._last_save = now
                        self.save_state()
                    log.info("smart money: %d tracked wallets, %d wallets scored, %d open positions, %d coins, %d events, "
                             "sol_usd %s (ticker %s, swap est %s), tape-only pools %d",
                             len(self.led.tracked), len(self.led.wallets), len(self.led.pos), len(self.led.mints), self.led.events,
                             round(self.sol_usd, 2) if self.sol_usd else None,
                             round(self._sol_ext, 2) if self._sol_ext_fresh(now) else None,
                             round(sorted(self._sol_est)[len(self._sol_est) // 2], 2) if self._sol_est else None,
                             len(getattr(self, "_tape_pools", ()) or ()))
            except Exception:
                log.exception("smart-money maintenance failed")

    # ------------------------------------------------------------------ desk hooks
    def on_scan(self, toks):
        """Free side-data from the desk's own scan: PumpSwap pool -> mint map, pool liquidity, USD prices."""
        px = {}
        with self.lock:
            for m, t in (toks or {}).items():
                q = t.get("quote_mint")
                if q and q != WSOL_MINT:
                    # NOT A SOL PAIR: no stream price or tape (unknown, not a fake); the quote marks these coins
                    if m not in self.non_sol:
                        self.non_sol.add(m)
                        self.led.mints.pop(m, None)
                    if t.get("pair"):
                        self.pool_mint.pop(t["pair"], None)
                elif t.get("pair") and t.get("stage") == "graduated":
                    # ONE POOL PER MINT (ABTC Dec 10 23:24Z: bought on a stream px 1.3x the quote, the catastrophe floor
                    # then fired 11 s later at -44% while the pool was unchanged and only dust traded: two PumpSwap pools
                    # mapped to one mint fed alternating prices). Keep only the scan's current pair; drop the old one.
                    mp = getattr(self, "_mint_pool", None)
                    if mp is None:
                        mp = self._mint_pool = {}
                    old = mp.get(m)
                    if old and old != t["pair"] and self.pool_mint.get(old) == m:
                        self.pool_mint.pop(old, None)
                    mp[m] = t["pair"]
                    self.pool_mint[t["pair"]] = m
                    tpools = getattr(self, "_tape_pools", None)
                    if tpools is None:
                        tpools = self._tape_pools = set()
                    tpools.discard(t["pair"])
                    psp = t.get("pumpswap_pair")
                    if psp and psp != t["pair"]:
                        # best pool is not on PumpSwap: also map the coin's PumpSwap pool so the stream gives it a tape
                        # (flow only: its price can sit far off the main pool)
                        self.pool_mint[psp] = m
                        tpools.add(psp)
                if t.get("liq_usd"):
                    self.liq_usd[m] = t["liq_usd"]
                if t.get("price_usd"):
                    px[m] = t["price_usd"]
            self._px.update(px)
            if len(self.non_sol) > 20000:
                self.non_sol.clear()
            for d in (self.pool_mint, self.liq_usd, self._px, getattr(self, "_mint_pool", {})):
                if len(d) > 20000:
                    d.clear()

    def hot_mints(self, now=None, window_s=300.0, top=15, min_sol=10.0, min_wallets=8, min_avg_sol=0.1):
        """THE VOLUME (Jack Dec 10 2:39 PM CT "There's tons of opportunity out there. Look at the volume."): the pump.fun
        stream sees every curve/PumpSwap trade, but the scan universe only came from DexScreener/Gecko lists. Busiest SOL
        coins of the last window_s by SOL traded, from distinct real-size wallets (no dust volume bots), join the scan."""
        now = now or time.time()
        rows = []
        with self.lock:
            items = list(self.led.mints.items())
        for m, st in items:
            if m in self.non_sol or now - float(st.get("last") or 0) > window_s:
                continue
            sol, ws, n = 0.0, set(), 0
            for ts, buy, s_, w in list(st.get("flow") or ()):
                if ts >= now - window_s:
                    sol += float(s_ or 0)
                    ws.add(w)
                    n += 1
            if sol >= min_sol and len(ws) >= min_wallets and n and sol / n >= min_avg_sol:
                rows.append((sol, m))
        rows.sort(reverse=True)
        return [m for _, m in rows[:top]]

    def recent_mints(self, now=None):
        """Coins tracked wallets bought in the last in_window_min and still hold, best first; liquid enough for a $100
        position (pool liquidity >= scout_min_liq_usd, or unknown -> SCOUT's liquidity filters decide)."""
        now = now or time.time()
        agg = {}
        with self.lock:
            for ts, w, m, buy, sol, sc, liq in self.signals:
                if now - ts > self.cfg["in_window_min"] * 60:
                    continue
                a = agg.setdefault(m, {"in": {}, "liq": liq})
                if buy:
                    a["in"][w] = sc
                else:
                    a["in"].pop(w, None)
                if liq:
                    a["liq"] = liq
        ok = [(sum(a["in"].values()), m) for m, a in agg.items() if a["in"]
              and (a["liq"] is None or a["liq"] >= self.cfg["scout_min_liq_usd"])]
        return [m for _, m in sorted(ok, reverse=True)[: self.cfg["scout_max"]]]

    def features(self, tok, now=None):
        """Conviction inputs for a coin (no API calls): smart wallets in / selling, short-window trade flow."""
        now = now or time.time()
        m = tok.get("mint")
        sin, sout = {}, set()
        with self.lock:
            for ts, w, mm, buy, sol, sc, liq in self.signals:
                if mm != m:
                    continue
                age = now - ts
                if buy and age <= self.cfg["in_window_min"] * 60:
                    sin[w] = sc
                elif not buy:
                    if age <= self.cfg["in_window_min"] * 60:
                        sin.pop(w, None)
                    if age <= self.cfg["out_window_min"] * 60:
                        sout.add(w)
            fl = self.led.flow(m, now)
        out = {"sm_n": len(sin), "sm_q": round(sum(sin.values()) / 100.0, 3), "sm_out": len(sout),
               "sm_liq_usd": tok.get("liq_usd")}
        if fl:
            out.update(flow_buy_sol=fl["buy_sol"], flow_sell_sol=fl["sell_sol"], flow_n=fl["n"], flow_buyers=fl["buyers"])
        return out

    def scan_features(self, toks, now=None):
        """features() for every scanned coin in one pass (recorded on each scan row for the conviction model)."""
        now = now or time.time()
        win_in, win_out = self.cfg["in_window_min"] * 60, self.cfg["out_window_min"] * 60
        sin, sout = collections.defaultdict(dict), collections.defaultdict(set)
        out = {}
        with self.lock:
            for ts, w, mm, buy, sol, sc, liq in self.signals:
                if mm not in toks:
                    continue
                age = now - ts
                if buy and age <= win_in:
                    sin[mm][w] = sc
                elif not buy:
                    if age <= win_in:
                        sin[mm].pop(w, None)
                    if age <= win_out:
                        sout[mm].add(w)
            for m in toks:
                d = {"sm_n": len(sin.get(m, ())), "sm_q": round(sum(sin.get(m, {}).values()) / 100.0, 3), "sm_out": len(sout.get(m, ()))}
                fl = self.led.flow(m, now)
                if fl:
                    d.update(flow_buy_sol=fl["buy_sol"], flow_sell_sol=fl["sell_sol"], flow_n=fl["n"], flow_buyers=fl["buyers"])
                elif self.connected:   # stream up but no trade of this coin in the window: zero flow (recorded as 0, not missing)
                    d.update(flow_buy_sol=0.0, flow_sell_sol=0.0, flow_n=0, flow_buyers=0)
                try:
                    d.update(self.led.tells(m))
                except Exception:
                    pass
                out[m] = d
        return out

    def sellers_since(self, mint, since_epoch):
        """Tracked wallets that sold this coin after `since_epoch` (exit hint)."""
        with self.lock:
            return len({w for ts, w, m, buy, sol, sc, liq in self.signals if m == mint and not buy and ts >= since_epoch})

    def status(self):
        now = time.time()
        with self.lock:
            sig = [s for s in self.signals if now - s[0] <= 86400]
            return {"enabled": self.cfg["enabled"], "stream_connected": self.connected, "stream_error": self.error,
                    "last_msg_age_s": round(now - self.last_msg) if self.last_msg else None, "stream_msgs": self.msgs, "stream_reconnects": self.reconnects, "stream_endpoint": self.endpoint.split("//")[1],
                    "trade_events": self.led.events, "tracked_wallets": len(self.led.tracked), "wallets_scored": len(self.led.wallets),
                    "open_positions_watched": len(self.led.pos), "coins_watched": len(self.led.mints),
                    "signals_today": {"buys": self.today["buys"], "sells": self.today["sells"], "coins": len(self.today["coins"])},
                    "signals_24h": len(sig), "sol_usd": round(self.sol_usd, 2) if self.sol_usd else None,
                    "source": "public Solana RPC websocket (pump.fun + PumpSwap program logs), free, no key"}

    def text(self):
        s = self.status()
        st = "live" if s["stream_connected"] else f"down ({s['stream_error'] or 'starting'})"
        t = s["signals_today"]
        return (f"🐋 Smart money: {s['tracked_wallets']} tracked wallets (of {s['wallets_scored']} scored) · today {t['buys']} smart buys "
                f"in {t['coins']} coins, {t['sells']} sells · stream {st}")
