"""Jack's own meme profile, replayed in $ on our snapshot reads (Jack Dec 11 8:13 PM CT).

Jack: buys $5-20k mcap, about 0.5-1% of supply, rides to about -40%, would DCA half top / half bottom,
sells at least +20-50% but wants multi-x; fewer trades, bigger size, longer holds on conviction.

Two entry sets on the same 90-s snapshot paths (desk.prerun reads, no hindsight, fills at the read):
  band  = the first read of every scanned coin while its mcap is $5-20k (one entry per coin)
  ai    = our closed AI trades whose entry mcap was $5-20k (entry = first read at/after the buy)
Size = 0.75% of supply (mcap x 0.0075). Cost per side = 1.25% pump fee + 0.5% priority/slip + impact
(curve: size_SOL / vSOL with vSOL = sqrt(32.2 x mcap_SOL); graduated: size / (liq/2)). Coin gone from the
scan before the horizon = -99% on what is held. Halves = first 80% of entries split in two; holdout = newest 20%.
Logs PROFILE_START, PROFILE_ROW (Jack's own default per entry set), PROFILE_TOP, PROFILE_DONE.
"""
import json
import logging
import statistics
import threading
import time

from . import prerun

log = logging.getLogger("desk.profilefit")

FLAG = "profilefit_dec12_v2"   # v2: also books coins that left the scan at their last read (bound on the -99 rule)
BAND = (5000.0, 20000.0)
SOL_USD = 57.0
SUPPLY_FRAC = 0.0075


def _cost_pct(r, size_usd):
    """One side, in % of the trade."""
    mc = float(r.get("mcap") or 0)
    if (r.get("stage") or "") == "bonding_curve" or mc < 60000:
        mc_sol = max(mc / SOL_USD, 1.0)
        vsol = (32.2 * mc_sol) ** 0.5
        imp = (size_usd / SOL_USD) / max(vsol, 30.0) * 100
    else:
        liq = float(r.get("liq") or 0) or mc * 0.1
        imp = size_usd / max(liq / 2, 1.0) * 100
    return 1.25 + 0.5 + min(imp, 25.0)


def sim(L, i, size_usd, dca=None, floor=-40.0, take=30.0, frac=0.5, trail=None, max_min=120.0, end_t=None,
        gone_last=False):
    """$ P&L of one trade. dca=None: full size at the entry read; dca=-20: half at entry, half at the first read
    <= -20% (floor then -40% from the average). Partial sell `frac` at +take vs the average (filled at the
    take level, never above the read); the rest rides with the floor, an optional trail off the high, 2 h max."""
    p0, t0 = L[i]["px"], L[i]["t"]
    c_in = _cost_pct(L[i], size_usd)
    legs = [(p0, size_usd / 2 if dca is not None else size_usd)]
    avg = p0
    held = 1.0          # fraction of the position still held
    booked = 0.0        # $ from sold pieces, net of the sell cost
    took = False
    hi = p0
    added = dca is None

    def dep():
        return sum(u for _, u in legs)

    def val(p):        # $ value of what is held at price p, before the sell cost
        return sum(u * p / q for q, u in legs) * held

    last = L[i]
    for j in range(i + 1, len(L)):
        r = L[j]
        p, t = r["px"], r["t"]
        if t - t0 > max_min * 60:
            break
        last = r
        if not added and (p / p0 - 1) * 100 <= dca:
            legs.append((p, size_usd / 2))
            added = True
            tot_tok = sum(u / q for q, u in legs)
            avg = dep() / tot_tok
            hi = p
        hi = max(hi, p)
        rr = (p / avg - 1) * 100
        if rr <= floor:
            booked += val(p) * (1 - _cost_pct(r, val(p)) / 100)
            held = 0.0
            break
        if not took and rr >= take:
            px = avg * (1 + take / 100)
            piece = val(px) * frac
            booked += piece * (1 - _cost_pct(r, piece) / 100)
            held *= (1 - frac)
            took = True
            hi = p
            if held <= 1e-9:
                break
            continue
        if took and trail is not None and p <= hi * (1 - trail / 100):
            booked += val(p) * (1 - _cost_pct(r, val(p)) / 100)
            held = 0.0
            break
    if held > 0:
        gone = end_t is not None and L[-1]["t"] - t0 < max_min * 60 and end_t - L[-1]["t"] > 900
        p = avg * 0.01 if (gone and not gone_last) else last["px"]
        v = val(p)
        booked += v * (1 - _cost_pct(last, max(v, 1.0)) / 100)
    spent = sum(u * (1 + c_in / 100) for _, u in legs)
    return booked - spent, took


EXITS = []
for _d in (None, -20.0, -30.0):
    for _tk in (20.0, 30.0, 50.0):
        for _fr in (0.5, 2 / 3, 1.0):
            for _tr in ((None,) if _fr == 1.0 else (None, 25.0, 40.0)):
                EXITS.append({"dca": _d, "take": _tk, "frac": round(_fr, 3), "trail": _tr})
