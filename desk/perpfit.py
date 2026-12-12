"""PERPS FIT (Jack Dec 12 6:45 PM CT: "Can we dial in the brain on the perps too").

One-time in-bot backtest of the Coinbase US perps brain (desk/cbbreakout.py) on Coinbase's own perp candles, so every
change to the perps brain is judged on the market it trades. Pulls 15-minute candles for every tradable US perp (the
same universe rule as the live bot), builds 1h and 4h bars from them, and replays a grid of entry setups x filters x
exit plans:

  entries  break4   close past the 4-bar 1h range with volume >= 1.5x (the live break1h)
           donch24  close past the 24-bar (1 day) 1h high/low
           donch48  close past the 48-bar (2 day) 1h high/low
           pullback 1h EMA20/50 trend, dip to the EMA20, close back past the prior bar (the live pullback1h)
  filters  t1h      side agrees with the 1h EMA20/50 trend (live rule)
           any      no trend filter
           mtf      side agrees with the 1h AND the 4h EMA20/50 trend
           mtfbtc   mtf, and alts only trade the way BTC's 4h trend points
  exits    cur      live plan (break: stop at range middle, pullback: 1.5 ATR; trail 2 ATR armed at +2 ATR; 12 h)
           t1       stop 1.5 ATR, trail 2 ATR armed at +1 ATR, 24 h
           tp2      stop 1.5 ATR, take +3 ATR, 24 h
           wide     stop 2 ATR, trail 3 ATR armed at +2 ATR, 72 h
           be       stop 1.5 ATR, stop to break-even at +1.5 ATR, trail 2.5 ATR armed at +3 ATR, 48 h
           quick    stop 1 ATR, take +1.5 ATR, 12 h
Every stop is capped like live (<= 4% and < 60% of the liquidation distance). Fills: next 15m open after the signal
hour, taker fee 0.05% + slippage (0.02% BTC/ETH, 0.04% alts) each side, funding at each coin's current hourly rate for
the hours held (longs pay a positive rate). Size like live: $60 margin (or one whole contract), 10x BTC/ETH, 5x alts.
Exits walk 15m bars; within a bar the stop is checked before the favourable move (conservative).

Each variant is graded in net $ on two halves by time (H1/H2) and four quarters. Logs PERPFIT_START, PERPFIT_DATA,
PERPFIT_ROW (one per variant), PERPFIT_TOP, PERPFIT_DONE. Runs once per FLAG on a background thread.
"""
import json
import logging
import threading
import time
import urllib.parse

log = logging.getLogger("desk.perpfit")

FLAG = "perpfit_dec12_v5"   # v5: daily trend lookbacks/blend/holds, BTC + strength filters, vol sizing, 1-day reversal, all markets
# v4c   # v4c: 429s no longer cut a coin's history short
# v4b   # v4b: drawdown in close order (ChatGPT #8 review)
# v4   # v4: fades + daily momentum on 240 days (v3b: breakouts red in H1 everywhere)
# v3b   # v3: 240 days, every liquid perp, regime/time/size breakdown of the live set
# v2   # v2: neighbours of the wide exit, real Coinbase leverage caps, break4+donch24 combined
BASE = "https://api.coinbase.com/api/v3/brokerage"
DAYS = 240
FEE = 0.0005
SLIP_MAJOR, SLIP_ALT = 0.0002, 0.0004
MARGIN, LEV_MAJOR, LEV_ALT, MAX_MARGIN = 60.0, 10.0, 5.0, 1000.0   # v5: all markets, tag fits
VOL_USD = 12.0   # study every liquid coin; tag fits = one contract <= $120
RISK_USD = 6.0
MAJORS = ("BTC", "ETH")

