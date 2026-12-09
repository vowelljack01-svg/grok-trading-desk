"""AI TRADER (Dec 9 10:31 AM CT, Jack: "Why can't the bot do buys too? Like why can't you or Grok trade for me? That's why I
did that API key."). Claude Haiku trades its OWN $500 paper wallet next to the rules bot, so Jack can compare AI vs rules
day by day.

  - The code finds coins and gathers the data (the same scan candidates the rules bot sees, after the Skeptic's HARD safety
    gates: rug / honeypot / copycat / one-wallet supply etc. never reach the AI).
  - The AI reads each candidate's snapshot (chart numbers, 5m/1h flow, pool, holders, the rules brain's own read and soft
    flags) and decides BUY or SKIP, how big (1-10% of its wallet) and the plan (scalp / day hold / long hold).
  - While a position is open the AI decides HOLD / SELL / TRIM at the fill+5 min, the first -15% dip, and every 5 minutes.
  - Rug-safety exits stay in code: pool drained (liquidity < 40% of entry), price under half of the entry, and price data
    gone for 10 minutes. A 24-hour cap closes forgotten positions.

Paper only: its own wallet in meta aitrader_state, never touches the rules book. Spend: own cap (Jack approved ~$1.20/day
total on Dec 9 10:32 AM CT: $0.60/day for this trader + $0.60/day for the shadow judge), persisted in meta aitrader_spend.
When capped, no new buys; open positions keep the code safety exits and a plain hold. Logs AI_OPEN / AI_CLOSE / AI_SKIP.
"""
import json
import logging
import os
import queue
import threading
import time

from . import clock

log = logging.getLogger("desk.aitrader")

DEFAULTS = {"enabled": True, "model": "claude-haiku-5-5", "start_usd": 500.0, "daily_usd": 0.60, "monthly_usd": 18.0,
            "effort": "low", "max_tokens": 4000, "in_usd_per_m": 0.10, "out_usd_per_m": 0.50, "reask_min": 10.0,
            "every_min": 5.0, "dip_pct": -15.0, "max_open": 6, "slippage_pct": 1.5, "fee_pct": 1.0,
            "rug_liq_keep": 0.40, "rug_floor": 0.50, "stale_min": 10.0, "max_hold_h": 24.0, "queue_max": 40,
            "min_size_usd": 5.0}

SYSTEM = (
    "You are an aggressive but disciplined Solana meme-coin day trader running your own $500 paper wallet. You make the "
    "calls: what to buy, how much, how long to hold, when to sell. Good trades: real buyers stepping in (5m buys well ahead "
    "of sells, rising volume), a pool that is deep for the market cap, a floor that held after the first dump, a story or "
    "meta people are trading. Bad trades: buying the very top of a vertical candle, sellers in control, thin pools, dying "
    "volume, obvious copycats. Meme dips of 30-50% are normal while volume, buyers and the pool are intact; a rug is a rug. "
    "Don't get hung up on exact percentages: read the whole picture like a human trader. Be decisive and trade actively - "
    "skipping everything learns nothing - but size small when unsure. Give one short plain-English reason.")

ENTRY_SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["BUY", "SKIP"]},
    "size_pct": {"type": "integer", "description": "percent of wallet to spend, 1 to 10"},
    "plan": {"type": "string", "enum": ["scalp", "day_hold", "long_hold"]},
    "reason": {"type": "string"}},
    "required": ["action", "size_pct", "plan", "reason"], "additionalProperties": False}

HOLD_SCHEMA = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["HOLD", "SELL", "TRIM"]},
    "reason": {"type": "string"}},
    "required": ["verdict", "reason"], "additionalProperties": False}


def conf(cfg):
    return {**DEFAULTS, **((cfg or {}).get("ai_trader") or {})}


def _r(x, n=4):
    try:
        return round(float(x), n) if x is not None else None
    except (TypeError, ValueError):
        return None


def coin_view(tok):
    keys = ("symbol", "stage", "price_usd", "mcap", "liq_usd", "vol_5m", "vol_1h", "chg_5m", "chg_1h", "buys_5m", "sells_5m",
            "buys_1h", "sells_1h", "pair_age_min", "top1_pct", "top10_pct", "holders", "flow_buy_sol", "flow_sell_sol",
            "flow_buyers", "sm_n", "dist_high")
    out = {k: (_r(tok.get(k), 8) if isinstance(tok.get(k), (int, float)) else tok.get(k)) for k in keys if tok.get(k) is not None}
    if tok.get("price_usd") and tok.get("liq_usd") and tok.get("mcap"):
        out["pool_vs_mcap"] = _r(tok["liq_usd"] / tok["mcap"], 3)
    return out


