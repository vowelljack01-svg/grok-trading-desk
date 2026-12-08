"""Grok's exit tells (Dec 8, PR #8 (D)), SHADOW ONLY: recorded at each new live high, graded at day end.

1 early holders sell into strength: top_sold_frac up >= 0.10 since the previous peak
2 buy size shrinks while the buy count holds: SOL per buy down >= 30%, buys >= 80% of the previous peak's
4 higher high on less flow: new high on less buy SOL (60 s) than the previous peak
Rule under test: two of 1/2/4 together -> trim or tighten. We log the price % at the first two-tell moment
(t["exit_tells"]["first2_pct"]) so day end can compare it with the actual exit.
"""
import time

MIN_GAP_S = 15
KEEP = 10


def _snap(t, flow, now, watch, crowd, pct):
    w = [x for x in flow if x[0] >= now - 60]
    buys = [x for x in w if x[1]]
    bsol = sum(x[2] for x in buys)
    s = {"at": round(now), "pct": round(pct, 2), "buys": len(buys), "buy_sol": round(bsol, 3),
         "sol_per_buy": round(bsol / len(buys), 4) if buys else None}
    if watch:
        bought = sum(v[2] for v in watch.values() if len(v) > 2)
        s["top_sold_frac"] = round(sum(v[1] for v in watch.values()) / bought, 3) if bought else None
    if crowd is not None:
        s["new_buyers_10m"] = sum(1 for x in crowd if now - 600 <= x <= now)
    return s


def tells(prev, cur):
    out = []
    if prev.get("top_sold_frac") is not None and cur.get("top_sold_frac") is not None \
            and cur["top_sold_frac"] - prev["top_sold_frac"] >= 0.10:
        out.append("holders_selling")
    if prev.get("sol_per_buy") and cur.get("sol_per_buy") is not None and prev["buys"] \
            and cur["sol_per_buy"] <= 0.7 * prev["sol_per_buy"] and cur["buys"] >= 0.8 * prev["buys"]:
        out.append("size_shrinking")
    if prev.get("buy_sol") and cur["pct"] > prev["pct"] and cur["buy_sol"] < prev["buy_sol"]:
        out.append("high_on_less_flow")
    return out


def on_high(t, flow, pct, now=None, watch=None, crowd=None):
    """Call on a new live high. Mutates t["exit_tells"]. Never raises into the caller's loop."""
    if not flow:
        return
    now = now or time.time()
    et = t.get("exit_tells")
    if not isinstance(et, dict) or not isinstance(et.get("peaks"), list):   # None after a db reload
        et = t["exit_tells"] = {"peaks": []}
    peaks = et["peaks"]
    if peaks and now - peaks[-1]["at"] < MIN_GAP_S:
        return
    cur = _snap(t, flow, now, watch, crowd, pct)
    if peaks:
        cur["tells"] = tells(peaks[-1], cur)
        if len(cur["tells"]) >= 2 and "first2_pct" not in et:
            et.update(first2_pct=cur["pct"], first2_at=cur["at"], first2_tells=cur["tells"])
    peaks.append(cur)
    del peaks[:-KEEP]