EXITS = {
    "cur":   {"sl_atr": None, "trail_atr": 2.0, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 12},
    "t1":    {"sl_atr": 1.5, "trail_atr": 2.0, "arm_atr": 1.0, "tp_atr": None, "be_atr": None, "hours": 24},
    "tp2":   {"sl_atr": 1.5, "trail_atr": None, "arm_atr": None, "tp_atr": 3.0, "be_atr": None, "hours": 24},
    "wide":  {"sl_atr": 2.0, "trail_atr": 3.0, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 72},
    "be":    {"sl_atr": 1.5, "trail_atr": 2.5, "arm_atr": 3.0, "tp_atr": None, "be_atr": 1.5, "hours": 48},
    "quick": {"sl_atr": 1.0, "trail_atr": None, "arm_atr": None, "tp_atr": 1.5, "be_atr": None, "hours": 12},
    # v2 neighbours of "wide": a real edge holds when each knob moves a notch
    "w_t25": {"sl_atr": 2.0, "trail_atr": 2.5, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 72},
    "w_t4":  {"sl_atr": 2.0, "trail_atr": 4.0, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 72},
    "w_a1":  {"sl_atr": 2.0, "trail_atr": 3.0, "arm_atr": 1.0, "tp_atr": None, "be_atr": None, "hours": 72},
    "w_a3":  {"sl_atr": 2.0, "trail_atr": 3.0, "arm_atr": 3.0, "tp_atr": None, "be_atr": None, "hours": 72},
    "w_s15": {"sl_atr": 1.5, "trail_atr": 3.0, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 72},
    "w_s25": {"sl_atr": 2.5, "trail_atr": 3.0, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 72},
    "w_48h": {"sl_atr": 2.0, "trail_atr": 3.0, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 48},
    "mr":    {"sl_atr": 1.5, "trail_atr": None, "arm_atr": None, "tp_atr": 1.5, "be_atr": None, "hours": 12},
    "mr2":   {"sl_atr": 2.0, "trail_atr": None, "arm_atr": None, "tp_atr": 1.0, "be_atr": None, "hours": 8},
    "mr3":   {"sl_atr": 1.5, "trail_atr": None, "arm_atr": None, "tp_atr": 2.5, "be_atr": None, "hours": 24},
    "day":   {"sl_atr": 10.0, "trail_atr": None, "arm_atr": None, "tp_atr": None, "be_atr": None, "hours": 24},
    "day3":  {"sl_atr": 10.0, "trail_atr": None, "arm_atr": None, "tp_atr": None, "be_atr": None, "hours": 72},
    "day5":  {"sl_atr": 10.0, "trail_atr": None, "arm_atr": None, "tp_atr": None, "be_atr": None, "hours": 120},
    "day10": {"sl_atr": 10.0, "trail_atr": None, "arm_atr": None, "tp_atr": None, "be_atr": None, "hours": 240},
    "w_120": {"sl_atr": 2.0, "trail_atr": 3.0, "arm_atr": 2.0, "tp_atr": None, "be_atr": None, "hours": 120},
}
ENTRIES = ("tsm10", "tsm20", "tsm40", "tsm60", "tsmE", "tsmS20", "rev1")
FILTERS = ("any", "btc20")
RUN_EXITS = ("day", "day3", "day5", "day10")


# ---------------------------------------------------------------- bars + indicators
def agg(bars, sec):
    """15m bars [start, o, h, l, c, v] -> complete bars of `sec` seconds aligned to the epoch."""
    out, cur, n_need = [], None, sec // 900
    for b in bars:
        k = b[0] - b[0] % sec
        if cur is None or cur[0] != k:
            if cur is not None and cur[6] == n_need:
                out.append(cur[:6])
            cur = [k, b[1], b[2], b[3], b[4], b[5], 1]
        else:
            cur[2] = max(cur[2], b[2]); cur[3] = min(cur[3], b[3]); cur[4] = b[4]; cur[5] += b[5]; cur[6] += 1
    if cur is not None and cur[6] == n_need:
        out.append(cur[:6])
    return out


def ema_series(xs, n):
    k, out, e = 2 / (n + 1), [], None
    for x in xs:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def atr_series(bars, n=14):
    out, trs = [], []
    for i, b in enumerate(bars):
        pc = bars[i - 1][4] if i else b[4]
        trs.append(max(b[2] - b[3], abs(b[2] - pc), abs(b[3] - pc)))
        w = trs[-n:]
        out.append(sum(w) / len(w))
    return out