JACK = {"dca": -30.0, "take": 30.0, "frac": 0.5, "trail": 40.0}


def _f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


BAND_FILTERS = {
    "all": lambda f: True,
    "young_curve<45m": lambda f: (f.get("stage") == "bonding_curve") and (_f(f.get("age_min"), 1e9) <= 45),
    "not_pumped_1h<100": lambda f: _f(f.get("chg1h"), 0) < 100,
    "buyers_lead_bs5>=1.3": lambda f: _f(f.get("bs5"), 0) >= 1.3,
    "vol_live_v5/mcap>=0.05": lambda f: _f(f.get("v5_mcap"), 0) >= 0.05,
    "combo(lead+vol+not_pumped)": lambda f: _f(f.get("bs5"), 0) >= 1.3 and _f(f.get("v5_mcap"), 0) >= 0.05
    and _f(f.get("chg1h"), 0) < 100,
}
# Jack 8:35 PM CT: "usually less than a few hours old but at least 5-30 mins old"
for _lo in (5, 15, 30):
    BAND_FILTERS[f"age{_lo}m-3h"] = (lambda lo: lambda f: lo <= _f(f.get("age_min"), -1) <= 180)(_lo)
    BAND_FILTERS[f"age{_lo}m-3h+combo"] = (lambda lo, c=BAND_FILTERS["combo(lead+vol+not_pumped)"]:
                                          lambda f: lo <= _f(f.get("age_min"), -1) <= 180 and c(f))(_lo)
AI_FILTERS = {
    "all": lambda c: True,
    "value>=45": lambda c: _f(c.get("value"), 0) >= 45,
    "reasons>=5": lambda c: _f((c.get("src") or {}).get("reasons"), 0) >= 5,
    "call_score>=80": lambda c: _f((c.get("src") or {}).get("call_score"), 0) >= 80,
    "meme_score>=60": lambda c: _f((c.get("src") or {}).get("meme_score"), 0) >= 60,
    "age5m-3h": lambda c: 5 <= _f(c.get("pair_age_min"), -1) <= 180,
    "age15m-3h": lambda c: 15 <= _f(c.get("pair_age_min"), -1) <= 180,
    "age30m-3h": lambda c: 30 <= _f(c.get("pair_age_min"), -1) <= 180,
}


def _parts(entries):
    entries = sorted(entries, key=lambda e: e["t"])
    n = len(entries)
    ho = int(n * 0.8)
    mid = ho // 2
    return entries[:mid], entries[mid:ho], entries[ho:]


def _stats(pnls, takes):
    if not pnls:
        return {"n": 0}
    tot = sum(pnls)
    top5 = sum(sorted(pnls, reverse=True)[:5])
    return {"n": len(pnls), "per_tr": round(tot / len(pnls), 2), "med": round(statistics.median(pnls), 2),
            "tot": round(tot, 1), "take_rate": round(100 * sum(takes) / len(pnls)),
            "win": round(100 * sum(p > 0 for p in pnls) / len(pnls)),
            "top5_share": round(top5 / tot, 2) if tot else None}


def evaluate(entries, exit_kw, end_t, days, cache=None):
    """cache: {id(entry): (pnl, took)} for this exit, so filtered sets reuse one sim per entry."""
    def one(e):
        k = id(e)
        if cache is not None and k in cache:
            return cache[k]
        v = sim(e["L"], e["i"], e["size"], end_t=end_t, **exit_kw)
        v = (v[0], v[1], sim(e["L"], e["i"], e["size"], end_t=end_t, gone_last=True, **exit_kw)[0])
        if cache is not None:
            cache[k] = v
        return v
    out = {}
    allp = []
    for name, part in zip(("H1", "H2", "HO"), _parts(entries)):
        res = [one(e) for e in part]
        allp += res
        out[name] = _stats([r[0] for r in res], [r[1] for r in res])
        if res:
            out[name]["per_tr_gone_last"] = round(sum(r[2] for r in res) / len(res), 2)
            out[name]["gone"] = sum(r[2] - r[0] > 1e-6 for r in res)
    out["ALL"] = _stats([r[0] for r in allp], [r[1] for r in allp])
    if allp:
        out["ALL"]["per_tr_gone_last"] = round(sum(r[2] for r in allp) / len(allp), 2)
        out["ALL"]["gone"] = sum(r[2] - r[0] > 1e-6 for r in allp)
    out["per_day"] = round(len(entries) / days, 1) if days else None
    out["usd_day"] = round(out["ALL"].get("tot", 0) / days, 1) if days else None
    return out


def _green(res, min_n=30):
    return all(res[h].get("n", 0) >= (min_n if h != "HO" else 1) and res[h].get("per_tr", -1) > 0
               for h in ("H1", "H2", "HO"))


