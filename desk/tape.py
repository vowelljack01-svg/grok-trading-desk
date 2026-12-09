"""Tape check: the last look before a paper buy, on the live on-chain trade stream (paper only, never sends a trade).

Why (Dec 8, 501 closed trades): stop-loss exits lost $497.81, more than the whole -$414 loss. Stops at -12/-15% filled at a
median -22.8%, and 77 of them hit inside the first minute. The bot buys on DexScreener prices that move every ~25-30 s, so
it often buys a coin that is already falling on-chain, at a price that no longer exists. A disciplined trader looks at the
tape before clicking buy. This does the same with the free pump.fun / PumpSwap stream (desk/smartmoney.py):

  1. fresh   - the coin traded on-chain in the last `fresh_s` seconds and the stream is live (else: stale price, no buy)
  2. not falling - the live on-chain price is not more than `max_below_pct` under the price the bot was about to pay
  3. not chasing - the live price is not more than `max_above_pct` over it (the DexScreener price is stale and the move
                   already ran)
  4. buyers in control - over the last `flow_s` seconds, SOL sold <= `max_sell_ratio` x SOL bought (when at least
                   `min_flow_sol` SOL traded), and at least `min_buyers` different wallets bought

Marks and stops run on the quote, so a buy records the quote as its entry reference. When the live price is far above
the quote ("chasing"), the paper fill is charged at the live price (pay_px) while stops stay on the quote, so a stale quote
never hands a paper trade a head start the chain did not offer (Grok, Dec 8).
mode "enforce" blocks on the rules in `enforce_rules` (others are recorded only); "shadow" records the verdict on the trade but never blocks. Every verdict is stored on the trade
(entry_tape) and every block is logged as TAPE_BLOCK, so the rule can be judged in dollars later."""
import json, logging, threading, time

log = logging.getLogger("desk.tape")

DEFAULTS = {"enabled": True, "mode": "enforce", "fresh_s": 20, "max_below_pct": 6.0, "max_above_pct": 15.0,
            "flow_s": 30, "min_flow_sol": 0.5, "max_sell_ratio": 1.5, "min_buyers": 2, "fill_at_worse": False, "max_dev_pct": 50.0,
            "require_live": True,
            # per-stage minimum buying in the flow window (Grok, Dec 8 9:19 AM CT: curve coins with < 3 SOL bought in 30 s
            # n28 0 wins, < 6 buyers n23 0 wins, >= 30 SOL n7 57% wins). Busy curve coins still trade; thin ones wait a scan.
            "stage_min": {"bonding_curve": {"buy_sol": 10.0, "buyers": 6}},
            # per-playbook minimum SOL bought in the flow window (Grok + Claude, Dec 8 10:05 AM CT: graduated_trend with
            # < 5 SOL bought in 30 s n14 -$10.40 0 wins; all playbooks < 5 SOL n35, 0 winners)
            "playbook_min": {},          # config.json: {"graduated_trend": {"buy_sol": 5.0}}
            "shadow_min_buy_sol": 5.0,
            # entry floor (Dec 8 day end, Grok's grade of 103 closed trades): entries with < 1 SOL bought in the 30 s
            # window n19, 0 wins, -$22.80 (best MFE +10%); >= 1 SOL n84, 16 wins, -$0.59/trade. Not a trade cut: the coin
            # is re-checked next scan and buys once real buying shows up.
            "min_buy_sol_all": 1.0, "min_buyers_all": 0,   # config.json sets 30 (#99)   # recorded on every buy (would_thin_all) to grade a global floor on Dec 9
            # rules that block in enforce mode; the rest are recorded only (would_block) so they can be judged in $
            # fragile (Dec 8 2:30 PM CT, Jeje): the few wallets that just made the pop hold enough to push price through our
            # -12% stop by themselves. Jeje: $10.4k pool, 3 wallets bought ~2.4 SOL each in 40 s, we bought the exact top,
            # one 4 SOL sell = -12% stop in 40 s. A pop on a deep pool or a crowd still trades; this one waits for the
            # pullback / higher-low entry instead of buying the top.
            "fragile_top_n": 3, "fragile_pool_pct": 6.0,
            # Grok 2:37 PM CT: liq_usd counts both pool sides, so the crew that can push a 12% stop alone is ~3.2% of
            # liq_usd ((1/sqrt(1-s)-1)/2), not 6%. Shadow line recorded on every buy (would_fragile_tight); grade Dec 9
            # in net $ (buys at 3.2-6% vs < 3.2%) before tightening the enforced line.
            "fragile_shadow_pct": 3.2,
            # Grok 2:38 PM CT recheck at the live sol_usd (~$60): Jeje was 4.2% (under 6%), and today's >=3.1% pops were
            # the BETTER bucket (n5 -$0.36/trade vs n13 -$0.97). So 'fragile' is record-only until a Dec 9 grade.
            "enforce_rules": ["no_live", "mismatch", "stale", "falling", "sellers", "buyers", "thin"]}