def trend_at(h4, e20, e50, t):
    """4h trend (+1/-1/0) from the last 4h bar CLOSED at or before time t."""
    lo, hi = 0, len(h4) - 1
    j = -1
    while lo <= hi:
        mid = (lo + hi) // 2
        if h4[mid][0] + 14400 <= t:
            j, lo = mid, mid + 1
        else:
            hi = mid - 1
    if j < 50:
        return 0
    return 1 if e20[j] > e50[j] else -1


# ---------------------------------------------------------------- signals
def signals(h1, entry, ctx):
    """[(i, side(+1/-1), stop_dist_price or None)] on closed 1h bar i."""
    closes = [b[4] for b in h1]
    e20, e50 = ctx["e20"], ctx["e50"]
    out = []
    for i in range(60, len(h1)):
        b, c = h1[i], h1[i][4]
        side, stop = 0, None
        if entry.startswith("break4"):
            vm = {"break4": 1.5, "break4v12": 1.2, "break4v2": 2.0, "break4v0": 0.0}[entry]
            rng = h1[i - 4:i]
            hi, lo = max(x[2] for x in rng), min(x[3] for x in rng)
            vols = [x[5] for x in h1[i - 20:i]]
            avg = sum(vols) / len(vols)
            if avg and b[5] >= vm * avg:
                if c > hi:
                    side = 1
                elif c < lo:
                    side = -1
            stop = abs(c - (hi + lo) / 2)
        elif entry in ("donch12", "donch24", "donch48"):
            n = int(entry[5:])
            rng = h1[i - n:i]
            hi, lo = max(x[2] for x in rng), min(x[3] for x in rng)
            # a fresh break only (the bar before was still inside), so a trend doesn't fire every hour
            if c > hi and h1[i - 1][4] <= hi:
                side = 1
            elif c < lo and h1[i - 1][4] >= lo:
                side = -1
            stop = abs(c - (hi + lo) / 2)
        elif entry == "fade4":
            # breakout FADE: a 4-bar range break on 1.5x volume, traded the other way (breaks failed in v3)
            rng = h1[i - 4:i]
            hi, lo = max(x[2] for x in rng), min(x[3] for x in rng)
            vols = [x[5] for x in h1[i - 20:i]]
            avg = sum(vols) / len(vols)
            if avg and b[5] >= 1.5 * avg:
                side = -1 if c > hi else (1 if c < lo else 0)
            stop = ctx["atr"][i]
        elif entry in ("stretch", "stretch_rng", "stretch3"):
            # STRETCH FADE: close k ATR away from the 1h EMA20 -> bet on the snap back
            a = ctx["atr"][i]
            k = 3.0 if entry == "stretch3" else 2.5
            if a and abs(c - e20[i]) >= k * a:
                side = -1 if c > e20[i] else 1
                if entry == "stretch_rng" and abs(e20[i] - e50[i]) >= 0.5 * a:
                    side = 0
            stop = a
        elif entry.startswith("tsm") or entry == "rev1":
            # v5 DAILY family, evaluated only at the UTC day close
            if (b[0] + 3600) % 86400 != 0 or i < 24 * 61:
                continue
            rets = [h1[i - 24 * k][4] / h1[i - 24 * (k + 1)][4] - 1 for k in range(20)]
            m_ = sum(rets) / 20
            dvol = (sum((r - m_) ** 2 for r in rets) / 19) ** 0.5 or 1e-9
            ctx.setdefault("dvol", {})[i] = dvol
            sgn = lambda n: 1 if c > h1[i - 24 * n][4] else -1   # noqa: E731
            if entry == "rev1":
                r1 = rets[0]
                if abs(r1) >= 2 * dvol:
                    side = -1 if r1 > 0 else 1
            elif entry == "tsmE":
                s3 = [sgn(10), sgn(20), sgn(60)]
                if abs(sum(s3)) == 3:
                    side = s3[0]
            elif entry == "tsmS20":
                r20 = c / h1[i - 480][4] - 1
                if abs(r20) >= 0.5 * dvol * 20 ** 0.5:
                    side = 1 if r20 > 0 else -1
            else:
                side = sgn(int(entry[3:]))
            stop = None
        elif entry in ("tsmom20", "tsmom5"):
            # DAILY MOMENTUM: at each UTC day close, hold the direction of the last N days' return for a day
            n = 480 if entry == "tsmom20" else 120
            if (b[0] + 3600) % 86400 == 0 and i >= n:
                side = 1 if c > h1[i - n][4] else -1
            stop = None
        elif entry == "pullback":
            a = ctx["atr"][i]
            touch = 0.3 * a
            p = h1[i - 1]
            if e20[i] > e50[i] and b[3] <= e20[i] + touch and c > p[2] and c > e20[i]:
                side = 1
            elif e20[i] < e50[i] and b[2] >= e20[i] - touch and c < p[3] and c < e20[i]:
                side = -1
            stop = 1.5 * a
        if side:
            out.append((i, side, stop))
    _ = closes
    return out


