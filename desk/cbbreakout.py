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

MORE PERPS (Jack Dec 11 5:57 AM CT "Why aren't we doing more perps and coin base stuff?"; it fired once in 2 days on BTC/ETH
only). Now:
  coins   = "auto": every Coinbase US perpetual-style market with 24h volume >= min_vol_usd (top max_coins by volume)
  setups  = break1h (above, WITH the 1h EMA20/50 trend only), pullback1h (1h trend by
            EMA20 vs EMA50, price dips to the EMA20 and the last bar closes back past the prior bar's high/low; stop
            1.5 ATR, trail 2 ATR). Longs and shorts.
  risk    = margin_usd per trade, lev capped by Coinbase's margin rate and lev_alt (5x) off BTC/ETH; stop always well
            inside liquidation (sl <= max_sl_pct and < 60% of 1/lev); at most max_open positions.
Each close carries tag setup=<name> so every setup is graded on its own net $.

DAILY TREND (Jack Dec 12 "find a way to be profitable", perpfit v3/v4): over 240 days every 1h breakout variant lost in
Apr-Aug and only paid in the last ~4 months' downtrend. The one family that held both halves and beat shuffled-price luck
is daily trend-following: at each UTC day close (6 PM CT) go long a coin that is up over 20 days, short one that is
down, hold 3 days (stop ~2 daily ATR, max 4%). That is now the only default setup; break1h / donch24 / pullback1h stay
available through cfg setups.
"""
import json, logging, threading, time, urllib.parse

log = logging.getLogger("desk.cbbreakout")

DEFAULTS = {"enabled": True, "coins": "auto", "majors": ["BTC", "ETH"], "min_vol_usd": 5e6, "max_coins": 12,
            "setups": ["trend20d"], "max_open": 6,
            # DAILY TREND (perpfit v4 Dec 12): at each UTC day close hold the side of the 20-day return; HOLD 5 DAYS (v5,
            # tradable coins: 5 d +$2.91 | +$8.04 per trade n234 +$1,583 vs 3 d +$1.61 | +$5.10 n345 +$1,467; 1 d and
            # 10 d green too, so the edge doesn't hang on one hold length. 10/40/60-day lookbacks, a 10/20/60 blend, a
            # BTC-agreement filter and fading 2-sigma days did not beat 20 days held 5)
            # OWN $500 PAPER WALLET (Jack Dec 11 8:13 PM CT "Use 500 paper bucks in each wallet"): each trade's margin =
            # margin_frac of the wallet's equity (12% = $60 at $500), never more margin in use than wallet_use of equity
            "wallet_usd": 500.0, "margin_frac": 0.12, "wallet_use": 0.9,
            "td_days": 20, "td_hold_min": 7200, "td_sl_datr": 2.0, "td_late_s": 7200, "with_trend_only": True,
            # RIDE THE MOVE (perpfit Dec 12): stop 2 ATR, trail 3 ATR once +2 ATR, up to 72 h
            "exit_plan": "wide", "wide_sl_atr": 2.0, "wide_trail_atr": 3.0, "wide_arm_atr": 2.0, "wide_minutes": 4320,
            "donch_bars": 24,
            "margin_usd": 60.0, "max_margin_usd": 120.0, "lev": 10.0, "lev_alt": 5.0, "vol_mult": 1.5, "vol_mult_15m": 2.0,
            "range_bars": 4, "trail_atr": 2.0, "max_sl_pct": 4.0, "min_sl_pct": 0.3, "max_minutes": 720,
            "max_minutes_15m": 240, "pb_sl_atr": 1.5, "pb_touch_atr": 0.3, "check_min": 5}
GRAN = {"ONE_HOUR": 3600, "FIFTEEN_MINUTE": 900, "ONE_DAY": 86400}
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


def _ema(xs, n):
    k = 2 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e = x * k + e * (1 - k)
    return e


def _atr(bars, n=14):
    trs = [max(b["high"] - b["low"], abs(b["high"] - p["close"]), abs(b["low"] - p["close"]))
           for p, b in zip(bars[-n - 1:-1], bars[-n:])]
    return sum(trs) / len(trs) if trs else 0.0


def pullback(bars, cfg=None):
    """Trend pullback on closed 1h bars: EMA20 above EMA50 (up trend), the last bar's low came within pb_touch_atr x ATR
    of the EMA20, and it closed back above the prior bar's high -> long. Mirror for a down trend -> short."""
    c = {**DEFAULTS, **(cfg or {})}
    if len(bars) < 55:
        return None
    closes = [b["close"] for b in bars]
    e20, e50 = _ema(closes[-60:], 20), _ema(closes[-60:], 50)
    last, prev = bars[-1], bars[-2]
    atr = _atr(bars)
    if not atr:
        return None
    touch = float(c["pb_touch_atr"]) * atr
    close = last["close"]
    if e20 > e50 and last["low"] <= e20 + touch and close > prev["high"] and close > e20:
        side = "long"
    elif e20 < e50 and last["high"] >= e20 - touch and close < prev["low"] and close < e20:
        side = "short"
    else:
        return None
    sl = min(float(c["max_sl_pct"]), max(float(c["min_sl_pct"]), float(c["pb_sl_atr"]) * atr / close * 100))
    return {"side": side, "close": close, "ema": [round(e20, 6), round(e50, 6)], "sl_pct": round(sl, 3),
            "trail_pct": round(float(c["trail_atr"]) * atr / close * 100, 3), "atr_pct": round(atr / close * 100, 3), "vol_x": None}


