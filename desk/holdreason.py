"""REASON TO HOLD (Dec 8, Jack: "The biggest hole I see is conviction ... if you would have just held shitcoin you'd be up
big. Put together a reason to hold and build upon that").

A fixed -12% stop sells every dip, the good ones too (Shitcoin: 9 stops on a coin that went $38k -> $300k). A blanket
-25% stop tested worse (Grok replay, 86 runner entries: -14.6% vs -11.4%/trade), so the hold is not a wider number: it is
EVIDENCE, checked on every mark while the trade sits under its stop:

  buyers   5m buys >= sells (DexScreener)                   - the crowd is still buying the dip
  volume   5m volume >= 60% of the 5m volume at entry       - interest has not dried up
  pool     liquidity >= 90% of the pool at entry           - nobody is pulling the pool
  flow     live stream, last 30 s: sold SOL <= 1.5x bought  - no dump happening right now
  runner   1h change at entry >= +80% (proven mover)        - the coin has shown it can run

Score = reasons present. Hold (skip the fixed stop) when score >= min_score (4 of 5) and price is above the hard floor
(-25% from fill). The hold breaks, and the trade sells, the first mark the score drops below min_score or the floor is hit.
Evidence exits (live sell flow, sell-pressure spike, volume faded, smart money selling, pool collapse) are untouched: they
are the reasons NOT to hold. Every hold is logged on the trade (hold_reason JSON) and graded: pnl at the first stop hit
vs the final exit = what holding earned or cost. Weights/thresholds are the first version; Claude + Grok refit them."""
import logging
import time

log = logging.getLogger("desk.hold")

DEFAULTS = {"enabled": True, "mode": "live", "min_score": 4, "floor_pct": 25.0, "vol_keep": 0.6, "liq_keep": 0.9,
            "flow_window_s": 30, "flow_max_sell_ratio": 1.5, "runner_chg_1h": 80.0,
            "dump_vm": 0.03, "dump_max_mcap": 200000.0}
# v1.1 (Dec 8 noon, Claude's own-pool study, 2,119 dips of -12..-20% after a +25% run, 249 coins, both halves):
# a small coin (< $200k) dipping on heavy volume (5m volume >= 3% of mcap) went another -25% first 50-64% of the time,
# median low -70% (rugs). Never hold that dip. Bigger coins with a quiet dip recovered to the high 55-62%.


def cfg_of(cfg):
    return {**DEFAULTS, **((cfg or {}).get("hold_reason") or {})}


def evidence(t, tok, flow, c, now=None):
    """Reasons present right now -> {name: bool or None (unknown)}."""
    now = now or time.time()
    b, s = tok.get("buys_5m"), tok.get("sells_5m")
    v5, v0 = tok.get("vol_5m"), t.get("entry_vol_5m")
    liq, l0 = tok.get("liq_usd"), t.get("liq_at_entry")
    ev = {"buyers": (b >= s) if b is not None and s is not None else None,
          "volume": (v5 >= v0 * c["vol_keep"]) if v5 is not None and v0 else None,
          "pool": (liq >= l0 * c["liq_keep"]) if liq and l0 else None,
          "flow": None,
          "runner": (float(t.get("entry_chg_1h") or 0) >= c["runner_chg_1h"])}
    if flow is not None:
        cut = now - c["flow_window_s"]
        bs = sum(x[2] for x in flow if x[0] >= cut and x[1])
        ss = sum(x[2] for x in flow if x[0] >= cut and not x[1])
        ev["flow"] = ss <= c["flow_max_sell_ratio"] * max(bs, 0.05) if (bs or ss) else True
    return ev


def stream_features(t, flow, now=None, window_s=60, sol_usd=None, since=None, watch=None, liq_sol=None, crowd=None):
    """Wallet-level picture of the dip from the live stream (the part the old data never had)."""
    if not flow:
        return None
    now = now or time.time()
    cut = now - window_s
    w = [x for x in flow if x[0] >= cut]
    buys = [x for x in w if x[1]]
    sells = [x for x in w if not x[1]]
    et = t.get("entry_tape") or {}
    if isinstance(et, str):
        try:
            import json
            et = json.loads(et)
        except ValueError:
            et = {}
    top = set(et.get("top_buyers") or [])
    try:
        from . import clock
        t0 = clock.parse(t["opened_at"]).timestamp()
    except Exception:
        t0 = 0
    top_sold = {x[3] for x in flow if not x[1] and x[3] in top and x[0] >= t0}
    early = {x[3] for x in flow if x[1] and t0 <= x[0] <= t0 + 60}           # bought in the first minute after our entry
    early_sold = {x[3] for x in flow if not x[1] and x[3] in early}
    last_buy = max([x[0] for x in flow if x[1]] or [0])
    liq = t.get("last_liq") or t.get("liq_at_entry")
    ms = max([x[2] for x in sells] or [0.0])
    after = [x for x in flow if since and x[0] > since]                         # dip buyers since the first stop hit
    extra = {"net_sol": round(sum(x[2] for x in buys) - sum(x[2] for x in sells), 3),
             "max_sell_pct_liq": round(ms * sol_usd / liq * 100, 2) if sol_usd and liq else None,
             "since_last_buy_s": round(now - last_buy, 1) if last_buy else None,
             "early_buyers": len(early), "early_sold": len(early_sold),
             "dip_buyers_after": len({x[3] for x in after if x[1]}) if since else None,
             "dip_buy_sol_after": round(sum(x[2] for x in after if x[1]), 3) if since else None}
    if watch:
        sold = {w: v for w, v in watch.items() if v[0]}
        bought = sum(v[2] for v in watch.values() if len(v) > 2)
        extra.update(top_sold_full=len(sold), top_sold_sol=round(sum(v[1] for v in sold.values()), 3),
                     top_sold_frac=round(sum(v[1] for v in watch.values()) / bought, 3) if bought else None,
                     top_exited=sum(1 for v in watch.values() if len(v) > 2 and v[2] and v[1] >= 0.8 * v[2]))
    if crowd is not None:   # new (never-seen) buyers per 10 min vs the 10 min before: is the crowd still arriving?
        a = sum(1 for x in crowd if now - 600 <= x <= now)
        b = sum(1 for x in crowd if now - 1200 <= x < now - 600)
        extra.update(new_buyers_10m=a, new_buyers_prev_10m=b, crowd_ratio=round(a / b, 2) if b else None)
    if liq_sol:
        extra["max_sell_pct_pool"] = round(ms / liq_sol * 100, 2)
    return {**extra, "buy_sol": round(sum(x[2] for x in buys), 3), "sell_sol": round(sum(x[2] for x in sells), 3),
            "buyers": len({x[3] for x in buys}), "sellers": len({x[3] for x in sells}),
            "max_sell": round(max([x[2] for x in sells] or [0.0]), 3), "max_buy": round(max([x[2] for x in buys] or [0.0]), 3),
            "top_buyers_known": len(top), "top_buyers_sold": len(top_sold), "n": len(w)}


