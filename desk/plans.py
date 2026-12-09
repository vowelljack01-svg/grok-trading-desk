"""CONVICTION PLANS (Jack, Dec 9 5:09 AM CT): "The bot needs to build every trade around a conviction score and either
Fade / Scalp / Day hold 30ish mins to multiple hours / Long hold multiple days (rare)". And 5:09 AM: "my word isn't gospel,
you have the data". So the plan is Jack's shape, the points come from the data, and every weight here is a lean to grade.

One score (0-100) per buy from what the desk sees at the fill, built from the Dec 7-9 coin study (270 scanned coins,
first-sight features vs 6 h outcome, picked on H1 and checked on H2) and Grok's 23 Nov-Dec one-day runners vs lookalikes:
  - pool / mcap < 0.1 ............ 0 of 41 runners (both halves)                -> big minus
  - 5m buys/sells < 1.1 .......... almost never ran                             -> big minus; >= 1.3 plus
  - 5m volume / mcap ............. survivors >= 0.5 at first sight              -> plus by tier
  - young pair (< 15 min) ........ most runners (and most rugs) are young        -> small plus (rugs handled by the plan cap)
  - pair >= 6 h old .............. 1 of 106 ran 2x                               -> minus
  - first-hour volume >= $230k ... Grok: runners' first 30 m median $394k vs $38k for lookalikes -> plus
  - proven runner (1h +80%, $150k) and early X authors (>= 5; survivors 9 and 16 vs <= 3) -> plus. Paid callers are fine.
  - 30 s tape: 25+ SOL bought -> plus; net dump -> minus.

Plan by score: fade (skip) < scalp < day hold < long hold. Holding is capped by the HOLD STATE finding (Dec 9: all 21
quick-exit rugs were new pairs < 45 min or re-entries): a risk-state coin starts as a scalp at most and earns the day hold
while held (green + score still high). Long hold also needs the safe state and graduation. While a trade is open the score
is re-read about once a minute on the mark data: up a level when it is green and the score holds, down a level (tighter
exits) when the score falls. Every move is written to t.plan_path. Graded daily by plan.
"""
import time

DEFAULTS = {
    "enabled": False, "fade_live": True,
    "fade_below": 20, "day_at": 55, "long_at": 80,
    # OLD AND QUIET = fade (Jack, Dec 9 6:21 AM CT, BITCAT: 13.6 h old pair, 5m volume < 5% of mcap, -17% in 35 s).
    # Pairs 6 h+ won 2 of 27 since the reset, and 45 min+ pairs lost about 2x per trade on both halves ("late").
    "fade_old_quiet": True,
    "rescore_s": 60, "up_day_pct": 10.0, "up_long_pct": 30.0, "up_min_open": 3.0,
    # exits per plan (stops/locks from the fill). Scalp keeps the playbook's own stop and exits and sells into the spike.
    "scalp": {"spike_pct": 20.0, "spike_frac": 0.5, "profit_locks": [[10.0, 5.0], [20.0, 12.0], [35.0, 22.0]],
              # ROOM (Jack, Dec 9 8:36 AM CT: "at least hold for 20 or 30 minutes... crypto dips are pretty big... a rug is a
              # rug"). The first room_min minutes a scalp has no -12% stop and no sell-flow exit: only rug exits (rug-size
              # dump, pool pulled beyond the price move, dev out, dead coin) and a room_floor_pct floor. After the window
              # the normal -12% stop comes back. Graded daily (t.room) against the same trades' POST_EXIT paths.
              "room": True, "room_min": 20.0, "room_floor_pct": 40.0},
    "day": {"floor_pct": 30.0, "activation_pct": 60.0, "trail_pct": 25.0, "time_stop_minutes": 360, "spike_pct": 20.0,
            "spike_frac": 0.5, "profit_locks": [[15.0, 6.0], [25.0, 12.0], [40.0, 22.0], [60.0, 35.0], [100.0, 55.0],
                                                [200.0, 120.0]]},
    "long": {"floor_pct": 50.0, "activation_pct": 100.0, "trail_pct": 35.0, "time_stop_minutes": 2880, "spike_pct": 50.0,
             "spike_frac": 0.33, "profit_locks": [[50.0, 15.0], [100.0, 50.0], [200.0, 120.0], [400.0, 250.0]]},
}
ORDER = ["fade", "scalp", "day", "long"]
LABEL = {"fade": "Fade", "scalp": "Scalp", "day": "Day hold", "long": "Long hold"}


def conf(cfg):
    c = {**DEFAULTS, **((cfg or {}).get("plans") or {})}
    for k in ("scalp", "day", "long"):
        c[k] = {**DEFAULTS[k], **(((cfg or {}).get("plans") or {}).get(k) or {})}
    return c