def signals_any(h1, entry, ctx):
    if entry != "combo":
        return signals(h1, entry, ctx)
    # live set (Dec 12): break4 and donch24 share one position per coin; the earlier signal wins
    seen = {}
    for e in ("break4", "donch24"):
        for i, s, st in signals(h1, e, ctx):
            seen.setdefault(i, (i, s, st))
    return [seen[i] for i in sorted(seen)]


def passes(filt, side, i, h1, ctx, btc_tr4):
    if filt == "any":
        return True
    if filt == "btc20":
        # alts only trade the way BTC's own 20-day return points (BTC/ETH always)
        if ctx["major"]:
            return True
        bs = ctx.get("btc20", {}).get(h1[i][0])
        return bs is None or bs == side
    t1 = 1 if ctx["e20"][i] > ctx["e50"][i] else -1
    if side != t1:
        return False
    if filt == "t1h":
        return True
    t_end = h1[i][0] + 3600
    if trend_at(ctx["h4"], ctx["h4e20"], ctx["h4e50"], t_end) != side:
        return False
    if filt == "mtf":
        return True
    if ctx["major"] or btc_tr4 is None:
        return True
    return btc_tr4(t_end) == side


# ---------------------------------------------------------------- exits on 15m bars
def simulate(m15, idx15, t_entry, side, entry_px, atr, stop_cur, plan, cap_pct):
    """Walk 15m bars from t_entry. Returns (exit_px, exit_t, why)."""
    sl_d = (plan["sl_atr"] * atr) if plan["sl_atr"] else stop_cur
    sl_d = min(max(sl_d, entry_px * 0.003), entry_px * cap_pct / 100)
    stop = entry_px - side * sl_d
    tp = entry_px + side * plan["tp_atr"] * atr if plan["tp_atr"] else None
    trail = plan["trail_atr"] * atr if plan["trail_atr"] else None
    arm = plan["arm_atr"] * atr if plan["arm_atr"] is not None and plan["trail_atr"] else None
    be = plan["be_atr"] * atr if plan["be_atr"] else None
    end_t = t_entry + plan["hours"] * 3600
    best = entry_px
    k = idx15.get(t_entry)
    if k is None:
        return None
    while k < len(m15):
        b = m15[k]
        o, h, lo, c = b[1], b[2], b[3], b[4]
        # protective level from what was known BEFORE this bar
        lvl = stop
        if trail is not None and side * (best - entry_px) >= arm:
            lvl = max(lvl, best - trail) if side > 0 else min(lvl, best + trail)
        adverse = lo if side > 0 else h
        if (side > 0 and adverse <= lvl) or (side < 0 and adverse >= lvl):
            px = min(o, lvl) if side > 0 else max(o, lvl)   # a gap through the level fills at the open
            return px, b[0] + 900, "stop" if lvl == stop else "trail"
        fav = h if side > 0 else lo
        if tp is not None and side * (fav - tp) >= 0:
            return (max(o, tp) if side > 0 else min(o, tp)), b[0] + 900, "tp"
        best = max(best, fav) if side > 0 else min(best, fav)
        if be is not None and side * (best - entry_px) >= be:
            stop = max(stop, entry_px * (1 + 0.001)) if side > 0 else min(stop, entry_px * (1 - 0.001))
        if b[0] + 900 >= end_t:
            return c, b[0] + 900, "time"
        k += 1
    return None   # still open at the end of the data: not counted


