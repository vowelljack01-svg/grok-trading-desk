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
