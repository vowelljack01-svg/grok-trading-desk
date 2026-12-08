"""Gronkbot chat commands for the engine. Backup only: the bot trades by itself; Jack's control is /live.

/live            show the switch      /live on | /live off
/engine          wallet, open positions, results by chain
/ebuy <chain> <token> <usd> [tp=20 sl=12 trail=15]
/esell <chain> <token> [pct]
"""
import html

from . import api, live

CMDS = ("/live", "/engine", "/ebuy", "/esell")


def _kv(parts):
    out = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            try:
                out[k.lower()] = float(v)
            except ValueError:
                pass
    return out


def handle(cmd, arg, store):
    a = arg.split()
    if cmd == "/live":
        if not a:
            on = live.is_live(store)
            return f"<b>Live: {'ON' if on else 'OFF'}</b> ({'real money' if on else 'paper'})\n/live on – go live\n/live off – back to paper"
        return html.escape(live.set_live(store, a[0].lower() in ("on", "1", "yes")))
    if cmd == "/engine":
        s = api.status()
        if s.get("ok") is False:
            return html.escape(s["error"])
        lines = [f"<b>Engine ({s['mode']})</b> {' '.join(s['chains'])}",
                 f"Wallet ${s['equity_usd']:.2f} ({s['pnl_usd']:+.2f}) cash ${s['cash_usd']:.2f}",
                 f"Closed {s['closed']} trades, {s['wins']} green, net ${s['closed_net_usd']:+.2f}"]
        for c, b in s["by_chain"].items():
            lines.append(f"  {c}: {b['trades']} trades ${b['net_usd']:+.2f}")
        for p in s["positions"][:10]:
            lines.append(f"• {html.escape(p['symbol'])} ({p['chain']}) ${p['value_usd']:.2f} {p['pnl_pct']:+.1f}%")
        if s["orders"]:
            lines.append(f"{s['orders']} resting orders")
        return "\n".join(lines)
    if cmd == "/ebuy":
        if len(a) < 3:
            return "Usage: /ebuy &lt;chain&gt; &lt;token&gt; &lt;usd&gt; [tp=20 sl=12 trail=15]"
        kv = _kv(a[3:])
        exits = {"tp": [[kv["tp"], 0.5]] if "tp" in kv else [], "sl_pct": kv.get("sl"), "trail_pct": kv.get("trail")}
        try:
            usd = float(a[2])
        except ValueError:
            return "usd must be a number"
        r = api.submit({"side": "buy", "chain": a[0].lower(), "token": a[1], "size_usd": usd, "exits": exits, "source": "manual"})
    elif cmd == "/esell":
        if len(a) < 2:
            return "Usage: /esell &lt;chain&gt; &lt;token&gt; [pct]"
        try:
            pct = float(a[2]) if len(a) > 2 else 100.0
        except ValueError:
            return "pct must be a number"
        r = api.submit({"side": "sell", "chain": a[0].lower(), "token": a[1], "pct": pct, "source": "manual"})
    else:
        return None
    if not r.get("ok"):
        return f"Not done: {html.escape(str(r.get('error')))}"
    return f"Paper {r['side']} ${r['usd']:.2f} @ ${r['fill_usd']:.8g} (impact {r['impact_pct']:.1f}%)"