# ---------------------------------------------------------------- run
def backtest(data, funding, lots, entries=ENTRIES, filters=FILTERS, exits=tuple(EXITS), max_lev=None):
    """data: coin -> 15m bars. Returns {variant: [trade dicts]}."""
    btc_tr4 = None
    prep = {}
    for coin, m15 in data.items():
        h1, h4 = agg(m15, 3600), agg(m15, 14400)
        if len(h1) < 120 or len(h4) < 60:
            continue
        cl1, cl4 = [b[4] for b in h1], [b[4] for b in h4]
        ctx = {"atrp": None, "e20": ema_series(cl1, 20), "e50": ema_series(cl1, 50), "atr": atr_series(h1),
               "h4": h4, "h4e20": ema_series(cl4, 20), "h4e50": ema_series(cl4, 50), "major": coin in MAJORS}
        ctx["atrp"] = [x / c * 100 for x, c in zip(ctx["atr"], cl1)]
        prep[coin] = (m15, {b[0]: k for k, b in enumerate(m15)}, h1, ctx)
    if "BTC" in prep:
        bh1 = prep["BTC"][2]
        b20 = {bh1[j][0]: (1 if bh1[j][4] > bh1[j - 480][4] else -1) for j in range(480, len(bh1))}
        for v in prep.values():
            v[3]["btc20"] = b20
        bctx = prep["BTC"][3]
        btc_tr4 = lambda t: trend_at(bctx["h4"], bctx["h4e20"], bctx["h4e50"], t)   # noqa: E731
    res = {}
    for coin, (m15, idx15, h1, ctx) in prep.items():
        major = ctx["major"]
        lev = min(LEV_MAJOR if major else LEV_ALT, float((max_lev or {}).get(coin) or 99))   # Coinbase caps (BTC 9x, alts 3-4x)
        slip = SLIP_MAJOR if major else SLIP_ALT
        cap = min(4.0, 0.6 * 100 / lev)
        fund = float(funding.get(coin) or 0.0)
        for entry in entries:
            sigs = signals_any(h1, entry, ctx)
            for filt in filters:
                if entry == "pullback" and filt == "any":
                    continue   # pullback is a trend setup by definition: "any" = t1h
                ok = [(i, s, st) for i, s, st in sigs if passes(filt, s, i, h1, ctx, btc_tr4)]
                for ex in exits:
                    key = f"{entry}|{filt}|{ex}"
                    lst = res.setdefault(key, [])
                    busy_until = 0
                    for i, side, st in ok:
                        t_entry = h1[i][0] + 3600
                        if t_entry < busy_until:
                            continue
                        k = idx15.get(t_entry)
                        if k is None:
                            continue
                        raw = m15[k][1]
                        entry_px = raw * (1 + side * slip)
                        r = simulate(m15, idx15, t_entry, side, entry_px, ctx["atr"][i], st, EXITS[ex], cap)
                        if r is None:
                            continue
                        px, t_exit, why = r
                        exit_px = px * (1 - side * slip)
                        need = float(lots.get(coin) or 0) * raw / lev * 1.05
                        margin = max(MARGIN, need)
                        if margin > MAX_MARGIN:
                            continue
                        ntl = margin * lev
                        gross = ntl * side * (exit_px / entry_px - 1)
                        hours = (t_exit - t_entry) / 3600
                        net = gross - ntl * FEE * 2 - fund * ntl * side * hours
                        a = ctx["atr"][i]
                        plan = EXITS[ex]
                        sl_d = (plan["sl_atr"] * a) if plan["sl_atr"] else st
                        sl_pct = min(max(sl_d / entry_px * 100, 0.3), cap)
                        # RISK SIZING: the same trade sized so the stop costs RISK_USD (notional capped at 2x the fixed size)
                        ntl_r = min(RISK_USD / (sl_pct / 100), 2 * ntl)
                        net_r = net * ntl_r / ntl
                        # VOL SIZING (v5): notional so a 1-sigma day moves VOL_USD (cap 2x the fixed size)
                        dv = (ctx.get("dvol") or {}).get(i)
                        net_v = net * min(VOL_USD / dv, 2 * ntl) / ntl if dv else net
                        atrp = a / h1[i][4] * 100
                        hist = ctx["atrp"][max(0, i - 720):i]
                        rank = sum(1 for x in hist if x < atrp) / len(hist) if hist else 0.5
                        vols = [x[5] for x in h1[i - 20:i]]
                        vx = h1[i][5] / (sum(vols) / len(vols)) if sum(vols) else 0
                        gap = abs(ctx["e20"][i] - ctx["e50"][i]) / a if a else 0
                        hr = time.gmtime(t_entry)
                        tags = {"vol": "lo" if rank < 0.33 else ("hi" if rank > 0.66 else "mid"),
                                "utc": f"{(hr.tm_hour // 8) * 8:02d}-{(hr.tm_hour // 8) * 8 + 7:02d}",
                                "wkend": "y" if hr.tm_wday >= 5 else "n", "volx": ">=2" if vx >= 2 else "<2",
                                "trend": "strong" if gap >= 1.5 else ("mid" if gap >= 0.5 else "weak"),
                                "side": "L" if side > 0 else "S", "fits": "y" if need <= 120 else "n",
                                "maj": "y" if major else "n"}
                        lst.append({"coin": coin, "t": t_entry, "side": side, "net": net, "why": why, "h": hours, "t_exit": t_exit,
                                    "net_r": net_r, "net_v": net_v, "tags": tags})
                        busy_until = t_exit
    return res


