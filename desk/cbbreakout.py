"""COINBASE US PERPS: 4h range breakout on BTC / ETH (Jack Dec 9 10:44 PM CT: "add... the COINBASE stuff too, I want all the
opportunities"; setup from Grok #8 Dec 10 04:48Z). Paper only, through the trader engine (chain "cb"), so everything it
does is something a US Coinbase account can do live.

Rule (checked a few minutes after each hour closes):
  range  = high / low of the 4 closed 1h bars before the last closed bar
  long   = last 1h close above the range high with 1h volume >= vol_mult x its 20-bar average; short = mirror
  stop   = range midpoint (sl_pct from the close), capped at max_sl_pct
  trail  = trail_atr x 1h ATR(14), armed once the trade is up that much
One position per coin; source "brain:cb_breakout" keeps its dollars separate. Grok hasn't backtested it on Coinbase
data: it is graded on paper, net of fees and funding, before anything else leans on it.
"""
import json, logging, threading, time, urllib.parse

log = logging.getLogger("desk.cbbreakout")

DEFAULTS = {"enabled": True, "coins": ["BTC", "ETH"], "margin_usd": 60.0, "max_margin_usd": 120.0, "lev": 10.0, "vol_mult": 1.5, "range_bars": 4,
            "trail_atr": 2.0, "max_sl_pct": 4.0, "min_sl_pct": 0.3, "max_minutes": 720, "check_min": 5}
BASE = "https://api.coinbase.com/api/v3/brokerage"


def signal(bars, cfg=None):
    """bars: closed 1h candles oldest -> newest, dicts with high/low/close/volume. Returns an order sketch or None."""
    c = {**DEFAULTS, **(cfg or {})}
    n = int(c["range_bars"])
    if len(bars) < max(21, n + 15):
        return None
    last, rng = bars[-1], bars[-1 - n:-1]
    hi, lo = max(b["high"] for b in rng), min(b["low"] for b in rng)
    vols = [b["volume"] for b in bars[-21:-1]]
    avg = sum(vols) / len(vols) if vols else 0
    if not avg or last["volume"] < float(c["vol_mult"]) * avg:
        return None
    close = last["close"]
    trs = []
    for prev, b in zip(bars[-15:-1], bars[-14:]):
        trs.append(max(b["high"] - b["low"], abs(b["high"] - prev["close"]), abs(b["low"] - prev["close"])))
    atr = sum(trs) / len(trs)
    mid = (hi + lo) / 2
    if close > hi:
        side = "long"
    elif close < lo:
        side = "short"
    else:
        return None
    sl = min(float(c["max_sl_pct"]), max(float(c["min_sl_pct"]), abs(close - mid) / close * 100))
    trail = round(float(c["trail_atr"]) * atr / close * 100, 3)
    return {"side": side, "close": close, "range": [hi, lo], "sl_pct": round(sl, 3), "trail_pct": trail,
            "vol_x": round(last["volume"] / avg, 2), "atr_pct": round(atr / close * 100, 3)}


def parse_candles(r):
    """Coinbase /candles response (newest first) -> closed bars oldest first (the still-open bar is dropped)."""
    rows = []
    for x in (r or {}).get("candles") or []:
        try:
            rows.append({"start": int(x["start"]), "high": float(x["high"]), "low": float(x["low"]),
                         "close": float(x["close"]), "volume": float(x["volume"])})
        except (KeyError, TypeError, ValueError):
            continue
    rows.sort(key=lambda b: b["start"])
    now = time.time()
    return [b for b in rows if b["start"] + 3600 <= now]


class CbBreakout:
    def __init__(self, desk, cfg=None, getter=None, api=None):
        self.desk = desk
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self._get = getter
        self.api = api
        self.done = {}     # coin -> start of the bar already acted on

    def _http(self, url):
        if self._get:
            return self._get(url)
        from trader.net import http_get
        return http_get(url, {"Accept": "application/json"})

    def _api(self):
        if self.api is None:
            from trader import api
            self.api = api
        return self.api

    def bars(self, pid):
        end = int(time.time())
        q = {"start": end - 40 * 3600, "end": end, "granularity": "ONE_HOUR"}
        return parse_candles(self._http(f"{BASE}/market/products/{pid}/candles?{urllib.parse.urlencode(q)}"))

    def tick(self):
        api = self._api()
        eng = api.engine() if hasattr(api, "engine") else None
        cb = (getattr(eng, "perpv", {}) or {}).get("cb") if eng else None
        if cb is None:
            return []
        mk = cb.hl.markets()
        st = api.status() or {}
        held = {(p.get("chain"), str(p.get("token"))) for p in st.get("positions") or []}
        out = []
        for coin in self.cfg["coins"]:
            m = mk.get(coin)
            if not m or ("cb", coin) in held:
                continue
            bars = self.bars(m["pid"])
            if not bars or self.done.get(coin) == bars[-1]["start"]:
                continue
            self.done[coin] = bars[-1]["start"]
            sig = signal(bars, self.cfg)
            if not sig:
                continue
            lev = min(float(self.cfg["lev"]), float(m.get("max_lev") or 1))
            need = float(m.get("lot") or 0) * float(m.get("mark") or 0) / lev * 1.05   # one whole contract
            margin = max(float(self.cfg["margin_usd"]), need)
            if margin > float(self.cfg["max_margin_usd"]):
                log.info("CB_BREAKOUT_SKIP %s", json.dumps({"coin": coin, "why": f"one contract needs ${need:.0f} margin"}))
                continue
            o = {"side": "buy" if sig["side"] == "long" else "sell", "chain": "cb", "token": coin,
                 "size_usd": round(margin, 2), "lev": lev,
                 "exits": {"sl_pct": sig["sl_pct"], "trail_pct": sig["trail_pct"], "trail_arm_pct": sig["trail_pct"],
                           "max_minutes": float(self.cfg["max_minutes"])},
                 "source": "brain:cb_breakout", "tag": f"cb_breakout;vol_x={sig['vol_x']};atr={sig['atr_pct']}"}
            res = api.submit(o)
            log.info("CB_BREAKOUT %s", json.dumps({"coin": coin, "signal": sig, "order": o, "result": res}, default=str))
            out.append(coin)
        return out

    def start(self):
        if not self.cfg["enabled"]:
            return self

        def loop():
            while True:
                try:
                    self.tick()
                except Exception as e:
                    log.warning("cb breakout tick failed: %s", str(e)[:160])
                time.sleep(float(self.cfg["check_min"]) * 60)
        threading.Thread(target=loop, name="cb-breakout", daemon=True).start()
        return self
