"""Macro desk feed (Jack, Dec 8 2:09 PM CT: "Why aren't yall talking about more? BTC eth robinhood shorts longs etc").

Every `every_s` the bot logs MACRO_SNAPSHOT: majors (BTC/ETH/SOL/HYPE) plus the busiest HIP-3 markets (stocks, indices, other
dexes) from Hyperliquid -- mark, 24h change, change since the last snapshot, funding (annualized %), OI and volume. Claude reads
it from the logs (the sandbox can't reach Hyperliquid) for the macro segment of each call-room round; long/short calls go to
calls.jsonl as {"chain": "hl", ...} lines and are filled on paper by trader/ (desk/calls.py), so every call gets scored.
"""
import json, logging, threading, time

log = logging.getLogger("desk.macro")
MAJORS = ("BTC", "ETH", "SOL", "HYPE")


def summarize(mk, last=None, n_hip3=8):
    """mk: {coin: hl.markets row}. Returns rows for majors + top HIP-3 markets by 24h volume."""
    last = last or {}
    pick = [c for c in MAJORS if c in mk]
    pick += [c for c, _ in sorted(((c, m) for c, m in mk.items() if ":" in c), key=lambda x: -(x[1].get("vol_24h") or 0))[:n_hip3]]
    out = []
    for c in pick:
        m = mk[c]
        mark, prev = m.get("mark"), m.get("prev_day")
        out.append({"coin": c, "mark": mark,
                    "chg_24h": round((mark / prev - 1) * 100, 2) if mark and prev else None,
                    "chg_since": round((mark / last[c] - 1) * 100, 2) if mark and last.get(c) else None,
                    "fund_apr": round((m.get("funding") or 0) * 24 * 365 * 100, 1),
                    "oi_m": round((m.get("oi_usd") or 0) / 1e6, 1), "vol_m": round((m.get("vol_24h") or 0) / 1e6, 1)})
    return out


class Macro:
    def __init__(self, desk, cfg=None):
        self.desk = desk
        self.cfg = {"enabled": True, "every_s": 900, **(cfg or {})}
        self.last = {}

    def snap(self):
        from trader import api
        e = api.engine()
        hl = getattr(getattr(e, "perps", None), "hl", None)
        if hl is None:   # HL trading is off (US), but its public market data still feeds the macro talk
            if getattr(self, "_hl", None) is None:
                from trader.hl import Hyperliquid
                self._hl = Hyperliquid()
            hl = self._hl
        mk = hl.all_markets()
        rows = summarize(mk, self.last)
        self.last = {r["coin"]: r["mark"] for r in rows}
        self.rows = rows   # dashboard briefing reads the majors' 24h change
        log.info("MACRO_SNAPSHOT %s", json.dumps(rows))
        return rows

    def _loop(self):
        time.sleep(60)   # let the trader engine come up
        while not self.desk.stop_event.is_set():
            try:
                self.snap()
            except Exception as ex:
                log.warning("macro snapshot failed: %s", str(ex)[:120])
            self.desk.stop_event.wait(float(self.cfg["every_s"]))

    def start(self):
        if self.cfg.get("enabled"):
            threading.Thread(target=self._loop, name="macro", daemon=True).start()
        return self
