"""Strategy lines + venues for the simple dashboard (Jack, Dec 8 2:19 PM CT: "Correct everything and show it on the website
dashboard"). Each line shows its own paper P&L (since the scoreboard reset and today), and each venue says whether we could
trade it LIVE (Jack 2:18 PM CT: only paper-trade what we can 100% do once live).
"""
import datetime
from zoneinfo import ZoneInfo

from . import clock

VENUES = [
    {"venue": "Solana spot (Jupiter, own wallet)", "live": True, "status": "paper now, live-capable"},
    {"venue": "Base / BSC / ETH / Arbitrum spot (Kyber, own wallet)", "live": True, "status": "paper now, live-capable"},
    {"venue": "Hyperliquid perps + stocks + copy", "live": False, "status": "OFF: blocked for US users, market data only"},
    {"venue": "Coinbase US perps (BTC/ETH/SOL/XRP + alts, up to ~10x)", "live": True, "status": "paper now, live-capable (needs trade-only API key)"},
]


def _line(name, rows, today, live=True, note=""):
    n = len(rows)
    net = sum(r["net"] for r in rows)
    cost = sum(r["cost"] for r in rows)
    tod = [r for r in rows if r["day"] == today]
    return {"line": name, "live": live, "note": note, "trades": n, "wins": sum(1 for r in rows if r["net"] > 0),
            "net_usd": round(net, 2), "net_pct": round(100 * net / cost, 2) if cost else None,
            "today_trades": len(tod), "today_net_usd": round(sum(r["net"] for r in tod), 2)}


def classify(t):
    sig = str(t.get("signal") or "")
    if "desk call" in sig:
        return "Desk calls (Claude + Grok apes)"
    if (t.get("strategy") or "pump") == "revival":
        return "Comebacks / revivals" if "comeback" in sig else "Revivals (old coins waking)"
    return "Solana memes (bot)"


def build(desk, engine_state=None):
    z = ZoneInfo(desk.cfg.get("timezone", "America/Chicago"))
    today = clock.now().astimezone(z).date()
    from .ops import scoreboard_since
    since = scoreboard_since(desk)
    cut = clock.parse(since) if since else None
    groups = {}
    for t in desk.db.trades("status='closed'", order="closed_at ASC", limit=20000):
        ca = clock.parse(t["closed_at"])
        if cut and ca < cut:
            continue
        groups.setdefault(classify(t), []).append({"net": float(t.get("pnl_usd") or 0), "cost": float(t.get("size_usd") or 0),
                                                   "day": ca.astimezone(z).date()})
    order = ["Solana memes (bot)", "Comebacks / revivals", "Revivals (old coins waking)", "Desk calls (Claude + Grok apes)"]
    lines = [_line(k, groups.get(k, []), today) for k in order if k in groups or k != "Revivals (old coins waking)"]
    if engine_state is None:
        try:
            from trader import api
            e = api.engine()
            engine_state = e.state if e is not None else {}
        except Exception:
            engine_state = {}
    evm, hl, cb = [], [], []
    for r in (engine_state or {}).get("closed") or []:
        ts = r.get("closed_at")
        if not ts or (cut and ts < cut.timestamp()):
            continue
        row = {"net": float(r.get("net_usd") or 0), "cost": float(r.get("cost_usd") or 0),
               "day": datetime.datetime.fromtimestamp(ts, z).date()}
        {"hl": hl, "cb": cb}.get(r.get("chain"), evm).append(row)
    lines.append(_line("Other chains spot (Base/BSC/ETH/Arb)", evm, today))
    lines.append(_line("Macro perps (Coinbase US)", cb, today))
    if hl:
        lines.append(_line("Hyperliquid (stopped: not tradable from US)", hl, today, live=False, note="history only"))
    return {"since": since, "lines": lines, "venues": VENUES}