def donchian(bars, cfg=None):
    """Fresh break of the last donch_bars 1h high/low (default 24 = one day): the last bar closes past it and the bar
    before was still inside. Side must agree with the 1h EMA20/50 trend (checked in _signal)."""
    c = {**DEFAULTS, **(cfg or {})}
    n = int(c["donch_bars"])
    if len(bars) < max(55, n + 2):
        return None
    rng = bars[-1 - n:-1]
    hi, lo = max(b["high"] for b in rng), min(b["low"] for b in rng)
    last, prev = bars[-1], bars[-2]
    close = last["close"]
    if close > hi and prev["close"] <= hi:
        side = "long"
    elif close < lo and prev["close"] >= lo:
        side = "short"
    else:
        return None
    atr = _atr(bars)
    if not atr:
        return None
    sl = min(float(c["max_sl_pct"]), max(float(c["min_sl_pct"]), abs(close - (hi + lo) / 2) / close * 100))
    return {"side": side, "close": close, "range": [hi, lo], "sl_pct": round(sl, 3),
            "trail_pct": round(float(c["trail_atr"]) * atr / close * 100, 3), "atr_pct": round(atr / close * 100, 3), "vol_x": None}


def trend_day(days, cfg=None, now=None):
    """Closed daily bars oldest -> newest. Fires only right after a UTC day close (a late start after a deploy waits
    for the next close): side = sign of the close vs the close td_days earlier."""
    c = {**DEFAULTS, **(cfg or {})}
    n = int(c["td_days"])
    if len(days) < n + 1:
        return None
    last = days[-1]
    if now is not None and now - (last["start"] + 86400) > float(c["td_late_s"]):
        return None
    close, ref = last["close"], days[-1 - n]["close"]
    if close == ref:
        return None
    trs = [max(b["high"] - b["low"], abs(b["high"] - p["close"]), abs(b["low"] - p["close"])) for p, b in zip(days[-15:-1], days[-14:])]
    datr = sum(trs) / len(trs) / close * 100
    return {"side": "long" if close > ref else "short", "close": close, "ret_pct": round((close / ref - 1) * 100, 2),
            "sl_pct": round(min(float(c["td_sl_datr"]) * datr, float(c["max_sl_pct"])), 3), "trail_pct": None,
            "atr_pct": round(datr, 3), "vol_x": None}


def _trend(bars):
    cl = [x["close"] for x in bars[-60:]]
    return "long" if _ema(cl, 20) > _ema(cl, 50) else "short"


