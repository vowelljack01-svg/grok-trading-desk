"""Coinbase US perpetual-style futures (Coinbase Financial Markets, CFTC-regulated, open to US retail): read-only client.

Same interface as trader.hl.Hyperliquid so trader.perps.Perps can paper-trade it. Uses only PUBLIC market data
(no key): GET /api/v3/brokerage/market/products?product_type=FUTURE&contract_expiry_type=PERPETUAL and
/market/product_book. Only products on the US venue (product_venue "FCM") are offered, so everything we paper-trade
is something a US account can trade live. Sizes are whole nano contracts (`lot`), leverage is capped by Coinbase's
intraday margin rate, funding comes from the product's live rate.

Going live later needs a Coinbase CDP API key with TRADE permission only (no transfer/withdraw), set by Jack in Railway.
"""
import os
import time
import urllib.parse

from .net import Limiter, NetError, http_get

BASE = os.environ.get("CB_BASE", "https://api.coinbase.com/api/v3/brokerage")
_LIM = Limiter(0.12)   # public endpoints allow ~10 req/s


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _interval_hours(v):
    """funding_interval like "3600s" -> 1.0 (default hourly)."""
    s = str(v or "").strip().rstrip("s")
    h = _f(s, 3600.0) / 3600.0
    return h if h > 0 else 1.0


class CoinbaseFutures:
    chain = "cb"

    def __init__(self, getter=None, clock=time.time, taker_fee=None):
        self._get = getter or http_get
        self.clock = clock
        # paper taker fee as a fraction of notional; Coinbase quotes nano perps "as low as 0.02%" plus per-contract
        # exchange/NFA fees, so default a little higher. CB_FUT_FEE overrides.
        self.taker_fee = float(taker_fee if taker_fee is not None else os.environ.get("CB_FUT_FEE", "0.0005"))
        self.meta = {}        # coin -> {"pid", "lot", "max_lev"}
        self._mk = {}
        self._mk_at = 0.0

    def _call(self, path, params):
        _LIM.wait()
        return self._get(f"{BASE}{path}?{urllib.parse.urlencode(params)}", {"Accept": "application/json"})

    def _perp_style(self, fd):
        if str(fd.get("contract_expiry_type", "")).upper() == "PERPETUAL" or fd.get("perpetual_details"):
            return True
        if fd.get("funding_rate") not in (None, "", "0", 0) or fd.get("funding_interval"):
            return True
        exp = str(fd.get("contract_expiry") or "")
        try:   # dated monthlies expire within months; perpetual-style ones ~5 years out
            import datetime
            t = datetime.datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp()
            return t - self.clock() > 365 * 86400
        except ValueError:
            return False

    def dexes(self):
        return [""]

    @staticmethod
    def dex_of(coin):
        return ""

    def markets(self, dex=""):
        """{coin: {"mark", "funding" (per hour), "max_lev", "lot", "pid", "vol_24h", "dex"}} for US perpetual products."""
        if self._mk and self.clock() - self._mk_at < 2:   # one product list per tick is plenty
            return self._mk
        # US "perpetual-style" contracts carry a ~5-year expiry, so don't filter by expiry type at the API: fetch every
        # future and keep the US ones that fund like a perp (funding_rate present, or PERPETUAL, or expiry > 1 year out).
        r = self._call("/market/products", {"product_type": "FUTURE", "limit": 1000, "get_all_products": "true"})
        out = {}
        seen = {}
        for p in (r or {}).get("products") or []:
            fd0 = p.get("future_product_details") or {}
            k = f"{p.get('product_venue') or fd0.get('venue')}/{fd0.get('contract_expiry_type')}"
            seen.setdefault(k, []).append(p.get("product_id"))
            fd = p.get("future_product_details") or {}
            venue = p.get("product_venue") or fd.get("venue") or ""
            if str(venue).upper() not in ("FCM", "CDE") and not str(p.get("product_id", "")).endswith("-CDE"):
                continue                                           # US venue only (INTX/Deribit = non-US)
            if p.get("trading_disabled") or p.get("is_disabled") or str(p.get("status", "online")).lower() not in ("online", ""):
                continue
            if not self._perp_style(fd):
                continue
            mark = _f(p.get("price"))
            lot = _f(fd.get("contract_size"))
            if mark <= 0 or lot <= 0:
                continue
            coin = str(fd.get("contract_root_unit") or p.get("base_currency_id") or p["product_id"].split("-")[0]).upper()
            im = fd.get("intraday_margin_rate") or {}
            rate = max(_f(im.get("long_margin_rate")), _f(im.get("short_margin_rate"))) or 0.1
            vol = _f(p.get("volume_24h")) * lot * mark
            row = {"mark": mark, "funding": _f(fd.get("funding_rate")) / _interval_hours(fd.get("funding_interval")),
                   "max_lev": max(1, int(1 / rate + 1e-9)), "lot": lot, "pid": p["product_id"], "vol_24h": vol,
                   "oi_usd": _f(fd.get("open_interest")) * lot * mark, "dex": "", "name": fd.get("display_name") or coin}
            if coin not in out or vol > out[coin]["vol_24h"]:
                out[coin] = row
        if not out:
            raise NetError("no US perpetual-style products; saw " + "; ".join(f"{k} x{len(v)} e.g. {v[:3]}" for k, v in seen.items())[:400])
        for c, m in out.items():
            self.meta[c] = {"pid": m["pid"], "lot": m["lot"], "max_lev": m["max_lev"]}
        self._mk, self._mk_at = out, self.clock()
        return out

    def all_markets(self):
        return self.markets("")

    def book(self, coin):
        m = self.meta.get(coin) or self.markets().get(coin)
        if not m:
            raise NetError(f"no Coinbase US perp for {coin}")
        r = self._call("/market/product_book", {"product_id": m["pid"], "limit": 100})
        pb = (r or {}).get("pricebook") or {}
        f = lambda side: [(_f(x.get("price")), _f(x.get("size")) * m["lot"]) for x in side or [] if _f(x.get("price")) > 0]  # noqa: E731
        bids, asks = f(pb.get("bids")), f(pb.get("asks"))
        if not bids or not asks:
            raise NetError(f"empty book for {coin}")
        return {"bids": bids, "asks": asks}

    def user_positions(self, user, dex=""):
        raise NetError("Coinbase positions are private (no wallet copy on Coinbase)")
