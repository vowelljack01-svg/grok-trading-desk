"""CONVICTION BRAIN: hold on reasons, not on % lines (Jack, Dec 9 8:41 AM CT: "the key with this bot is not to get hung up
on percentages... It is the conviction brain" and "if you're off by a minute or off by 1%... it fell right through the
floor").

Every trade writes down its thesis at the fill: what the coin looked like when we bought (volume, buyers, flow, pool) and the
story (meta, X heat). On every mark the brain re-reads four things a trader watches:

  story  - is the coin still being traded? 5m volume keeps >= story_keep of the entry level, or stays busy vs its mcap
  floor  - pool not pulled beyond what the price move explains, and no breakdown: the last 3-minute low is more than
           lower_low_pct under the one before it and the price hasn't reclaimed that earlier low
  crowd  - buyers still coming (5m buy count >= crowd_keep of entry) and the key early holders haven't left (< 3 out)
  flow   - buyers still at least matching sellers on the 5m count (buys/sells >= flow_min)

The trade holds while the thesis holds. It sells when the thesis BREAKS (<= break_at checks true with floor or crowd among
the lost, or floor AND crowd both lost) on break_reads reads in a row while the trade is red and past the scalp room (green trades are run by the locks/trail, which only bank profit). Rug exits (rug-size dump,
liquidity pulled, dev out) and a wide safety floor stay underneath as the net, never as the reason to sell a normal dip.
Every read is kept on the trade (t.thesis) so the day-end replay grades the brain against POST_EXIT, by check.
"""
import logging

log = logging.getLogger("desk.thesis")

DEFAULTS = {"enabled": True, "story_keep": 0.35, "story_vm": 0.05, "pool_keep": 0.85, "lower_low_pct": 5.0,
            "bucket_min": 3.0, "crowd_keep": 0.35, "holders_out_max": 3, "flow_min": 0.85,
            "break_at": 1, "break_reads": 2, "keep_reads": 40, "vote_after_min": 20.0, "need_core_lost": True}


def conf(cfg):
    return {**DEFAULTS, **((cfg or {}).get("thesis") or {})}


def _f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def open_thesis(trade, tok, tape=None, cfg=None):
    """At the fill: the reasons we bought, kept as the baseline the brain re-reads against."""
    c = conf(cfg)
    if not c["enabled"]:
        return None
    tape = tape or {}
    x = tape.get("x_early") or {}
    b, s = _f(tok.get("buys_5m"), 0), _f(tok.get("sells_5m"), 0)
    th = {"base": {"vol5": _f(tok.get("vol_5m"), 0), "buys5": b, "bs5": round((b + 1) / (s + 1), 2),
                   "liq": _f(tok.get("liq_usd"), 0), "mcap": _f(tok.get("mcap"), 0),
                   "buy_sol": tape.get("buy_sol"), "buyers": tape.get("buyers")},
          "story": {"x_heat": x.get("heat"), "authors": x.get("authors"), "meta": (trade.get("entry_reason") or "")[:120]},
          "lows": [], "reads": [], "weak": 0, "score": 4}
    why = [f"volume ${th['base']['vol5']:,.0f}/5m", f"buyers {b:.0f} vs sellers {s:.0f}/5m", f"pool ${th['base']['liq']:,.0f}"]
    if x.get("heat") in ("hot", "hot_unverified"):
        why.append(f"X talk {x.get('authors')} accounts")
    th["why"] = ", ".join(why)
    trade["thesis"] = th
    return th


def read(t, tok, mid, minutes_open, cfg=None, holders_out=0):
    """Re-read the thesis on a mark. Returns (exit_reason or None, checks dict)."""
    c = conf(cfg)
    th = t.get("thesis")
    if not c["enabled"] or not isinstance(th, dict) or not mid:
        return None, None
    base = th.get("base") or {}
    e = _f(t.get("entry_ref"), 0)
    v5, mc = _f(tok.get("vol_5m")), _f(tok.get("mcap"), 0)
    b, s = _f(tok.get("buys_5m")), _f(tok.get("sells_5m"))
    liq = _f(tok.get("liq_usd"))
    # floor: 3-minute lows; a breakdown is a lower 3-min low (> lower_low_pct under the previous) not yet reclaimed
    lows = th.setdefault("lows", [])
    k = int(minutes_open // c["bucket_min"])
    if len(lows) <= k:
        lows.extend([None] * (k + 1 - len(lows)))
    lows[k] = mid if lows[k] is None else min(lows[k], mid)
    done = [x for x in lows[:k] if x is not None]
    lower = 1 - c["lower_low_pct"] / 100
    broke_down = len(done) >= 2 and done[-1] < done[-2] * lower and mid < done[-2]
    pool_ok = True
    if liq and base.get("liq") and e:
        pool_ok = liq >= base["liq"] * (max(mid, 1e-18) / e) ** 0.5 * c["pool_keep"]
    checks = {
        "story": v5 is None or (base.get("vol5") and v5 >= base["vol5"] * c["story_keep"]) or (mc and v5 / mc >= c["story_vm"]),
        "floor": bool(pool_ok and not broke_down),
        "crowd": (b is None or not base.get("buys5") or b >= base["buys5"] * c["crowd_keep"]) and holders_out < c["holders_out_max"],
        "flow": b is None or s is None or (b + 1) / (s + 1) >= c["flow_min"],
    }
    checks = {k_: bool(v_) for k_, v_ in checks.items()}
    score = sum(checks.values())
    red = e and mid < e
    # Grok #8 14:43Z: 30-s/5m flow is the noisiest check, so a break needs floor or crowd among the lost; and inside the
    # scalp room (first vote_after_min) only rug exits + the floor act, so the brain doesn't bring back an early stop.
    core_lost = not checks["floor"] or not checks["crowd"]
    # Grok #8 14:50Z: floor AND crowd both gone is a broken thesis even if volume and flow still pass (2/4).
    broken = (score <= c["break_at"] and (core_lost or not c["need_core_lost"])) or (not checks["floor"] and not checks["crowd"])
    can_vote = minutes_open >= c["vote_after_min"]
    th["weak"] = (th.get("weak", 0) + 1) if (broken and red and can_vote) else 0
    pct = round((mid / e - 1) * 100, 1) if e else None
    if score != th.get("score"):
        log.info("THESIS %s %.1f min %+.1f%%: %d/4 %s", t.get("symbol"), minutes_open, pct or 0, score,
                 " ".join(f"{k_}{'+' if v_ else '-'}" for k_, v_ in checks.items()))
    th["score"] = score
    reads = th.setdefault("reads", [])
    reads.append({"min": round(minutes_open, 1), "pct": pct, "score": score, **{k_: int(v_) for k_, v_ in checks.items()}})
    del reads[:-c["keep_reads"]]
    if th["weak"] >= c["break_reads"]:
        lost = [k_ for k_, v_ in checks.items() if not v_]
        th["broke"] = {"min": round(minutes_open, 1), "pct": pct, "lost": lost}
        return f"thesis broke ({', '.join(lost)} gone, {score}/4 still true)", checks
    return None, checks


def label(t):
    th = t.get("thesis")
    if not isinstance(th, dict):
        return ""
    return th.get("why") or ""
