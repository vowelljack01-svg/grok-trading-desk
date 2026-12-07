"""Exit-rule variants and path replay (paper only).

A variant overrides a few exit settings relative to the baseline (config strategy: stop 12%, trail arms at +30%,
10% trail, 45-min time stop):
  stop_pct          initial stop distance
  activation_pct    gain at which the trailing stop arms
  trail_pct         trailing distance off the high
  time_stop_minutes time stop while the trail never armed
  no_green_minutes  early "no follow-through" exit: if the price has not been above the entry reference by this
                    many minutes, exit at the current mid
Replay walks a recorded price path (price_path rows) with the same conservative rules as the live exit check:
gap-through fills at the worse observed mid, candle lows that touch a stop fill at the stop. Costs (slippage, fees)
are the ones recorded on the trade. If no rule fires on the recorded path, the trade's actual exit is used.
"""

BASELINE = "baseline"

# Small bounded set per coin type. Keys are stable ids used in tuner state, audit log and trade tags.
VARIANTS = {
    BASELINE: {},
    "stop8": {"stop_pct": 8},
    "arm15": {"activation_pct": 15},
    "arm20": {"activation_pct": 20},
    "nogreen3": {"no_green_minutes": 3},
    "nogreen5": {"no_green_minutes": 5},
    "nogreen10": {"no_green_minutes": 10},
    "stop8_arm20": {"stop_pct": 8, "activation_pct": 20},
}


def variant_params(name, strategy_cfg):
    s = strategy_cfg
    p = {"stop_pct": s["stop_pct"], "activation_pct": s["activation_pct"], "trail_pct": s["trail_pct"],
         "time_stop_minutes": s["time_stop_minutes"], "no_green_minutes": None}
    p.update(VARIANTS.get(name or BASELINE, {}))
    return p


def describe(name):
    v = VARIANTS.get(name or BASELINE, {})
    if not v:
        return "baseline exits"
    bits = []
    if "stop_pct" in v:
        bits.append(f"stop {v['stop_pct']}%")
    if "activation_pct" in v:
        bits.append(f"trail arms at +{v['activation_pct']}%")
    if "no_green_minutes" in v:
        bits.append(f"exit if not green within {v['no_green_minutes']}m")
    return ", ".join(bits)


def net_pnl_pct(trade, raw_exit):
    """Net % return for an exit at raw mid `raw_exit`, using the trade's entry fill and cost settings."""
    fill_in = trade["fill_price"]
    slip, fee = (trade.get("slippage_pct") or 0) / 100, (trade.get("fee_pct") or 0) / 100
    out = raw_exit * (1 - slip) * (1 - fee)
    cost_in = fill_in * (1 + fee)
    return (out / cost_in - 1) * 100


def replay(trade, path, params):
    """Simulate one exit variant on a recorded path. Returns dict(pnl_pct, reason, t_min, complete)."""
    e = trade["entry_ref"]
    stop = e * (1 - params["stop_pct"] / 100)
    act = e * (1 + params["activation_pct"] / 100)
    hw, armed, trail_stop, green = e, False, None, False
    for p in path:
        mid, t = p["mid"], p["t_min"] or 0.0
        if mid is None:
            continue
        if p.get("event") == "close":
            break   # the actual exit happened here; don't look past it
        low = p.get("low")
        hw = max(hw, mid)
        if mid > e:
            green = True
        if not armed and hw >= act:
            armed = True
        if armed:
            trail_stop = hw * (1 - params["trail_pct"] / 100)
        eff, kind = stop, "stop"
        if armed and trail_stop and trail_stop > eff:
            eff, kind = trail_stop, "trail"
        probe = min(mid, low) if low is not None else mid
        if probe <= eff:
            px = mid if mid <= eff else eff
            return {"pnl_pct": net_pnl_pct(trade, px), "reason": kind, "t_min": t, "complete": True}
        ng = params.get("no_green_minutes")
        if ng and not green and not armed and t >= ng:
            return {"pnl_pct": net_pnl_pct(trade, mid), "reason": "no_green", "t_min": t, "complete": True}
        if not armed and t >= params["time_stop_minutes"]:
            return {"pnl_pct": net_pnl_pct(trade, mid), "reason": "time", "t_min": t, "complete": True}
    return {"pnl_pct": trade.get("pnl_pct") or 0.0, "reason": "actual", "t_min": trade.get("hold_minutes"), "complete": False}