class AITrader:
    def __init__(self, desk, cfg):
        self.desk, self.cfg = desk, conf(cfg)
        self.db = getattr(desk, "db", None)
        self.lock = threading.RLock()
        self.q = queue.Queue(maxsize=self.cfg["queue_max"])
        self.thread, self.client = None, None
        self.asked = {}           # mint -> last time the AI was asked to buy it
        self.state = self._load("aitrader_state") or {}
        if not self.state.get("cash") and not self.state.get("open"):
            self.state = {"start": self.cfg["start_usd"], "cash": self.cfg["start_usd"], "open": {}, "closed": [],
                          "since": clock.iso()}
        self.state.setdefault("open", {})
        self.state.setdefault("closed", [])
        self.spend = self._load("aitrader_spend") or {}

    # ---------------------------------------------------------------- persistence / spend
    def _load(self, k):
        try:
            return dict(self.db.get_meta(k) or {}) if self.db is not None else {}
        except Exception:
            return {}

    def _save(self):
        try:
            if self.db is not None:
                self.db.set_meta("aitrader_state", self.state)
        except Exception:
            log.exception("aitrader save failed")

    def ready(self):
        return self.cfg["enabled"] and bool(os.environ.get("ANTHROPIC_API_KEY"))

    def over_cap(self):
        s = self.spend if self.spend.get("month") == time.strftime("%Y-%m", time.gmtime()) else {}
        day = s.get("day_usd", 0.0) if s.get("day") == time.strftime("%Y-%m-%d", time.gmtime()) else 0.0
        return float(s.get("usd", 0.0)) >= self.cfg["monthly_usd"] or float(day) >= self.cfg["daily_usd"]

    def _book_spend(self, usage):
        usd = (usage.input_tokens * self.cfg["in_usd_per_m"] + usage.output_tokens * self.cfg["out_usd_per_m"]) / 1e6
        m, d = time.strftime("%Y-%m", time.gmtime()), time.strftime("%Y-%m-%d", time.gmtime())
        if self.spend.get("month") != m:
            self.spend = {"month": m, "usd": 0.0, "calls": 0}
        if self.spend.get("day") != d:
            self.spend.update(day=d, day_usd=0.0, day_calls=0)
        self.spend["usd"] = round(self.spend.get("usd", 0.0) + usd, 5)
        self.spend["day_usd"] = round(self.spend.get("day_usd", 0.0) + usd, 5)
        self.spend["day_calls"] = self.spend.get("day_calls", 0) + 1
        self.spend["calls"] = self.spend.get("calls", 0) + 1
        try:
            self.db.set_meta("aitrader_spend", dict(self.spend))
        except Exception:
            pass

    def _call(self, content, schema):
        if self.client is None:
            import anthropic
            self.client = anthropic.Anthropic(timeout=30.0, max_retries=1)
        r = self.client.messages.create(
            model=self.cfg["model"], max_tokens=self.cfg["max_tokens"], system=SYSTEM,
            output_config={"effort": self.cfg["effort"], "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": content}])
        self._book_spend(r.usage)
        if r.stop_reason == "refusal":
            return None
        text = next((b.text for b in r.content if b.type == "text"), "")
        return json.loads(text)

    # ---------------------------------------------------------------- worker
    def _start(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, name="aitrader", daemon=True)
            self.thread.start()

    def _run(self):
        while True:
            try:
                job = self.q.get(timeout=60)
            except queue.Empty:
                return
            try:
                if job[0] == "entry":
                    self._entry(*job[1:])
                else:
                    self._hold(*job[1:])
            except Exception as e:   # never let the AI trader hurt the desk
                log.warning("aitrader call failed: %s", str(e)[:160])

    def _put(self, job):
        try:
            self.q.put_nowait(job)
        except queue.Full:
            return False
        self._start()
        return True

    # ---------------------------------------------------------------- entries
    def consider(self, tok, rules_read=None, soft=None, holders=None):
        """Called from the scan pipeline for each candidate that passed the hard safety gates. Never blocks."""
        if not self.ready() or not tok or not tok.get("mint") or not tok.get("price_usd"):
            return False
        m = tok["mint"]
        now = time.time()
        with self.lock:
            if m in self.state["open"] or len(self.state["open"]) >= self.cfg["max_open"]:
                return False
            if now - self.asked.get(m, 0) < self.cfg["reask_min"] * 60:
                return False
            if self.over_cap():
                return False
            self.asked[m] = now
        snap = {"coin": coin_view(tok), "rules_brain_read": (rules_read or [])[:4], "soft_flags": (soft or [])[:4],
                "holders": holders or {}, "wallet_cash_usd": round(self.state["cash"], 2),
                "open_positions": len(self.state["open"])}
        return self._put(("entry", dict(tok), snap))

    def _entry(self, tok, snap):
        if self.over_cap():
            return
        out = self._call("Candidate coin (JSON). BUY or SKIP?\n" + json.dumps(snap, default=str), ENTRY_SCHEMA)
        if not out:
            return
        if out.get("action") != "BUY":
            log.info("AI_SKIP %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"), "reason": out.get("reason", "")[:160]}))
            return
        self.open(tok, max(1, min(10, int(out.get("size_pct") or 3))), out.get("plan") or "scalp", out.get("reason") or "")

    def open(self, tok, size_pct, plan, reason):
        c = self.cfg
        with self.lock:
            m = tok["mint"]
            if m in self.state["open"] or len(self.state["open"]) >= c["max_open"]:
                return None
            equity = self.equity()
            size = round(min(self.state["cash"], max(c["min_size_usd"], equity * size_pct / 100)), 2)
            if size < c["min_size_usd"]:
                return None
            fill = tok["price_usd"] * (1 + c["slippage_pct"] / 100)
            fee = size * c["fee_pct"] / 100
            qty = (size - fee) / fill
            p = {"id": f"AI-{tok.get('symbol')}-{m[:4]}-{int(time.time())}", "mint": m, "symbol": tok.get("symbol"),
                 "pair": tok.get("pair"), "url": tok.get("url"), "opened_at": clock.iso(), "opened_ts": time.time(),
                 "entry_px": tok["price_usd"], "fill": fill, "qty": qty, "size_usd": size, "realized_usd": 0.0,
                 "liq0": tok.get("liq_usd"), "plan": plan, "why": reason[:200], "last_px": tok["price_usd"],
                 "last_seen": time.time(), "high": tok["price_usd"], "asks": [], "dipped": False}
            self.state["cash"] = round(self.state["cash"] - size, 4)
            self.state["open"][m] = p
            self._save()
        log.info("AI_OPEN %s", json.dumps({"id": p["id"], "symbol": p["symbol"], "mint": m, "size_usd": size, "size_pct": size_pct,
                                           "plan": plan, "why": p["why"], "price": tok["price_usd"]}))
        self._notify(f"🤖 AI BUY {p['symbol']} · ${size:.2f} · {plan.replace('_', ' ')}\nWhy: {p['why']}")
        return p

    # ---------------------------------------------------------------- holding
    def mark(self, lookup=None):
        """Called from the desk's mark loop: price the AI positions, run the code safety exits, queue AI hold checks."""
        with self.lock:
            mints = list(self.state["open"])
        if not mints:
            return
        try:
            toks = (lookup or self.desk.md.lookup)(mints) or {}
        except Exception:
            toks = {}
        now = time.time()
        for m in mints:
            with self.lock:
                p = self.state["open"].get(m)
            if not p:
                continue
            tok = toks.get(m) or {}
            px = tok.get("price_usd")
            if px:
                p["last_px"], p["last_seen"], p["high"] = px, now, max(p.get("high") or px, px)
                if tok.get("liq_usd") is not None:
                    p["last_liq"] = tok["liq_usd"]
            why = self._safety(p, tok, now)
            if why:
                self.close(m, why, frac=1.0)
                continue
            if not px or not self.ready() or self.over_cap():
                continue
            mins = (now - p["opened_ts"]) / 60
            pct = (px / p["entry_px"] - 1) * 100
            last = p["asks"][-1] if p["asks"] else None
            moment = None
            if pct <= self.cfg["dip_pct"] and not p.get("dipped"):
                p["dipped"], moment = True, "first dip"
            elif mins >= self.cfg["every_min"] and (last is None or mins - last >= self.cfg["every_min"]):
                moment = "check-in"
            if moment and not p.get("pending"):
                p["asks"].append(round(mins, 1))
                p["pending"] = True
                snap = {"position": {"symbol": p["symbol"], "plan": p["plan"], "why_bought": p["why"], "minutes_held": round(mins, 1),
                                     "pnl_pct": round(pct, 1), "high_since_buy_pct": round((p["high"] / p["entry_px"] - 1) * 100, 1),
                                     "pool_now_vs_entry": _r((p.get("last_liq") or 0) / p["liq0"], 2) if p.get("liq0") else None,
                                     "moment": moment, "trimmed": p["realized_usd"] > 0},
                        "coin_now": coin_view(tok)}
                if not self._put(("hold", m, snap)):
                    p["pending"] = False
        self._save()

    def _safety(self, p, tok, now):
        c = self.cfg
        if now - (p.get("last_seen") or now) >= c["stale_min"] * 60:
            return "safety: price data gone for 10 min"
        px = p.get("last_px")
        if px and px <= p["entry_px"] * c["rug_floor"]:
            return "safety: rug floor (price under half of entry)"
        liq, l0 = tok.get("liq_usd"), p.get("liq0")
        if liq is not None and l0 and liq < l0 * c["rug_liq_keep"]:
            return "safety: pool drained"
        if now - p["opened_ts"] >= c["max_hold_h"] * 3600:
            return "safety: 24h cap"
        return None

    def _hold(self, m, snap):
        try:
            out = self._call("Open position (JSON). HOLD, SELL, or TRIM (sell half)?\n" + json.dumps(snap, default=str), HOLD_SCHEMA)
        finally:
            with self.lock:
                p = self.state["open"].get(m)
                if p:
                    p["pending"] = False
        if not out:
            return
        v, why = out.get("verdict"), (out.get("reason") or "")[:160]
        log.info("AI_HOLD_CHECK %s", json.dumps({"mint": m, "symbol": snap["position"]["symbol"], "verdict": v,
                                                 "pnl_pct": snap["position"]["pnl_pct"], "reason": why}))
        if v == "SELL":
            self.close(m, "AI sell: " + why, frac=1.0)
        elif v == "TRIM":
            with self.lock:
                p = self.state["open"].get(m)
            if p and p["realized_usd"] <= 0:
                self.close(m, "AI trim: " + why, frac=0.5)

    def close(self, m, reason, frac=1.0):
        c = self.cfg
        with self.lock:
            p = self.state["open"].get(m)
            if not p:
                return None
            px = p.get("last_px") or p["entry_px"]
            q = p["qty"] * frac
            proceeds = q * px * (1 - c["slippage_pct"] / 100)
            proceeds -= proceeds * c["fee_pct"] / 100
            self.state["cash"] = round(self.state["cash"] + proceeds, 4)
            p["realized_usd"] = round(p["realized_usd"] + proceeds, 4)
            p["qty"] -= q
            if frac < 0.999:
                self._save()
                log.info("AI_TRIM %s", json.dumps({"id": p["id"], "symbol": p["symbol"], "proceeds": round(proceeds, 2), "reason": reason}))
                self._notify(f"🤖 AI TRIM {p['symbol']} · sold half · {reason}")
                return p
            pnl = round(p["realized_usd"] - p["size_usd"], 2)
            row = {"id": p["id"], "symbol": p["symbol"], "mint": m, "opened_at": p["opened_at"], "closed_at": clock.iso(),
                   "size_usd": p["size_usd"], "pnl_usd": pnl, "pnl_pct": round(pnl / p["size_usd"] * 100, 2) if p["size_usd"] else 0.0,
                   "plan": p["plan"], "why": p["why"], "exit_reason": reason[:200],
                   "held_min": round((time.time() - p["opened_ts"]) / 60, 1),
                   "high_pct": round((p["high"] / p["entry_px"] - 1) * 100, 1)}
            self.state["open"].pop(m, None)
            self.state["closed"] = (self.state["closed"] + [row])[-2000:]
            self._save()
        log.info("AI_CLOSE %s", json.dumps(row))
        self._notify(f"🤖 AI SELL {row['symbol']} {row['pnl_pct']:+.1f}% (${pnl:+.2f}) · AI wallet {self.equity():.2f}\nWhy sold: {reason}")
        return row

    # ---------------------------------------------------------------- reporting
    def equity(self):
        with self.lock:
            return round(self.state["cash"] + sum(p["qty"] * (p.get("last_px") or p["entry_px"]) for p in self.state["open"].values()), 2)

    def summary(self, tz="America/Chicago"):
        from zoneinfo import ZoneInfo
        z = ZoneInfo(tz)
        today = clock.now().astimezone(z).date()
        rows = list(self.state.get("closed") or [])
        tod = [r for r in rows if clock.parse(r["closed_at"]).astimezone(z).date() == today]
        eq = self.equity()
        return {"equity": eq, "start": self.state.get("start", self.cfg["start_usd"]),
                "pnl_usd": round(eq - self.state.get("start", self.cfg["start_usd"]), 2), "since": self.state.get("since"),
                "trades": len(rows), "wins": sum(1 for r in rows if r["pnl_usd"] > 0),
                "today": {"trades": len(tod), "pnl_usd": round(sum(r["pnl_usd"] for r in tod), 2),
                          "wins": sum(1 for r in tod if r["pnl_usd"] > 0)},
                "open": [{"symbol": p["symbol"], "size_usd": p["size_usd"], "plan": p["plan"], "why": p["why"],
                          "pnl_pct": round(((p.get("last_px") or p["entry_px"]) / p["entry_px"] - 1) * 100, 1)}
                         for p in self.state["open"].values()],
                "recent": rows[-10:][::-1], "spend": {k: self.spend.get(k) for k in ("day_usd", "day_calls", "usd")},
                "ready": self.ready(), "capped": self.over_cap()}

    def _notify(self, text):
        tg = getattr(self.desk, "telegram", None)
        try:
            if tg is not None and hasattr(tg, "send"):
                tg.send(text)
        except Exception:
            pass
