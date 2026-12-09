"""ENTRY READ (Dec 9 10:30 AM CT, Jack: "these percentages are killing us"). The entry is a judgment call, like the hold
brain (desk/thesis.py), not a fixed dip % and a timer.

A pumping coin goes on the watch list. Every scan re-reads it like a trader watching the chart:
  - pulled back   : price is under the high it made while we watched (any size; a pullback is a pullback)
  - floor         : the low is holding - no new low on the last reads, and price is back above it
  - turning up    : this read is higher than the last one
  - buyers back   : 5m buys >= sells and the buy/sell balance is better than it was at the low
  - sellers fading: 5m sells are lower than at the low
  - story alive   : 5m volume still at least half of what it was when we started watching (or vol/mcap >= 0.05)
Buy when it pulled back, the floor holds, it is turning up, and 2 of the last 3 agree.

The watch ends when the story dies (volume gone while price sits under where we started), not on a clock. Rug-safety
backstops stay as fixed numbers: a 40%+ dump from the high is a falling knife (dropped), price under half of where we
started is a collapse (dropped), and a 2-hour hard cap keeps the list from growing forever.

STARTER (same day): a coin pumping with a heavy crowd (buyers >= 2x sellers over 5m, 200+ buys, pool $15k+, graduated) gets
a small starter buy on the pump instead of only waiting. Everything else about the trade (rug exits, thesis hold) is the
same. Graded at day end by entry_reason ("entry read" / "starter") in net $.
"""

DEFAULTS = {"enabled": True, "floor_reads": 2, "agree": 2, "story_keep": 0.5, "story_vm": 0.05, "max_watch_min": 120.0,
            "starter": True, "starter_bs": 2.0, "starter_min_buys": 200, "starter_min_liq": 15000.0, "starter_mult": 0.5}


def conf(cfg):
    return {**DEFAULTS, **((cfg or {}).get("entry_read") or {})}


def _n(x):
    try:
        return float(x) if x is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def strong_crowd(f, cfg):
    """A heavy crowd on a pump: buy a small starter now rather than only wait for a dip."""
    c = conf(cfg)
    if not c["enabled"] or not c["starter"] or f.get("stage") != "graduated":
        return False
    b, s = _n(f.get("buys_5m")), _n(f.get("sells_5m"))
    return b >= c["starter_min_buys"] and (b + 1) / (s + 1) >= c["starter_bs"] and _n(f.get("liq")) >= c["starter_min_liq"]


def start(w, tok):
    """Baseline when the coin goes on the watch list."""
    b, s = _n(tok.get("buys_5m")), _n(tok.get("sells_5m"))
    px = _n(tok.get("price_usd")) or w.get("ref")
    w["er"] = {"vol0": _n(tok.get("vol_5m")), "reads": [{"px": px, "bs": round((b + 1) / (s + 1), 2), "sells": s}],
               "hi": px, "lo": px, "low_i": 0, "low_bs": (b + 1) / (s + 1), "low_sells": s}


def read(w, tok, cfg, now_min):
    """One look at a watched setup. Returns ("buy", why) / ("drop", why) / (None, checks)."""
    c = conf(cfg)
    er = w.setdefault("er", {"vol0": _n(tok.get("vol_5m")), "reads": []})
    px = _n(tok.get("price_usd"))
    b, s = _n(tok.get("buys_5m")), _n(tok.get("sells_5m"))
    bs = (b + 1) / (s + 1)
    vol5, mcap = _n(tok.get("vol_5m")), _n(tok.get("mcap"))
    reads = er["reads"]
    prev = reads[-1]["px"] if reads else w.get("ref") or px
    reads.append({"px": px, "bs": round(bs, 2), "sells": s})
    i = len(reads) - 1
    # the pullback is measured from the latest high and the lowest read SINCE that high (not from where we started)
    if er.get("hi") is None or px > er["hi"]:
        er.update(hi=px, lo=px, low_i=i, low_bs=bs, low_sells=s)
    elif px <= er["lo"]:
        er.update(lo=px, low_i=i, low_bs=bs, low_sells=s)
    if len(reads) > 30:
        drop = len(reads) - 30
        del reads[:drop]
        er["low_i"] = max(0, er["low_i"] - drop)
    story = vol5 >= er["vol0"] * c["story_keep"] or (mcap > 0 and vol5 / mcap >= c["story_vm"])
    if now_min >= c["max_watch_min"]:
        return "drop", "watched 2h without a setup"
    if not story and px < w["ref"]:
        return "drop", "story died: volume gone while price sits under where we started"
    hi, lo = er["hi"], er["lo"]
    pulled = lo < hi and px < hi
    since_low = len(reads) - 1 - er["low_i"]
    floor = pulled and since_low >= c["floor_reads"] and px > lo
    turning = px > prev
    buyers = b >= s and bs >= (er["low_bs"] or 0)
    fading = s <= er["low_sells"]
    checks = {"pulled": pulled, "floor": floor, "turning": turning, "buyers": buyers, "fading": fading, "story": story}
    agree = sum((buyers, fading, story))
    if pulled and floor and turning and agree >= c["agree"]:
        dip = (lo / hi - 1) * 100 if hi else 0.0
        parts = [k for k in ("buyers", "fading", "story") if checks[k]]
        return "buy", (f"floor held {since_low} reads after a {dip:.0f}% pullback, turning up, "
                       + ", ".join({"buyers": "buyers back", "fading": "sellers fading", "story": "volume alive"}[k] for k in parts))
    return None, checks
