"""Fixed per-transaction costs for paper fills (owner, Dec 7: "these two dollar minimums are killing me... because of the fees").

The percentage costs (stage slippage_pct + fee_pct per side) already model price impact and the pump.fun / PumpSwap / bot fee.
What they missed is the flat cost every Solana swap pays regardless of size:
  base signature fee  0.000005 SOL
  priority fee        ~0.0005 SOL   (what trading bots default to so a memecoin swap lands in a busy block)
  Jito tip / bribe    ~0.0005 SOL
  -> fixed_fee_sol_per_tx = 0.001 SOL per buy, per partial sell and per final sell.
The token-account rent (~0.00204 SOL) is refundable when the account is closed on the final sell, so it is not charged.
USD value uses the live SOL/USD the smart-money stream estimates (sanity bounded), else sol_usd_fallback.
At SOL ~$66 that is ~$0.066 per transaction: a $2 trade lost ~6.6% of size to fixed fees round trip, a $5 trade ~2.7%,
a $10 trade ~1.3%, a $20 trade ~0.7% -- on top of the ~5% (graduated) / ~8% (curve) percentage costs."""

DEFAULTS = {"fixed_fee_sol_per_tx": 0.001, "sol_usd_fallback": 150.0}


def cfg_of(cfg):
    return {**DEFAULTS, **((cfg or {}).get("costs") or {})}


def sol_usd(desk, cfg=None):
    sm = getattr(desk, "smart", None)
    v = getattr(sm, "sol_usd", None) if sm is not None else None
    if v and 20 < float(v) < 2000:
        return float(v)
    return float(cfg_of(cfg if cfg is not None else getattr(desk, "cfg", {}))["sol_usd_fallback"])


def fixed_fee_usd(desk, cfg=None):
    """Flat USD cost of one swap transaction right now."""
    c = cfg_of(cfg if cfg is not None else getattr(desk, "cfg", {}))
    return round(float(c["fixed_fee_sol_per_tx"]) * sol_usd(desk, cfg), 6)


def table(desk, sizes=(2, 5, 10, 15, 20)):
    f = fixed_fee_usd(desk)
    return {"fixed_fee_usd_per_tx": f, "sol_usd": round(sol_usd(desk), 2), "fixed_fee_sol_per_tx": cfg_of(getattr(desk, "cfg", {}))["fixed_fee_sol_per_tx"],
            "round_trip_fixed_pct_of_size": {f"${s}": round(2 * f / s * 100, 2) for s in sizes}}


# ---------------------------------------------------------------- price impact vs pool depth
IMPACT_DEFAULTS = {"impact_enabled": True, "curve_virtual_sol_k": 32.0, "max_impact_pct": 25.0}


def quote_reserve_usd(tok, desk=None, cfg=None):
    """USD depth on the quote (SOL) side of the pool a buy walks into.
    Graduated (PumpSwap / Raydium): constant-product pool, quote side ~ half the reported liquidity.
    Bonding curve: pump.fun's virtual reserves (30 SOL x 1.073B tokens, k ~ 3.2e10) give quote reserve
    vSOL = sqrt(32 x mcap_in_SOL), i.e. R_usd = sqrt(32 x mcap_usd x SOL_usd)  (~$3.2k at a $5k mcap, ~$10k at $50k)."""
    c = {**IMPACT_DEFAULTS, **cfg_of(cfg if cfg is not None else getattr(desk, "cfg", {}))}
    liq = float(tok.get("liq_usd") or 0)
    if tok.get("stage") == "bonding_curve" or liq <= 0:
        mcap = float(tok.get("mcap") or 0)
        if mcap <= 0:
            return None
        return (c["curve_virtual_sol_k"] * mcap * sol_usd(desk, cfg)) ** 0.5
    return liq / 2.0


def impact_pct(tok, size_usd, desk=None, cfg=None):
    """Average price impact (%) of a market buy of size_usd (and, symmetrically, of selling it back): for x*y=k the average
    fill is ~ size/R above the pre-trade price. Added on top of the stage's flat slippage_pct, per side."""
    c = {**IMPACT_DEFAULTS, **cfg_of(cfg if cfg is not None else getattr(desk, "cfg", {}))}
    if not c["impact_enabled"] or not size_usd:
        return 0.0
    r = quote_reserve_usd(tok, desk, cfg)
    if not r:
        return 0.0
    return round(min(c["max_impact_pct"], float(size_usd) / r * 100), 3)
