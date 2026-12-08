"""Paper perps on Hyperliquid (phase 2): long/short any HL market, BTC to stocks, up to each market's max leverage.

Isolated margin per position, paid from the engine's one dollar wallet. Opens and closes walk the real L2 book
(real slippage) and pay the taker fee; funding is charged hourly from the live rate; a mark through the
liquidation price loses the margin. Exit plans (TP ladder / SL / trail / time) use the PRICE move in the
position's direction, same as spot. PAPER ONLY.
"""
import logging

from .hl import walk
from .net import NetError  # noqa: F401

log = logging.getLogger("trader.perps")


def liq_price(entry, lev, max_lev, long):
    mmr = 0.5 / max(max_lev, 1)                     # HL maintenance margin = half of initial margin at max leverage
    return entry * (1 - 1 / lev + mmr) if long else entry * (1 + 1 / lev - mmr)


class Perps:
    def __init__(self, engine, hl):
        self.e = engine
        self.hl = hl                                  # venue client: Hyperliquid or CoinbaseFutures (same interface)
        self.chain = getattr(hl, "chain", "hl")
        self.key = "perps" if self.chain == "hl" else f"perps_{self.chain}"
        self.mk = {}                                  # coin -> market row
        engine.state.setdefault(self.key, {})

    @property
    def book(self):
        return self.e.state.setdefault(self.key, {})

    def refresh(self, coins):
        dexes = {self.hl.dex_of(c) for c in coins}
        for d in dexes:
            self.mk.update(self.hl.markets(d))
        for c in coins:
            if c in self.mk:
                self.e.px[f"{self.chain}:{c}"] = self.mk[c]["mark"]

    def open(self, o, margin, why):
        coin, long = o.token, o.side == "buy"
        if coin not in self.mk:
            self.refresh([coin])
        m = self.mk.get(coin)
        if not m:
            return {"ok": False, "error": f"no {self.chain} market {coin}"}
        lev = max(1.0, min(float(o.lev or 3), m["max_lev"]))
        margin = min(float(margin), self.e.state["cash_usd"])
        if margin <= 0:
            return {"ok": False, "error": "not enough paper cash"}
        cur = self.book.get(coin)
        if cur and cur["long"] != long:
            return {"ok": False, "error": "opposite position open: close it first"}
        b = self.hl.book(coin)
        side = b["asks"] if long else b["bids"]
        px, sz, ntl = walk(side, notional=margin * lev)
        if not sz:
            return {"ok": False, "error": "empty book"}
        lot = m.get("lot")
        if lot:   # whole contracts only (Coinbase nano futures): round down, refuse below one contract
            n = int(sz / lot + 1e-9)
            if n < 1:
                return {"ok": False, "error": f"below one contract ({lot:g} {coin} = ${lot * px:,.0f} notional; "
                                              f"need ${lot * px / lev:,.2f}+ margin at {lev:.0f}x)"}
            px, sz, ntl = walk(side, size=n * lot)
        slip = abs(px / m["mark"] - 1) * 100
        cap = o.max_impact_pct if o.max_impact_pct is not None else self.e.max_impact_pct
        if slip > cap:
            return {"ok": False, "error": f"slippage {slip:.1f}% > {cap:.0f}%"}
        fee = ntl * self.hl.taker_fee
        used = ntl / lev
        self.e.state["cash_usd"] -= used + fee
        if cur:
            tot = cur["size"] + sz
            cur["entry"] = (cur["entry"] * cur["size"] + px * sz) / tot
            cur["size"], cur["margin"] = tot, cur["margin"] + used
            cur["lev"] = cur["entry"] * tot / cur["margin"]
            cur["fees"] += fee
            cur["cost_usd"] += used + fee
        else:
            cur = self.book[coin] = {"coin": coin, "long": long, "size": sz, "entry": px, "lev": lev, "margin": used,
                                     "max_lev": m["max_lev"], "fees": fee, "funding": 0.0, "returned": 0.0, "cost_usd": used + fee,
                                     "opened_at": self.e.clock(), "fund_at": self.e.clock(), "best": px, "tp_done": [],
                                     "exits": None, "source": o.source, "tag": o.tag}
        cur["liq"] = liq_price(cur["entry"], cur["lev"], cur["max_lev"], long)
        if o.exits is not None:
            cur["exits"] = o.exits.__dict__ if hasattr(o.exits, "__dict__") else dict(o.exits)
        self.e.state["fills"] += 1
        self.e._save()
        self.e._say(f"{'LONG' if long else 'SHORT'} {coin} ${ntl:,.0f} ({lev:.0f}x) @ {px:.6g} liq {cur['liq']:.6g} ({why})")
        return {"ok": True, "side": "long" if long else "short", "chain": self.chain, "token": coin, "usd": round(used, 4),
                "notional": round(ntl, 2), "fill_usd": px, "impact_pct": round(slip, 3), "lev": cur["lev"], "liq": cur["liq"],
                "gas_usd": round(fee, 4), "route": "hyperliquid", "why": why}

    def close(self, coin, frac, why, px_override=None):
        p = self.book.get(coin)
        if not p:
            return {"ok": False, "error": "no position"}
        frac = max(0.0, min(1.0, float(frac)))
        sz = p["size"] if frac >= 0.999 else p["size"] * frac
        lot = (self.mk.get(coin) or {}).get("lot")
        if lot and sz < p["size"]:
            sz = int(sz / lot + 1e-9) * lot
            if sz <= 0:
                return {"ok": False, "error": "less than one contract to sell"}
        if px_override is None:
            b = self.hl.book(coin)
            px, got, ntl = walk(b["bids"] if p["long"] else b["asks"], size=sz)
            if not got:
                return {"ok": False, "error": "empty book"}
            sz = got
        else:
            px, ntl = px_override, sz * px_override
        share = sz / p["size"]
        pnl = (px - p["entry"]) * sz * (1 if p["long"] else -1)
        fee = ntl * self.hl.taker_fee if px_override is None else 0.0
        back = max(p["margin"] * share + pnl - fee, 0.0)          # isolated: can't lose more than the margin
        if why.startswith("LIQUIDATED"):   # HL liquidation: the remaining maintenance margin is lost too
            back = 0.0
        self.e.state["cash_usd"] += back
        p["returned"] += back
        p["fees"] += fee
        p["margin"] -= p["margin"] * share
        p["size"] -= sz
        self.e.state["fills"] += 1
        res = {"ok": True, "side": "close", "chain": self.chain, "token": coin, "usd": round(back, 4), "fill_usd": px,
               "pnl_usd": round(pnl - fee, 4), "why": why, "impact_pct": 0.0, "gas_usd": round(fee, 4)}
        if p["size"] <= 1e-12 or p["margin"] <= 1e-9:
            self.book.pop(coin)
            net = p["returned"] - p["cost_usd"] - p["funding"]   # every dollar out of and back into the wallet
            rec = {"chain": self.chain, "token": coin, "symbol": coin, "side": "long" if p["long"] else "short",
                   "lev": round(p["lev"], 2), "cost_usd": round(p["cost_usd"], 4), "net_usd": round(net, 4),
                   "pct": round(100 * net / p["cost_usd"], 2) if p["cost_usd"] else 0.0, "funding_usd": round(p["funding"], 4),
                   "opened_at": p["opened_at"], "closed_at": self.e.clock(), "why": why, "source": p["source"], "tag": p["tag"]}
            self.e.state["closed"] = (self.e.state["closed"] + [rec])[-500:]
            log.info("TRADER_CLOSED %s", rec)
            res["closed"] = rec
        self.e._save()
        self.e._say(f"CLOSE {coin} {frac * 100:.0f}% @ {px:.6g} pnl ${pnl - fee:+.2f} ({why})")
        return res

    def tick(self, now):
        if not self.book:   # marks were refreshed by Engine.refresh_prices at the top of the tick
            return
        for coin in list(self.book):
            p, m = self.book[coin], self.mk.get(coin)
            if not m:
                continue
            mark, d = m["mark"], (1 if p["long"] else -1)
            hours = int((now - p["fund_at"]) // 3600)
            if hours > 0:   # hourly funding: longs pay a positive rate, shorts receive it
                pay = m["funding"] * p["size"] * mark * d * hours
                p["funding"] += pay
                self.e.state["cash_usd"] -= pay
                p["fund_at"] += 3600 * hours
            if (p["long"] and mark <= p["liq"]) or (not p["long"] and mark >= p["liq"]):
                self.close(coin, 1.0, f"LIQUIDATED @ {mark:.6g}", px_override=p["liq"])
                continue
            p["best"] = max(p["best"], mark) if p["long"] else min(p["best"], mark)
            if p.get("exits"):
                self._exits(coin, p, mark, d, now)

    def _exits(self, coin, p, mark, d, now):
        from .orders import Exits
        ex = Exits.from_dict(p["exits"])
        gain = 100 * d * (mark / p["entry"] - 1)
        best = 100 * d * (p["best"] / p["entry"] - 1)
        if ex.sl_pct is not None and gain <= -abs(ex.sl_pct):
            return self.close(coin, 1.0, f"stop {gain:+.2f}%")
        if ex.trail_pct and best >= ex.trail_arm_pct and 100 * d * (mark / p["best"] - 1) <= -ex.trail_pct:
            return self.close(coin, 1.0, f"trail {gain:+.2f}% (best {best:+.2f}%)")
        if ex.max_minutes and now - p["opened_at"] >= 60 * ex.max_minutes:
            return self.close(coin, 1.0, f"time {gain:+.2f}%")
        for i, (lvl, frac) in enumerate(ex.tp):
            if i in p["tp_done"] or gain < lvl:
                continue
            p["tp_done"].append(i)
            r = self.close(coin, frac, f"tp{i + 1} {gain:+.2f}%")
            if coin not in self.book:
                return r

    def snapshot(self):
        out, value = [], 0.0
        for c, p in self.book.items():
            mark = self.e.px.get(f"{self.chain}:{c}") or p["entry"]
            upnl = (mark - p["entry"]) * p["size"] * (1 if p["long"] else -1)
            value += max(p["margin"] + upnl, 0)
            out.append({"coin": c, "side": "long" if p["long"] else "short", "lev": round(p["lev"], 1),
                        "notional": round(p["size"] * mark, 2), "entry": p["entry"], "mark": mark, "liq": p["liq"],
                        "upnl_usd": round(upnl, 2), "roe_pct": round(100 * upnl / p["margin"], 1) if p["margin"] else 0.0,
                        "funding_usd": round(p["funding"], 4)})
        return out, value
