"""TRADE BRAIN: the AI trader's own learned model (Jack Dec 12 9:20 PM CT: "These brains need to be ultra smart and learning
and having depth every day ... making advanced decisions"; "I don't want it to be scared ... build conviction and be smart
and make educated decisions instead of decisions based on fear").

What it is. Our own model, trained only on our own data, that gives every look of the AI trader a calibrated read:
  p_take   odds the coin goes +20% before it falls 35%, within 30 min of the look (the first-passage label of
           callfollow.anchor, taken from the coin's own price path, never from our position),
  p_floor  odds it falls 35% (or rugs) first,
  ev_pct   expected % after costs = 20*p_take - 35*p_floor + (end move when neither) - cost,
  rank     where this look sits among recent looks (top 10% = strongest conviction).
The LLMs (Haiku/Sonnet meme, story, value, p_take) are INPUTS here, next to flow, tape, holders, dev, chart, X and the call
bot's score. The brain does the weighing; the LLM judges what a formula can't (picture, name, story).

Two models, each for both targets:
  pre   market facts only (known before the AI answers) -> a "BRAIN READ" note in the AI's ask,
  post  the same facts + the AI's own answer -> conviction sizing after a BUY.

How it learns. Every AI look stores ~60 decision-time facts with its anchor (callfollow.anchor feats["bf"]); when the label
resolves the row goes to table brain_rows. Every refit_h hours (and soon after boot) it refits on the latest rows in a
child process (pure-python gradient-boosted trees, desk/gbt.py, so the trading threads never wait):
  walk-forward: fit on the oldest 60% -> predict the next 20%; fit on the oldest 80% -> predict the last 20%. Those two
  unseen blocks are the two halves every claim is judged on. Then a final fit on everything is what runs live.
It never trusts itself on faith. Status climbs only on evidence (effect + 90% bootstrap interval, reconcile.diff_ci; no fixed
sample-size cutoffs, small samples just give wide intervals):
  shadow   reads are logged with every look and graded, nothing else changes,
  advise   its top-ranked looks beat the average look in EV in BOTH unseen halves (the ranking is real) -> the AI sees the
           BRAIN READ note on every ask,
  live     on top of that it beats the AI's own p_take (paired Brier, interval above zero) and its top picks out-earn the AI's
           BUYs -> conviction sizing on BUYs (bigger on strong reads, smaller on weak ones; never a block).
It can also step down: every refit re-checks, and the daily scorecard grades the reads it actually gave live (tb_pre /
tb_post stored on each anchor) against the AI's p_take per CT day, today vs yesterday. Rug-safety exits and blocks stay in
code; the brain never turns them off.
Logs TRADEBRAIN_FIT / TRADEBRAIN_DAY. State in meta trade_brain. /api/tradebrain.
"""
import json
import logging
import math
import threading
import time

log = logging.getLogger("desk.tradebrain")

DEFAULTS = {"on": True, "refit_h": 1.0, "first_delay_s": 300.0, "days": 7.0, "max_rows": 12000, "min_rows": 300,
            "cost_pct": 4.8, "up": 20.0, "dn": -35.0, "n_trees": 120, "depth": 3, "lr": 0.06,
            "size_tilt": True, "tilt_max": 1.5, "tilt_min": 0.6, "level": 0.90,
            # LET IT WORK (Jack Dec 12 9:32 PM CT: "Let it go right now. Don't let it just watch ... It's paper. We have to
            # experiment"): force_live acts on every read now (note to the AI, conviction sizing, brain buys) while the
            # evidence status is still earned and reported next to it ("earned"). Off = back to evidence-gated.
            "force_live": True, "boot_from_calls": True, "brain_buy": True, "brain_buy_ranks": ["top10", "top20"],
            "brain_buy_size_pct": {"top10": 6, "top20": 4}}
CFG = dict(DEFAULTS)
MISSING = -999.0
STATE = {"m": None}
_LOCK = threading.Lock()

PRE = ("mcap", "liq", "liq_mcap", "v5", "v1h", "v5_mcap", "v5_pace", "chg5", "chg1h", "bs5", "bs1h", "trades5", "per_trade",
       "age", "curve", "top1", "top10", "holders", "dex_paid", "boosts", "call_score", "p_runner", "dev_launches", "pace_sol",
       "early10", "early20", "micro", "dup", "dev_sold_frac", "sm_n", "flow_buy", "flow_sell", "flow_buyers",
       "live", "t30_b", "t30_s", "t30_buyers", "t30_sellers", "t5_b", "t5_s", "t5_buyers", "t5_sellers", "t5_net", "new10",
       "new_ratio", "last_trade_s", "pool_sol", "dev_bought", "dev_sold_tok", "dev_sold", "dev_net", "dev_out", "dev_absorb",
       "dev_since_sell", "surge30", "two_sided", "pnl_ring", "other_pad",
       "eflags", "reoffer", "watched", "x_heat", "x_authors", "x_posts", "x_first_min", "x_news", "h2")
# h2 = 1 on boot rows (call book, 2 h path label), 0 on our own 30-min first-passage looks and on every live read, so the
# trees keep the two horizons apart instead of mixing them (ChatGPT review #8 7645499217).
# hour of day is recorded (hr_sin/hr_cos) but not learned yet: with ~2 days of data it was the top split (first live fit
# 03:40Z Dec 12), i.e. it learned "which session" rather than "which coin". Add it back once a week of looks exists.
AI = ("ai_buy", "ai_watch", "ai_value", "ai_p_take", "ai_meme", "ai_story", "ai_reasons", "ai_size")
POST = PRE + AI


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _lg(v):
    x = _f(v)
    return None if x is None else math.log1p(max(x, 0.0))


def _ratio(a, b):
    a, b = _f(a), _f(b)
    if a is None and b is None:
        return None
    return math.log(((a or 0.0) + 1.0) / ((b or 0.0) + 1.0))