def _f(x, d=None):
    try:
        return float(x) if x is not None else d
    except (TypeError, ValueError):
        return d


def score(tok, tape=None, x=None):
    """tok: DexScreener-style token dict; tape: 30 s on-chain tape (buy_sol/sell_sol) or None; x: early X read or None.
    Returns {"score": 0-100, "parts": {name: points}}."""
    tok, tape = tok or {}, tape or {}
    parts = {}
    mc, liq = _f(tok.get("mcap"), 0), _f(tok.get("liq_usd"), 0)
    b, s = _f(tok.get("buys_5m")), _f(tok.get("sells_5m"))
    v5, v1h = _f(tok.get("vol_5m"), 0), _f(tok.get("vol_1h"), 0)
    age, c1h = _f(tok.get("pair_age_min")), _f(tok.get("chg_1h"), 0)
    if mc > 0:
        lm = liq / mc
        parts["pool"] = -40 if lm < 0.1 else (5 if lm >= 0.2 else 0)
        vm = v5 / mc
        parts["volume"] = 20 if vm >= 0.5 else 12 if vm >= 0.15 else 6 if vm >= 0.05 else -5
    if b is not None and s is not None:
        bs = (b + 1) / (s + 1)
        parts["buyers"] = -30 if bs < 1.1 else 15 if bs >= 1.6 else 10 if bs >= 1.3 else 0
    if age is not None:
        parts["age"] = 8 if age < 15 else 4 if age < 60 else -15 if age >= 360 else 0
        if age <= 60 and v1h >= 230000:
            parts["first_hour_vol"] = 15
    if c1h >= 80 and v1h >= 150000:
        parts["runner"] = 10
    bsol, ssol = _f(tape.get("buy_sol"), 0), _f(tape.get("sell_sol"), 0)
    if tape:
        if liq > 0 and (ssol - bsol) / (liq / 1000) >= 1.0:
            parts["tape"] = -20
        elif bsol >= 25:
            parts["tape"] = 10
    if (tape.get("cb_trend") or {}).get("match") == "mint":   # on a Coinbase trending / movers list (Jack, Dec 9)
        parts["coinbase"] = 5
    if x and int(x.get("new_10m") or 0) >= 10 and x.get("growth_ok", True):   # growth_ok: the read reached back past 10 min
        # X GROWTH, not the count (Grok #8, Dec 9 11:27Z): >= 10 new distinct authors in 10 min = 7/16 runners, 0/7 duds;
        # the raw author count was filled by raids and sniper-bot templates. No minus for zero X (SIS, BAWSAQ ran on none).
        parts["x_growth"] = 10
    sc = max(0, min(100, 30 + sum(parts.values())))
    return {"score": int(round(sc)), "parts": parts}


def level(sc, c):
    if sc < c["fade_below"]:
        return "fade"
    if sc >= c["long_at"]:
        return "long"
    if sc >= c["day_at"]:
        return "day"
    return "scalp"


def cap_for(trade):
    """Highest plan a trade may START in: risk state (pair < 45 min or a re-entry) starts as a scalp at most;
    long hold needs a graduated coin in the safe state."""
    if trade.get("hold_state") != "safe":
        return "scalp"
    if trade.get("stage") != "graduated":
        return "day"
    return "long"


def _min(a, b):
    return a if ORDER.index(a) <= ORDER.index(b) else b


def apply(trade, plan, c, base=None, keep_stop=False):
    """Set the trade's exits for this plan. Scalp keeps the playbook stop/exits (set at the fill) and sells into the spike."""
    base = base or trade["entry_ref"]
    p = c.get(plan) or {}
    trade["plan"] = plan
    trade["spike_pct"], trade["spike_frac"] = p.get("spike_pct"), p.get("spike_frac")
    if plan == "scalp":
        if trade.get("deep_hold") and isinstance(trade.get("thesis"), dict):   # brain on: down to scalp keeps the room floor
            st = base * (1 - float(p.get("room_floor_pct", 40.0)) / 100)
            trade["stop"] = max(trade.get("stop") or 0, st)
            trade["deep_floor_pct"] = float(p.get("room_floor_pct", 40.0))
        elif trade.get("deep_hold"):   # coming down from a hold: back to a normal stop, never below where the stop already is
            trade["deep_hold"] = 0
            st = base * (1 - 12.0 / 100)
            trade["stop"] = max(trade.get("stop") or 0, st)
        if not trade.get("profit_locks"):
            trade["profit_locks"] = p["profit_locks"]
        return trade
    st = base * (1 - p["floor_pct"] / 100)
    trade.update(stop=max(trade.get("stop") or 0, st) if keep_stop else st,
                 activation_price=base * (1 + p["activation_pct"] / 100), trail_pct=p["trail_pct"],
                 time_stop_minutes=p["time_stop_minutes"], partial_tp_pct=None, partial_frac=None,
                 profit_locks=p["profit_locks"], sell_spike_ratio=None, vol_fade_frac=None,
                 deep_hold=1, deep_floor_pct=p["floor_pct"])
    return trade


