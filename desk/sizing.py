"""Size governor (paper only): the last sizing step in RISK, after the tier / conviction / tuner size. It can only shrink.

Round 6 (Dec 8, $500 start): 17 trades of $40+ won once and lost $170; 42 gapped stops lost $298. Thin pools gap hardest:
over all closed trades, stop fills landed 12.4 pts past the stop on bonding curves (median 7.8), 8.8 pts at $10-15k
liquidity, 4.2 at $15-25k and 1.9 at $25-50k. So size follows pool depth and the round's drawdown:
  depth    x clamp(depth_usd / full_depth_usd, depth_min_mult, 1)   depth = reported liquidity (graduated) or 2 x the
           pump.fun curve's quote reserve (bonding curve); full size from $50k
  pool cap size <= max_pct_of_liq % of the depth  ($30 in a $12k pool, $100 needs $40k)
  drawdown x0.5 once the round is down > 20% of its start balance, x0.35 past -35% (applies to every tier)
The $5 minimum still holds (a shrink never drops a trade below it); a pool cap under the minimum skips the trade."""
from . import costs

DEFAULTS = {"enabled": True, "full_depth_usd": 50000.0, "depth_min_mult": 0.3, "max_pct_of_liq": 0.25,
            "dd_brakes": [[20.0, 0.5], [35.0, 0.35]]}


def cfg_of(cfg):
    return {**DEFAULTS, **(((cfg or {}).get("risk") or {}).get("governor") or {})}


def depth_usd(tok, desk=None, cfg=None):
    liq = float(tok.get("liq_usd") or 0)
    if tok.get("stage") != "bonding_curve" and liq > 0:
        return liq
    r = costs.quote_reserve_usd(tok, desk, cfg)
    return 2.0 * r if r else 0.0


def round_drawdown_pct(desk):
    """How far the current round is below its start balance (positive number, 0 when up)."""
    rounds, book = getattr(desk, "rounds", None), getattr(desk, "book", None)
    start = getattr(rounds, "start_balance", None) if rounds is not None else None
    if not start or book is None:
        return 0.0
    return max(0.0, (1 - book.equity() / float(start)) * 100)


def dd_mult(dd_pct, brakes):
    m = 1.0
    for lvl, mult in sorted(brakes or []):
        if dd_pct > lvl:
            m = min(m, float(mult))
    return m


def govern(tok, size, min_usd, desk=None, cfg=None, dd_pct=None):
    """Returns (size, note, skip_reason). size is never larger than the input."""
    c = cfg_of(cfg if cfg is not None else getattr(desk, "cfg", {}))
    if not c["enabled"] or not size:
        return size, None, None
    d = depth_usd(tok, desk, cfg)
    dm = max(c["depth_min_mult"], min(1.0, d / c["full_depth_usd"])) if d else c["depth_min_mult"]
    cap = d * c["max_pct_of_liq"] / 100 if d else None
    dd = round_drawdown_pct(desk) if dd_pct is None else dd_pct
    bm = dd_mult(dd, c["dd_brakes"])
    want = size * dm * bm
    if cap is not None:
        want = min(want, cap)
    note = f"governor: depth ${d:,.0f} x{dm:.2f}, pool cap ${cap:,.2f}" if cap is not None else f"governor: depth unknown x{dm:.2f}"
    note += f", round drawdown {dd:.0f}% x{bm:.2f}"
    if cap is not None and cap < min_usd:
        return None, note, f"pool too thin for the ${min_usd:g} minimum (cap ${cap:.2f} = {c['max_pct_of_liq']:g}% of ${d:,.0f} depth)"
    new = round(min(size, max(min_usd, want)), 2)
    return new, note + f" -> ${new:.2f} (from ${size:.2f})", None