def features(tok, snap=None, out=None, now=None):
    """Decision-time facts of one AI look as {name: float|None}. Missing stays None (the trees learn 'not known')."""
    d_ = lambda v: v if isinstance(v, dict) else {}   # live data mixes notes (strings) into dicts: never trust a shape
    t = d_(tok)
    s = d_(t.get("_src"))
    sn = d_(snap)
    lt = d_(sn.get("live_tape"))
    t30 = d_(lt.get("30s"))
    t5 = d_(lt.get("5m"))
    dev = d_(lt.get("dev"))
    st = d_(sn.get("story"))
    x = d_(st.get("x"))
    br = d_(s.get("brain"))
    mc, lq = _f(t.get("mcap")), _f(t.get("liq_usd") if t.get("liq_usd") is not None else t.get("liq"))
    v5, v1 = _f(t.get("vol_5m")), _f(t.get("vol_1h"))
    b5, s5 = _f(t.get("buys_5m")), _f(t.get("sells_5m"))
    n5 = (b5 or 0) + (s5 or 0) if (b5 is not None or s5 is not None) else None
    g = lambda k: _f(t.get(k)) if t.get(k) is not None else _f(br.get(k))
    now = time.time() if now is None else now
    try:
        from zoneinfo import ZoneInfo
        import datetime as dt
        dtm_ = dt.datetime.fromtimestamp(now, ZoneInfo("America/Chicago"))
        hr = dtm_.hour + dtm_.minute / 60
    except Exception:
        hr = ((now / 3600) - 6) % 24
    nb, npv = _f(lt.get("new_buyers_10m")), _f(lt.get("new_buyers_prev_10m"))
    f = {"mcap": _lg(mc), "liq": _lg(lq), "liq_mcap": (lq / mc if lq is not None and mc else None),
         "v5": _lg(v5), "v1h": _lg(v1), "v5_mcap": (v5 / mc if v5 is not None and mc else None),
         "v5_pace": (v5 * 12 / v1 if v5 is not None and v1 else None), "chg5": _f(t.get("chg_5m")), "chg1h": _f(t.get("chg_1h")),
         "bs5": _ratio(b5, s5), "bs1h": _ratio(t.get("buys_1h"), t.get("sells_1h")), "trades5": _lg(n5),
         "per_trade": (v5 / n5 if v5 is not None and n5 else None), "age": _lg(t.get("pair_age_min")),
         "curve": (1.0 if t.get("stage") == "bonding_curve" else 0.0) if t.get("stage") else None,
         "top1": g("top1_pct"), "top10": g("top10_pct"), "holders": _lg(t.get("holders")),
         "dex_paid": 1.0 if t.get("dex_paid") else 0.0, "boosts": _f(t.get("boosts")),
         "call_score": _f(s.get("call_score")), "p_runner": _f(t.get("p_runner_scan")),
         "dev_launches": g("dev_launches"), "pace_sol": g("pace_sol"), "early10": g("early10_hold"), "early20": g("early20_hold"),
         "micro": g("micro_share"), "dup": g("dup_share"), "dev_sold_frac": g("dev_sold_frac"), "sm_n": _f(t.get("sm_n")),
         "flow_buy": _lg(t.get("flow_buy_sol")), "flow_sell": _lg(t.get("flow_sell_sol")), "flow_buyers": _lg(t.get("flow_buyers")),
         "live": (1.0 if lt.get("live") else 0.0) if lt else None,
         "t30_b": _lg(t30.get("sol_bought")), "t30_s": _lg(t30.get("sol_sold")), "t30_buyers": _f(t30.get("buyers")),
         "t30_sellers": _f(t30.get("sellers")), "t5_b": _lg(t5.get("sol_bought")), "t5_s": _lg(t5.get("sol_sold")),
         "t5_buyers": _f(t5.get("buyers")), "t5_sellers": _f(t5.get("sellers")),
         "t5_net": (_f(t5.get("sol_bought")) or 0) - (_f(t5.get("sol_sold")) or 0) if t5 else None,
         "new10": nb, "new_ratio": _ratio(nb, npv) if nb is not None else None, "last_trade_s": _f(lt.get("last_trade_s_ago")),
         "pool_sol": _f(lt.get("pool_sol")), "dev_bought": _f(dev.get("bought_sol")), "dev_sold_tok": _f(dev.get("sold_tok_frac")),
         # DEV SELLING IS WEIGHED, NOT BLOCKED (Jack Dec 12 10:59 PM CT "Sometimes a dev sells"): how much, net, whether the
         # dev is all the way out, and whether buyers absorbed it since the dev's last sell
         "dev_sold": _f(dev.get("sold_sol")),
         "dev_net": ((_f(dev.get("bought_sol")) or 0) - (_f(dev.get("sold_sol")) or 0)) if dev else None,
         "dev_out": (1.0 if (_f(dev.get("sold_tok_frac")) or 0) >= 0.95 else 0.0) if dev.get("sold_tok_frac") is not None else None,
         "dev_absorb": (_ratio(d_(dev.get("after")).get("sol_bought"), d_(dev.get("after")).get("sol_sold"))
                        if d_(dev.get("after")) else None),
         "dev_since_sell": _f(dev.get("since_last_sell_s")),
         "surge30": _f(s.get("surge30")), "two_sided": 1.0 if s.get("two_sided") else 0.0, "pnl_ring": _f(s.get("pnl_ring")),
         "other_pad": 1.0 if s.get("other_pad") else 0.0, "eflags": float(len(s.get("entry_flags") or [])) if isinstance(s.get("entry_flags"), (list, tuple)) else 0.0,
         "reoffer": 1.0 if str(sn.get("note") or "").startswith("re-offer") else 0.0,
         "watched": 1.0 if str(s.get("signal") or "").startswith("watch") else 0.0,
         "x_heat": _f(x.get("heat")) if not isinstance(x.get("heat"), str) else None, "x_authors": _f(x.get("authors")),
         "x_posts": _f(x.get("posts")), "x_first_min": _f(x.get("first_post_min_ago")),
         "x_news": float(len(x.get("news_domains") or [])) if x and isinstance(x.get("news_domains") or [], (list, tuple)) else None,
         "hr_sin": math.sin(hr / 24 * 2 * math.pi), "hr_cos": math.cos(hr / 24 * 2 * math.pi), "h2": 0.0}
    if out:
        a = str(out.get("action") or "").upper()
        rs = out.get("reasons") if isinstance(out.get("reasons"), dict) else None
        f.update({"ai_buy": 1.0 if a == "BUY" else 0.0, "ai_watch": 1.0 if a == "WATCH" else 0.0, "ai_value": _f(out.get("value")),
                  "ai_p_take": _f(out.get("p_take")), "ai_meme": _f(out.get("meme_score")), "ai_story": _f(out.get("story_score")),
                  "ai_reasons": float(sum(1 for v in rs.values() if v is True)) if rs else None,
                  "ai_size": _f(out.get("size_pct"))})
    return {k: (round(v, 5) if isinstance(v, float) else v) for k, v in f.items()}


def vec(f, names):
    return [MISSING if (f or {}).get(k) is None else float(f[k]) for k in names]


def label_ev(row, c=None):
    """The yardstick every look is graded on: % move to the first barrier (or the end move when neither) minus costs."""
    c = {**DEFAULTS, **(c or {})}
    lab = row.get("label")
    if lab == "take":
        g = c["up"]
    elif lab == "floor":
        g = c["dn"]
    else:
        e = _f(row.get("end_pct"))
        g = max(min(e if e is not None else 0.0, c["up"]), c["dn"])
    return g - c["cost_pct"]


