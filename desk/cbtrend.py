"""Coinbase trending memes (Jack, Dec 9 5:18 AM CT: "Look on COINBASE's trending memes too").

The Coinbase app's trending / top-mover lists have no documented public API; coinbase.com reads them from
api.coinbase.com/v2/assets/search (no key). The documented public Exchange API gives 24 h stats for every listed
product. Every 15 min (3 small calls, nothing on GeckoTerminal) this logs CB_TREND with what each source returned and
keeps the latest lists in memory. A buy whose contract is on a Coinbase list gets entry_tape.cb_trend, and a contract
match adds plans.cb_points (default +5) to the conviction score. Symbol-only matches are recorded, not scored (tickers repeat).
The sandbox can't reach Coinbase, so the first CB_TREND lines say which sources work from Railway.
"""
import json
import logging
import re
import threading
import time

from . import data

log = logging.getLogger("desk.cbtrend")

APP = "https://api.coinbase.com/v2/assets/search?base=USD&filter={f}&include_prices=true&limit=50&resolution=day&sort=rank"
SOURCES = [("app_trending", APP.format(f="trending")), ("app_gainers", APP.format(f="top_gainers"))]
EX_STATS = "https://api.exchange.coinbase.com/products/stats"
ADDR = re.compile(r"\b(0x[0-9a-fA-F]{40}|[1-9A-HJ-NP-Za-km-z]{32,44})\b")


def parse_app(d):
    """[{symbol, name, change_day, addrs}] from an assets/search reply (shape not documented: read defensively)."""
    out = []
    for it in (d or {}).get("data") or []:
        if not isinstance(it, dict):
            continue
        chg = None
        try:
            chg = float(((it.get("latest_price") or {}).get("percent_change") or {}).get("day")) * 100
        except (TypeError, ValueError):
            pass
        blob = json.dumps(it, default=str)
        addrs = sorted({a for a in ADDR.findall(blob) if not a.isdigit() and len(a) >= 32})
        out.append({"symbol": str(it.get("symbol") or it.get("code") or ""), "name": str(it.get("name") or ""),
                    "change_day": round(chg, 1) if chg is not None else None, "addrs": addrs[:5]})
    return out


def parse_ex(d, top=15):
    rows = []
    for pid, v in (d or {}).items():
        s = (v or {}).get("stats_24hour") or {}
        try:
            o, last, vol = float(s.get("open") or 0), float(s.get("last") or 0), float(s.get("volume") or 0)
        except (TypeError, ValueError):
            continue
        if o > 0 and pid.endswith("-USD"):
            rows.append({"symbol": pid[:-4], "change_day": round((last / o - 1) * 100, 1), "vol_usd": round(vol * last)})
    rows.sort(key=lambda r: -r["change_day"])
    return rows[:top]


class CBTrend:
    def __init__(self, desk=None, cfg=None, get=None):
        self.desk, self.cfg = desk, {"enabled": True, "interval_s": 900, **(cfg or {})}
        self.get = get or (lambda u: data.get_json(u, timeout=10, stale_ok=False))
        self.lists, self.status, self.at = {}, {}, 0.0
        self.mints, self.symbols = set(), set()

    def poll(self):
        for name, url in SOURCES:
            try:
                rows = parse_app(self.get(url))
                self.lists[name], self.status[name] = rows, f"ok {len(rows)}"
            except Exception as e:
                self.status[name] = f"fail: {str(e)[:80]}"
        try:
            rows = parse_ex(self.get(EX_STATS))
            self.lists["exchange_movers"], self.status["exchange_movers"] = rows, f"ok {len(rows)}"
        except Exception as e:
            self.status["exchange_movers"] = f"fail: {str(e)[:80]}"
        self.mints = {a for rows in self.lists.values() for r in rows for a in r.get("addrs") or ()}
        self.symbols = {r["symbol"].upper() for rows in self.lists.values() for r in rows if r.get("symbol")}
        self.at = time.time()
        log.info("CB_TREND %s", json.dumps({"status": self.status, "mints": len(self.mints),
                                           "top": {k: [(r["symbol"], r.get("change_day")) for r in v[:10]]
                                                   for k, v in self.lists.items()}}, default=str))

    def hit(self, mint, symbol):
        """None, or {"match": "mint"|"symbol", "lists": [...]} when the coin is on a Coinbase list."""
        lists = [k for k, v in self.lists.items() if any(mint in (r.get("addrs") or ()) for r in v)]
        if lists:
            return {"match": "mint", "lists": lists}
        s = (symbol or "").upper()
        lists = [k for k, v in self.lists.items() if any(r.get("symbol", "").upper() == s for r in v)] if s else []
        return {"match": "symbol", "lists": lists} if lists else None

    def _loop(self):
        time.sleep(60)
        while True:
            try:
                self.poll()
            except Exception:
                log.exception("coinbase trend poll failed")
            time.sleep(float(self.cfg["interval_s"]))

    def start(self):
        if self.cfg.get("enabled"):
            threading.Thread(target=self._loop, name="cbtrend", daemon=True).start()