def grade(trades, t0, t1):
    mid = (t0 + t1) / 2
    q = (t1 - t0) / 4

    def pt(xs):
        return round(sum(x["net"] for x in xs) / len(xs), 2) if xs else None
    h1 = [x for x in trades if x["t"] < mid]
    h2 = [x for x in trades if x["t"] >= mid]
    qs = [pt([x for x in trades if t0 + j * q <= x["t"] < t0 + (j + 1) * q]) for j in range(4)]
    eq, peak, dd = 0.0, 0.0, 0.0
    # REALIZED drawdown in CLOSE order (ChatGPT #8 review Dec 12): sorting by entry time let overlapping trades hide
    # losses behind later-opened winners. Open-trade (mark-to-market) swings are not included.
    for x in sorted(trades, key=lambda x: x.get("t_exit", x["t"])):
        eq += x["net"]; peak = max(peak, eq); dd = max(dd, peak - eq)
    return {"n": len(trades), "tot": round(sum(x["net"] for x in trades), 2), "pt": pt(trades), "h1": pt(h1), "h2": pt(h2),
            "n1": len(h1), "n2": len(h2), "q": qs, "win": round(100 * sum(x["net"] > 0 for x in trades) / len(trades)) if trades else None,
            "dd": round(dd, 2), "long": round(sum(x["net"] for x in trades if x["side"] > 0), 2),
            "short": round(sum(x["net"] for x in trades if x["side"] < 0), 2),
            "maj": round(sum(x["net"] for x in trades if x["coin"] in MAJORS), 2),
            "alt": round(sum(x["net"] for x in trades if x["coin"] not in MAJORS), 2),
            "hold_h": round(sum(x["h"] for x in trades) / len(trades), 1) if trades else None,
            "tot_r": round(sum(x.get("net_r", x["net"]) for x in trades), 2),
            "h1_r": round(sum(x.get("net_r", x["net"]) for x in h1), 2), "h2_r": round(sum(x.get("net_r", x["net"]) for x in h2), 2),
            "fit_tot": round(sum(x["net"] for x in trades if (x.get("tags") or {}).get("fits", "y") == "y"), 2),
            "h1_v": round(sum(x.get("net_v", x["net"]) for x in h1), 2), "h2_v": round(sum(x.get("net_v", x["net"]) for x in h2), 2),
            "fit": _fit(trades, mid)}


def _fit(trades, mid):
    f = [x for x in trades if (x.get("tags") or {}).get("fits", "y") == "y"]
    a = [x["net"] for x in f if x["t"] < mid]
    b = [x["net"] for x in f if x["t"] >= mid]
    return [len(f), round(sum(a) / len(a), 2) if a else None, round(sum(b) / len(b), 2) if b else None, round(sum(a) + sum(b), 2)]


