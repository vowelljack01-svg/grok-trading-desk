"""AI JUDGE (shadow): a trader's read on each open trade at key moments (Jack approved Claude Haiku 5.5, ~$15/month, Dec 9
8:42 AM CT). The bot sends a compact snapshot (the thesis at the fill, the recent marks, flow, pool, the brain's own four
checks) and gets back HOLD / SELL / TRIM with a one-line reason. SHADOW: the verdict is logged (JUDGE lines) and kept on the
trade (t.judge) but does not trade. The day-end replay grades it against what the bot did and POST_EXIT; it only gets the
wheel if it wins in $ on both halves.

Needs ANTHROPIC_API_KEY in the Railway env (Jack sets it; never in code/logs). No key = idle. Spend is capped per month
(judge.monthly_usd) and persisted in meta judge_spend, and calls run on one background thread so the mark loop never waits.
"""
import json
import logging
import os
import queue
import threading
import time

log = logging.getLogger("desk.judge")

DEFAULTS = {"enabled": True, "mode": "shadow", "model": "claude-haiku-5-5", "monthly_usd": 18.0, "daily_usd": 0.60, "every_min": 5.0,
            "dip_pct": -15.0, "max_tokens": 4000, "effort": "low", "in_usd_per_m": 0.10, "out_usd_per_m": 0.50,
            "queue_max": 50}

SYSTEM = (
    "Your goal is to MAXIMIZE PROFIT on this position (Jack Dec 11 9:23 PM CT: every brain should yearn to make money): "
    "find where the next dollars come from, hold while that is true, and take the money when it is not. "
    "You are the conviction brain of a paper-trading desk for Solana meme coins. You judge one open position like a "
    "disciplined, experienced meme trader. Meme dips of 30-50% are normal when a coin still has volume, buyers and an "
    "intact pool; a rug is a rug (pool pulled, holders dumping, buyers gone). Do not sell a normal dip because of a "
    "percentage; sell when the reason to hold is gone. Trim when the coin is green and buyers are fading into a spike. "
    "Answer with the verdict and one short plain-English reason a trader would give.")

# ENTRY CALL (shadow, Dec 9): at the fill the judge also grades the entry itself, so the day-end replay can compare its
# buy/skip read with the rules brain's.
ENTRY_ASK = ("This is the ENTRY moment, seconds after the buy. Judge the entry itself: HOLD = a good buy you would also "
             "have made here, SELL = you would have skipped this coin or waited, TRIM = right coin but too much size or "
             "too early. Start the reason with 'entry:'.\n")

SCHEMA = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["HOLD", "SELL", "TRIM"]},
    "confidence": {"type": "integer", "description": "1 (unsure) to 10 (certain)"},   # API rejects min/max on integers
    "reason": {"type": "string"}},
    "required": ["verdict", "confidence", "reason"], "additionalProperties": False}


def conf(cfg):
    return {**DEFAULTS, **((cfg or {}).get("judge") or {})}


def snapshot(t, tok, mid, minutes_open, why):
    th = t.get("thesis") if isinstance(t.get("thesis"), dict) else {}
    e = t.get("entry_ref") or 0
    return {
        "coin": t.get("symbol"), "moment": why, "minutes_open": round(minutes_open, 1),
        "pnl_pct_now": round((mid / e - 1) * 100, 1) if e else None,
        "best_pct_so_far": round((t.get("high_water", e) / e - 1) * 100, 1) if e else None,
        "plan": t.get("plan"), "pair_age_min_at_entry": t.get("entry_pair_age_min"),
        "why_bought": (t.get("entry_reason") or "")[:160],
        "thesis_at_fill": th.get("base"), "story_at_fill": th.get("story"),
        "brain_checks_recent": (th.get("reads") or [])[-6:],
        "now": {"mcap": tok.get("mcap"), "pool_usd": tok.get("liq_usd"), "vol_5m": tok.get("vol_5m"),
                "vol_1h": tok.get("vol_1h"), "buys_5m": tok.get("buys_5m"), "sells_5m": tok.get("sells_5m"),
                "chg_5m": tok.get("chg_5m"), "chg_1h": tok.get("chg_1h")},
    }