# ------------------------------------------------------------------ fitting (pure functions; run in a child process)
def _purged(rows, cut):
    """Indexes of rows[:cut] whose label was available before rows[cut]'s decision time (overlapping windows purged)."""
    if cut >= len(rows):
        return list(range(cut))
    t_test = rows[cut]["t"]
    return [i for i in range(cut) if float(rows[i].get("t_label") or rows[i]["t"]) <= t_test]


def _platt(p, y):
    """Calibrate raw tree odds on unseen predictions: y ~ sigmoid(a*logit(p)+b), a few Newton steps."""
    z = [math.log(max(min(q, 1 - 1e-4), 1e-4) / (1 - max(min(q, 1 - 1e-4), 1e-4))) for q in p]
    a, b = 1.0, 0.0
    for _ in range(25):
        ga = gb = haa = hab = hbb = 0.0
        for zi, yi in zip(z, y):
            q = 1 / (1 + math.exp(-max(min(a * zi + b, 30), -30)))
            w = max(q * (1 - q), 1e-6)
            ga += (q - yi) * zi
            gb += q - yi
            haa += w * zi * zi
            hab += w * zi
            hbb += w
        haa += 1e-3
        hbb += 1e-3
        det = haa * hbb - hab * hab
        if abs(det) < 1e-12:
            break
        da, db = (hbb * ga - hab * gb) / det, (haa * gb - hab * ga) / det
        a, b = a - da, b - db
        if abs(da) + abs(db) < 1e-6:
            break
    return [round(a, 5), round(b, 5)]


def _cal(p, ab):
    if not ab:
        return p
    q = max(min(p, 1 - 1e-4), 1e-4)
    z = ab[0] * math.log(q / (1 - q)) + ab[1]
    return 1 / (1 + math.exp(-max(min(z, 30), -30)))


def auc(p, y):
    pos = [a for a, b in zip(p, y) if b]
    neg = [a for a, b in zip(p, y) if not b]
    if not pos or not neg:
        return None
    s = sorted((v, i) for i, v in enumerate(p))
    ranks = [0.0] * len(p)
    i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[j + 1][0] == s[i][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[s[k][1]] = (i + j) / 2 + 1
        i = j + 1
    rp = sum(r for r, b in zip(ranks, y) if b)
    return round((rp - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)), 4)


def _top(ev_pred, ev_real, frac=0.2):
    n = max(1, int(round(len(ev_pred) * frac)))
    idx = sorted(range(len(ev_pred)), key=lambda i: -ev_pred[i])[:n]
    return [ev_real[i] for i in idx]


def _mean(v):
    return round(sum(v) / len(v), 3) if v else None


