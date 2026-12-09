"""Pure strategy rules shared by the agents and the replay script (no I/O here)."""
import math


def kfmt(x):
    if x is None:
        return "-"
    return f"${x / 1e6:.1f}M" if abs(x) >= 1e6 else f"${x / 1e3:.1f}k" if abs(x) >= 1e3 else f"${x:.0f}"


def signal(tok, cfg):
    """Momentum signal. Returns (signal|None, reason_if_none)."""
    sc = cfg["scout"]
    c1h, c5 = tok.get("chg_1h"), tok.get("chg_5m")
    vol1h = tok.get("vol_1h") or 0
    if c1h is None or c5 is None:
        return None, "no price-change data"
    accel = (tok.get("vol_5m") or 0) / (vol1h / 12) if vol1h else 0.0
    b, s = tok.get("buys_1h") or 0, tok.get("sells_1h") or 0
    if vol1h < sc["min_vol_1h_usd"]:
        return None, f"volume too low ({kfmt(vol1h)}/1h)"
    if c1h < sc["min_chg_1h_pct"]:
        return None, f"not moving (1h {c1h:+.0f}%)"
    if c5 < sc["min_chg_5m_pct"]:
        return None, f"momentum fading (5m {c5:+.1f}%)"
    if accel < sc["min_vol_accel"]:
        return None, f"volume not accelerating ({accel:.1f}x)"
    strength = min(c1h, 100) / 10 + accel + (b / max(s, 1) - 1) * 2 + math.log10(max(vol1h, 1) / 1000)
    return {"strength": round(strength, 2), "accel": round(accel, 2), "chg_1h": c1h, "chg_5m": c5, "vol_1h": vol1h,
            "buys_1h": b, "sells_1h": s, "liq": tok.get("liq_usd"), "mcap": tok.get("mcap"),
            "text": f"1h {c1h:+.0f}%, 5m {c5:+.1f}%, vol accel {accel:.1f}x, buys/sells 1h {b}/{s}"}, None


def filters(tok, cfg, size_usd=None):
    """Stage-appropriate hard filters. Returns list of plain failure strings (empty = pass)."""
    st = tok.get("stage")
    c = cfg["filters"].get(st)
    if c is None:
        return [f"unknown stage {st}"]
    f = []
    if st not in cfg["strategy"]["trade_stages"]:
        f.append("bonding-curve coin (watch only)" if st == "bonding_curve" else f"{st} not traded")
    if not tok.get("price_usd"):
        f.append("no price")
    age = tok.get("pair_age_min")
    if age is None or age < c["min_pair_age_min"]:
        f.append(f"too new ({0 if age is None else age:.0f}m old)")
    m5 = (tok.get("buys_5m") or 0) + (tok.get("sells_5m") or 0)
    if m5 < c["min_txns_5m"]:
        f.append(f"stale price ({m5} trades/5m)")
    if (tok.get("mcap") or 0) < c["min_mcap_usd"]:
        f.append(f"mcap {kfmt(tok.get('mcap'))} < {kfmt(c['min_mcap_usd'])}")
    liq = tok.get("liq_usd") or 0
    if c.get("min_liquidity_usd") and liq < c["min_liquidity_usd"]:
        f.append(f"liquidity {kfmt(liq)} < {kfmt(c['min_liquidity_usd'])}")
    mult = c.get("min_liq_multiple_of_size") or 0
    if mult:
        size = size_usd if size_usd is not None else cfg["starting_balance_usd"] * cfg["risk"]["per_coin_cap_pct"] / 100
        if liq < size * mult:
            f.append(f"liquidity {kfmt(liq)} < {mult:.0f}x size")
    if (tok.get("vol_1h") or 0) < c["min_vol_1h_usd"]:
        f.append(f"volume {kfmt(tok.get('vol_1h'))}/1h < {kfmt(c['min_vol_1h_usd'])}")
    b, s = tok.get("buys_1h") or 0, tok.get("sells_1h") or 0
    if b + s < c["min_txns_1h"]:
        f.append(f"only {b + s} trades/1h")
    ratio = b / s if s else float("inf")
    if not c["buy_sell_ratio_min"] <= ratio <= c["buy_sell_ratio_max"]:
        f.append(f"buy/sell ratio {ratio:.2f} out of range")
    if (tok.get("chg_5m") or 0) > c["max_5m_pump_pct"]:
        f.append(f"chasing (5m {tok['chg_5m']:+.0f}% > {c['max_5m_pump_pct']}%)")
    if (tok.get("chg_1h") or 0) > c["max_1h_pump_pct"]:
        f.append(f"overextended (1h {tok['chg_1h']:+.0f}%)")
    return f


def update_marks(pos, mid, high_px=None):
    """Update high/low water and trail state from a fresh mid price (mutates pos). Returns True if trail just armed.
    high_px: the price the high may rise to (a confirmed high); defaults to mid."""
    pos["high_water"] = max(pos.get("high_water") or pos["entry_ref"], mid if high_px is None else min(mid, high_px))
    if mid > pos["entry_ref"]:
        pos["went_green"] = True
    pos["low_water"] = min(pos.get("low_water") or pos["entry_ref"], mid)
    apply_locks(pos)
    just = False
    if not pos.get("trail_armed") and pos["high_water"] >= pos["activation_price"]:
        pos["trail_armed"], just = True, True
    if pos.get("trail_armed"):
        pos["trail_stop"] = pos["high_water"] * (1 - pos["trail_pct"] / 100)
    return just


