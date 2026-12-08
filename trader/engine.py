"""Multi-chain paper execution engine (phase 1: spot on Solana, Base, BNB, Ethereum, Arbitrum).

The brain (or a manual command) calls submit(Order). Market orders fill at once on a real aggregator quote
(Jupiter on Solana, KyberSwap on EVM chains): real route, real price impact, real gas estimate. Limit / TWAP /
scale / chase orders rest in the book and are worked by tick(), which also runs each position's exit plan
(take-profit ladder, stop loss, trailing stop, time stop). Triggers are checked on DexScreener prices; every fill
is priced on a fresh quote, so a gapped stop fills where the market really is. One dollar wallet across chains.

PAPER ONLY: no wallet, no signature, no transaction is ever sent.
"""
import json
import logging
import math
import threading
import time

from .net import NetError
from .orders import PERP_CHAINS, Exits, Order

log = logging.getLogger("trader.engine")
META_KEY = "trader_state_v1"


def pkey(chain, token):
    return f"{chain}:{token}"


class Engine:
    def __init__(self, venues, prices, store=None, start_usd=500.0, max_impact_pct=25.0, clock=time.time, notify=None, hl=None, hl_trading=False,
                 cbf=None):
        self.venues = venues              # {"sol": Jupiter(), "base": Kyber("base"), ...}
        self.feed = prices                # DexPrices
        self.store = store                # anything with get_meta/set_meta (desk.db) or None
        self.max_impact_pct = float(max_impact_pct)
        self.clock = clock
        self.notify = notify
        self.lock = threading.RLock()
        self.px = {}                      # "chain:token" -> USD
        self.native_usd = {}              # chain -> USD price of its native coin
        self.info = {}                    # "chain:token" -> {liq, vol_24h, symbol}
        self.errors = 0
        self.last_tick = None
        self.state = self._load() or {"cash_usd": float(start_usd), "start_usd": float(start_usd), "positions": {},
                                      "orders": {}, "closed": [], "seq": 0, "fills": 0, "since": self.clock()}
        from .perps import Perps
        self.perpv = {}                   # perp venues by chain: "cb" Coinbase US futures (tradable), "hl" Hyperliquid
        if cbf is not None:
            self.perpv["cb"] = Perps(self, cbf)
        self.perps = None                 # Hyperliquid (macro data + copier; trading gated by hl_trading)
        self.hl_trading = hl_trading   # False in prod: HL is data-only (US geo-block); see submit()
        if hl is not None:
            self.perps = self.perpv["hl"] = Perps(self, hl)
            from .copy import Copier
            self.copier = Copier(self, hl)
        else:
            self.copier = None

    # ------------------------------------------------------------ persistence
    def _load(self):
        if not self.store:
            return None
        try:
            raw = self.store.get_meta(META_KEY)
            return json.loads(raw) if raw else None
        except Exception as e:
            log.warning("trader: state load failed: %s", e)
            return None

    def _save(self):
        if self.store:
            try:
                self.store.set_meta(META_KEY, json.dumps(self.state, separators=(",", ":")))
            except Exception as e:
                log.warning("trader: state save failed: %s", e)

    def _say(self, text):
        log.info("TRADER %s", text)
        if self.notify:
            try:
                self.notify(text)
            except Exception:
                pass

    # ------------------------------------------------------------ prices
    def refresh_prices(self, extra=()):
        want = {}
        pw = {c: set(pv.book) for c, pv in self.perpv.items()}
        for k in list(self.state["positions"]) + [pkey(w["order"]["chain"], w["order"]["token"]) for w in self.state["orders"].values()] + list(extra):
            c, t = k.split(":", 1)
            if c in PERP_CHAINS:
                if c in pw:
                    pw[c].add(t)
                continue
            want.setdefault(c, set()).add(t)
        for c, coins in pw.items():
            if coins:
                self.perpv[c].refresh(sorted(coins))
        for c in want:
            v = self.venues.get(c)
            wrapped = getattr(v, "wrapped", None) or getattr(v, "native", None)
            want[c].add(wrapped)
        for c, toks in want.items():
            got = self.feed.prices(c, sorted(toks))
            v = self.venues.get(c)
            wrapped = getattr(v, "wrapped", None) or getattr(v, "native", None)
            for t, row in got.items():
                if t == wrapped:
                    self.native_usd[c] = row["usd"]
                self.px[pkey(c, t)] = row["usd"]
                self.info[pkey(c, t)] = {"liq": row.get("liq"), "vol_24h": row.get("vol_24h"), "symbol": row.get("symbol")}

    # ------------------------------------------------------------ fills
    def _fill_buy(self, o, usd, why):
        v = self.venues[o.chain]
        k = pkey(o.chain, o.token)
        nusd = self.native_usd.get(o.chain)
        if not nusd:
            return {"ok": False, "error": f"no {o.chain} native price"}
        usd = min(float(usd), self.state["cash_usd"])
        if usd <= 0:
            return {"ok": False, "error": "not enough paper cash"}
        q = v.quote(v.native, o.token, int(usd / nusd * 10 ** v.native_decimals), native_usd=nusd)
        cap = o.max_impact_pct if o.max_impact_pct is not None else self.max_impact_pct
        if q["impact_pct"] > cap:
            return {"ok": False, "error": f"price impact {q['impact_pct']:.1f}% > {cap:.0f}%"}
        mark = self.px.get(k)
        p = self.state["positions"].get(k)
        if p is None:
            if not mark:
                return {"ok": False, "error": "no market price for this token"}
            # decimals from the quote itself: raw_out * price / usd ~= 10^dec (impact is far below 10x)
            dec = max(0, min(30, round(math.log10(q["out"] * mark / usd)))) if q["out"] else 18
            p = self.state["positions"][k] = {
                "chain": o.chain, "token": o.token, "symbol": o.symbol or (self.info.get(k) or {}).get("symbol") or o.token[:6],
                "raw": 0, "decimals": dec, "cost_usd": 0.0, "sold_usd": 0.0, "avg_usd": None, "peak_usd": None,
                "opened_at": self.clock(), "tp_done": [], "exits": None, "source": o.source, "tag": o.tag, "buys": 0, "sells": 0}
        units = q["out"] / 10 ** p["decimals"]
        fill = usd / units if units else mark
        old = p["raw"] / 10 ** p["decimals"]
        p["avg_usd"] = ((p["avg_usd"] or fill) * old + fill * units) / max(old + units, 1e-30)
        p["peak_usd"] = max(p["peak_usd"] or 0, fill)
        # token tax (fee-on-transfer, e.g. honeypot.is buy_tax %): you receive fewer tokens. Entry price/avg stay on the
        # market basis so exits trigger on the chart; the tax shows up as fewer tokens held (multiplicative with sell tax).
        bt = max(0.0, min(99.0, float(o.buy_tax_pct or 0)))
        p["raw"] += int(q["out"] * (1 - bt / 100))
        if o.sell_tax_pct is not None:
            p["sell_tax_pct"] = max(0.0, min(99.0, float(o.sell_tax_pct)))
        if bt:
            p["buy_tax_pct"] = bt
        p["cost_usd"] += usd + q["gas_usd"]
        p["buys"] += 1
        self.state["cash_usd"] -= usd + q["gas_usd"]
        if o.exits is not None:
            p["exits"] = o.exits.__dict__ if isinstance(o.exits, Exits) else Exits.from_dict(o.exits).__dict__
        self.state["fills"] += 1
        self._save()
        self._say(f"BUY {p['symbol']} ({o.chain}) ${usd:.2f} @ ${fill:.8g} impact {q['impact_pct']:.1f}% gas ${q['gas_usd']:.2f} ({why})")
        return {"ok": True, "side": "buy", "chain": o.chain, "token": o.token, "usd": round(usd, 4), "fill_usd": fill,
                "impact_pct": q["impact_pct"], "gas_usd": q["gas_usd"], "route": q["route"], "why": why}

    def _fill_sell(self, k, frac, why):
        p = self.state["positions"].get(k)
        if not p or p["raw"] <= 0:
            return {"ok": False, "error": "no position"}
        v = self.venues[p["chain"]]
        nusd = self.native_usd.get(p["chain"]) or 0
        frac = max(0.0, min(1.0, float(frac)))
        amt = p["raw"] if frac >= 0.999 else int(p["raw"] * frac)
        if amt <= 0:
            return {"ok": False, "error": "nothing to sell"}
        try:
            q = v.quote(p["token"], v.native, amt, native_usd=nusd)
            got, gas, impact, route = q["out"] / 10 ** v.native_decimals * nusd, q["gas_usd"], q["impact_pct"], q["route"]
        except NetError as e:   # no route = dead/rugged coin: book the slice at -99%
            got, gas, impact, route = p["cost_usd"] * (amt / p["raw"]) * 0.01, 0.0, 99.0, f"no route ({e})"
        got *= 1 - (p.get("sell_tax_pct") or 0) / 100   # sell tax cuts the proceeds of every leg
        net = max(got - gas, 0.0)
        units = amt / 10 ** p["decimals"]
        fill = got / units if units else None
        p["raw"] -= amt
        p["sold_usd"] += net
        p["sells"] += 1
        self.state["cash_usd"] += net
        self.state["fills"] += 1
        res = {"ok": True, "side": "sell", "chain": p["chain"], "token": p["token"], "usd": round(net, 4), "fill_usd": fill,
               "impact_pct": impact, "gas_usd": gas, "route": route, "why": why}
        if p["raw"] <= 0:
            res["closed"] = self._close(k, why)
        self._save()
        self._say(f"SELL {p['symbol']} ({p['chain']}) {frac * 100:.0f}% -> ${net:.2f} @ ${fill or 0:.8g} ({why})")
        return res

    def _close(self, k, why):
        p = self.state["positions"].pop(k)
        net = p["sold_usd"] - p["cost_usd"]
        rec = {"chain": p["chain"], "token": p["token"], "symbol": p["symbol"], "cost_usd": round(p["cost_usd"], 4),
               "net_usd": round(net, 4), "pct": round(100 * net / p["cost_usd"], 2) if p["cost_usd"] else 0.0,
               "opened_at": p["opened_at"], "closed_at": self.clock(), "why": why, "source": p["source"], "tag": p["tag"],
               "buy_tax_pct": p.get("buy_tax_pct", 0.0), "sell_tax_pct": p.get("sell_tax_pct", 0.0)}
        self.state["closed"] = (self.state["closed"] + [rec])[-500:]
        for oid in [i for i, w in self.state["orders"].items()
                    if pkey(w["order"]["chain"], w["order"]["token"]) == k and w["order"]["side"] == "sell"]:
            self.state["orders"].pop(oid, None)
        log.info("TRADER_CLOSED %s", json.dumps(rec))
        return rec

    # ------------------------------------------------------------ API
    def submit(self, order):
        try:
            o = order if isinstance(order, Order) else Order.from_dict(order)
        except TypeError as e:
            return {"ok": False, "error": f"bad order: {e}"}
        err = o.validate()
        if err:
            return {"ok": False, "error": err}
        if o.chain == "hl" and o.adds() and not self.hl_trading:
            # Jack, Dec 8 2:18 PM CT: "don't paper trade things unless we can 100 percent do them once live". Hyperliquid is
            # geo-blocked for US users, so HL perps/stocks/copy are market DATA only (macro talk); closes still go through.
            return {"ok": False, "error": "hyperliquid trading off: not tradable live from the US (analysis only)"}
        if (o.chain in PERP_CHAINS and o.chain not in self.perpv) or (o.chain not in PERP_CHAINS and o.chain not in self.venues):
            return {"ok": False, "error": f"{o.chain} venue not switched on"}
        k = pkey(o.chain, o.token)
        with self.lock:
            if not o.adds() and k not in self.state["positions"] and not (o.chain in self.perpv and o.token in self.perpv[o.chain].book):
                return {"ok": False, "error": "no position"}
            try:
                self.refresh_prices([k])
            except NetError as e:
                return {"ok": False, "error": f"price feed: {e}"}
            if o.kind == "market":
                return self._market(o, why=o.source)
            if o.kind == "chase":
                r = self._try_chase(o, self.px.get(k), self.px.get(k))
                if r and r.get("ok"):
                    return r
            return self._rest(o)

    def _market(self, o, why, size_usd=None, frac=None):
        try:
            if o.chain in self.perpv:
                pv = self.perpv[o.chain]
                if o.adds():
                    return pv.open(o, size_usd if size_usd is not None else o.size_usd, why)
                return pv.close(o.token, frac if frac is not None else (o.pct or 100) / 100.0, why)
            if o.side == "buy":
                return self._fill_buy(o, size_usd if size_usd is not None else o.size_usd, why)
            return self._fill_sell(pkey(o.chain, o.token), frac if frac is not None else (o.pct or 100) / 100.0, why)
        except NetError as e:
            self.errors += 1
            return {"ok": False, "error": f"quote: {e}"}

    def _rest(self, o):
        self.state["seq"] += 1
        oid = f"o{self.state['seq']}"
        now = self.clock()
        w = {"id": oid, "order": o.to_dict(), "placed_at": now, "ref_usd": self.px.get(pkey(o.chain, o.token)),
             "expires_at": now + 60 * o.minutes if o.minutes and o.kind != "twap" else None}
        if o.kind == "twap":
            w.update(left=o.slices, next_at=now, every_s=60.0 * o.minutes / o.slices)
        if o.kind == "scale":
            n, hi, lo = o.levels, o.high_usd, o.low_usd
            lv = [hi - (hi - lo) * i / (n - 1) for i in range(n)]
            w["levels"] = lv if o.side == "buy" else sorted(lv)
            w["done"] = []
        self.state["orders"][oid] = w
        self._save()
        return {"ok": True, "resting": oid, "kind": o.kind}

    def cancel(self, oid=None, chain=None, token=None):
        with self.lock:
            ids = [i for i, w in self.state["orders"].items() if (oid is None or i == oid)
                   and (token is None or (w["order"]["token"] == token and w["order"]["chain"] == (chain or w["order"]["chain"])))]
            for i in ids:
                self.state["orders"].pop(i, None)
            self._save()
            return len(ids)

    def set_exits(self, chain, token, exits):
        with self.lock:
            p = self.state["positions"].get(pkey(chain, token))
            if not p:
                return False
            p["exits"] = (exits if isinstance(exits, Exits) else Exits.from_dict(exits)).__dict__
            p["tp_done"] = []
            self._save()
            return True

    # ------------------------------------------------------------ the worker
    def _try_chase(self, o, px, ref):
        if not px or not ref:
            return None
        ok = px <= ref * (1 + o.max_slip_pct / 100) if o.side == "buy" else px >= ref * (1 - o.max_slip_pct / 100)
        if not ok:
            return None
        r = self._market(o, why="chase")
        return r if r.get("ok") or "impact" not in (r.get("error") or "") else None

    def tick(self):
        with self.lock:
            if self.copier is not None and self.copier.wallets:
                try:
                    self.copier.poll(self.clock())
                except Exception as e:
                    self.errors += 1
                    log.warning("trader: copy poll failed: %s", e)
            if not self.state["positions"] and not self.state["orders"] and not any(pv.book for pv in self.perpv.values()):
                self.last_tick = self.clock()
                return
            try:
                self.refresh_prices()
            except NetError as e:
                self.errors += 1
                log.warning("trader: price feed %s", e)
                return
            now = self.clock()
            self.last_tick = now
            for oid, w in list(self.state["orders"].items()):
                try:
                    self._work(oid, w, now)
                except Exception as e:   # one bad order never stops the rest
                    self.errors += 1
                    log.warning("trader: order %s failed: %s", oid, e)
            for k in list(self.state["positions"]):
                try:
                    self._exits(k, now)
                except Exception as e:
                    self.errors += 1
                    log.warning("trader: exits %s failed: %s", k, e)
            for c, pv in self.perpv.items():
                try:
                    pv.tick(now)
                except Exception as e:
                    self.errors += 1
                    log.warning("trader: %s perps failed: %s", c, e)

    def _work(self, oid, w, now):
        o = Order.from_dict(w["order"])
        px = self.px.get(pkey(o.chain, o.token))
        done = False
        if w.get("expires_at") and now >= w["expires_at"]:
            done = True
        elif px is None:
            return
        elif o.kind == "limit":   # buy side waits for the price to come down, sell side for it to go up
            if (px <= o.limit_usd) if o.side == "buy" else (px >= o.limit_usd):
                r = self._market(o, why="limit")
                done = r.get("ok") or r.get("error") == "no position"
        elif o.kind == "chase":
            r = self._try_chase(o, px, w.get("ref_usd"))
            done = bool(r and r.get("ok"))
        elif o.kind == "twap" and now >= w["next_at"]:
            left = w["left"]
            label = f"twap {o.slices - left + 1}/{o.slices}"
            if o.adds():
                r = self._market(o, why=label, size_usd=o.size_usd / o.slices)
            else:   # each slice sells an equal share of what's still planned
                r = self._market(o, why=label, frac=1.0 / left if (o.pct or 100) >= 100 else (o.pct / 100.0) / o.slices)
            w["left"] = left - 1
            w["next_at"] = now + w["every_s"]
            done = w["left"] <= 0 or r.get("error") == "no position"
        elif o.kind == "scale":
            for i, lv in enumerate(w["levels"]):
                if i in w["done"] or not ((o.side == "buy" and px <= lv) or (o.side == "sell" and px >= lv)):
                    continue
                if o.adds():
                    r = self._market(o, why=f"scale {i + 1}/{o.levels}", size_usd=o.size_usd / o.levels)
                else:
                    r = self._market(o, why=f"scale {i + 1}/{o.levels}", frac=1.0 / (o.levels - len(w["done"])))
                if r.get("ok"):
                    w["done"].append(i)
            done = len(w["done"]) >= o.levels
        if done:
            self.state["orders"].pop(oid, None)
        self._save()

    def _exits(self, k, now):
        p = self.state["positions"].get(k)
        px = self.px.get(k)
        if not p or not px:
            return
        p["peak_usd"] = max(p.get("peak_usd") or 0, px)
        if not p.get("avg_usd") or not p.get("exits"):
            return
        ex = Exits.from_dict(p["exits"])
        gain = 100 * (px / p["avg_usd"] - 1)
        peak_gain = 100 * (p["peak_usd"] / p["avg_usd"] - 1)
        sell = lambda why, frac=1.0: self._market(Order("sell", p["token"], chain=p["chain"]), why=why, frac=frac)  # noqa: E731
        if ex.sl_pct is not None and gain <= -abs(ex.sl_pct):
            return sell(f"stop {gain:+.1f}%")
        if ex.trail_pct and peak_gain >= ex.trail_arm_pct and px <= p["peak_usd"] * (1 - ex.trail_pct / 100):
            return sell(f"trail {gain:+.1f}% (peak {peak_gain:+.1f}%)")
        if ex.max_minutes and now - p["opened_at"] >= 60 * ex.max_minutes:
            return sell(f"time {gain:+.1f}%")
        for i, (lvl, frac) in enumerate(ex.tp):
            if i in p["tp_done"] or gain < lvl:
                continue
            p["tp_done"].append(i)
            r = sell(f"tp{i + 1} {gain:+.1f}%", frac)
            if not r.get("ok") or k not in self.state["positions"]:
                return r

    # ------------------------------------------------------------ views
    def snapshot(self):
        with self.lock:
            s = self.state
            pos, value = [], 0.0
            for k, p in s["positions"].items():
                px = self.px.get(k)
                v = p["raw"] / 10 ** p["decimals"] * px * (1 - (p.get("sell_tax_pct") or 0) / 100) if px else 0.0
                value += v
                pos.append({"symbol": p["symbol"], "chain": p["chain"], "token": p["token"], "value_usd": round(v, 2),
                            "cost_usd": round(p["cost_usd"], 2),
                            "pnl_pct": round(100 * (v + p["sold_usd"] - p["cost_usd"]) / p["cost_usd"], 1) if p["cost_usd"] else 0.0,
                            "exits": p.get("exits"), "source": p["source"]})
            perps = []
            for c, pv in self.perpv.items():
                rows, pval = pv.snapshot()
                perps += [dict(r, venue=c) for r in rows]
                value += pval
            closed = s["closed"]
            equity = s["cash_usd"] + value
            by_chain = {}
            for c in closed:
                b = by_chain.setdefault(c["chain"], {"trades": 0, "net_usd": 0.0})
                b["trades"] += 1
                b["net_usd"] = round(b["net_usd"] + c["net_usd"], 4)
            return {"mode": "paper", "cash_usd": round(s["cash_usd"], 2), "equity_usd": round(equity, 2),
                    "start_usd": s["start_usd"], "pnl_usd": round(equity - s["start_usd"], 2), "positions": pos, "perps": perps,
                    "orders": len(s["orders"]), "closed": len(closed), "closed_net_usd": round(sum(c["net_usd"] for c in closed), 2),
                    "wins": sum(1 for c in closed if c["net_usd"] > 0), "by_chain": by_chain, "fills": s["fills"],
                    "watching": len(self.copier.wallets) if self.copier else 0, "errors": self.errors, "last_tick": self.last_tick, "chains": sorted(self.venues) + sorted(self.perpv)}