def fetch(get, pid, days=DAYS):
    now = int(time.time())
    end, start0, bars = now - now % 900, now - days * 86400, {}
    empties = 0
    while end > start0:
        st = max(start0, end - 340 * 900)
        q = {"start": st, "end": end, "granularity": "FIFTEEN_MINUTE"}
        # RETRY (Dec 12): a 429 used to look like "no older data" and silently cut the history (ETH 7k of 23k bars),
        # so every run graded a different data set. Retry with backoff; only 3 empty pages in a row end a coin.
        r = None
        for k in range(6):
            try:
                r = get(f"{BASE}/market/products/{pid}/candles?{urllib.parse.urlencode(q)}")
                break
            except Exception as e:
                log.info("PERPFIT_FETCH_FAIL %s", json.dumps({"pid": pid, "err": str(e)[:80], "try": k}))
                time.sleep(1.5 * (k + 1))
        if r is None:
            raise RuntimeError(f"candles for {pid} failed 6 times")
        c = (r or {}).get("candles") or []
        for x in c:
            try:
                s = int(x["start"])
                if s + 900 <= now:
                    bars[s] = [s, float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]), float(x["volume"])]
            except (KeyError, TypeError, ValueError):
                continue
        end = st
        time.sleep(0.45)   # 4 coins in parallel -> ~8 requests/s, under Coinbase's public limit
        empties = 0 if c else empties + 1
        if empties >= 3 and bars:
            break
    return sorted(bars.values())