def parse_locks(v):
    """profit_locks: [[arm_pct, lock_pct], ...] (list or JSON text) -> sorted list of (arm, lock) floats."""
    if not v:
        return []
    if isinstance(v, str):
        try:
            import json
            v = json.loads(v)
        except ValueError:
            return []
    out = []
    for x in v or []:
        try:
            out.append((float(x[0]), float(x[1])))
        except (TypeError, ValueError, IndexError):
            pass
    return sorted(out)


def apply_locks(pos):
    """Profit lock (Dec 8, round 6: 5 of 7 top-tier holds that reached +30% gave it all back to the -15% stop, e.g. ALM
    +71% -> -7%, WAJ +61% -> -3%). Once the high water reaches +arm% above the entry reference, the stop ratchets up to
    +lock% (never down). Mutates pos["stop"] / pos["lock_level_pct"]. Returns True if a lock moved the stop."""
    locks = parse_locks(pos.get("profit_locks"))
    e = pos.get("entry_ref")
    if not locks or not e:
        return False
    g = ((pos.get("high_water") or e) / e - 1) * 100
    moved = False
    for arm, lock in locks:
        lvl = e * (1 + lock / 100)
        if g >= arm and lvl > (pos.get("stop") or 0):
            pos["stop"], pos["lock_level_pct"], moved = lvl, lock, True
    return moved


def check_exit(pos, mid, minutes_open, cfg, low=None, high_px=None):
    """Decide an exit. Returns (reason, raw_exit_price_before_slippage) or (None, None).

    Conservative gap-through fills: if the observed mid is already below the stop, we fill at the mid (worse than
    the stop), never at the stop. If only a candle low touched the stop while the mid is above it, we fill at the stop.
    The initial stop always stays as a safety net under an armed trail.
    high_px: confirmed-high cap for the high water (the scan path passes the previous mark, so one spiky print can't
    arm a trail or a lock; RUMORS Dec 9: +32% mark spike -> sold +0.4% on the next mark)."""
    update_marks(pos, mid, high_px)
    probe = min(mid, low) if low is not None else mid
    eff, kind = pos["stop"], "stop"
    if pos.get("trail_armed") and pos.get("trail_stop") and pos["trail_stop"] > eff:
        eff, kind = pos["trail_stop"], "trail"
    if probe <= eff:
        gapped = mid <= eff
        px = mid if gapped else eff
        stop_pct = (1 - pos["stop"] / pos["entry_ref"]) * 100 if pos.get("entry_ref") else cfg["strategy"]["stop_pct"]
        e_ = pos.get("entry_ref")
        lock_or_trail = kind == "trail" or (e_ and pos["stop"] >= e_ * 0.999 and pos.get("lock_level_pct") is not None)
        grace = float((cfg.get("strategy") or {}).get("lock_grace_min", 3.0) or 0)
        keep = float((cfg.get("strategy") or {}).get("lock_grace_keep_pct", 5.0) or 0)
        # #96: also hold a near-breakeven give-back in the grace window (BITCAT +17% -> sold +3% in 35 s, GME +17% ->
        # sold +1% in 10 s): a lock/trail only sells early if it still banks >= keep% over fill.
        if lock_or_trail and e_ and minutes_open < grace and px < e_ * (1 + keep / 100):
            # EARLY LOCK GUARD (Dec 8 4:19 PM CT, Jack: "You're still buying and instantly selling stuff"). In the first
            # minutes a one-tick spike raises the high, arms a lock/trail, and the next tick "locks" a LOSS: BUCK +20% ->
            # sold after 1 s, Clownflare +17% -> -9.8% in 52 s, SATINU +12% -> -5.4% in 62 s. A profit protector that would
            # sell below our fill is not protecting a profit: early on, only the real stop closes a red trade.
            hard = pos.get("stop0") or e_ * (1 - float(cfg["strategy"]["stop_pct"]) / 100)
            if probe > hard:
                return None, None
            gapped = mid <= hard
            return (f"stop loss (-{(1 - hard / e_) * 100:.0f}%)" + (" - gapped through, filled at market" if gapped else ""),
                    mid if gapped else hard)
        if kind == "trail":
            label = f"trailing stop ({pos['trail_pct']:.0f}% off high)"
        elif pos.get("entry_ref") and pos["stop"] >= pos["entry_ref"] * 0.999 and pos.get("lock_level_pct") is not None:
            label = f"profit lock (stop raised to {pos['lock_level_pct']:+.0f}% after the run)"
        else:
            label = f"stop loss (-{stop_pct:.0f}%)"
        return label + (" - gapped through, filled at market" if gapped else ""), px
    tsm = pos.get("time_stop_minutes") or cfg["strategy"]["time_stop_minutes"]   # per-trade (revival strategy) or global
    if not pos.get("trail_armed") and minutes_open >= tsm:
        return f"time stop ({tsm:.0f}m, trail never armed)", mid
    ng = pos.get("no_green_minutes")   # exit-variant: early "no follow-through" exit
    if ng and not pos.get("trail_armed") and not pos.get("went_green") and minutes_open >= ng:
        return f"no follow-through (not green within {ng:.0f}m)", mid
    return None, None


def excursions(pos):
    e = pos["entry_ref"]
    hw, lw = max(pos.get("high_water") or e, e), min(pos.get("low_water") or e, e)
    return round((hw - e) / e * 100, 2), round((e - lw) / e * 100, 2)