def build_entries(coins, closed):
    """(band, ai) entry lists of {t, L, i, size, f|c}."""
    band, ai = [], []   # band: per coin, every in-band read (each filter takes the coin's first read that passes)
    for m, L in coins.items():
        ok = []
        for i, r in enumerate(L):
            mc = _f(r.get("mcap"), 0)
            if BAND[0] <= mc <= BAND[1] and i < len(L) - 1:
                ok.append({"t": r["t"], "L": L, "i": i, "size": mc * SUPPLY_FRAC, "f": prerun.feats(L, i), "m": m})
        if ok:
            band.append(ok)
    for c in closed or []:
        mc = _f(c.get("mcap0"), 0)
        if not (BAND[0] <= mc <= BAND[1]) or c.get("void") or c.get("quarantined"):
            continue
        L = coins.get(c.get("mint"))
        t0 = prerun._ts(c.get("opened_at")) if hasattr(prerun, "_ts") else None
        if not L or t0 is None:
            continue
        i = next((k for k, r in enumerate(L) if 0 <= r["t"] - t0 <= 180), None)
        if i is None or i >= len(L) - 1:
            continue
        ai.append({"t": t0, "L": L, "i": i, "size": mc * SUPPLY_FRAC, "c": c, "m": c.get("mint")})
    return band, ai


def run(desk, since="2026-12-08T00:00:00+00:00", closed=None, rows_iter=None):
    t_start = time.time()
    if rows_iter is None:
        # pass 1: only coins that ever sat in the band (keeps memory low), pass 2: their reads
        keep = set()
        for r in prerun._stream(desk, since):
            mc = _f(r.get("mcap"), 0)
            if r.get("mint") and BAND[0] <= mc <= BAND[1]:
                keep.add(r["mint"])
        rows_iter = (r for r in prerun._stream(desk, since) if r.get("mint") in keep)
    coins, _ = prerun.reads(rows_iter, step_s=90.0, min_mcap=0.0, max_pts=2400)
    if closed is None:
        try:
            closed = list(desk.aitrader.state.get("closed") or [])
        except Exception:
            closed = []
    end_t = max((L[-1]["t"] for L in coins.values() if L), default=time.time())
    band, ai = build_entries(coins, closed)
    sets = {}
    for k, fn in BAND_FILTERS.items():
        sets["band:" + k] = [e for e in (next((x for x in ok if fn(x["f"])), None) for ok in band) if e]
    for k, fn in AI_FILTERS.items():
        sets["ai:" + k] = [e for e in ai if fn(e["c"])]
    t_all = [ok[0]["t"] for ok in band] + [e["t"] for e in ai]
    days = max((max(t_all) - min(t_all)) / 86400, 0.5) if t_all else 1.0
    log.info("PROFILE_START %s", json.dumps({"flag": FLAG, "coins": len(coins), "band": len(band), "ai": len(ai),
                                             "days": round(days, 2), "build_s": round(time.time() - t_start, 1)}))
    top = []
    for sname, ents in sets.items():
        if len(ents) < 10:
            log.info("PROFILE_ROW %s", json.dumps({"set": sname, "n": len(ents), "skip": "too few"}))
    caches = [{} for _ in EXITS]
    for sname, ents in sets.items():
        if len(ents) < 10:
            continue
        d = max((max(e["t"] for e in ents) - min(e["t"] for e in ents)) / 86400, 0.5)
        for xi, ex in enumerate(EXITS):
            time.sleep(0)
            res = evaluate(ents, ex, end_t, d, cache=caches[xi])
            worst = min(res[h].get("per_tr", -99) for h in ("H1", "H2", "HO"))
            worst_gl = min(res[h].get("per_tr_gone_last", -99) for h in ("H1", "H2", "HO"))
            row = {"set": sname, "exit": ex, "res": res, "worst": worst, "worst_gone_last": worst_gl,
                   "green": _green(res)}
            top.append(row)
            if ex == JACK:
                log.info("PROFILE_ROW %s", json.dumps(row))
    top.sort(key=lambda r: -r["worst"])
    for r in top[:10]:
        log.info("PROFILE_TOP %s", json.dumps(r))
    for r in sorted(top, key=lambda r: -r["worst_gone_last"])[:10]:
        log.info("PROFILE_TOP_GONELAST %s", json.dumps(r))
    good = [r for r in top if r["green"]]
    log.info("PROFILE_DONE %s", json.dumps({"cells": len(top), "green_all3": len(good),
                                            "secs": round(time.time() - t_start, 1)}))
    try:
        desk.db.set_meta(FLAG, {"at": time.time(), "cells": len(top), "green": len(good)})
    except Exception:
        pass
    return top


def start_once(desk, delay_s=60.0):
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
            log.warning("profile fit failed: %s", e)

    th = threading.Thread(target=go, name="profilefit", daemon=True)
    th.start()
    return th