def cfg_of(cfg):
    return {**DEFAULTS, **((cfg or {}).get("tape") or {})}


def read(desk, mint, now=None):
    """Live state for one mint from the stream: {px_usd, age_s, buy_sol, sell_sol, buyers, n} or {why}."""
    sm = getattr(desk, "smart", None)
    if sm is None:
        return {"why": "no stream"}
    sol_usd = getattr(sm, "sol_usd", None)
    if not sol_usd:
        return {"why": "no SOL/USD"}
    now = now or time.time()
    lock = getattr(sm, "lock", None)
    with (lock if lock is not None else threading.RLock()):
        st = sm.led.mints.get(mint)
        if not st or not st.get("px"):
            return {"why": "coin not seen on-chain"}
        last, px, flow = st.get("last") or 0, st["px"], list(st.get("flow") or ())
    return {"px_usd": px * sol_usd, "age_s": round(now - last, 1), "flow": flow, "now": now, "sol_usd": sol_usd}


def check(desk, tok, cfg=None, now=None):
    """(ok, reason, info). ok=True also when mode is shadow (info['would_block'] says what enforce would do)."""
    c = cfg_of(cfg if cfg is not None else getattr(desk, "cfg", {}))
    if not c["enabled"]:
        return True, "tape check off", {"mode": "off"}
    ref = float(tok.get("price_usd") or 0)
    r = read(desk, tok.get("mint"), now)
    info = {"mode": c["mode"], "ref_px": ref}
    why = rule = None
    if "why" in r:
        info["live"] = False
        if c["require_live"]:
            why, rule = f"no live on-chain price ({r['why']})", "no_live"
    else:
        info.update(live=True, live_px=r["px_usd"], age_s=r["age_s"])
        cut = r["now"] - c["flow_s"]
        b = s = 0.0
        buyers = set()
        for ts, buy, sol, w in r["flow"]:
            if ts >= cut:
                if buy:
                    b += sol
                    buyers.add(w)
                else:
                    s += sol
        dev = (r["px_usd"] / ref - 1) * 100 if ref > 0 else 0.0
        info.update(dev_pct=round(dev, 2), buy_sol=round(b, 3), sell_sol=round(s, 3), buyers=len(buyers))
        # conviction brain (Dec 8): the biggest buyers in the stream window at entry ("key holders"), so a later stop
        # can see whether they are the ones selling (desk/holdreason.py stream features)
        tb = {}
        for ts, buy, sol, w in r["flow"]:
            if buy and w:
                tb[w] = tb.get(w, 0.0) + sol
        top_ = sorted(tb.items(), key=lambda kv: -kv[1])[:10]
        info["top_buyers"] = [w for w, _ in top_]
        info["top_buyers_sol"] = [round(v, 4) for _, v in top_]
        liq_ = float(tok.get("liq_usd") or 0)
        topn_usd = sum(v for _, v in top_[:int(c["fragile_top_n"])]) * float(r.get("sol_usd") or 0)
        info["top_pool_pct"] = round(topn_usd / liq_ * 100, 2) if liq_ > 0 else None
        if info["top_pool_pct"] is not None:
            info["would_fragile_tight"] = info["top_pool_pct"] >= float(c["fragile_shadow_pct"])
        # entry selection features (Dec 8, never-green study): one whale making the pop vs a crowd; crowd arriving or not
        fl = list(r["flow"])
        now_ = r["now"]
        info["max_buy_sol"] = round(max([x[2] for x in fl if x[1] and x[0] >= cut] or [0.0]), 3)
        seen_, new10, new_prev = set(), set(), set()
        for ts_, buy_, sol_, w_ in sorted(fl, key=lambda x: x[0]):
            if buy_ and w_ not in seen_:
                seen_.add(w_)
                if ts_ >= now_ - 600:
                    new10.add(w_)
                elif ts_ >= now_ - 1200:
                    new_prev.add(w_)
        info.update(new_buyers_10m=len(new10), new_buyers_prev_10m=len(new_prev),
                    flow_span_s=round(now_ - fl[0][0], 1) if fl else None)
        if abs(dev) > c["max_dev_pct"]:
            # live vs quote this far apart = a wrong pool or price unit, not a real move (Dec 8: LONG +383%, BISONS +472%
            # filled at the live price and marked at -96/-99% on the quote). Never trade on a mismatched price.
            rule = "mismatch"
            why = f"price mismatch: live {dev:+.0f}% vs quote"
        elif r["age_s"] > c["fresh_s"]:
            rule = "stale"
            why = f"stale: last on-chain trade {r['age_s']:.0f}s ago"
        elif dev < -c["max_below_pct"]:
            rule = "falling"
            why = f"already falling: live price {dev:+.1f}% vs the price it would pay"
        elif dev > c["max_above_pct"]:
            rule = "chasing"
            why = f"chasing: live price {dev:+.1f}% above the quoted price"
        elif b + s >= c["min_flow_sol"] and s > c["max_sell_ratio"] * b:
            rule = "sellers"
            why = f"sellers in control: {s:.2f} SOL sold vs {b:.2f} bought in {c['flow_s']}s"
        elif len(buyers) < c["min_buyers"]:
            rule = "buyers"
            why = f"only {len(buyers)} buyer(s) in {c['flow_s']}s"
        elif info["top_pool_pct"] is not None and tok.get("stage") != "bonding_curve" \
                and info["top_pool_pct"] >= float(c["fragile_pool_pct"]) and "fragile" in (c.get("enforce_rules") or ()):
            # #101: only when enforced. As a record-only rule it used to end this elif chain, so the thin and crowd
            # checks below never ran (Dec 9 overnight: 16 of 32 trades bought with 3-29 buyers past the #99 crowd gate).
            rule = "fragile"
            why = (f"fragile pop: top {int(c['fragile_top_n'])} fresh buyers hold {info['top_pool_pct']:.1f}% of the "
                   f"${liq_:,.0f} pool, enough to dump it through our stop; wait for the pullback")
        else:
            sm = (c.get("stage_min") or {}).get(tok.get("stage")) or {}
            pm = (c.get("playbook_min") or {}).get(tok.get("playbook")) or {}
            if b < float(c.get("min_buy_sol_all") or 0):
                rule = "thin"
                why = f"thin: only {b:.2f} SOL bought in {c['flow_s']}s (needs {float(c['min_buy_sol_all']):g})"
            elif len(buyers) < int(c.get("min_buyers_all") or 0):
                # CROWD (#99, Dec 8 night): Dec 8's 200 trades, entries with 30+ distinct buyers in the 30 s window lost
                # -$0.45/tr before 2 PM CT and -$0.35/tr after (held-out) vs -$0.76 / -$1.04 under 30. Both deep-hold rugs
                # (RWA 4 buyers, AMEP 25) were under 30. Not a ban: the coin is re-checked every scan and buys when it fills.
                rule = "crowd"
                why = f"no crowd yet: {len(buyers)} buyers in {c['flow_s']}s (waits for {int(c['min_buyers_all'])})"
            elif b < float(sm.get("buy_sol") or 0) or len(buyers) < int(sm.get("buyers") or 0):
                rule = "thin"
                why = f"thin {tok.get('stage')}: {b:.1f} SOL bought by {len(buyers)} buyers in {c['flow_s']}s"
            elif b < float(pm.get("buy_sol") or 0):
                rule = "thin"
                why = f"thin {tok.get('playbook')}: {b:.1f} SOL bought in {c['flow_s']}s (needs {float(pm['buy_sol']):g})"
        if "buy_sol" in info and c.get("shadow_min_buy_sol"):
            info["would_thin_all"] = info["buy_sol"] < float(c["shadow_min_buy_sol"])
    info["would_block"] = why
    info["rule"] = rule
    block = bool(why) and c["mode"] == "enforce" and rule in (c.get("enforce_rules") or ())
    info["blocked"] = block
    log.info("TAPE_%s %s %s: %s", "BLOCK" if block else ("SHADOW_BLOCK" if why else "OK"),
             tok.get("symbol"), tok.get("mint"), json.dumps(info, default=str))
    if block:
        return False, why, info
    return True, why or "tape ok", info


def fill_ref(tok, info, cfg=None):
    """Price to buy at: the higher of the quoted and live prices when fill_at_worse (never better than the market)."""
    c = cfg_of(cfg)
    ref = float(tok.get("price_usd") or 0)
    live = info.get("live_px")
    if c["fill_at_worse"] and live and ref and info.get("mode") == "enforce":
        return max(ref, live)
    return ref


def pay_px(tok, info, cfg=None):
    """Price the paper buy actually pays: the live price when the quote is stale-low by more than max_above_pct
    (and within max_dev_pct, i.e. not a mismatch), else the quote. Entry reference / stops stay on the quote."""
    c = cfg_of(cfg)
    ref = float(tok.get("price_usd") or 0)
    live = info.get("live_px")
    if live and ref and info.get("rule") == "chasing" and live > ref:
        return live
    return ref
