"""Hyperliquid read-only client (public info API, free, no account): markets, order books, any wallet's positions.

Covers the main perp dex (BTC, ETH, SOL, HYPE, ...) and the HIP-3 builder dexes (stocks etc., coins named "xyz:TSLA").
"""
import json
import os
import time
import urllib.error
import urllib.request

from .net import Limiter, NetError

URL = os.environ.get("HL_INFO_URL", "https://api.hyperliquid.xyz/info")
_LIM = Limiter(0.12)   # info weight budget is 1200/min; book/ctx calls are weight 2-20


def http_post(body, timeout=10):
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise NetError(f"HTTP {e.code}") from None
    except Exception as e:
        raise NetError(f"{type(e).__name__}: {str(e)[:120]}") from None


class Hyperliquid:
    chain = "hl"
    taker_fee = 0.00045   # base tier taker fee (paper)

    def __init__(self, poster=None, clock=time.time):
        self._post = poster or http_post
        self.clock = clock
        self._dexes = None
        self._dex_at = 0
        self.meta = {}        # coin -> {"max_lev", "sz_dec", "dex"}

    def _call(self, body):
        _LIM.wait()
        return self._post(body)

    def dexes(self):
        if self._dexes is None or self.clock() - self._dex_at > 3600:
            try:
                rows = self._call({"type": "perpDexs"}) or []
                self._dexes = [""] + [d["name"] for d in rows if isinstance(d, dict) and d.get("name")]
            except NetError:
                self._dexes = self._dexes or [""]
            self._dex_at = self.clock()
        return self._dexes

    @staticmethod
    def dex_of(coin):
        return coin.split(":", 1)[0] if ":" in coin else ""

    def markets(self, dex=""):
        """{coin: {"mark", "funding" (per hour, fraction), "max_lev", "vol_24h", "oi_usd", "dex"}} for one dex."""
        r = self._call({"type": "metaAndAssetCtxs", "dex": dex})
        if not isinstance(r, list) or len(r) < 2:
            raise NetError("bad metaAndAssetCtxs")
        out = {}
        for u, c in zip(r[0].get("universe") or [], r[1] or []):
            if not u or u.get("isDelisted") or not c or c.get("markPx") is None:
                continue
            name = u["name"]
            mark = float(c["markPx"])
            self.meta[name] = {"max_lev": int(u.get("maxLeverage") or 1), "sz_dec": int(u.get("szDecimals") or 0), "dex": dex}
            out[name] = {"mark": mark, "funding": float(c.get("funding") or 0), "max_lev": self.meta[name]["max_lev"],
                         "vol_24h": float(c.get("dayNtlVlm") or 0), "oi_usd": float(c.get("openInterest") or 0) * mark, "dex": dex,
                         "prev_day": float(c.get("prevDayPx") or 0) or None}
        return out

    def all_markets(self):
        out = {}
        for d in self.dexes():
            try:
                out.update(self.markets(d))
            except NetError:
                continue
        return out

    def book(self, coin):
        r = self._call({"type": "l2Book", "coin": coin})
        lv = (r or {}).get("levels") if isinstance(r, dict) else None
        if not lv or len(lv) < 2:
            raise NetError(f"no book for {coin}")
        f = lambda side: [(float(x["px"]), float(x["sz"])) for x in side]  # noqa: E731
        return {"bids": f(lv[0]), "asks": f(lv[1])}

    def user_positions(self, user, dex=""):
        """Any wallet's open perps (public): {coin: {"szi", "entry", "lev", "upnl"}}."""
        r = self._call({"type": "clearinghouseState", "user": user, "dex": dex}) or {}
        out = {}
        for ap in r.get("assetPositions") or []:
            p = (ap or {}).get("position") or {}
            if p.get("coin") and float(p.get("szi") or 0) != 0:
                out[p["coin"]] = {"szi": float(p["szi"]), "entry": float(p.get("entryPx") or 0),
                                  "lev": float((p.get("leverage") or {}).get("value") or 1), "upnl": float(p.get("unrealizedPnl") or 0)}
        return out


def walk(levels, notional=None, size=None):
    """Fill against book levels; returns (avg_px, size_filled, notional_filled). Stops when the book runs out."""
    got_sz = got_ntl = 0.0
    for px, sz in levels:
        if notional is not None:
            take = min(sz, (notional - got_ntl) / px)
        else:
            take = min(sz, size - got_sz)
        if take <= 0:
            break
        got_sz += take
        got_ntl += take * px
        if (notional is not None and got_ntl >= notional * 0.999999) or (size is not None and got_sz >= size * 0.999999):
            break
    return (got_ntl / got_sz if got_sz else None), got_sz, got_ntl