def give_room(trade, c, base=None):
    """Scalp ROOM at the fill: deep-hold exits (rug exits only) with a wide floor for the first room_min minutes."""
    p = c.get("scalp") or {}
    if not p.get("room") or trade.get("plan") != "scalp":
        return trade
    base = base or trade["entry_ref"]
    fl = float(p["room_floor_pct"])
    trade.update(stop=base * (1 - fl / 100), deep_hold=1, deep_floor_pct=fl, room=1, sell_spike_ratio=None, vol_fade_frac=None)
    return trade


def end_room(t, minutes_open, cfg):
    """After the room window: back to the normal scalp stop (-12% from the fill). Returns True when the room ended now."""
    if t.get("room") != 1 or t.get("plan") != "scalp":
        return False
    if isinstance(t.get("thesis"), dict) and ((cfg or {}).get("thesis") or {}).get("enabled", True):
        return False   # the conviction brain (desk/thesis.py) judges the hold from here: no clock, no -12% line
    c = conf(cfg)
    if minutes_open < float((c.get("scalp") or {}).get("room_min", 20.0)):
        return False
    t["room"] = 2
    t["deep_hold"] = 0
    base = t.get("entry_ref")
    if base:
        t["stop"] = max(t.get("stop") or 0, base * (1 - 12.0 / 100))
    return True


def at_open(trade, tok, tape, x, cfg):
    """Score + plan at the fill. Returns (plan, info). plan 'fade' means skip (when fade_live)."""
    c = conf(cfg)
    sc = score(tok, tape, x)
    raw = level(sc["score"], c)
    if c.get("fade_old_quiet") and sc["parts"].get("age", 0) < 0 and sc["parts"].get("volume", 0) < 0:
        raw = "fade"
        sc = {**sc, "why": "old and quiet (6 h+ pair, 5m volume < 5% of mcap)"}
    plan = raw if raw == "fade" else _min(raw, cap_for(trade))
    info = {"score": sc["score"], "parts": sc["parts"], "raw": raw, "cap": cap_for(trade), **({"why": sc["why"]} if sc.get("why") else {})}
    return plan, info


def stamp(trade, plan, info):
    trade["plan"] = plan
    trade["plan_score"] = info["score"]
    trade["plan_start"] = plan
    trade["plan_path"] = [{"min": 0.0, "plan": plan, "score": info["score"], "parts": info["parts"],
                           **({"capped_from": info["raw"]} if info["raw"] != plan else {})}]


def rescore(t, tok, mid, minutes_open, cfg, now=None):
    """Re-read the score on mark data (no tape, entry X read kept). Moves the plan up one level when the trade is green
    and the score supports it, down one level when the score falls below the current plan. Returns the new plan or None."""
    c = conf(cfg)
    if not c["enabled"] or not t.get("plan") or t["plan"] == "fade":
        return None
    now = now or time.time()
    if now - (t.get("_plan_rescored") or 0) < c["rescore_s"]:
        return None
    t["_plan_rescored"] = now
    x = ((t.get("entry_tape") or {}).get("x_early")) if isinstance(t.get("entry_tape"), dict) else None
    sc = score(tok, None, x)
    t["plan_score_now"] = sc["score"]
    lvl = level(sc["score"], c)
    cur = t["plan"]
    i, j = ORDER.index(cur), ORDER.index(lvl)
    gain = (mid / t["entry_ref"] - 1) * 100 if t.get("entry_ref") else 0
    new = None
    if j > i and cur != "long" and minutes_open >= c["up_min_open"]:
        nxt = ORDER[i + 1]
        need = c["up_day_pct"] if nxt == "day" else c["up_long_pct"]
        ok = gain >= need
        if nxt == "long":
            ok = ok and t.get("stage") == "graduated" and (_f(tok.get("pair_age_min"), 0) >= 45)
        if ok:
            new = nxt
    elif j < i and cur in ("day", "long"):
        new = ORDER[i - 1] if ORDER[i - 1] != "fade" else "scalp"
    if not new:
        return None
    apply(t, new, c, keep_stop=True)
    t.setdefault("plan_path", []).append({"min": round(minutes_open, 1), "plan": new, "score": sc["score"],
                                          "gain_pct": round(gain, 1), "parts": sc["parts"]})
    return new


def label(t):
    p = t.get("plan")
    if not p:
        return ""
    sc = t.get("plan_score")
    return f"{LABEL.get(p, p)}" + (f" (score {sc:.0f})" if sc is not None else "")
