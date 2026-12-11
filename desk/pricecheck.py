"""ONE PRICE CHECK FOR EVERY BOOKED TRADE (Jack Dec 11 7:50 AM CT: "Why do we keep having all these bugs ... You keep having
price problems ... It's like we're refixing the same stuff every day").

Every fake win or loss so far came from ONE price source being believed on its own:
  - 'call'    Dec 10 19:26Z  +2056% in 6 s     stream px 21x the quote (PumpSwap pair quoted in PUMP, read as SOL)
  - BITPE     Dec 11 01:49Z  +168.75%          stream px 2.96x the quote on a $1M coin; the agreed high was +4.4%
  - AU79      Dec 11 05:10Z  -97.5%            3,622 SOL 'sold' from a $493k pool (more than the pool holds)
  - Jimothy   Dec 11 07:53Z  -66.6%            a 0.35x quote from another pool; the stream sat flat at entry
  - Dec 10 21:57Z-Dec 11 09:24Z live-tick takes ~$40 overstated (SOL/USD swap estimate ran 5-19% high)

Each got its own patch in the mark loop. This module is the backstop that does not care WHICH source lied:
  guard_exit()  - before a sell is booked: never book above the high both sources agreed on (graduated coins), and
                  never book a crash on a graduated coin while the live pool still trades near entry.
  audit_close() - after a close is built: flags rows that can't be real; aitrader quarantines them at once (voided,
                  pnl 0, AI_CLOSE_QUARANTINE), and the sweep re-checks the book every status tick.
Checked on 174 real closes Dec 10 14:00Z-Dec 11 13:50Z: flags exactly the 4 known fakes and nothing else.
"""

EXIT_OVER_HIGH_PTS = 10.0    # booked exit may sit at most this many points above the agreed high (mfe)
GRAD_JUMP_PCT = 200.0        # a graduated pool can't 3x inside 2 minutes without the tape showing it
GRAD_JUMP_S = 120.0
CRASH_PCT = -50.0            # graduated exit at -50% or worse ...
TAPE_OK_PCT = -25.0          # ... while the last 30 s tape row (taken within 90 s of the close) still reads above -25%


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def audit_close(r):
    """Reasons a closed trade row is impossible (empty list = looks real)."""
    e, x = _f(r.get("entry_px")), _f(r.get("exit_px"))
    size, pnl = _f(r.get("size_usd")), _f(r.get("pnl_usd"))
    if e <= 0 or x <= 0:
        # UNAUDITABLE, NOT FAKE (Dec 11 13:57Z: ~250 real Dec 9-10 closes written before entry_px/exit_px existed were
        # quarantined, ~+$106 dropped from history). No price fields = only the $ sanity check applies.
        return ["pnl_impossible"] if size > 0 and (pnl < -size - 0.05 or pnl > 20 * size) else []
    out = []
    mv = (x / e - 1) * 100
    mfe = _f(r.get("mfe_pct") if r.get("mfe_pct") is not None else r.get("high_pct"))
    held_s = _f(r.get("held_min")) * 60
    grad = r.get("stage") == "graduated"
    if mv > 20 and mv > mfe + EXIT_OVER_HIGH_PTS:
        out.append("exit_above_high")          # BITPE: sold at +182% when both sources never agreed on more than +4.4%
    if grad and mv >= GRAD_JUMP_PCT and held_s < GRAD_JUMP_S:
        out.append("graduated_jump")           # 'call': +2056% in 6 s on a $13k pool
    t30 = r.get("tape30") or []
    try:
        last = t30[-1]
        tape_recent = _f(last[0]) >= held_s - 90
        tape_pct = _f(last[1])
    except (IndexError, TypeError):
        tape_recent, tape_pct = False, None
    if grad and mv <= CRASH_PCT and tape_recent and tape_pct is not None and tape_pct > TAPE_OK_PCT:
        out.append("tape_disagrees")           # AU79 / Jimothy: booked a crash while the pool traded near entry
    if size > 0 and (pnl < -size - 0.05 or pnl > 20 * size):
        out.append("pnl_impossible")           # lost more than the stake, or a 20x on a paper flip
    return out


def guard_exit(p, px, reason, live=None, live_swaps_60s=0):
    """The price a sell may be booked at. Returns (px, note or None).

    - Graduated coins: never above the agreed high x 1.10 (the high only moves where stream and quote agree, so a sale
      above it means one source said so alone). Curve coins are exempt: the quote really lags curve prints.
    - Graduated coins: a crash print (<= half of entry) while a fresh stream price with 2+ swaps in the last 60 s still sits
      at >= 0.8x entry books at the stream price. A pulled pool has no swaps, so a real rug still books the crash.
    - Dead coins / pulled pools ('price data gone', 'dead coin') are never touched."""
    try:
        e = float(p["entry_px"])
        px = float(px)
    except (KeyError, TypeError, ValueError):
        return px, None
    if e <= 0 or px <= 0 or "price data gone" in reason or "dead coin" in reason:
        return px, None
    if p.get("stage0") != "graduated":
        return px, None
    hi = _f(p.get("high")) or e
    cap = max(hi, e) * (1 + EXIT_OVER_HIGH_PTS / 100)
    if px > cap:
        return cap, f"exit {px / e:.2f}x capped at the agreed high {cap / e:.2f}x"
    if px <= e * 0.5 and live and float(live) >= e * 0.8 and int(live_swaps_60s or 0) >= 2:
        return float(live), f"crash print {px / e:.2f}x while the pool trades at {float(live) / e:.2f}x"
    return px, None