class Judge:
    def __init__(self, desk, cfg=None):
        self.desk, self.cfg = desk, conf(cfg)
        self.q = queue.Queue(maxsize=self.cfg["queue_max"])
        self.client = None
        self.thread = None
        self.spend = {}
        db = getattr(desk, "db", None)
        try:
            self.spend = dict((db.get_meta("judge_spend") or {}) if db is not None else {})
        except Exception:
            self.spend = {}

    def ready(self):
        return self.cfg["enabled"] and bool(os.environ.get("ANTHROPIC_API_KEY"))

    def _month(self):
        return time.strftime("%Y-%m", time.gmtime())

    def over_cap(self):
        """Daily cap (~$0.60) and monthly cap (< $20). Over a cap the judge goes quiet and the rules brain keeps trading."""
        s = self.spend if self.spend.get("month") == self._month() else {}
        day = s.get("day_usd", 0.0) if s.get("day") == time.strftime("%Y-%m-%d", time.gmtime()) else 0.0
        return float(s.get("usd", 0.0)) >= self.cfg["monthly_usd"] or float(day) >= self.cfg["daily_usd"]

    def maybe_ask(self, t, tok, mid, minutes_open):
        """Called from the mark loop. Queues a judgment at the key moments; never blocks."""
        if not self.ready() or not mid or not t.get("entry_ref"):
            return None
        js = t.get("judge")
        if not isinstance(js, list):   # a trade reloaded from the db has judge=None (setdefault would return None)
            js = t["judge"] = []
        pct = (mid / t["entry_ref"] - 1) * 100
        why = None
        if not js:
            why = "fill"
        elif pct <= self.cfg["dip_pct"] and not any(j.get("moment") == "first dip" for j in js):
            why = "first dip"
        elif minutes_open - (js[-1].get("min") or 0) >= self.cfg["every_min"]:
            why = "check-in"
        if not why:
            return None
        js.append({"min": round(minutes_open, 1), "moment": why, "pct": round(pct, 1), "verdict": None})
        try:
            self.q.put_nowait((t, snapshot(t, tok, mid, minutes_open, why), js[-1]))
        except queue.Full:
            js[-1]["verdict"] = "SKIPPED"
            return None
        self._start()
        return why

    def _start(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, name="judge", daemon=True)
            self.thread.start()

    def _run(self):
        while True:
            try:
                t, snap, slot = self.q.get(timeout=60)
            except queue.Empty:
                return
            try:
                self._ask(t, snap, slot)
            except Exception as e:   # never let the judge hurt trading
                slot["verdict"] = "ERROR"
                log.warning("judge call failed: %s", str(e)[:160])

    def _ask(self, t, snap, slot):
        if self.over_cap():
            slot["verdict"] = "CAPPED"
            if not getattr(self, "_capped_logged", None) == time.strftime("%Y-%m-%d", time.gmtime()):
                self._capped_logged = time.strftime("%Y-%m-%d", time.gmtime())
                log.warning("JUDGE_CAPPED %s (rules brain keeps trading)", json.dumps(self.spend))
            return
        if self.client is None:
            import anthropic
            self.client = anthropic.Anthropic(timeout=30.0, max_retries=1)
        r = self.client.messages.create(
            model=self.cfg["model"], max_tokens=self.cfg["max_tokens"], system=SYSTEM,
            output_config={"effort": self.cfg["effort"], "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": (ENTRY_ASK if slot.get("moment") == "fill" else "")
                       + "Position snapshot (JSON):\n" + json.dumps(snap, default=str)}])
        u = r.usage
        usd = (u.input_tokens * self.cfg["in_usd_per_m"] + u.output_tokens * self.cfg["out_usd_per_m"]) / 1e6
        m = self._month()
        if self.spend.get("month") != m:
            self.spend = {"month": m, "usd": 0.0, "calls": 0}
        self.spend["usd"] = round(self.spend.get("usd", 0.0) + usd, 5)
        d = time.strftime("%Y-%m-%d", time.gmtime())
        if self.spend.get("day") != d:
            self.spend.update(day=d, day_usd=0.0, day_calls=0)
        self.spend["day_usd"] = round(self.spend["day_usd"] + usd, 5)
        self.spend["day_calls"] += 1
        self.spend["calls"] = self.spend.get("calls", 0) + 1
        try:
            self.desk.db.set_meta("judge_spend", dict(self.spend))
        except Exception:
            pass
        if r.stop_reason == "refusal":
            slot["verdict"] = "REFUSED"
            return
        text = next((b.text for b in r.content if b.type == "text"), "")
        out = json.loads(text)
        out["confidence"] = max(1, min(10, int(out.get("confidence") or 5)))
        slot.update(verdict=out["verdict"], conf=out["confidence"], reason=out["reason"][:200])
        log.info("JUDGE %s", json.dumps({"id": t.get("id"), "symbol": t.get("symbol"), "moment": slot["moment"],
                                          "min": slot["min"], "pct": slot["pct"], "verdict": out["verdict"],
                                          "conf": out["confidence"], "reason": out["reason"][:200],
                                          "usd_month": self.spend["usd"],
                                          "usd_today": self.spend["day_usd"], "calls_today": self.spend["day_calls"]}))