def run(desk, get=None, markets=None):
    t_start = time.time()
    if get is None:
        from trader.net import http_get
        get = lambda u: http_get(u, {"Accept": "application/json"}, timeout=20)   # noqa: E731
    if markets is None:
        from trader.cbf import CoinbaseFutures
        markets = CoinbaseFutures().markets()
    uni = []
    for c, m in sorted(markets.items(), key=lambda kv: -float(kv[1].get("vol_24h") or 0)):
        lev = min(LEV_MAJOR if c in MAJORS else LEV_ALT, float(m.get("max_lev") or 1))
        need = float(m.get("lot") or 0) * float(m.get("mark") or 0) / lev * 1.05
        if float(m.get("vol_24h") or 0) >= 1e6 and need <= MAX_MARGIN:
            uni.append(c)
    uni = uni[:30]
    log.info("PERPFIT_START %s", json.dumps({"flag": FLAG, "coins": uni, "days": DAYS}))
    # FAST PULL (Dec 12): other threads deploy every few minutes and a one-coin-at-a-time pull (~10 min) never finished
    # CACHE (Dec 12): other threads deploy every ~3 min, which killed the pull before it finished. Each coin's candles
    # are saved (zlib) in meta as soon as they arrive, so a restarted run picks up where the last one stopped.
    import base64
    import zlib
    day = time.strftime("%Y%m%d", time.gmtime())

    def cached(c):
        key = f"perpfit_cache_{day}_{DAYS}_{markets[c]['pid']}"
        try:
            hit = desk.db.get_meta(key)
            if hit:
                return json.loads(zlib.decompress(base64.b64decode(hit)))
        except Exception:
            pass
        bars = fetch(get, markets[c]["pid"])
        try:
            desk.db.set_meta(key, base64.b64encode(zlib.compress(json.dumps(bars).encode(), 6)).decode())
        except Exception:
            pass
        return bars
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        data = dict(zip(uni, ex.map(cached, uni)))
    t0 = min((b[0] for v in data.values() for b in v[:1]), default=0)
    t1 = max((b[0] for v in data.values() for b in v[-1:]), default=0)
    t0 += 60 * 3600   # warm-up for the 1h EMA50 etc.
    log.info("PERPFIT_DATA %s", json.dumps({"bars": {c: len(v) for c, v in data.items()}, "from": t0, "to": t1,
                                            "funding": {c: markets[c].get("funding") for c in uni}}))
    res = backtest(data, {c: markets[c].get("funding") for c in uni}, {c: markets[c].get("lot") for c in uni},
                   max_lev={c: markets[c].get("max_lev") for c in uni}, exits=RUN_EXITS)
    rows = []
    for key, trades in res.items():
        g = grade([x for x in trades if x["t"] >= t0], t0, t1)
        g["v"] = key
        rows.append(g)
        log.info("PERPFIT_ROW %s", json.dumps(g))
    # NULL BAR (v4): the same grid on each coin's own 15m bars in shuffled order (same volatility, no trends or
    # snap-backs). With ~40 variants some look green by luck; a real edge has to beat the best of the shuffled runs.
    import random
    null_best = {}
    for seed in (1, 2):
        rnd = random.Random(seed)
        sh = {}
        for c, bars in data.items():
            if len(bars) < 200:
                continue
            rel = [(b[1] / b[4], b[2] / b[4], b[3] / b[4], b[4] / p[4], b[5]) for p, b in zip(bars, bars[1:])]
            rnd.shuffle(rel)
            px, out = bars[0][4], []
            for b, r in zip(bars[1:], rel):
                px *= r[3]
                out.append([b[0], px * r[0], px * r[1], px * r[2], px, r[4]])
            sh[c] = out
        nres = backtest(sh, {c: markets[c].get("funding") for c in uni}, {c: markets[c].get("lot") for c in uni},
                        max_lev={c: markets[c].get("max_lev") for c in uni}, exits=RUN_EXITS)
        for key, trades in nres.items():
            g = grade([x for x in trades if x["t"] >= t0], t0, t1)
            if g["n1"] >= 15 and g["n2"] >= 15:
                null_best[key] = max(null_best.get(key, -99), min(g["h1"], g["h2"]))
    log.info("PERPFIT_NULL %s", json.dumps(dict(sorted(null_best.items(), key=lambda kv: -kv[1])[:15])))
    for r in rows:
        r["null"] = null_best.get(r["v"])
    good = [r for r in rows if r["n1"] >= 15 and r["n2"] >= 15 and (r["h1"] or 0) > 0 and (r["h2"] or 0) > 0]
    good.sort(key=lambda r: -min(r["h1"], r["h2"]))
    log.info("PERPFIT_TOP %s", json.dumps([{k: r.get(k) for k in ("v", "n", "h1", "h2", "q", "tot", "dd", "win", "null", "fit", "h1_v", "h2_v")} for r in good[:20]]))
    # coin + side detail for the top 3, so a result carried by one coin is visible
    for r in good[:3]:
        by = {}
        for x in res[r["v"]]:
            if x["t"] >= t0:
                k = f"{x['coin']}{'L' if x['side'] > 0 else 'S'}"
                by[k] = round(by.get(k, 0) + x["net"], 2)
        log.info("PERPFIT_DETAIL %s", json.dumps({"v": r["v"], "by": by}))
    for live in [r["v"] for r in sorted(rows, key=lambda r: -(r["tot"] or 0))[:3]]:
        tr = [x for x in res.get(live, []) if x["t"] >= t0]
        for tag in ("vol", "utc", "wkend", "volx", "trend", "side", "fits", "maj", "coin"):
            vals = sorted({(x["coin"] if tag == "coin" else x["tags"][tag]) for x in tr})
            out = {}
            for v in vals:
                g = grade([x for x in tr if (x["coin"] if tag == "coin" else x["tags"][tag]) == v], t0, t1)
                out[v] = [g["n"], g["h1"], g["h2"], g["tot"]]
            log.info("PERPFIT_SPLIT %s", json.dumps({"v": live, "tag": tag, "by": out}))
    log.info("PERPFIT_DONE %s", json.dumps({"variants": len(rows), "green_both": len(good), "secs": round(time.time() - t_start)}))
    for c in uni:   # free the cache once the run has finished
        try:
            desk.db.set_meta(f"perpfit_cache_{day}_{DAYS}_{markets[c]['pid']}", None)
        except Exception:
            pass
    try:
        desk.db.set_meta(FLAG, {"at": time.time(), "green_both": len(good)})
    except Exception:
        pass
    return rows


def start_once(desk, delay_s=20.0):
    try:
        if desk.db.get_meta(FLAG):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        try:
            run(desk)
        except Exception as e:
            log.warning("perps fit failed: %s", e)

    th = threading.Thread(target=go, name="perpfit", daemon=True)
    th.start()
    return th
