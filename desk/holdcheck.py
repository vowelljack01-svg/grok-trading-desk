"""Hold check (Jack, Dec 9 4:02 AM CT): "go back and look at all the quick trades and see what would have happened if
you would have held - would it have eventually turned green?"

One-time backfill, run in a background thread inside the bot (the sandbox can't reach price APIs). For every trade closed
since the scoreboard reset that was held under `max_hold_min` minutes, pull the pool's 5-minute candles from
GeckoTerminal (one call per pool, ~83 h of history) and measure, from the price we paid:
  - did it trade back above our fill after we sold (green_after), and how high did it go (peak_after_pct)
  - where it was 1 h / 4 h / 24 h after the exit (rugs: price < 5% of fill = -100%)
  - three "held instead" plans: hold 24h, hold until back to +5% (else 24h), deep floor (-70 floor / take +20)
Logs one HOLD_CHECK line per trade and a HOLD_CHECK_SUMMARY; result kept in meta `hold_check`.
"""
import json
import logging
import threading
import time
from datetime import datetime

from . import data

log = logging.getLogger("desk.holdcheck")

FLAG = "hold_check_dec9_v1"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana"


def _ts(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def candles_for(pair, mint, get=None):
    """[(ts, o, h, l, c)] oldest first, 5-minute candles, USD, base token. Falls back to the token's top pool."""
    get = get or data.get_json
    for p in [pair, None]:
        try:
            if p is None:
                d = get(f"{GECKO}/tokens/{mint}/pools?page=1", stale_ok=False)
                pools = (d or {}).get("data") or []
                if not pools:
                    return []
                p = (pools[0].get("attributes") or {}).get("address")
                time.sleep(7)
            if not p:
                continue
            d = get(f"{GECKO}/pools/{p}/ohlcv/minute?aggregate=5&limit=1000&currency=usd&token=base", stale_ok=False)
            lst = (((d or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
            out = sorted((float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in lst)
            if out:
                return out
        except Exception as e:
            log.info("hold check candles %s: %s", (p or mint)[:8], e)
            # Dec 9 11:15Z: the studies' 429s also knocked the scanner's GeckoTerminal coin sources out (gecko:pumpswap,
            # trending_pools). On a 429 the study steps aside for 3 min so trading gets the budget.
            time.sleep(180 if "429" in str(e) else 7)
    return []


def grade(t, cs, now=None, rug_frac=0.05, take_pct=20.0, floor_pct=70.0, be_pct=5.0):
    """What holding would have done for one closed trade, given 5-min candles cs (oldest first)."""
    now = now or time.time()
    fill = float(t.get("fill_price") or t.get("entry_ref") or 0)
    te = _ts(t.get("closed_at"))
    t0 = _ts(t.get("opened_at"))
    if not fill or not te or not cs:
        return None
    fee_pct = (float(t.get("fees_usd") or 0) / float(t.get("size_usd") or 1)) * 100
    after = [c for c in cs if c[0] >= te]                 # candles that start after the exit (entry candle excluded)
    if not after:
        return None
    pct = lambda px: (px / fill - 1) * 100
    last_ts, last_c = cs[-1][0], cs[-1][4]
    dead = last_c < fill * rug_frac

    def at(h):
        tgt = te + h * 3600
        if tgt > now:
            return None if not dead else -100.0          # not there yet (unless already dead)
        prior = [c for c in cs if c[0] <= tgt]
        if not prior:
            return None
        c = prior[-1][4]
        return -100.0 if c < fill * rug_frac else round(pct(c), 1)

    win24 = [c for c in after if c[0] <= te + 86400]
    peak = max(c[2] for c in win24)
    peak_ts = next(c[0] for c in win24 if c[2] == peak)
    low_before_peak = min([c[3] for c in win24 if c[0] <= peak_ts] or [peak])
    first_green = next((c[0] for c in win24 if c[2] >= fill), None)
    low_before_green = min([c[3] for c in win24 if first_green is None or c[0] <= first_green] or [fill])
    v24 = at(24)
    if v24 is None:                                       # under 24h ago: use the latest price
        v24 = -100.0 if dead else round(pct(last_c), 1)
    # plan B: hold until back to +be_pct, else the 24h value
    be_hit = next((c for c in win24 if c[2] >= fill * (1 + be_pct / 100)), None)
    plan_be = be_pct if be_hit else v24
    # plan C: deep floor - first of (-floor, +take) after the exit, else the 24h value
    plan_deep = v24
    for c in win24:
        if c[3] <= fill * (1 - floor_pct / 100):
            plan_deep = -100.0 if c[3] < fill * rug_frac else -(floor_pct + 5)
            break
        if c[2] >= fill * (1 + take_pct / 100):
            plan_deep = take_pct
            break
    size = float(t.get("size_usd") or 0)
    usd = lambda p: round(size * (p - fee_pct) / 100, 3) if p is not None else None
    return {"id": t.get("id"), "symbol": t.get("symbol"), "mint": t.get("mint"), "held_min": round((te - t0) / 60, 2) if t0 else None,
            "exit_reason": (t.get("exit_reason") or "")[:60], "pnl_pct": t.get("pnl_pct"), "pnl_usd": t.get("pnl_usd"),
            "size_usd": size, "green_after": first_green is not None, "plus10_after": peak >= fill * 1.10,
            "green_after_min": round((first_green - te) / 60, 1) if first_green else None,
            "dip_before_green_pct": round(pct(low_before_green), 1),
            "peak_after_pct": round(pct(peak), 1), "peak_after_min": round((peak_ts - te) / 60, 1),
            "dip_before_peak_pct": round(pct(low_before_peak), 1),
            "at_1h": at(1), "at_4h": at(4), "at_24h": v24, "dead_now": dead,
            "hold24_usd": usd(v24), "hold_be_usd": usd(plan_be), "hold_deep_usd": usd(plan_deep),
            "plan_be_pct": plan_be, "plan_deep_pct": plan_deep}


def summarize(rows):
    rows = [r for r in rows if r]
    n = len(rows)
    if not n:
        return {"n": 0}
    s = lambda k: round(sum((r.get(k) or 0) for r in rows), 2)
    return {"n": n, "actual_usd": s("pnl_usd"), "hold24_usd": s("hold24_usd"), "hold_be_usd": s("hold_be_usd"),
            "hold_deep_usd": s("hold_deep_usd"),
            "green_after": sum(1 for r in rows if r["green_after"]), "plus10_after": sum(1 for r in rows if r["plus10_after"]),
            "dead_now": sum(1 for r in rows if r["dead_now"]),
            "red_trades": sum(1 for r in rows if (r.get("pnl_usd") or 0) < 0),
            "red_then_green": sum(1 for r in rows if (r.get("pnl_usd") or 0) < 0 and r["green_after"]),
            "hold24_better": sum(1 for r in rows if (r.get("hold24_usd") or 0) > (r.get("pnl_usd") or 0))}


def run(desk, cfg=None, max_hold_min=10.0, sleep_s=25.0):
    from .ops import scoreboard_since
    since = scoreboard_since(desk) or "2026-12-08T15:12:00+00:00"
    trades = desk.db.trades("status='closed' AND closed_at >= ?", (since,), order="closed_at ASC")
    quick = []
    for t in trades:
        a, b = _ts(t.get("opened_at")), _ts(t.get("closed_at"))
        if a and b and (b - a) / 60 < max_hold_min and (t.get("strategy") or "pump") == "pump" and t.get("fill_price"):
            quick.append(t)
    log.info("HOLD_CHECK_START %s", json.dumps({"since": since, "closed": len(trades), "quick": len(quick)}))
    cache, rows = {}, list((desk.db.get_meta("hold_check_partial") or {}).get("rows") or [])
    done = {r.get("id") for r in rows}
    for t in quick:
        if t.get("id") in done:   # resume after a redeploy
            continue
        key = t.get("pair") or t.get("mint")
        if key not in cache:
            cache[key] = candles_for(t.get("pair"), t.get("mint"))
            time.sleep(sleep_s)
        try:
            r = grade(t, cache[key])
        except Exception as e:
            log.info("hold check grade %s failed: %s", t.get("id"), e)
            r = None
        if r:
            rows.append(r)
            log.info("HOLD_CHECK %s", json.dumps(r))
            try:
                desk.db.set_meta("hold_check_partial", {"rows": rows})
            except Exception:
                pass
        else:
            log.info("HOLD_CHECK_MISS %s", json.dumps({"id": t.get("id"), "symbol": t.get("symbol"), "candles": len(cache[key] or [])}))
    summ = {**summarize(rows), "since": since, "quick": len(quick), "max_hold_min": max_hold_min}
    log.info("HOLD_CHECK_SUMMARY %s", json.dumps(summ))
    try:
        desk.db.set_meta("hold_check", {"summary": summ, "rows": rows[-400:]})
        desk.db.set_meta(FLAG, {"at": time.time(), "n": len(rows)})
    except Exception as e:
        log.warning("hold check save failed: %s", e)
    return summ


def start_once(desk, cfg=None, delay_s=60.0):
    try:
        if desk.db.get_meta(FLAG):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        try:
            run(desk, cfg)
        except Exception as e:
            log.warning("hold check failed: %s", e)

    th = threading.Thread(target=go, name="holdcheck", daemon=True)
    th.start()
    return th


# ---- ENTRY/EXIT STUDY (Jack, Dec 9 4:23 AM CT: "you still haven't answered my question about good entries and exits on
# those old coins"). Safe-state trades (pair >= 45 min, not a re-entry). From each buy signal, 5-minute candles:
# entries: now (our fill) or a limit d% below it within 30 min; exits: +10 target, or half at +20 then a 25% trail; both with
# a -40 floor, rug (< 5% of entry) = -100%, 4 h max. When a candle hits both levels the low is taken first (conservative).
FLAG2 = "entry_exit_study_dec9_v2"


def sim_exit(cs, e, t_in, plan, floor=40.0, max_h=4.0, rug_frac=0.05):
    after = [c for c in cs if c[0] > t_in and c[0] <= t_in + max_h * 3600]
    if not after:
        return None
    half, peak, got = 0.0, e, []
    for c in after:
        lo, hi = c[3], c[2]
        if lo < e * rug_frac:
            return (got[0] * 0.5 + -100.0 * 0.5) if got else -100.0
        if lo <= e * (1 - floor / 100):
            r = -floor
            return (got[0] * 0.5 + r * 0.5) if got else r
        if plan == "t10":
            if hi >= e * 1.10:
                return 10.0
        else:   # half at +20, then trail 25% off the peak
            if not got and hi >= e * 1.20:
                got.append(20.0)
                peak = hi
            elif got:
                if lo <= peak * 0.75:
                    return got[0] * 0.5 + ((peak * 0.75) / e - 1) * 100 * 0.5
                peak = max(peak, hi)
    last = (after[-1][4] / e - 1) * 100
    return (got[0] * 0.5 + last * 0.5) if got else last


def floor_entry(cs, t0, look_back_min=30.0, window_min=90.0, band=0.03, gap_min=10.0, bounce=0.03):
    """Jack's playbook floor: price tests the same low 2+ times (within +-3%, 10+ min apart) and the second test candle
    closes 3%+ off its low -> buy at that close. A break more than 3% below the floor resets it."""
    pre = [c for c in cs if t0 - look_back_min * 60 <= c[0] < t0]
    floor = min(c[3] for c in pre) if pre else None
    touches = []
    for c in cs:
        if c[0] < t0 or c[0] > t0 + window_min * 60:
            continue
        lo, cl = c[3], c[4]
        if floor is None or lo < floor * (1 - band):
            floor, touches = lo, [c[0]]
            continue
        if lo <= floor * (1 + band):
            if touches and c[0] - touches[-1] >= gap_min * 60 and cl >= lo * (1 + bounce):
                return cl, c[0]
            if not touches or c[0] - touches[-1] >= gap_min * 60:
                touches.append(c[0])
    return None


def higher_low_entry(cs, t0, window_min=90.0, step=0.03):
    """Higher low on real buyers (5-min candles): a swing low >= 3% above the previous swing low, then a candle closing
    above the high of the swing-low candle -> buy at that close."""
    w = [c for c in cs if t0 - 1800 <= c[0] <= t0 + window_min * 60]
    lows = []
    for i in range(1, len(w) - 1):
        if w[i][3] <= w[i - 1][3] and w[i][3] <= w[i + 1][3]:
            if lows and w[i][3] >= lows[-1] * (1 + step) and w[i][0] >= t0:
                for j in range(i + 1, len(w)):
                    if w[j][4] > w[i][2]:
                        return w[j][4], w[j][0]
                    if w[j][3] < w[i][3]:
                        break
            lows.append(w[i][3])
    return None


def entry_exit(t, cs, dips=(0, 5, 8, 12), window_min=30.0):
    fill = float(t.get("fill_price") or 0)
    t0 = _ts(t.get("opened_at"))
    if not fill or not t0 or not cs:
        return None
    fee = (float(t.get("fees_usd") or 0) / float(t.get("size_usd") or 1)) * 100
    out = {"id": t.get("id"), "symbol": t.get("symbol"), "actual_pct": t.get("pnl_pct"), "size_usd": t.get("size_usd"),
           "opened_at": t.get("opened_at")}
    for d in dips:
        if d == 0:
            e, t_in = fill, t0
        else:
            hit = next((c for c in cs if t0 <= c[0] <= t0 + window_min * 60 and c[3] <= fill * (1 - d / 100)), None)
            if not hit:
                out[f"d{d}"] = None
                continue
            e, t_in = fill * (1 - d / 100), hit[0]
        out[f"d{d}"] = {p: (None if (r := sim_exit(cs, e, t_in, p)) is None else round(r - fee, 2)) for p in ("t10", "h20")}
    for k, fn in (("floor2", floor_entry), ("hl", higher_low_entry)):
        hit = fn(cs, t0)
        if not hit:
            out[k] = None
            continue
        e, t_in = hit
        out[k] = {p: (None if (r := sim_exit(cs, e, t_in, p)) is None else round(r - fee, 2)) for p in ("t10", "h20")}
        out[k]["vs_fill_pct"] = round((e / fill - 1) * 100, 1)
    return out


def run_entries(desk, sleep_s=25.0):
    from .ops import scoreboard_since
    since = scoreboard_since(desk) or "2026-12-08T15:12:00+00:00"
    trades = desk.db.trades("status='closed' AND opened_at >= ?", (since,), order="opened_at ASC")
    safe = []
    for t in trades:
        age = t.get("entry_pair_age_min")
        o = _ts(t.get("opened_at"))
        re_ = any(u is not t and u.get("mint") == t.get("mint") and _ts(u.get("closed_at")) and 0 <= o - _ts(u["closed_at"]) <= 3600
                  for u in trades)
        if age is not None and float(age) >= 45 and not re_ and (t.get("strategy") or "pump") == "pump" and t.get("fill_price"):
            safe.append(t)
    log.info("ENTRY_STUDY_START %s", json.dumps({"since": since, "trades": len(trades), "safe": len(safe)}))
    cache, rows = {}, list((desk.db.get_meta("entry_study_partial") or {}).get("rows") or [])
    done = {r.get("id") for r in rows}
    for t in safe:
        if t.get("id") in done:   # resume after a redeploy
            continue
        key = t.get("pair") or t.get("mint")
        if key not in cache:
            cache[key] = candles_for(t.get("pair"), t.get("mint"))
            time.sleep(sleep_s)
        try:
            r = entry_exit(t, cache[key])
        except Exception as e:
            log.info("entry study %s failed: %s", t.get("id"), e)
            r = None
        if r:
            rows.append(r)
            log.info("ENTRY_STUDY %s", json.dumps(r))
            try:
                desk.db.set_meta("entry_study_partial", {"rows": rows})
            except Exception:
                pass
    summ = {}
    for half in ("H1", "H2", "ALL"):
        rs = [r for r in rows if half == "ALL" or (half == "H1") == (str(r["opened_at"]) < "2026-12-09T00:00")]
        s = {"n": len(rs), "actual_usd": round(sum(r["size_usd"] * r["actual_pct"] / 100 for r in rs), 2)}
        for d in ("d0", "d5", "d8", "d12", "floor2", "hl"):
            for p in ("t10", "h20"):
                vals = [(r["size_usd"], r[d][p]) for r in rs if r.get(d) and r[d].get(p) is not None]
                s[f"{d}_{p}"] = {"n": len(vals), "usd": round(sum(sz * v / 100 for sz, v in vals), 2)}
        summ[half] = s
    log.info("ENTRY_STUDY_SUMMARY %s", json.dumps(summ))
    try:
        desk.db.set_meta("entry_study", {"summary": summ, "rows": rows[-300:]})
        desk.db.set_meta(FLAG2, {"at": time.time(), "n": len(rows)})
    except Exception as e:
        log.warning("entry study save failed: %s", e)
    return summ


def start_entry_study_once(desk, delay_s=90.0):
    try:
        if desk.db.get_meta(FLAG2):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        for _ in range(0):   # runs alongside the hold check (Jack wants it now); both pace their GeckoTerminal calls
            try:
                if desk.db.get_meta(FLAG):
                    break
            except Exception:
                break
            time.sleep(30)
        try:
            run_entries(desk)
        except Exception as e:
            log.warning("entry study failed: %s", e)

    th = threading.Thread(target=go, name="entrystudy", daemon=True)
    th.start()
    return th