def parse_candles(r, bar_s=3600):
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
    return [b for b in rows if b["start"] + bar_s <= now]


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

    def bars(self, pid, gran="ONE_HOUR", n=40):
        end = int(time.time())
        bs = GRAN.get(gran, 3600)
        q = {"start": end - n * bs, "end": end, "granularity": gran}
        return parse_candles(self._http(f"{BASE}/market/products/{pid}/candles?{urllib.parse.urlencode(q)}"), bs)

    def universe(self, mk):
        coins = self.cfg["coins"]
        if coins != "auto":
            return [c for c in coins if c in mk]
        # ONLY COINS WE CAN TRADE (Dec 11): gold/PAXG contracts need ~$780 margin for one lot, over max_margin_usd, so they
        # took universe slots and were skipped at every signal. A coin whose single contract can't fit is left out, so the
        # slot goes to the next liquid market.
        rows = sorted(((float(m.get("vol_24h") or 0), c) for c, m in mk.items()), reverse=True)
        out = [c for v, c in rows if v >= float(self.cfg["min_vol_usd"]) and self._fits(c, mk[c])][: int(self.cfg["max_coins"])]
        now = time.time()
        if now - getattr(self, "_uni_t", 0) >= 3600:
            self._uni_t = now
            log.info("CB_PERPS_UNIVERSE %s", json.dumps({"coins": out, "all": len(mk),
                                                         "vol_m": {c: round(float(mk[c].get("vol_24h") or 0) / 1e6, 1) for c in out}}))
        return out

    def _lev(self, coin, m):
        cap = float(self.cfg["lev"]) if coin in self.cfg["majors"] else float(self.cfg["lev_alt"])
        return min(cap, float(m.get("max_lev") or 1))

    def _fits(self, coin, m):
        try:
            need = float(m.get("lot") or 0) * float(m.get("mark") or 0) / self._lev(coin, m) * 1.05
        except (TypeError, ValueError, ZeroDivisionError):
            return False
        return need <= float(self.cfg["max_margin_usd"])

    def _signal(self, setup, pid):
        if setup == "break1h":
            # WITH THE TREND ONLY (Grok #8 12:04Z, #350 code on Coinbase BTC/ETH/SOL 1h, Nov 10-Dec 11): breaks with the
            # 1h EMA20/50 trend n73 +$0.67 | +$2.37 per trade, against it n46 -$1.81 | -$2.74 (red both halves).
            b = self.bars(pid, "ONE_HOUR", 70)
            sig = signal(b, self.cfg) if b else None
            if sig and len(b) >= 55:
                cl = [x["close"] for x in b[-60:]]
                tr = "long" if _ema(cl, 20) > _ema(cl, 50) else "short"
                sig["trend"] = "with" if sig["side"] == tr else "against"
                if sig["trend"] == "against" and self.cfg.get("with_trend_only", True):
                    log.info("CB_BREAKOUT_AGAINST_TREND %s", json.dumps({"pid": pid, "side": sig["side"], "close": sig["close"]}))
                    sig = None
            return b, sig
        if setup == "trend20d":
            # DAILY TREND (perpfit v4 Dec 12, 240 days of Coinbase perp candles, 12 tradable coins, net of fees/funding,
            # graded against the same rules on shuffled bars): long if the coin is up over 20 days, short if down, held
            # 3 days: n586 +$1.05 | +$3.30 per trade, +$1,401, max DD $419; shuffled-bars best -$1.02. Every 1h breakout
            # variant was red on Apr-Aug (v3), so the breakouts are off.
            b = self.bars(pid, "ONE_DAY", int(self.cfg["td_days"]) + 8)
            return b, trend_day(b, self.cfg, time.time()) if b else None
        if setup == "donch24":
            # 1-DAY BREAK WITH THE 1h TREND (perpfit Dec 12, 117 days of Coinbase perp 15m candles, 7 coins, wide exit):
            # n338 +$3.66 | +$1.13 per trade net; against-trend/any adds trades but H2 thinner.
            b = self.bars(pid, "ONE_HOUR", 70)
            sig = donchian(b, self.cfg) if b else None
            if sig and _trend(b) != sig["side"]:
                sig = None
            return b, sig
        if setup == "break15m":
            b = self.bars(pid, "FIFTEEN_MINUTE", 40)
            return b, (signal(b, {**self.cfg, "vol_mult": self.cfg["vol_mult_15m"]}) if b else None)
        if setup == "pullback1h":
            b = self.bars(pid, "ONE_HOUR", 70)
            return b, (pullback(b, self.cfg) if b else None)
        return None, None

    def wallet(self, eng=None, st=None):
        """The perps bot's own paper wallet: wallet_usd from its start (set on first use) + every cb_breakout close since
        + open P&L. Also margin in use. The engine's cash is shared, so this is what sizes perps trades."""
        eng = eng if eng is not None else (self._api().engine() if hasattr(self._api(), "engine") else None)
        start = float(self.cfg["wallet_usd"])
        if eng is None:
            return {"start_usd": start, "equity_usd": start, "realized_usd": 0.0, "open_usd": 0.0, "margin_used_usd": 0.0}
        with eng.lock:
            t0 = eng.state.get("perps_wallet_t0")
            if t0 is None:
                t0 = eng.state["perps_wallet_t0"] = time.time()
            closed = [c for c in eng.state.get("closed") or [] if "cb_breakout" in str(c.get("source") or "")
                      and float(c.get("closed_at") or 0) >= t0]
            book = dict(eng.state.get("perps_cb") or {})
        realized = sum(float(c.get("net_usd") or 0) for c in closed)
        st = st if st is not None else (self._api().status() or {})
        opn = [p for p in st.get("perps") or [] if str(p.get("venue")) == "cb"]
        upnl = sum(float(p.get("upnl_usd") or 0) for p in opn)
        used = sum(float(p.get("margin") or 0) for p in book.values() if "cb_breakout" in str(p.get("source") or ""))
        return {"start_usd": start, "equity_usd": round(start + realized + upnl, 2), "realized_usd": round(realized, 2),
                "open_usd": round(upnl, 2), "margin_used_usd": round(used, 2), "since": t0, "trades": len(closed)}

    def tick(self):
        api = self._api()
        eng = api.engine() if hasattr(api, "engine") else None
        cb = (getattr(eng, "perpv", {}) or {}).get("cb") if eng else None
        if cb is None:
            return []
        if hasattr(eng, "state") and hasattr(eng, "lock") and not eng.state.get("perps_unstack_dec11"):
            try:
                self.unstack(eng)   # the engine starts after this bot, so the one-time fix runs on the first live tick
            except Exception as e:
                log.warning("perps unstack failed: %s", str(e)[:160])
        mk = cb.hl.markets()
        st = api.status() or {}
        held = {(p.get("chain"), str(p.get("token"))) for p in st.get("positions") or []}
        # STACKING BUG (Dec 11 8:51 AM CT): open perps live in status()["perps"] (venue + coin), not in "positions", so the
        # bot never saw its own BTC/ETH shorts and added to them on every new bar and every deploy (7 BTC + 4 ETH adds,
        # ~$4.7k notional at 9x instead of one $60-margin trade each), and max_open never counted them.
        held |= {(str(p.get("venue")), str(p.get("coin"))) for p in st.get("perps") or []}
        n_open = sum(1 for k in held if k[0] == "cb")
        try:
            w = self.wallet(eng, st)
        except Exception as e:
            log.warning("perps wallet read failed: %s", str(e)[:120])
            w = None
        out = []
        for coin in self.universe(mk):
            m = mk.get(coin)
            if not m or ("cb", coin) in held:
                continue
            for setup in self.cfg["setups"]:
                if n_open >= int(self.cfg["max_open"]):
                    return out
                bars, sig = self._signal(setup, m["pid"])
                if not bars or self.done.get((coin, setup)) == bars[-1]["start"]:
                    continue
                self.done[(coin, setup)] = bars[-1]["start"]
                if not sig:
                    continue
                lev = self._lev(coin, m)
                # stop always well inside liquidation (~100/lev %): never risk a liquidation before the stop
                sl = min(sig["sl_pct"], 0.6 * 100 / lev)
                need = float(m.get("lot") or 0) * float(m.get("mark") or 0) / lev * 1.05   # one whole contract
                base = float(self.cfg["margin_usd"]) if not w else float(self.cfg["margin_frac"]) * w["equity_usd"]
                margin = max(base, need)
                if w and w["margin_used_usd"] + margin > float(self.cfg["wallet_use"]) * w["equity_usd"]:
                    log.info("CB_BREAKOUT_SKIP %s", json.dumps({"coin": coin, "setup": setup, "why": "perps wallet fully used",
                                                               "wallet": w}))
                    continue
                if margin > float(self.cfg["max_margin_usd"]):
                    log.info("CB_BREAKOUT_SKIP %s", json.dumps({"coin": coin, "setup": setup, "why": f"one contract needs ${need:.0f} margin"}))
                    continue
                mins = float(self.cfg["max_minutes_15m"] if setup == "break15m" else self.cfg["max_minutes"])
                exits = {"sl_pct": round(sl, 3), "trail_pct": sig["trail_pct"], "trail_arm_pct": sig["trail_pct"], "max_minutes": mins}
                if setup == "trend20d":
                    exits = {"sl_pct": round(min(sig["sl_pct"], 0.6 * 100 / lev), 3), "max_minutes": float(self.cfg["td_hold_min"])}
                elif self.cfg.get("exit_plan") == "wide" and setup != "break15m":
                    # RIDE THE MOVE (perpfit Dec 12, 117 days, both halves net of fees/funding): live break1h with its old
                    # exit (range-middle stop, 2 ATR trail, 12 h) n518 +$0.63 | +$0.69 per trade; same entries with a
                    # 2 ATR stop and a 3 ATR trail armed at +2 ATR, up to 72 h: n380 +$2.20 | +$1.71, smaller drawdown.
                    # Quick takes (+1.5 ATR) and fixed +3 ATR takes were red both halves: the edge is in the big moves.
                    a = sig["atr_pct"]
                    exits = {"sl_pct": round(min(float(self.cfg["wide_sl_atr"]) * a, float(self.cfg["max_sl_pct"]), 0.6 * 100 / lev), 3),
                             "trail_pct": round(float(self.cfg["wide_trail_atr"]) * a, 3),
                             "trail_arm_pct": round(float(self.cfg["wide_arm_atr"]) * a, 3),
                             "max_minutes": float(self.cfg["wide_minutes"])}
                o = {"side": "buy" if sig["side"] == "long" else "sell", "chain": "cb", "token": coin,
                     "size_usd": round(margin, 2), "lev": lev,
                     "exits": exits,
                     "source": "brain:cb_breakout",
                     "tag": f"cb_breakout;setup={setup};vol_x={sig.get('vol_x')};atr={sig['atr_pct']}"}
                res = api.submit(o)
                if w and (res or {}).get("ok"):
                    w["margin_used_usd"] += margin
                log.info("CB_BREAKOUT %s", json.dumps({"coin": coin, "setup": setup, "signal": sig, "order": o, "result": res}, default=str))
                out.append(coin)
                n_open += 1
                break
        return out

    # ONE-TIME UNSTACK (Jack Dec 11 9:07 AM CT "Are they inflated? ... We need to correct that"): before #362 the bot
    # added to its own open shorts on every bar/deploy. Each position is cut back to its FIRST fill, as if the adds
    # never happened: the adds' margin and fees go back to the wallet with no profit or loss, funding is scaled down.
    UNSTACK = {"BTC": {"size": 0.01, "entry": 46605.0, "margin": 51.7833, "fee": 0.233},
               "ETH": {"size": 0.3, "entry": 1449.0, "margin": 48.3, "fee": 0.2174}}

    def unstack(self, eng=None):
        eng = eng or (self._api().engine() if hasattr(self._api(), "engine") else None)
        if eng is None:
            return []
        done = []
        with eng.lock:
            if eng.state.get("perps_unstack_dec11"):
                return []
            book = eng.state.get("perps_cb") or {}
            for coin, first in self.UNSTACK.items():
                p = book.get(coin)
                if not p or p.get("long") or "cb_breakout" not in str(p.get("source") or "") or p["size"] <= first["size"] * 1.001:
                    continue
                ratio = first["size"] / p["size"]
                refund = (p["margin"] - first["margin"]) + (p["fees"] - first["fee"])
                fund_back = p["funding"] * (1 - ratio)
                eng.state["cash_usd"] += refund + fund_back
                was = {k: p[k] for k in ("size", "entry", "margin", "lev")}
                p.update(size=first["size"], entry=first["entry"], margin=first["margin"], fees=first["fee"],
                         funding=p["funding"] * ratio, cost_usd=first["margin"] + first["fee"])
                p["lev"] = p["entry"] * p["size"] / p["margin"]
                from trader.perps import liq_price
                p["liq"] = liq_price(p["entry"], p["lev"], p["max_lev"], False)
                p["best"] = min(p["best"], p["entry"])
                done.append(coin)
                log.info("PERPS_UNSTACK %s", json.dumps({"coin": coin, "was": was, "now": {k: p[k] for k in ("size", "entry", "margin", "lev", "liq")},
                                                         "cash_back": round(refund + fund_back, 2)}))
            if book:   # an engine that hasn't loaded its book yet doesn't burn the one-time fix
                eng.state["perps_unstack_dec11"] = True
                eng._save()
        return done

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

# pullback1h was dropped Dec 12 (perpfit: n638 -$1.46 | +$0.25 per trade with its exit, flips with any exit); still
# available by adding "pullback1h" to cfg setups.
# break15m was dropped (Grok #8 12:04Z backtest: n307 -$0.64/trade, red in both halves and red before fees); still
# available by adding "break15m" to cfg setups.