def fit_all(rows, c):
    """rows: [{t, label, end_pct, bf: {...}, ai_p_take?, ai_buy?}] sorted by t. Returns the full model dict (no I/O)."""
    from . import gbt
    from .reconcile import diff_ci
    c = {**DEFAULTS, **(c or {})}
    n = len(rows)
    ml = max(20, min(80, n // 60))
    kw = {"n_trees": c["n_trees"], "depth": c["depth"], "lr": c["lr"], "min_leaf": ml}
    yt = [1 if r["label"] == "take" else 0 for r in rows]
    yf = [1 if r["label"] == "floor" else 0 for r in rows]
    evr = [label_ev(r, c) for r in rows]
    end_v = [max(min(_f(r.get("end_pct")) or 0.0, c["up"]), c["dn"]) if r["label"] == "neither" else None for r in rows]
    neither_mean = _mean([v for v in end_v if v is not None]) or 0.0   # live reads only (all history is past for them)
    cuts = [int(n * 0.6), int(n * 0.8), n]
    out = {"n": n, "fit_at": time.time(), "neither_mean": neither_mean, "base_take": _mean(yt), "base_floor": _mean(yf),
           "t0": rows[0]["t"], "t1": rows[-1]["t"], "models": {}, "eval": {}}
    for var, names in (("pre", PRE), ("post", POST)):
        X = [vec(r["bf"], names) for r in rows]
        oos = {"take": [], "floor": []}
        for a, b in ((0, 1), (1, 2)):
            # PURGE: only rows whose label was known before the first test row's decision time train this fold
            tr = _purged(rows, cuts[a])
            for tgt, y in (("take", yt), ("floor", yf)):
                m = gbt.fit([X[i] for i in tr], [y[i] for i in tr], **kw)
                oos[tgt].extend(gbt.predict(m, x) for x in X[cuts[a]:cuts[b]])
        ys_t, ys_f = yt[cuts[0]:], yf[cuts[0]:]
        h0 = cuts[1] - cuts[0]
        # H2 calibration follows the same availability cutoff as its base model. An earlier H1 decision can still have
        # an unfinished outcome at H2's start; its label cannot calibrate that prediction. With none mature, grade raw.
        cal_i = [i - cuts[0] for i in _purged(rows, cuts[1]) if i >= cuts[0]]
        c1t = _platt([oos["take"][i] for i in cal_i], [ys_t[i] for i in cal_i]) if cal_i else None
        c1f = _platt([oos["floor"][i] for i in cal_i], [ys_f[i] for i in cal_i]) if cal_i else None
        pt = oos["take"][:h0] + [_cal(p, c1t) for p in oos["take"][h0:]]
        pf = oos["floor"][:h0] + [_cal(p, c1f) for p in oos["floor"][h0:]]
        cal_t, cal_f = _platt(oos["take"], ys_t), _platt(oos["floor"], ys_f)
        # each half's 'neither' value comes from that fold's eligible (purged) history only, never from held-out rows
        nm_h = []
        for a in (0, 1):
            v_ = [end_v[i] for i in _purged(rows, cuts[a]) if end_v[i] is not None]
            nm_h.append(_mean(v_) or 0.0)
        evp = [20 * a_ - 35 * b_ + (1 - a_ - b_) * nm_h[0 if k < h0 else 1] - c["cost_pct"]
               for k, (a_, b_) in enumerate(zip(pt, pf))]
        evo = evr[cuts[0]:]
        h = cuts[1] - cuts[0]
        halves = {}
        for name, sl in (("H1", slice(0, h)), ("H2", slice(h, None))):
            e_, r_ = evp[sl], evo[sl]
            top = _top(e_, r_)
            halves[name] = {"n": len(r_), "auc_take": auc(pt[sl], ys_t[sl]),
                            "brier_take": _mean([(p - y) ** 2 for p, y in zip(pt[sl], ys_t[sl])]),
                            "top20_ev": _mean(top), "all_ev": _mean(r_), "top_vs_all": diff_ci(top, r_, n_boot=600, level=c["level"])}
        # AI's own p_take on the same unseen rows (when it gave one), paired per row
        ai = [(i, _f(rows[cuts[0] + i].get("ai_p_take"))) for i in range(len(evo))]
        ai = [(i, (p / 100 if p > 1 else p)) for i, p in ai if p is not None]
        vs_ai = None
        if ai:
            bb = [(pt[i] - ys_t[i]) ** 2 for i, _ in ai]
            ab = [(p - ys_t[i]) ** 2 for i, p in ai]
            buys = [evo[i] for i in range(len(evo)) if rows[cuts[0] + i].get("ai_buy")]
            topn = _top([evp[i] for i, _ in ai], [evo[i] for i, _ in ai])
            vs_ai = {"n": len(ai), "brier_brain": _mean(bb), "brier_ai": _mean(ab),
                     "auc_brain": auc([pt[i] for i, _ in ai], [ys_t[i] for i, _ in ai]),
                     "auc_ai": auc([p for _, p in ai], [ys_t[i] for i, _ in ai]),
                     # paired: per-row Brier gain of the brain over the AI (>0 = brain closer to what happened)
                     "brier_gain": diff_ci([a_ - b_ for a_, b_ in zip(ab, bb)], [0.0], n_boot=600, level=c["level"]),
                     "ai_buys_ev": _mean(buys), "n_ai_buys": len(buys),
                     "brain_top_vs_ai_buys": diff_ci(topn, buys, n_boot=600, level=c["level"]) if buys else None}
        # final fit on everything (what runs live), with the calibration learned on unseen blocks
        mt, mf = gbt.fit(X, yt, **kw), gbt.fit(X, yf, **kw)
        pall = sorted(20 * _cal(gbt.predict(mt, x), cal_t) - 35 * _cal(gbt.predict(mf, x), cal_f) for x in X[cuts[0]:])
        imp = gbt.importance(mt, list(names))
        out["models"][var] = {"names": list(names), "take": mt, "floor": mf, "cal_take": cal_t, "cal_floor": cal_f,
                              "ev_cuts": [pall[int(len(pall) * q)] for q in (0.3, 0.6, 0.8, 0.9)] if pall else [],
                              "ev_raw_mean": round(sum(pall) / len(pall), 3) if pall else None,
                              "ev_p50": pall[len(pall) // 2] if pall else None,   # exact median for top_half (G1 gate)
                              "top_feats": sorted(imp.items(), key=lambda kv: -kv[1])[:12]}
        out["eval"][var] = {"halves": halves, "vs_ai": vs_ai}
    # SUPPORT (Jack Dec 12 10:29 PM CT "Sesame looks like a dead coin"): how many training rows look like a coin in size and
    # stage. A read on a coin type the brain has barely seen (SESAME: $1.8k curve coin) is low confidence: it may inform the
    # AI but never overrule it with a brain buy.
    sup = {}
    for r in rows:
        k = _sup_key(r["bf"])
        if k:
            sup[k] = sup.get(k, 0) + 1
    out["support"] = sup
    out["status"], out["why"] = decide(out["eval"])
    return out


def _sup_key(f):
    mc = (f or {}).get("mcap")
    if mc is None:
        return None
    return f"{int((f or {}).get('curve') or 0)}:{int(round(float(mc) * 2))}"   # log1p(mcap) in half steps, curve vs pool


def decide(ev):
    """shadow -> advise -> live, on evidence in both unseen halves (interval lower bounds, no fixed n)."""
    def ranks(v):
        hs = (v or {}).get("halves") or {}
        return bool(hs) and all(((h.get("top_vs_all") or {}).get("lo") or -1) > 0 for h in hs.values())
    pre, post = ev.get("pre") or {}, ev.get("post") or {}
    if not (ranks(pre) or ranks(post)):
        return "shadow", "top-ranked looks do not yet out-earn the average look in both unseen halves"
    va = post.get("vs_ai") or pre.get("vs_ai") or {}
    bg = (va.get("brier_gain") or {}).get("lo")
    tb = (va.get("brain_top_vs_ai_buys") or {}).get("p_better")
    if bg is not None and bg > 0 and tb is not None and tb >= 0.8:
        return "live", "ranks looks in both halves, reads odds better than the AI, and its top picks beat the AI's buys"
    return "advise", "ranks looks in both halves; not yet proven better than the AI's own odds"


def _child(rows, c, q):
    try:
        q.put(("ok", fit_all(rows, c)))
    except Exception as e:   # pragma: no cover
        q.put(("err", repr(e)))


def fit_isolated(rows, c, timeout=900):
    """Run fit_all in a spawned child so the trading threads never wait on the GIL."""
    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    p = ctx.Process(target=_child, args=(rows, c, q), daemon=True)
    p.start()
    try:
        kind, val = q.get(timeout=timeout)
    finally:
        p.join(5)
        if p.is_alive():
            p.terminate()
    if kind != "ok":
        raise RuntimeError(val)
    return val


# ------------------------------------------------------------------ live reads
def read(f, var="pre"):
    """{p_take, p_floor, ev_pct, rank, status} for one look, or None with no model."""
    with _LOCK:
        m = STATE.get("m")
    if not m or var not in (m.get("models") or {}):
        return None
    from . import gbt
    mm = m["models"][var]
    x = vec(f, mm["names"])
    pt = _cal(gbt.predict(mm["take"], x), mm.get("cal_take"))
    pf = _cal(gbt.predict(mm["floor"], x), mm.get("cal_floor"))
    nm = float(m.get("neither_mean") or 0.0)
    ev = 20 * pt - 35 * pf + max(0.0, 1 - pt - pf) * nm - float(DEFAULTS["cost_pct"])
    cuts = mm.get("ev_cuts") or []
    ev_raw = 20 * pt - 35 * pf
    rank = ("top10" if len(cuts) > 3 and ev_raw >= cuts[3] else "top20" if len(cuts) > 2 and ev_raw >= cuts[2]
            else "upper" if len(cuts) > 1 and ev_raw >= cuts[1] else "lower" if cuts and ev_raw >= cuts[0] else "bottom30")
    st = "live" if CFG.get("force_live") else m.get("status")
    em = mm.get("ev_raw_mean")
    edge = round(ev_raw - em, 2) if em is not None else None   # vs the average recent look, same yardstick
    sk = _sup_key(f)
    sup = (m.get("support") or {}).get(sk, 0) if sk and m.get("support") is not None else None
    return {"p_take": round(pt, 3), "p_floor": round(pf, 3), "ev_pct": round(ev, 2), "edge_pct": edge, "rank": rank, "status": st,
            "ev_raw": round(ev_raw, 3), "var": var,
            "support": sup,
            "earned": m.get("status"), "boot": bool(m.get("boot_n"))}


def half_info(r):
    """{top, thr, thr_src, ev_raw, var, rank} for the G1 gate log, or None with no read. thr = the EV median the read was
    compared to: ev_p50 of the live fit (exact), else 2/3 of the way from the 30th to the 60th percentile cut (linear)."""
    if not r or r.get("rank") is None:
        return None
    with _LOCK:
        m = STATE.get("m")
    mm = ((m or {}).get("models") or {}).get(r.get("var") or "post") or {}
    cuts = mm.get("ev_cuts") or []
    thr, src = None, None
    if mm.get("ev_p50") is not None:
        thr, src = float(mm["ev_p50"]), "p50"
    elif len(cuts) >= 2:
        thr, src = cuts[0] + (cuts[1] - cuts[0]) * 2 / 3, "interp"
    if r["rank"] in ("top10", "top20", "upper"):
        top = True
    elif r["rank"] == "bottom30":
        top = False
    else:   # 'lower' = 30th-60th: without the raw value or a threshold, count it as the bottom half
        top = bool(thr is not None and r.get("ev_raw") is not None and r["ev_raw"] >= thr)
    return {"top": top, "thr": None if thr is None else round(thr, 3), "thr_src": src, "ev_raw": r.get("ev_raw"),
            "var": r.get("var"), "rank": r["rank"], "fit_at": (m or {}).get("fit_at")}


def top_half(r):
    """True when a read sits in the top half of recent looks by raw EV (20*p_take - 35*p_floor), False below, None with
    no read. Used by the graduated BUY gate in aitrader (EXPERIMENTS.md G1)."""
    h = half_info(r)
    return None if h is None else h["top"]


def brain_buy(r, c=None):
    """BRAIN BUY: the AI said WATCH/SKIP but the brain's read is strong with positive expected profit -> the brain's own
    small buy (size % by rank), tagged src.brain_buy and reported separately. None = no buy. Rug screens ran before the ask."""
    c = {**CFG, **(c or {})}
    if not r or r.get("status") != "live" or not c.get("brain_buy"):
        return None
    # Positive EV outright, or (while the yardstick is still the call book's harsh 2 h path, where even good calls average
    # negative) a clear edge over the average look with the run more likely than the dump.
    # Positive expected profit outright (bb_need_pos_ev, Dec 12 11:21Z): the old "edge over the average look" fallback let
    # Starknet (EV -0.3%, rugged 32 s in) and SESAME (EV -4.9%) through. Since own 30-min looks train the brain, EV is
    # no longer negative everywhere, so the fallback is off by default.
    pos_ = (r.get("ev_pct") or 0) > 0
    if not pos_ and (c.get("bb_need_pos_ev", True) or not ((r.get("edge_pct") or 0) > 0 and r.get("p_take", 0) > r.get("p_floor", 1))):
        return None
    if r.get("rank") not in (c.get("brain_buy_ranks") or []):
        return None
    if r.get("support") is not None and r["support"] < int(c.get("bb_min_support", 30)):
        return None   # a coin type the brain has barely seen: low confidence, it doesn't overrule the AI there
    return int((c.get("brain_buy_size_pct") or {}).get(r["rank"], 4))


def rug_tells(tok, snap, c=None):
    """Rug tells that skip a brain buy (dev selling removed Dec 12 10:59 PM CT). NO RUGS on the brain's own buys (Jack Dec 9 top rule; SESAME 04:11Z Dec 12: dev sold 16.6 vs 9.8 SOL bought, 59% of
    buyers flagged, 5.8 SOL pool, AI said SKIP). The model was booted on call-book rows that have no live tape or dev data,
    so it cannot know these yet. Until its own rows teach it, a brain buy (not an AI buy) skips coins showing them.
    Returns the tells found ([] = clean)."""
    c = {**CFG, **(c or {})}
    t = tok if isinstance(tok, dict) else {}
    s = t.get("_src") if isinstance(t.get("_src"), dict) else {}
    sn = snap if isinstance(snap, dict) else {}
    lt = sn.get("live_tape") if isinstance(sn.get("live_tape"), dict) else {}
    dev = lt.get("dev") if isinstance(lt.get("dev"), dict) else {}
    tl = s.get("tells") if isinstance(s.get("tells"), dict) else {}
    out = []
    # dev selling is NOT a tell here any more (Jack Dec 12 10:59 PM CT "Sometimes a dev sells"): the brain weighs it as
    # features (dev_sold, dev_net, dev_out, dev_absorb, dev_since_sell); LP pulled / fake pool / bundle dumps stay hard in
    # the rug screen before the ask.
    if (_f(tl.get("flagged_share")) or 0) >= float(c.get("bb_max_flagged", 0.5)):
        out.append("flagged_buyers")
    ps = _f(lt.get("pool_sol"))
    if t.get("stage") == "bonding_curve" and ps is not None and ps < float(c.get("bb_min_pool_sol", 10.0)):
        out.append("tiny_pool")
    # Starknet 11:13Z Dec 12 (AI WATCH 35, 0/9 reasons; rug dump 32 s after the brain bought): dust buyers, 91% bot
    # trades in 30 s, 2 entry flags. A brain override needs the coin's own crowd to be real.
    if s.get("dust_buyers"):
        out.append("dust_buyers")
    br = s.get("brain") if isinstance(s.get("brain"), dict) else {}
    if (_f(br.get("bot_share_30s")) or 0) >= float(c.get("bb_max_bot_share", 80)):
        out.append("bot_crowd")
    # 2+ entry flags = the ENTRY CHECK's worst profile (Dec 11 study: 2 flags -$4.79/tr, 3+ -$8.50/tr; frog64 had 4)
    if len(s.get("entry_flags") or []) >= int(c.get("bb_max_entry_flags", 2)):
        out.append("entry_flags_%d" % len(s.get("entry_flags") or []))
    return out


def status():
    with _LOCK:
        m = STATE.get("m")
    return (m or {}).get("status") or "none"


def note(r, m=None):
    """The BRAIN READ the AI sees (advise/live). Framed as conviction from data, not fear."""
    if not r:
        return None
    with _LOCK:
        m = m or STATE.get("m") or {}
    base = m.get("base_take")
    return (f"OUR LEARNED BRAIN (our own model, trained on {m.get('n')} of our past calls and looks, graded on ones it never saw): "
            f"odds this goes +20% before -35% in 30 min = {r['p_take'] * 100:.0f}% (average look "
            f"{(base or 0) * 100:.0f}%); odds of -35% first = {r['p_floor'] * 100:.0f}% (average {(m.get('base_floor') or 0) * 100:.0f}%); "
            f"edge vs the average look {(r.get('edge_pct') or 0):+.1f} pts; this look ranks {r['rank']} of recent looks"
            + (f" (LOW CONFIDENCE: it has seen only {r['support']} coins like this one)" if r.get("support") is not None
               and r["support"] < int(CFG.get("bb_min_support", 30)) else "") + ". "
            "(The brain's absolute EV still runs low while it learns from a harsh 2-hour yardstick; judge it by the odds "
            "and the rank, not the sign.) Use it to build conviction: a strong read is "
            "a reason to buy with size, a weak read is a reason for a smaller size or a sharper entry, not fear. Your read of "
            "the picture, name, story and X still counts; say where you disagree with the brain and why.")


def size_mult(r, c=None):
    """Conviction sizing (live status only): strong reads size up, weak reads size down, never zero."""
    c = {**CFG, **(c or {})}
    if not r or r.get("status") != "live" or not c.get("size_tilt"):
        return 1.0
    return {"top10": c["tilt_max"], "top20": 1.3, "upper": 1.1, "lower": 0.85, "bottom30": c["tilt_min"]}.get(r["rank"], 1.0)


# ------------------------------------------------------------------ rows, daily grade, loop
def store_row(db, row):
    """A resolved anchor with its brain facts -> brain_rows (training data)."""
    if db is None or not (row.get("feats") or {}).get("bf"):
        return
    try:
        db.insert("brain_rows", {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row.get("t") or time.time())),
                                 "mint": row.get("mint"), "label": row.get("label"), "data": json.dumps(row, default=str)})
    except Exception:
        log.exception("brain row insert failed")


def load_rows(db, days, max_rows):
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
    out = []
    for r in db.query("SELECT data FROM brain_rows WHERE ts >= ? ORDER BY id ASC", (since,)):
        try:
            d = json.loads(r["data"])
        except (TypeError, ValueError):
            continue
        if d.get("label") not in ("take", "floor", "neither"):
            continue
        fe = d.get("feats") or {}
        bf = fe.get("bf") or {}
        t_ = float(d.get("t") or 0)
        out.append({"t": t_, "t_label": t_ + 60 * float(d.get("res_min") or 30), "horizon": "30m", "target": "fp20_35_v1",
                    "label": d["label"], "end_pct": d.get("end_pct"), "bf": dict(bf, h2=0.0),
                    "ai_p_take": d.get("p_take"), "ai_buy": str(d.get("kind") or "").upper() == "BUY",
                    "tb_pre": fe.get("tb_pre"), "tb_post": fe.get("tb_post")})
    out.sort(key=lambda r: r["t"])
    return out[-int(max_rows):]


def boot_rows(db, days, c=None):
    """BOOTSTRAP from the call book (every followed call since Dec 11, with its call-time facts and 2 h path) so the brain
    can work before its own looks pile up. Horizon is the call book's 2 h, not 30 min: take = +20% and never -35%,
    floor = -35% and never +20%, both hit = left out (order unknown), else neither with the end move. Only the facts the
    call book has at call time (pool, volume, moves, flow, holders, tells, call score); the rest stay missing.
    Rows are marked boot and dropped as soon as the brain's own labelled looks are enough."""
    c = {**CFG, **(c or {})}
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
    out = []
    seen = set()
    for r in db.query("SELECT mint, data FROM call_book WHERE ts >= ? ORDER BY id ASC", (since,)):
        try:
            d = json.loads(r["data"])
        except (TypeError, ValueError):
            continue
        hi, lo = _f(d.get("peak_pct")), _f(d.get("low_pct"))
        fe = d.get("feat") if isinstance(d.get("feat"), dict) else {}
        t0 = _f(d.get("t0")) or _f(fe.get("called_ts"))
        if hi is None or lo is None or not t0 or not fe:
            continue
        key = (r["mint"], int(t0))   # deploy re-writes of the same call (#462) count once
        if key in seen:
            continue
        seen.add(key)
        up, dn = hi >= c["up"], lo <= c["dn"]
        if up and dn:
            continue
        lab = "take" if up else "floor" if dn else "neither"
        tok = dict(fe, _src={"call_score": fe.get("call_score")})
        # call-time facts only (ChatGPT review #8 7645499217): the call book's 'ai' and 'bought' are overwritten by later
        # answers, so they never become inputs here; 'bought' stays only as a comparison group in the replay.
        # FROZEN FIRST AI ANSWER (#467 ai_first): only when it came within boot_ai_max_s of the call. Default 0 = off
        # (ChatGPT #8 7646404870): an answer given seconds after t0 is not a t0 fact, and the boot label runs from t0, so
        # the row can't be re-anchored. The post model learns the AI's answer from our own looks (anchored at the answer).
        af = d.get("ai_first") if isinstance(d.get("ai_first"), dict) else {}
        out_ = None
        if af.get("action") and _f(af.get("since_call_s")) is not None and \
                0 <= _f(af.get("since_call_s")) <= float(c.get("boot_ai_max_s", 0)):
            out_ = {"action": str(af.get("action")).upper(), "value": af.get("value"), "meme_score": af.get("meme"),
                    "story_score": af.get("story")}
        bf = dict(features(tok, None, out_, now=t0), h2=1.0)
        out.append({"t": t0, "t_label": t0 + 7200, "horizon": "2h", "target": "boot_callbook_v1",
                    "label": lab, "end_pct": d.get("end_pct"), "bf": bf, "ai_p_take": None,
                    "ai_buy": bool(d.get("bought")), "boot": True, "pnl_pct": _f(d.get("pnl_pct")),
                    "symbol": d.get("symbol")})
    out.sort(key=lambda r: r["t"])
    return out


REPLAY_FLAG = "tradebrain_replay_v6"


def replay(rows, c=None):
    """WHAT IF WE'D HAD THE BRAIN ALL ALONG (Jack Dec 12 10:26 PM CT). Walk-forward by CT day over the call book: for each
    day, fit on every call BEFORE that day only, read that day's calls, and pick the way the live brain does (top-20% read
    by the cut points of the training reads, edge over the training average, run likelier than dump). Same yardstick for
    everyone (call book 2 h path: +20% first = +20, -35% first = -35, else the end move, minus 4.8% cost), $ at $20 a
    trade; AI buys also with their ACTUAL closed %. No rug-tell filter (the call book has no live tape)."""
    from . import gbt
    c = {**CFG, **(c or {})}
    # walk-forward blocks: CT days when there are several, else equal time blocks (the call book only began Dec 11, so the
    # first live run had one CT day and no out-of-sample day: 04:33Z Dec 12, empty result)
    days = {}
    for r in rows:
        days.setdefault(_ct_day(r["t"]), []).append(r)
    if len([d for d in days.values() if len(d) >= int(c.get("replay_min_train", 150))]) < 2 and len(rows) >= 200:
        rows = sorted(rows, key=lambda r: r["t"])
        nb = int(c.get("replay_blocks", 5))
        days = {}
        for i, r in enumerate(rows):
            b = min(nb - 1, i * nb // len(rows))
            days.setdefault(b, []).append(r)
        days = {f"block{b + 1} {_ct_hm(v[0]['t'])}-{_ct_hm(v[-1]['t'])} CT": v for b, v in days.items()}
    order = sorted(days, key=lambda d: days[d][0]["t"])
    out = {"days": {}, "note": "walk-forward: each day read by a brain fit only on earlier days"}
    tot = {"brain": [], "ai_yard": [], "ai_real": [], "all": [], "combo": [], "ai_sized": []}
    for i, d in enumerate(order):
        test = days[d]
        t_first = min(r["t"] for r in test) if test else 0
        # purge: an earlier call whose 2 h outcome was still running at this block's first decision stays out
        train = [r for dd in order[:i] for r in days[dd] if float(r.get("t_label") or r["t"]) <= t_first]
        if len(train) < int(c.get("replay_min_train_block", 100)) or not test:
            continue
        ml = max(20, min(80, len(train) // 60))
        kw = {"n_trees": c["n_trees"], "depth": c["depth"], "lr": c["lr"], "min_leaf": ml}
        X = [vec(r["bf"], PRE) for r in train]
        mt = gbt.fit(X, [1 if r["label"] == "take" else 0 for r in train], **kw)
        mf = gbt.fit(X, [1 if r["label"] == "floor" else 0 for r in train], **kw)
        tr_ev = sorted(20 * gbt.predict(mt, x) - 35 * gbt.predict(mf, x) for x in X)
        mean_ev = sum(tr_ev) / len(tr_ev)
        cut20, cut10, cut30 = tr_ev[int(len(tr_ev) * 0.8)], tr_ev[int(len(tr_ev) * 0.9)], tr_ev[int(len(tr_ev) * 0.3)]
        rec = {"train_n": len(train), "calls": len(test), "brain": [], "ai_yard": [], "ai_real": [], "all": [], "combo": [],
               "ai_sized": [], "picks": []}
        for r in test:
            x = vec(r["bf"], PRE)
            pt, pf = gbt.predict(mt, x), gbt.predict(mf, x)
            ev = 20 * pt - 35 * pf
            y = label_ev(r, c)
            rec["all"].append(y)
            pick = ev >= cut20 and ev > mean_ev and pt > pf
            if pick:
                rec["brain"].append(y)
                rec["picks"].append([r.get("symbol"), r["label"], round(y, 1), "top10" if ev >= cut10 else "top20"])
            if r.get("ai_buy"):
                rec["ai_yard"].append(y)
                if r.get("pnl_pct") is not None:
                    rec["ai_real"].append(max(float(r["pnl_pct"]), -99.0))
                mult = 1.5 if ev >= cut10 else 1.3 if ev >= cut20 else 1.1 if ev >= mean_ev else 0.85 if ev >= cut30 else 0.6
                rec["ai_sized"].append(y * mult)
            if pick or r.get("ai_buy"):
                rec["combo"].append(y)
        summ = {"train_n": rec["train_n"], "calls": rec["calls"]}
        for k in ("brain", "ai_yard", "ai_real", "all", "combo", "ai_sized"):
            v = rec[k]
            tot[k].extend(v)
            summ[k] = {"n": len(v), "avg_pct": _mean(v), "usd_at_20": round(sum(v) * 0.2, 2) if v else 0.0,
                       "win": _mean([1 if a > 0 else 0 for a in v])}
        summ["picks"] = rec["picks"][:40]
        out["days"][d] = summ
    out["total"] = {k: {"n": len(v), "avg_pct": _mean(v), "usd_at_20": round(sum(v) * 0.2, 2) if v else 0.0,
                        "win": _mean([1 if a > 0 else 0 for a in v])} for k, v in tot.items()}
    from .reconcile import diff_ci
    if tot["brain"] and tot["ai_yard"]:
        out["brain_vs_ai_buys"] = diff_ci(tot["brain"], tot["ai_yard"], n_boot=1000)
    if tot["brain"] and tot["all"]:
        out["brain_vs_all_calls"] = diff_ci(tot["brain"], tot["all"], n_boot=1000)
    return out


def _replay_child(rows, c, q):
    try:
        q.put(("ok", replay(rows, c)))
    except Exception as e:   # pragma: no cover
        q.put(("err", repr(e)))


def run_replay(desk, c=None):
    import multiprocessing as mp
    c = {**CFG, **(c or {})}
    rows = boot_rows(desk.db, 60, c)
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    p = ctx.Process(target=_replay_child, args=(rows, c, q), daemon=True)
    p.start()
    try:
        kind, val = q.get(timeout=900)
    finally:
        p.join(5)
    if kind != "ok":
        raise RuntimeError(val)
    log.info("TRADEBRAIN_REPLAY %s", json.dumps(val, default=str))
    try:
        desk.db.set_meta(REPLAY_FLAG, {"at": time.time(), "result": val})
    except Exception:
        log.exception("replay save failed")
    return val


def start_replay_once(desk, c=None, delay_s=90.0):
    try:
        if desk.db.get_meta(REPLAY_FLAG):
            return None
    except Exception:
        return None

    def go():
        time.sleep(delay_s)
        try:
            run_replay(desk, c)
        except Exception as e:
            log.warning("TRADEBRAIN_REPLAY failed: %s", e)

    th = threading.Thread(target=go, name="tradebrain_replay", daemon=True)
    th.start()
    return th


def _ct_hm(ts):
    try:
        from zoneinfo import ZoneInfo
        import datetime as dt
        return dt.datetime.fromtimestamp(ts, ZoneInfo("America/Chicago")).strftime("%b %d %H:%M")
    except Exception:
        return time.strftime("%b %d %H:%M", time.gmtime(ts - 6 * 3600))


def _ct_day(ts):
    try:
        from zoneinfo import ZoneInfo
        import datetime as dt
        return dt.datetime.fromtimestamp(ts, ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
    except Exception:
        return time.strftime("%Y-%m-%d", time.gmtime(ts - 6 * 3600))


def daily(rows, c=None):
    """Live grade per CT day: the reads the brain actually gave (tb_pre/tb_post) vs the AI's p_take, same rows."""
    days = {}
    for r in rows:
        days.setdefault(_ct_day(r["t"]), []).append(r)
    out = {}
    for d, rs in sorted(days.items())[-7:]:
        y = [1 if r["label"] == "take" else 0 for r in rs]
        ev = [label_ev(r, c) for r in rs]
        rec = {"n": len(rs), "take_rate": _mean(y), "ev_all": _mean(ev)}
        for k in ("tb_pre", "tb_post"):
            pr = [(i, (r.get(k) or {}).get("p_take"), (r.get(k) or {}).get("ev_pct")) for i, r in enumerate(rs)
                  if isinstance(r.get(k), dict)]
            if pr:
                rec[k] = {"n": len(pr), "brier": _mean([(p - y[i]) ** 2 for i, p, _ in pr]), "auc": auc([p for _, p, _ in pr], [y[i] for i, _, _ in pr]),
                          "top20_ev": _mean(_top([e for _, _, e in pr], [ev[i] for i, _, _ in pr]))}
        ai = [(i, _f(r.get("ai_p_take"))) for i, r in enumerate(rs)]
        ai = [(i, p / 100 if p > 1 else p) for i, p in ai if p is not None]
        if ai:
            rec["ai"] = {"n": len(ai), "brier": _mean([(p - y[i]) ** 2 for i, p in ai]), "auc": auc([p for _, p in ai], [y[i] for i, _ in ai]),
                         "buys_ev": _mean([ev[i] for i, r in enumerate(rs) if r.get("ai_buy")])}
        out[d] = rec
    return out


def refit(desk, cfg=None):
    c = {**DEFAULTS, **(cfg or {})}
    rows = load_rows(desk.db, c["days"], c["max_rows"])
    day = daily(rows, c)
    boot_n = 0
    if len(rows) < int(c["min_rows"]) * 3 and c.get("boot_from_calls"):
        try:
            br = boot_rows(desk.db, c["days"], c)
        except Exception:
            log.exception("trade brain boot rows failed")
            br = []
        if br:
            t_own = rows[0]["t"] if rows else float("inf")
            br = [r for r in br if r["t"] < t_own]   # call book first, our own looks after: time order holds
            boot_n = len(br)
            rows = (br + rows)[-int(c["max_rows"]):]
    if len(rows) < int(c["min_rows"]):
        log.info("TRADEBRAIN_FIT %s", json.dumps({"skipped": "collecting", "rows": len(rows), "need": c["min_rows"], "daily": day}))
        with _LOCK:
            m = STATE.get("m")
        if m:
            m["daily"] = day
        return None
    t0 = time.time()
    m = fit_isolated(rows, c)
    m["daily"] = day
    m["boot_n"] = boot_n
    m["fit_s"] = round(time.time() - t0, 1)
    with _LOCK:
        prev = STATE.get("m")
        STATE["m"] = m
    try:
        desk.db.set_meta("trade_brain", m)
    except Exception:
        log.exception("trade brain save failed")
    log.info("TRADEBRAIN_FIT %s", json.dumps({"n": m["n"], "boot_n": boot_n, "force_live": bool(c.get("force_live")), "status": m["status"], "was": (prev or {}).get("status"), "why": m["why"],
                                              "base_take": m["base_take"], "base_floor": m["base_floor"], "eval": m["eval"],
                                              "top_feats": {v: m["models"][v]["top_feats"][:8] for v in m["models"]},
                                              "fit_s": m["fit_s"]}, default=str))
    log.info("TRADEBRAIN_DAY %s", json.dumps(day, default=str))
    try:
        ai = getattr(desk, "aitrader", None)
        log.info("TRADEBRAIN_BOARD %s", json.dumps(board(list((getattr(ai, "state", None) or {}).get("closed") or [])), default=str))
    except Exception:
        log.exception("trade brain board failed")
    return m


def board(closed):
    """Brain trades reported apart (Jack: tag them, report separately), per CT day: the brain's own buys, buys it sized up,
    buys it sized down, and AI buys it read but did not touch. Net $ with rugs at -99%."""
    out = {}
    for r in closed or []:
        s_ = r.get("src") or {}
        if not s_.get("tbrain") and not s_.get("brain_buy"):
            continue
        try:
            import datetime as dt
            from zoneinfo import ZoneInfo
            d = dt.datetime.fromisoformat(str(r.get("closed_at")).replace("Z", "+00:00")).astimezone(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
        except Exception:
            d = str(r.get("closed_at") or "")[:10]
        sz = s_.get("tbrain_size") or []
        g = ("brain_buy" if s_.get("brain_buy") else "sized_up" if len(sz) == 2 and sz[1] > sz[0]
             else "sized_down" if len(sz) == 2 and sz[1] < sz[0] else "read_only")
        pnl = _f(r.get("pnl_usd_rug99") if r.get("rug") else r.get("pnl_usd")) or 0.0
        b = out.setdefault(d, {}).setdefault(g, {"n": 0, "wins": 0, "net_usd": 0.0})
        b["n"] += 1
        b["wins"] += int(pnl > 0)
        b["net_usd"] = round(b["net_usd"] + pnl, 2)
    for d in out.values():
        for b in d.values():
            b["per_trade"] = round(b["net_usd"] / b["n"], 2) if b["n"] else None
    return dict(sorted(out.items())[-7:])


def summary(closed=None):
    with _LOCK:
        m = STATE.get("m")
    if not m:
        return {"status": "none", "note": "collecting looks; first fit after enough labelled looks"}
    return {"status": "live" if CFG.get("force_live") else m.get("status"), "earned": m.get("status"),
            "force_live": bool(CFG.get("force_live")), "boot_n": m.get("boot_n"), "why": m.get("why"), "n": m.get("n"), "fit_at": m.get("fit_at"), "fit_s": m.get("fit_s"),
            "base_take": m.get("base_take"), "base_floor": m.get("base_floor"), "eval": m.get("eval"), "daily": m.get("daily"),
            "top_feats": {v: mm.get("top_feats") for v, mm in (m.get("models") or {}).items()},
            "board": board(closed) if closed is not None else None}


def load(desk):
    try:
        m = desk.db.get_meta("trade_brain")
        if m:
            with _LOCK:
                STATE["m"] = m
    except Exception:
        log.exception("trade brain load failed")


def start(desk, cfg=None):
    c = {**DEFAULTS, **(cfg or {})}
    CFG.update(c)
    if not c.get("on", True):
        return None
    load(desk)

    def loop():
        time.sleep(float(c["first_delay_s"]) if STATE.get("m") else 20.0)   # no model yet: fit right away
        while True:
            try:
                refit(desk, c)
            except Exception:
                log.exception("trade brain refit failed")
            time.sleep(float(c["refit_h"]) * 3600)

    th = threading.Thread(target=loop, name="tradebrain", daemon=True)
    th.start()
    start_replay_once(desk, c)   # one-time "what if we'd had it all along" walk-forward (Jack Dec 12 10:26 PM CT)
    return th
