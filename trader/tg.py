"""Gronkbot chat commands for the engine. Backup only: the bot trades by itself; Jack's control is /live.

/live            show the switch      /live on | /live off
/engine          wallet, open positions, results by chain
/ebuy <chain> <token> <usd> [tp=20 sl=12 trail=15]
/esell <chain> <token> [pct]
/elong <coin> <margin usd> [lev=5 tp=3 sl=2 trail=1.5]    Coinbase US perps (BTC, ETH, SOL, XRP, DOGE ...)
/eshort <coin> <margin usd> [lev=5 ...]
/eclose <coin> [pct]
/ewatch <0x wallet> [copy=20 lev=10 name=whale]   track a Hyperliquid wallet (copy=$ margin per position mirrors it)
/eunwatch <0x wallet>     /ewallets
"""
import html

from . import api, live

PERP_VENUE = "cb"   # Coinbase US perpetual-style futures (Hyperliquid is US-blocked: data only)

CMDS = ("/live", "/engine", "/ebuy", "/esell", "/elong", "/eshort", "/eclose", "/ewatch", "/eunwatch", "/ewallets")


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


def _coin(x):
    """BTC -> BTC, xyz:tsla -> xyz:TSLA (HIP-3 dex prefix stays lower case)."""
    return f"{x.split(':', 1)[0].lower()}:{x.split(':', 1)[1].upper()}" if ":" in x else x.upper()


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
        for p in s.get("perps") or []:
            lines.append(f"• {html.escape(p['coin'])} {p['side']} {p['lev']:.0f}x ${p['notional']:,.0f} {p['roe_pct']:+.1f}% (liq {p['liq']:.6g})")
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
    elif cmd in ("/elong", "/eshort"):
        if len(a) < 2:
            return f"Usage: {cmd} &lt;coin&gt; &lt;margin usd&gt; [lev=5 tp=3 sl=2 trail=1.5]"
        kv = _kv(a[2:])
        try:
            usd = float(a[1])
        except ValueError:
            return "margin must be a number"
        exits = {"tp": [[kv["tp"], 0.5]] if "tp" in kv else [], "sl_pct": kv.get("sl"), "trail_pct": kv.get("trail")}
        r = api.submit({"side": "buy" if cmd == "/elong" else "sell", "chain": PERP_VENUE, "token": _coin(a[0]), "size_usd": usd,
                        "lev": kv.get("lev", 3), "exits": exits, "source": "manual"})
        if r.get("ok"):
            return (f"Paper {r['side']} {html.escape(r['token'])} ${r['notional']:,.0f} at {r['lev']:.0f}x @ {r['fill_usd']:.6g}"
                    f" (liq {r['liq']:.6g}, fee ${r['gas_usd']:.2f})")
    elif cmd == "/eclose":
        if not a:
            return "Usage: /eclose &lt;coin&gt; [pct]"
        try:
            pct = float(a[1]) if len(a) > 1 else 100.0
        except ValueError:
            return "pct must be a number"
        r = api.submit({"side": "sell", "chain": PERP_VENUE, "token": _coin(a[0]), "reduce": True, "pct": pct, "source": "manual"})
        if r.get("ok"):
            return f"Paper close {html.escape(r['token'])} @ {r['fill_usd']:.6g}, P&amp;L ${r['pnl_usd']:+.2f}"
    elif cmd == "/ewatch":
        if not a:
            return "Usage: /ewatch &lt;0x wallet&gt; [copy=20 lev=10 name=whale]"
        kv = _kv(a[1:])
        name = next((p.split("=", 1)[1] for p in a[1:] if p.lower().startswith("name=")), "")
        r = api.watch(a[0], name, kv.get("copy", 0), kv.get("lev", 10))
        if r.get("ok"):
            return (f"Watching {html.escape(r['wallet'][:8])}… "
                    + (f"and copying on paper with ${r['copy_usd']:.0f} per position" if r["copy_usd"] else "(alerts only)"))
    elif cmd == "/eunwatch":
        return "Stopped watching." if a and api.unwatch(a[0]) else "Not watching that wallet."
    elif cmd == "/ewallets":
        eng = api.engine()
        ws = (eng.copier.wallets if eng is not None and eng.copier is not None else {})
        if not ws:
            return "No wallets watched. /ewatch &lt;0x wallet&gt;"
        return "\n".join(f"• {html.escape(w['label'])}: {len(w.get('pos') or {})} open, {w['events']} moves, "
                         f"{'copy $%.0f' % w['copy_usd'] if w.get('copy_usd') else 'alerts'}" for w in ws.values())
    else:
        return None
    if not r.get("ok"):
        return f"Not done: {html.escape(str(r.get('error')))}"
    return f"Paper {r['side']} ${r['usd']:.2f} @ ${r['fill_usd']:.8g} (impact {r['impact_pct']:.1f}%)"