def decide(t, tok, mid, flow, cfg, now=None, sol_usd=None, watch=None, liq_sol=None, crowd=None):
    """Called when the fixed stop-loss would fire. Returns (hold: bool, note: str). Records the evidence on the trade."""
    c = cfg_of(cfg)
    if not c["enabled"]:
        return False, ""
    base = t.get("fill_price") or t["entry_ref"]
    ev = evidence(t, tok, flow, c, now)
    score = sum(1 for v in ev.values() if v)
    pct = (mid / base - 1) * 100
    floor_hit = pct <= -c["floor_pct"]
    mc, v5 = tok.get("mcap"), tok.get("vol_5m")
    dump = bool(mc and v5 is not None and mc < c["dump_max_mcap"] and v5 / mc >= c["dump_vm"])
    # v1.2 (Grok replay, 2,771 trades): holding without the runner reason loses on 4 of 5 days (3/4 score 399 holds);
    # pool is the only single separator (liq < 90% of entry: 71% hit the floor) -> both required
    core = bool(ev.get("runner")) and ev.get("pool") is not False
    pre_veto = score >= c["min_score"] and not floor_hit and core
    hold = pre_veto and not dump
    h = t.get("hold_reason") or {}
    if not isinstance(h, dict):
        h = {}
    if pre_veto and dump:
        h["vetoed"] = "dump"   # shadow: graded at day end (Grok: small heavy dips are a coin flip, 48/49)
    if not h.get("first_hit_pct"):
        h.update(first_hit_pct=round(pct, 2), first_hit_at=now or time.time(), first_score=score,
                 first_evidence={k: v for k, v in ev.items()}, first_stream=stream_features(t, flow, now, sol_usd=sol_usd, watch=watch, liq_sol=liq_sol, crowd=crowd),
                 first_vm=round(tok["vol_5m"] / tok["mcap"], 4) if tok.get("vol_5m") is not None and tok.get("mcap") else None,
                 first_mcap=tok.get("mcap"),
                 # Grok (C): Shitcoin was holdable because the crowd was broad and steady (>= 40 buyers, buys/h not
                 # decaying, pool rising). Logged at the stop for the good-hold vs bad-hold grade.
                 first_tok={"buys_1h": tok.get("buys_1h"), "sells_1h": tok.get("sells_1h"), "buys_5m": tok.get("buys_5m"),
                            "sells_5m": tok.get("sells_5m"), "liq": tok.get("liq_usd"),
                            "buy_rate_vs_1h": round(tok["buys_5m"] * 12 / tok["buys_1h"], 2)
                            if tok.get("buys_5m") is not None and tok.get("buys_1h") else None,
                            "liq_vs_entry": round(tok["liq_usd"] / t["liq_at_entry"], 3)
                            if tok.get("liq_usd") and t.get("liq_at_entry") else None})
    h["last_stream"] = stream_features(t, flow, now, sol_usd=sol_usd, since=h.get("first_hit_at"), watch=watch, liq_sol=liq_sol, crowd=crowd)
    h.update(last_score=score, last_pct=round(pct, 2), marks=h.get("marks", 0) + 1, mode=c["mode"],
             would_hold=bool(h.get("would_hold")) or hold, low_pct=min(h.get("low_pct", 0.0), round(pct, 2)))
    have = [k for k, v in ev.items() if v]
    miss = [k for k, v in ev.items() if not v]
    note = f"score {score}/5 (have {','.join(have) or '-'}; missing {','.join(miss) or '-'})"
    if floor_hit:
        note += f", floor -{c['floor_pct']:.0f}% hit"
    if dump:
        note += f", dump on a small coin (5m vol {v5 / mc:.0%} of mcap)"
    if not core:
        note += ", needs runner + pool"
    if c["mode"] != "live":
        h["shadow"] = True
        t["hold_reason"] = h
        return False, note
    if hold:
        h["held"] = True
    elif h.get("held"):
        h["broke"] = note
    t["hold_reason"] = h
    return hold, note
