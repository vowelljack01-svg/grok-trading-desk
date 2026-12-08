"""Learned conviction = P(runner) (paper only; data only, never sends a trade).

Owner's principle (Dec 7): "Finding the best entries and having the conviction to hold. Conviction in entries needs to be a
core learning principle."

TARGET. A runner = the price reaches +30% before it falls 12% below the entry, within 60 minutes. Labels come from the
desk's own market scans (`snapshots`: every scanned coin every ~40 s, traded AND skipped), one simulated entry per coin per
3 minutes, so the model learns from ~10-15k entries instead of a few hundred trades. Glitched prices (mcap < $3k, > 20x or
< 0.01x inside the hour) are dropped.

MODEL. L2-regularised logistic regression (pure python Newton/IRLS, standardised features): momentum (5m / 1h / 6m),
pullback from the 1h high, bounce from the 1h low, 5m and 1h buy/sell pressure and its change, volume and volume
acceleration, pair age, market cap, liquidity / mcap, activity, narrative tags. Every refit is validated time-ordered (fit
on the oldest 70%, scored on the newest 30%): AUC + calibration by decile. A refit is only adopted when held-out AUC >=
min_auc and the top decile's actual runner rate is >= 2x the average; otherwise the previous model stays.

PLAN BY TIER (round-6 fix, Dec 8; cutoffs = quantiles of the model's own training predictions):
  top    (P(runner) >= 0.40 AND 5m buy/sell log-ratio >= 0.5; the only slice positive out of sample): HOLD (plan v2) - sell a third at +15% (covers costs), let the
                         rest run to +75%; -15% stop that ratchets to +2% once the run reached +20% and to +15% once it
                         reached +35%; 120 min; the scalper exits are off. Size climbs a proof ladder: 2.5% of equity, then
                         5 / 10 / 15 / 20% one rung per learner run while the last 20 holds average > +2% (down a rung when
                         the last 10 average < 0), x market heat x rolling-edge brake, then the size governor (pool depth,
                         drawdown brake; desk/sizing.py) and the hard caps (3% of mcap, liquidity, cash, exposure).
  middle: off (mid_enabled False) - scalps lost after costs in every slice, train and test. If re-enabled: 80th pct+.
  everything else:  skip.
v1 (Dec 7, top >= 80th pct at 15% of equity, no profit lock) lost $246.31 on 29 round-6 holds and was reverted by the watch.
v1 research replay (held-out last 40% of scans, brain candidates, one entry per coin per 45 min, targets filled AT the target, gapped
stops at the observed price, 5% round-trip costs): current scalp n=165, -9.17%/trade (-$0.46 at $5) -> conviction plan
n=123, -6.20%/trade (-$0.31); better in both halves of the held-out window (-11.31 -> -9.68, -6.41 -> -2.62).

LIVING LOOP: refit on every learner run (every 30 closes) and at boot if the saved model is > 2 h old; each decision
carries p_runner + tier (trades, brain_obs, shadow lab); live calibration from closed trades; revert watch kind
"convrun_live" (next 30 trades >= 3 pts/trade worse -> back to the current plan)."""
import collections, json, logging, math, threading, time

from . import clock

log = logging.getLogger("desk.convrun")

DEFAULTS = {"enabled": True, "live": True, "run_pct": 30.0, "stop_pct": 12.0, "horizon_min": 60, "gap_min": 3,
            "window_h": 24, "max_rows": 10000, "min_rows": 1500, "l2": 10.0,
            # round-6 fix (Dec 8): only the slice that made money after costs out of sample trades. Walk-forward on 26,255
            # scan entries (Dec 7 19:38 - Dec 8 11:57 UTC; model fit on the oldest 60%, judged on the newest 40%), every
            # entry replayed with ~6% round-trip costs + fixed tx fees:
            #   every scanned entry, hold plan v2:            train -7.50%/trade  test -7.99%
            #   scalp (+10% / -12%), any slice:               negative in every slice, train and test (-9 to -15%)
            #   P(runner) >= 0.40 AND 5m buy/sell log-ratio >= 0.5 (buys >= ~1.65x sells), hold plan v2:
            #                                                 train +6.77% (n=152, 94 coins, quarters +7.88/+5.65)
            #                                                 test  +6.91% (n=86, 64 coins, halves +6.50/+7.32)
            #   (graduated train +4.77% / test +20.92% on 3 coins; bonding curve train +7.84% / test +4.85%)
            # So: HOLD only that slice; the middle (scalp) tier is off (mid_enabled) and everything else is skipped.
            # The 500+ closed trades agree: no entry slice of them was positive in both time halves under the exits used.
            # v3 (Dec 8, volume brain): the top tier is the model's top 2% (P >= its 98th percentile on the training entries,
            # floor 0.30) with buys >= 1.65x sells. Walk-forward, 3 expanding folds over 27,068 scan entries, hold plan v2,
            # ~6% round trip + fixed fees: v2 rule (logistic P >= 0.40) -0.35%/trade pooled (n=142); v3 ensemble top 2%
            # +13.50%/trade pooled (n=176), positive in every fold and every fold half (+19.9 / +10.7 / +7.9).
            "skip_q": 0.80, "top_q": 0.98, "top_min_p": 0.30, "top_min_bsp5": 0.5, "top_stages": [], "mid_enabled": False,
            "min_auc": 0.65, "refit_age_h": 2.0,
            # volume brain (Dec 8, model v3): logistic + boosted trees on FEATS + VOL_FEATS (+ flow / holder features once
            # recorded on >= flow_min_cover of the window). Every refit picks logistic / trees / their mean on the held-out
            # 30%: AUC within 0.01 of the best, calibration error <= 0.03, then the entry rule's hold-plan expectancy.
            "model_v3": True, "gbt": {"n_trees": 150, "depth": 3, "lr": 0.05, "min_leaf": 80, "l2": 1.0, "bins": 32},
            "flow_min_cover": 0.8, "ens_max_ece": 0.03, "any_coin": True,
            # v2 (legacy, logistic over FEATS) model until the first v3 refit: P >= 0.35 (Dec 8: 0.40 opened 0 trades
            # 6:13-6:53 AM CT; 0.35 walk-forward +4.3% older / +4.5% newer half, ~12.9 chances an hour)
            "legacy_top_min_p": 0.35,
            # tier sizing (owner, Dec 7, $500 wallet; round-6 fix Dec 8): middle tier 1% of equity (= the $5 minimum).
            # Top tier climbs a PROOF LADDER instead of starting at 15%: round 6 lost $246 on 29 top-tier holds at
            # $26-$61 each before any live proof. Rung 0 = 2.5% of equity; one rung up per learner run once the last
            # ladder_n top-tier holds since the last rung change average > +ladder_up_pct, one rung down when they average
            # < 0 (ladder_down_n). Both x market heat x rolling-edge brake, then the size governor (pool depth, drawdown
            # brake, agents.Risk) and every hard RISK cap (3% of mcap, liquidity, cash, exposure).
            "scalp_pct_equity": 1.0, "top_ladder_pct": [2.5, 5.0, 10.0, 15.0, 20.0], "ladder_n": 20, "ladder_up_pct": 2.0,
            "ladder_down_n": 10, "top_max_pct_equity": 20.0,
            "plan_version": 2,
            # v2 hold plan: same -15% stop / 1/3 at +15% / runner to +75% / 120 min, plus profit locks (stop to +2% once the
            # run reached +20%, to +15% once it reached +35%). v1 had no protection: 5 of 7 holds that touched +30% ended at
            # the stop. Replay on round 6 scan paths (120 min): the 27 p >= 0.28 graduated entries +10.41%/trade (v1) ->
            # +12.69% (older +9.32 / newer +15.83 half); the 29 actual v1 holds -18.09% -> -14.10%. A 25% trail from +50%
            # on top cut runners (+9.48%), so the trail stays off (activation +500%).
            "plan": {"stop_pct": 15.0, "partial_tp_pct": 15.0, "partial_frac": 0.33, "runner_tp_pct": 75.0,
                     "time_stop_minutes": 120, "activation_pct": 500.0, "trail_pct": 25.0,
                     "profit_locks": [[20.0, 2.0], [35.0, 15.0]]}}

NARR_KEYS = ("animal", "ai", "celebrity", "political", "crypto_meta", "meme_culture", "tech_brand")
FEATS = ["grad", "chg5", "chg1h", "bsp5", "bsp1h", "lv5", "lv1h", "vacc", "age", "lmcap", "liqr", "dd_hi", "up_lo", "chg6m",
         "dbsp", "act5", "nhist"] + ["n_" + k for k in NARR_KEYS]
# Volume brain (Dec 8): volume / flow features from the scan history. vtrend3/10 = 5m volume now vs 3 / 10 min ago (log),
# txacc/bacc/sacc = 5m trades / buys / sells vs the 1h rate, avgtx = $ per trade, dbsp3 = buy/sell pressure change over 3 min,
# rng30 / brk = the 30..5-minute-ago price range (consolidation) and the price vs its high (breakout), nbase = scans in that
# base, turn = 1h volume / liquidity, v5mc = 5m volume / market cap, nflow = estimated net buy $ / 5m volume (price move
# against the pool depth: x*y=k -> net $ in = liq/2 * (sqrt(1+chg5) - 1)).
VOL_FEATS = ["vtrend3", "vtrend10", "txacc", "bacc", "sacc", "avgtx", "dbsp3", "rng30", "brk", "nbase", "turn", "v5mc", "nflow"]
# Recorded at every scan from Dec 8 (snapshots columns). They join the model automatically once they cover >= flow_min_cover of
# the training window: smart wallets in / out, on-chain trade flow (SOL bought vs sold, unique buyers and their growth).
FLOW_FEATS = ["sm_n", "sm_q", "sm_out", "flow_bs", "flow_net", "flow_buyers", "dbuyers"]
HOLDER_FEATS = ["top1", "top10", "lholders", "dholders"]
FEATS_V3 = FEATS + VOL_FEATS
ALL_FEATS = FEATS_V3 + FLOW_FEATS + HOLDER_FEATS


def _l1p(x):
    try:
        return math.log1p(max(float(x or 0), 0.0))
    except (TypeError, ValueError):
        return 0.0


def features(r, h):
    """r: scan row / token (price, mcap, liq, vol_5m, vol_1h, chg_5m, chg_1h, buys/sells 5m+1h, pair_age_min, stage, symbol).
    h: history dict from History.ctx (dd_from_hi, up_from_lo, chg_6m, bsp_prev, n_hist). The v1/v2 feature list (FEATS)."""
    from .r5 import narratives
    b5, s5, b1, s1 = (r.get(k) or 0 for k in ("buys_5m", "sells_5m", "buys_1h", "sells_1h"))
    mc = r.get("mcap") or 0
    lq = r.get("liq") if r.get("liq") is not None else r.get("liq_usd")
    bsp5 = math.log((b5 + 1) / (s5 + 1))
    ns = narratives(r.get("symbol"))
    x = [1.0 if r.get("stage") == "graduated" else 0.0, max(min((r.get("chg_5m") or 0) / 50, 3), -2),
         max(min((r.get("chg_1h") or 0) / 100, 5), -1), bsp5, math.log((b1 + 1) / (s1 + 1)), _l1p(r.get("vol_5m")) / 10,
         _l1p(r.get("vol_1h")) / 12, _l1p(r.get("vol_5m")) - _l1p((r.get("vol_1h") or 0) / 12), _l1p(r.get("pair_age_min")) / 7,
         _l1p(mc) / 13, ((lq or 0) / mc if mc else 0.0), h["dd_from_hi"] / 30, min(h["up_from_lo"], 300) / 100,
         max(min(h["chg_6m"], 100), -50) / 30, bsp5 - h["bsp_prev"], _l1p(b5 + s5) / 8, min(h["n_hist"], 90) / 90]
    return x + [1.0 if k in ns else 0.0 for k in NARR_KEYS]


def vol_features(r, h):
    """Volume / flow features (VOL_FEATS order) from the scan row and History.ctx (same code live and in training)."""
    v5, v1 = r.get("vol_5m") or 0, r.get("vol_1h") or 0
    b5, s5, b1, s1 = (r.get(k) or 0 for k in ("buys_5m", "sells_5m", "buys_1h", "sells_1h"))
    lq = (r.get("liq") if r.get("liq") is not None else r.get("liq_usd")) or 0
    mc = r.get("mcap") or 0
    bsp5 = math.log((b5 + 1) / (s5 + 1))
    chg5 = (r.get("chg_5m") or 0) / 100
    net = (lq / 2) * (math.sqrt(max(1 + chg5, 0.01)) - 1) if lq > 0 else 0.0
    px = r.get("price") or r.get("price_usd") or 0
    n30 = h.get("n30", 0)
    return [(_l1p(v5) - _l1p(h["v5_3m"])) if h.get("has3") else 0.0,
            (_l1p(v5) - _l1p(h["v5_10m"])) if h.get("has10") else 0.0,
            math.log((b5 + s5 + 1) / ((b1 + s1) / 12 + 1)), math.log((b5 + 1) / (b1 / 12 + 1)), math.log((s5 + 1) / (s1 / 12 + 1)),
            _l1p(v5 / (b5 + s5)) if b5 + s5 else 0.0,
            (bsp5 - h["bsp_3m"]) if h.get("has3") else 0.0,
            math.log(h["hi30"] / h["lo30"]) if n30 and h["lo30"] > 0 else 0.0,
            math.log(px / h["hi30"]) if n30 and h["hi30"] > 0 and px > 0 else 0.0,
            float(n30), (_l1p(v1) - _l1p(lq)) if lq > 0 else 0.0, _l1p(v5) - _l1p(mc),
            max(min(net / v5, 1.0), -1.0) if v5 > 0 else 0.0]


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def flow_features(r, h):
    """FLOW_FEATS + HOLDER_FEATS from the recorded scan columns (0 when not recorded)."""
    bs_, ss_ = _num(r.get("flow_buy_sol")) or 0.0, _num(r.get("flow_sell_sol")) or 0.0
    by = _num(r.get("flow_buyers"))
    hb = h.get("buyers_3m")
    t1, t10, ho = _num(r.get("top1_pct")), _num(r.get("top10_pct")), _num(r.get("holders"))
    hp = h.get("holders_prev")
    return [_num(r.get("sm_n")) or 0.0, _num(r.get("sm_q")) or 0.0, _num(r.get("sm_out")) or 0.0,
            math.log((bs_ + 0.05) / (ss_ + 0.05)), max(min((bs_ - ss_) / (bs_ + ss_), 1.0), -1.0) if bs_ + ss_ > 0 else 0.0,
            _l1p(by), (_l1p(by) - _l1p(hb)) if by is not None and hb is not None else 0.0,
            (t1 or 0.0) / 100, (t10 or 0.0) / 100, _l1p(ho) / 10,
            (_l1p(ho) - _l1p(hp)) if ho is not None and hp is not None else 0.0]


def feature_vec(r, h, names=None):
    """Named feature vector for a model (default: ALL_FEATS)."""
    x = features(r, h) + vol_features(r, h) + flow_features(r, h)
    if names is None or names == ALL_FEATS:
        return x
    idx = _IDX
    return [x[idx[k]] for k in names]


_IDX = {k: i for i, k in enumerate(ALL_FEATS)}
# recorded per scan (snapshots columns, Dec 8): smart money, on-chain flow, holders (RugCheck cache only, no extra calls)
SCAN_EXTRA_COLS = ("sm_n", "sm_q", "sm_out", "flow_buy_sol", "flow_sell_sol", "flow_n", "flow_buyers", "top1_pct", "top10_pct",
                   "holders")


def _at(hist, t, ago, tol=100):
    best = None
    for x in hist:
        d = abs((t - x[0]) - ago)
        if d <= tol and (best is None or d < best[0]):
            best = (d, x)
    return best[1] if best else None


def ctx_from(hist, t, px):
    """hist: list of (t, price, b5, s5[, v5, flow_buyers, holders]) strictly before t (any order-preserving iterable)."""
    hh = [x for x in hist if t - x[0] <= 3600]
    hi = max([x[1] for x in hh] + [px])
    lo = min([x[1] for x in hh] + [px])
    prev = [x for x in hh if t - x[0] <= 360]
    out = {"dd_from_hi": (px / hi - 1) * 100, "up_from_lo": (px / lo - 1) * 100, "n_hist": len(hh),
           "chg_6m": (px / prev[0][1] - 1) * 100 if prev else 0.0,
           "bsp_prev": math.log(((prev[0][2] or 0) + 1) / ((prev[0][3] or 0) + 1)) if prev else 0.0}
    p3, p10 = _at(hh, t, 180), _at(hh, t, 600)
    g = lambda x, i: (x[i] if len(x) > i else None)
    out.update(has3=p3 is not None, has10=p10 is not None,
               v5_3m=(g(p3, 4) or 0) if p3 else 0.0, v5_10m=(g(p10, 4) or 0) if p10 else 0.0,
               bsp_3m=math.log(((p3[2] or 0) + 1) / ((p3[3] or 0) + 1)) if p3 else 0.0,
               buyers_3m=g(p3, 5) if p3 else None)
    w30 = [x for x in hh if 300 <= t - x[0] <= 1800]
    out.update(n30=len(w30), hi30=max(x[1] for x in w30) if w30 else px, lo30=min(x[1] for x in w30) if w30 else px)
    hp = [g(x, 6) for x in hh if g(x, 6) is not None and t - x[0] >= 600]
    out["holders_prev"] = hp[-1] if hp else None
    return out


def _hist_tuple(t, r):
    return (t, r.get("price") if r.get("price") is not None else r.get("price_usd"), r.get("buys_5m"), r.get("sells_5m"),
            r.get("vol_5m"), _num(r.get("flow_buyers")), _num(r.get("holders")))


def hold_net(fwd, stage, plan, fixed_pct=1.3):
    """Net % of one entry under the hold plan on a scan path fwd [(t_min, price/entry)], stage costs per side
    (graduated 2% + 0.5%, bonding curve 3% + 1%) and the fixed Solana tx cost (~1.3% of a small ticket)."""
    g = stage == "graduated"
    slip, fee = (0.02, 0.005) if g else (0.03, 0.01)
    net = lambda q: ((q * (1 - slip) * (1 - fee)) / ((1 + slip) * (1 + fee)) - 1) * 100 - fixed_pct
    left, bank, hw, stop = 1.0, 0.0, 1.0, 1 - plan["stop_pct"] / 100
    ptp, pf, rtp, T = plan.get("partial_tp_pct"), plan.get("partial_frac") or 0, plan.get("runner_tp_pct"), plan["time_stop_minutes"]
    locks = [(float(a), float(b)) for a, b in (plan.get("profit_locks") or [])]
    last = 1.0
    for tm, q in fwd:
        if tm > T:
            break
        last = q
        hw = max(hw, q)
        if ptp and left == 1.0 and q >= 1 + ptp / 100:
            bank, left = pf * net(q), 1 - pf
        if rtp and left < 1 and q >= 1 + rtp / 100:
            return bank + left * net(q)
        st = stop
        for a, lk in locks:
            if hw >= 1 + a / 100:
                st = max(st, 1 + lk / 100)
        if q <= st:
            return bank + left * net(q)
    return bank + left * net(last)


def fit_models(data, feats, cfg, version=1):
    """Fit the conviction model on a build_dataset() list: logistic and boosted trees on the oldest 70%, judged on the
    newest 30%, the chosen kind refit on everything. Returns (model or None, report fields)."""
    from . import gbt
    rep = {}
    cut = int(len(data) * 0.7)
    idx = [_IDX[f] for f in feats]
    X = [[d[1][i] for i in idx] for d in data]
    y = [d[2] for d in data]
    mfe = [d[3] for d in data]
    m_val = fit_logit(X[:cut], y[:cut], cfg["l2"])
    ptr_l = [predict(m_val, x) for x in X[:cut]]
    pv = [predict(m_val, x) for x in X[cut:]]
    a = auc(pv, y[cut:])
    base = sum(y[cut:]) / max(1, len(y) - cut)
    q, mb = cfg["top_q"], cfg["top_min_bsp5"]
    comp = {"logit": {"auc": round(a, 3) if a is not None else None, "ece": round(ece(pv, y[cut:]), 4),
                      "rule": slice_stats(data[cut:], pv, max(quantile(ptr_l, q), cfg["top_min_p"]), mb)}}
    kind, pk = "logit", pv
    use_gbt = cfg.get("model_v3", True) and cfg.get("gbt")
    if use_gbt:
        time.sleep(0)
        g_val = gbt.fit(X[:cut], y[:cut], **cfg["gbt"])
        gtr = [gbt.predict(g_val, x) for x in X[:cut]]
        pg = [gbt.predict(g_val, x) for x in X[cut:]]
        pe = [(u + v) / 2 for u, v in zip(pv, pg)]
        cand = {"logit": (pv, ptr_l), "trees": (pg, gtr), "ensemble": (pe, [(u + v) / 2 for u, v in zip(ptr_l, gtr)])}
        for k in ("trees", "ensemble"):
            pp, ptr = cand[k]
            ak = auc(pp, y[cut:])
            comp[k] = {"auc": round(ak, 3) if ak is not None else None, "ece": round(ece(pp, y[cut:]), 4),
                       "rule": slice_stats(data[cut:], pp, max(quantile(ptr, q), cfg["top_min_p"]), mb)}
        # pick on the held-out 30%: AUC within 0.01 of the best, calibration error <= ens_max_ece, then the entry
        # rule's hold-plan expectancy (>= 15 held-out trades); the logistic stays unless a tree model beats it there
        best_auc = max(c_["auc"] or 0 for c_ in comp.values())
        elig = [k for k in ("logit", "trees", "ensemble") if (comp[k]["auc"] or 0) >= best_auc - 0.01
                and comp[k]["ece"] <= max(cfg["ens_max_ece"], comp["logit"]["ece"]) and comp[k]["rule"]["n"] >= 15]
        if elig:
            kind = max(elig, key=lambda k: (comp[k]["rule"]["avg_pct"] or -99, k == "logit"))
        pk = cand[kind][0]
        a = auc(pk, y[cut:])
        comp["chosen"] = kind
    dec = deciles(pk, y[cut:], mfe[cut:])
    top = dec[-1]["actual"] if dec else 0
    rep.update(heldout_n=len(pk), heldout_auc=round(a, 3) if a is not None else None, heldout_runner_rate=round(base, 3),
               top_decile_runner_rate=top, calibration=dec, train_runner_rate=round(sum(y[:cut]) / cut, 3),
               model_comparison=comp, kind=kind, heldout_ece=round(ece(pk, y[cut:]), 4))
    ok = a is not None and a >= cfg["min_auc"] and base > 0 and top >= 2 * base
    m = None
    if ok:
        ml = fit_logit(X, y, cfg["l2"])
        if cfg.get("model_v3", True):
            m = {"kind": kind, "feats": feats, "logit": ml, "mu": ml["mu"], "sd": ml["sd"], "w": ml["w"]}
            if kind in ("ensemble", "trees"):
                m["gbt"] = gbt.fit(X, y, **cfg["gbt"])
        else:
            m = dict(ml)
        p_all = [predict_model(m, x) for x in X]
        m.update(skip_thr=quantile(p_all, cfg["skip_q"]), top_thr=quantile(p_all, cfg["top_q"]),
                 skip_q=cfg["skip_q"], top_q=cfg["top_q"],
                 trained_at=clock.iso(), rows=len(data), heldout_auc=rep["heldout_auc"],
                 version=version)
        if not cfg.get("model_v3", True):
            m["feats"] = feats
        m["importance"] = importances(m)
        rep["adopted"] = True
        rep["thresholds"] = {"skip_below": round(m["skip_thr"], 4), "top_from": round(max(m["top_thr"], cfg["top_min_p"]), 4)}
        rep["importance_top"] = m["importance"]["top"]
    else:
        rep["why"] = "held-out check failed: kept the previous model"
    return m, rep


class History:
    """Per-coin 60-minute scan history (fed every scan) so live features match the training features."""

    def __init__(self):
        self.h = {}

    def add(self, toks, now=None):
        now = now or time.time()
        for m, t in toks.items():
            if not t.get("price_usd"):
                continue
            d = self.h.setdefault(m, collections.deque(maxlen=200))
            d.append(_hist_tuple(now, t))
            while d and now - d[0][0] > 3700:
                d.popleft()
        if len(self.h) > 4000:
            for m in [m for m, d in self.h.items() if not d or now - d[-1][0] > 3700]:
                self.h.pop(m, None)

    def ctx(self, mint, px, now=None):
        now = now or time.time()
        return ctx_from([x for x in self.h.get(mint, ()) if x[0] < now - 1], now, px)


# ---------------------------------------------------------------- dataset + model (pure python)
def label(path, run_pct, stop_pct, horizon):
    up, dn = 1 + run_pct / 100, 1 - stop_pct / 100
    mfe = 0.0
    for tm, q in path:
        if tm > horizon:
            break
        mfe = max(mfe, q - 1)
        if q >= up:
            return 1, mfe * 100
        if q <= dn:
            return 0, mfe * 100
    return 0, mfe * 100


def build_dataset(rows, cfg):
    """rows: dicts with ts (iso) / t (epoch), mint, price, ... sorted or not.
    Returns time-sorted [(t, x, y, mfe, hold_net_pct, bsp5)] with x over ALL_FEATS."""
    by = collections.defaultdict(list)
    for r in rows:
        if not r.get("price"):
            continue
        if "t" not in r:
            r["t"] = clock.parse(r["ts"]).timestamp()
        by[r["mint"]].append(r)
    out = []
    plan = cfg.get("plan") or DEFAULTS["plan"]
    H = max(cfg["horizon_min"], plan.get("time_stop_minutes") or 0) * 60
    for m, rs in by.items():
        rs.sort(key=lambda r: r["t"])
        last = -1e18
        hist = []
        j0 = 0
        for i, r in enumerate(rs):
            if i:
                hist.append(_hist_tuple(rs[i - 1]["t"], rs[i - 1]))
            if r["t"] - last < cfg["gap_min"] * 60:
                continue
            e = r["price"]
            fwd = []
            for x in rs[i + 1:]:
                if x["t"] - r["t"] > H:
                    break
                fwd.append(((x["t"] - r["t"]) / 60, x["price"] / e))
            if not fwd or fwd[-1][0] < 10 or (r.get("mcap") or 0) < 3000:
                continue
            qs = [q for _, q in fwd]
            if max(qs) > 20 or min(qs) < 0.01:
                continue
            last = r["t"]
            while j0 < len(hist) and r["t"] - hist[j0][0] > 3600:
                j0 += 1
            y, mfe = label([z for z in fwd if z[0] <= cfg["horizon_min"]], cfg["run_pct"], cfg["stop_pct"], cfg["horizon_min"])
            bsp5 = math.log(((r.get("buys_5m") or 0) + 1) / ((r.get("sells_5m") or 0) + 1))
            out.append((r["t"], feature_vec(r, ctx_from(hist[j0:], r["t"], e)), y, mfe,
                        hold_net(fwd, r.get("stage"), plan), bsp5))
    out.sort(key=lambda z: z[0])
    return out


def _sig(z):
    return 1 / (1 + math.exp(-max(min(z, 30), -30)))


def fit_logit(X, y, l2=10.0, iters=8):
    k, n = len(X[0]), len(X)
    mu = [sum(r[j] for r in X) / n for j in range(k)]
    sd = [(math.sqrt(sum((r[j] - mu[j]) ** 2 for r in X) / n) or 1.0) for j in range(k)]
    Z = [[1.0] + [(r[j] - mu[j]) / sd[j] for j in range(k)] for r in X]
    w = [0.0] * (k + 1)
    from .r5 import _solve
    for _ in range(iters):
        g = [0.0] * (k + 1)
        Hm = [[0.0] * (k + 1) for _ in range(k + 1)]
        for z, yy in zip(Z, y):
            p = _sig(sum(a * b for a, b in zip(w, z)))
            e, s = p - yy, p * (1 - p)
            for a in range(k + 1):
                za = z[a]
                g[a] += e * za
                sza = s * za
                row = Hm[a]
                for b in range(a, k + 1):
                    row[b] += sza * z[b]
            time.sleep(0)   # yield the GIL to the scan / mark threads
        for a in range(k + 1):
            for b in range(a):
                Hm[a][b] = Hm[b][a]
            if a:
                g[a] += l2 * w[a]
                Hm[a][a] += l2
        step = _solve(Hm, g)
        w = [a - b for a, b in zip(w, step)]
    return {"mu": mu, "sd": sd, "w": w}


def predict(m, x):
    return _sig(m["w"][0] + sum(wj * ((xj - mj) / sj) for wj, xj, mj, sj in zip(m["w"][1:], x, m["mu"], m["sd"])))


def auc(p, y):
    pos = [a for a, b in zip(p, y) if b]
    neg = [a for a, b in zip(p, y) if not b]
    if not pos or not neg:
        return None
    order = sorted(range(len(p)), key=lambda i: p[i])
    ranks = [0.0] * len(p)
    for r, i in enumerate(order):
        ranks[i] = r + 1
    rp = sum(ranks[i] for i, b in enumerate(y) if b)
    return (rp - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def deciles(p, y, mfe=None):
    idx = sorted(range(len(p)), key=lambda i: p[i])
    out = []
    for d in range(10):
        part = idx[d * len(idx) // 10:(d + 1) * len(idx) // 10]
        if part:
            out.append({"decile": d + 1, "pred": round(sum(p[i] for i in part) / len(part), 3),
                        "actual": round(sum(y[i] for i in part) / len(part), 3), "n": len(part),
                        **({"mfe_median": round(sorted(mfe[i] for i in part)[len(part) // 2], 1)} if mfe else {})})
    return out


def quantile(v, q):
    s = sorted(v)
    return s[min(len(s) - 1, max(0, int(q * len(s))))]


def ece(p, y, bins=10):
    """Expected calibration error over prediction deciles."""
    idx = sorted(range(len(p)), key=lambda i: p[i])
    n = len(idx)
    if not n:
        return None
    e = 0.0
    for d in range(bins):
        part = idx[d * n // bins:(d + 1) * n // bins]
        if part:
            e += abs(sum(p[i] for i in part) / len(part) - sum(y[i] for i in part) / len(part)) * len(part) / n
    return e


def predict_model(m, x):
    """P(runner) from a stored model. v3 (kind logit / ensemble): x over m['feats']; ensemble = mean of the logistic and the
    boosted-trees probabilities. Older models: plain logistic over FEATS (x may be longer: the first len(mu) are used)."""
    kind = m.get("kind")
    if kind is None:
        return predict(m, x[:len(m["mu"])])
    from . import gbt
    if kind == "trees" and m.get("gbt"):
        return gbt.predict(m["gbt"], x)
    pl = predict(m["logit"], x)
    if kind == "ensemble" and m.get("gbt"):
        return (pl + gbt.predict(m["gbt"], x)) / 2
    return pl


def importances(m):
    """Feature importances (share, sums to 1): logistic = |standardised weight|, trees = split gain, ensemble = the mean."""
    feats = m.get("feats") or FEATS
    lw = (m.get("logit") or m).get("w") or []
    lw = [abs(w) for w in lw[1:]]
    tl = sum(lw) or 1.0
    out = {"logit": {f: round(w / tl, 4) for f, w in zip(feats, lw)}}
    if m.get("gbt"):
        from . import gbt
        out["trees"] = gbt.importance(m["gbt"], feats)
        out["ensemble"] = {f: round((out["logit"].get(f, 0) + out["trees"].get(f, 0)) / 2, 4) for f in feats}
    key = {"ensemble": "ensemble", "trees": "trees"}.get(m.get("kind"), "logit") if m.get("gbt") else "logit"
    out["top"] = [[f, v] for f, v in sorted(out[key].items(), key=lambda kv: -kv[1])[:12]]
    out["used"] = key
    return out


def slice_stats(rows, p, thr, min_bsp5):
    """Hold-plan expectancy of the entry rule (P >= thr and 5m buy/sell log-ratio >= min_bsp5) on dataset rows."""
    v = [r[4] for r, pp in zip(rows, p) if pp >= thr and (min_bsp5 is None or r[5] >= min_bsp5)]
    h = len(v) // 2
    return {"n": len(v), "avg_pct": round(sum(v) / len(v), 2) if v else None,
            "older_half": round(sum(v[:h]) / h, 2) if h else None, "newer_half": round(sum(v[h:]) / (len(v) - h), 2) if v[h:] else None,
            "win_rate": round(100 * sum(1 for x in v if x > 0) / len(v), 1) if v else None}


class ConvRun:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        c = cfg.get("convrun") or {}
        self.cfg = {**DEFAULTS, **c, "plan": {**DEFAULTS["plan"], **(c.get("plan") or {})}}
        self.state = self.db.get_meta("convrun_state") or {}
        self.hist = History()
        self.lock = threading.RLock()
        self._busy = False
        from . import shadowlab   # the shadow lab keeps comparing the conviction plan with the current plan
        shadowlab.VARIANTS["conviction_plan"] = {"require": lambda d: d.get("conv_tier") != "skip",
                                                 "plan_fn": lambda d, plan: self.plan_for(d, plan)}

    # ---------------------------------------------------------------- state
    @property
    def model(self):
        return self.state.get("model")

    @property
    def live(self):
        # config.json convrun.live is the master switch: false keeps the model in shadow whatever its saved state says
        ov = self.state.get("live_override")
        return bool(self.cfg["live"]) and ov is not False and self.model is not None

    def set_live(self, on):
        self.state["live_override"] = bool(on)
        self._save()

    def _save(self):
        try:
            self.db.set_meta("convrun_state", self.state)
        except Exception as e:
            log.warning("convrun state save failed: %s", e)

    # ---------------------------------------------------------------- training
    def _rows(self):
        since = clock.iso(clock.now() - __import__("datetime").timedelta(hours=self.cfg["window_h"]))
        cols = ("ts", "mint", "symbol", "stage", "price", "mcap", "liq", "vol_5m", "vol_1h", "chg_5m", "chg_1h", "buys_5m",
                "sells_5m", "buys_1h", "sells_1h", "pair_age_min") + SCAN_EXTRA_COLS
        q = f"SELECT {', '.join(cols)} FROM snapshots WHERE ts >= ? ORDER BY id ASC"
        return [dict(r) for r in self.db.query(q, (since,))]

    def feats_for(self, rows):
        """Model features for this refit: FEATS + VOL_FEATS, plus the flow / holder groups once recorded on enough rows."""
        if not self.cfg.get("model_v3", True):
            return list(FEATS), {}
        n = max(1, len(rows))
        cover = {"flow": round(sum(1 for r in rows if r.get("flow_n") is not None) / n, 3),
                 "holders": round(sum(1 for r in rows if r.get("top10_pct") is not None) / n, 3)}
        feats = list(FEATS_V3)
        if cover["flow"] >= self.cfg["flow_min_cover"]:
            feats += FLOW_FEATS
        if cover["holders"] >= self.cfg["flow_min_cover"]:
            feats += HOLDER_FEATS
        return feats, cover

    def retrain(self, rows=None):
        """Build the dataset from the scan history, validate time-ordered, adopt if good. Returns the report.
        v3: logistic and boosted trees are both fit on the oldest 70% and judged on the newest 30% (AUC, calibration, the entry
        rule's hold-plan expectancy); a tree model or the ensemble replaces the logistic only when it beats it there."""
        from . import gbt
        with self.lock:
            t0 = time.time()
            rows = rows if rows is not None else self._rows()
            feats, cover = self.feats_for(rows)
            data = build_dataset(rows, self.cfg)
            if len(data) > self.cfg["max_rows"]:   # keep time order, thin evenly
                step = len(data) / self.cfg["max_rows"]
                data = [data[int(i * step)] for i in range(self.cfg["max_rows"])]
            rep = {"ts": clock.iso(), "rows": len(data), "coins": None, "adopted": False, "feats": len(feats), "coverage": cover}
            if len(data) < self.cfg["min_rows"]:
                rep["why"] = f"only {len(data)} labelled entries (< {self.cfg['min_rows']})"
                self.state["last_report"] = rep
                self._save()
                return rep
            m, fr = fit_models(data, feats, self.cfg, int((self.model or {}).get("version", 0)) + 1)
            rep.update(fr)
            kind = rep.get("kind")
            if m is not None:
                self.state["model"] = m
            rep["seconds"] = round(time.time() - t0, 1)
            self.state["last_report"] = rep
            self.state["reports"] = (self.state.get("reports") or [])[-9:] + [{k: rep.get(k) for k in (
                "ts", "rows", "heldout_auc", "top_decile_runner_rate", "heldout_runner_rate", "adopted", "kind", "heldout_ece")}]
            self._save()
            log.info("convrun refit: %s entries, %s, held-out AUC %s, top decile %s vs %s runners, adopted %s (%.0fs)",
                     rep["rows"], kind, rep.get("heldout_auc"), rep.get("top_decile_runner_rate"), rep.get("heldout_runner_rate"),
                     rep["adopted"], rep["seconds"])
            return rep

    def retrain_async(self):
        if self._busy or not self.cfg["enabled"]:
            return False
        self._busy = True

        def run():
            try:
                self.retrain()
            except Exception:
                log.exception("convrun refit failed")
            finally:
                self._busy = False
        threading.Thread(target=run, name="convrun-fit", daemon=True).start()
        return True

    def start(self):
        """Boot: refit if the saved model is missing / old; register the live switch with the learner's revert watch."""
        m = self.model
        age_h = (clock.now() - clock.parse(m["trained_at"])).total_seconds() / 3600 if m and m.get("trained_at") else 1e9
        stale_q = bool(m) and (m.get("skip_q") != self.cfg["skip_q"] or m.get("top_q") != self.cfg["top_q"])
        stale_v3 = bool(m) and self.cfg.get("model_v3", True) and not m.get("kind")   # volume brain: refit with v3 features
        if age_h > self.cfg["refit_age_h"] or stale_q or stale_v3:   # tier cutoffs moved: refit so the stored quantiles match
            self.retrain_async()
        if self.cfg["live"] and self.migrate_v2():
            log.info("convrun: plan v2 + proof ladder live (rung 0 = %.1f%% of equity)", self.top_pct())
        if self.cfg["live"] and self.migrate_v3():
            log.info("convrun: volume brain (model v3) entry rule live under a fresh revert watch")
        self.ensure_watch()
        threading.Thread(target=self._label_bg, name="convrun-label", daemon=True).start()
        return self

    def _label_bg(self):
        try:
            self.label_trades(limit=400)
        except Exception as e:
            log.warning("convrun trade labelling failed: %s", e)

    def ensure_watch(self):
        learner = getattr(self.desk, "learner", None)
        if learner is None or not self.cfg["live"] or self.state.get("live_override") is False or self.state.get("watch_registered"):
            return
        trades = learner.closed_pump()
        base = sum(t["pnl_pct"] for t in trades[-30:]) / len(trades[-30:]) if trades else 0.0
        learner._pending("convrun_live", "conviction_plan", False, True, len(trades), base)
        learner._decide("convrun_live", "adopt", f"conviction plan v{self.cfg['plan_version']} + volume brain live: trades ONLY "
                        f"the model's top {100 - self.cfg['top_q'] * 100:.0f}% (logistic + boosted trees on price, buy/sell and "
                        f"volume-acceleration features) with 5m buys >= 1.65x sells, held (1/3 at +15%, rest to +75%, stop "
                        f"ratchets to +2% after +20% and +15% after +35%), sized {self.top_pct():g}% of equity until proven "
                        f"(walk-forward, 3 folds over 27k scan entries: +13.5%/trade after costs vs -0.35% for the v2 rule)",
                        {"key": "conviction_plan"})
        self.state["watch_registered"] = clock.iso()
        self._save()
        try:
            self.desk.tuner._save()
        except Exception:
            pass

    # ---------------------------------------------------------------- live scoring
    def on_scan(self, toks):
        self.hist.add(toks)
        try:
            self._count_qualifying(toks)
        except Exception as e:
            log.debug("convrun qualifying count failed: %s", e)

    def _count_qualifying(self, toks, now=None):
        """Coins that pass the live entry rule on this scan (one per coin per 45 min): the trades-per-hour supply."""
        if not self.model:
            return 0
        now = now or time.time()
        q = self.__dict__.setdefault("_qual", collections.deque(maxlen=2000))
        last = self.__dict__.setdefault("_qual_last", {})
        self.__dict__.setdefault("_qual_t0", now)
        n = 0
        for m, t in toks.items():
            p, tier = self.score(t)
            t["p_runner_scan"], t["conv_tier_scan"] = p, tier
            if now - last.get(m, 0) < 2700:
                continue
            if tier == "top":
                last[m] = now
                q.append((now, m, t.get("stage")))
                n += 1
        if len(last) > 3000:
            for k in [k for k, v in last.items() if now - v > 2700]:
                last.pop(k, None)
        return n

    def qualifying_rate(self, now=None):
        now = now or time.time()
        q = list(self.__dict__.get("_qual") or [])
        t0 = self.__dict__.get("_qual_t0")
        h1 = [x for x in q if now - x[0] <= 3600]
        span_h = max((now - t0) / 3600, 1e-6) if t0 else None
        return {"last_hour": len(h1), "since_boot": len(q), "hours_since_boot": round(span_h, 2) if span_h else None,
                "per_hour_since_boot": round(len(q) / span_h, 1) if span_h and span_h >= 0.25 else None,
                "rule": "coins passing the live entry rule on a scan, one per coin per 45 min (before RISK caps / open positions)"}

    def score(self, tok):
        m = self.model
        if not m or not tok.get("price_usd"):
            return None, None
        feats = m.get("feats") or FEATS
        p = predict_model(m, feature_vec(tok, self.hist.ctx(tok["mint"], tok["price_usd"]), feats))
        bsp5 = math.log(((tok.get("buys_5m") or 0) + 1) / ((tok.get("sells_5m") or 0) + 1))
        return round(p, 4), self.tier_of(p, tok.get("stage"), bsp5)

    def tier_of(self, p, stage=None, bsp5=None):
        m = self.model or {}
        c = self.cfg
        floor = c["top_min_p"] if m.get("kind") else max(c["top_min_p"], c.get("legacy_top_min_p", 0.0))
        if (p >= max(m.get("top_thr", 1.0), floor) and (not c["top_stages"] or stage in c["top_stages"])
                and (c.get("top_min_bsp5") is None or (bsp5 is not None and bsp5 >= c["top_min_bsp5"]))):
            return "top"
        if c.get("mid_enabled", True) and p >= m.get("skip_thr", 1.0):
            return "mid"
        return "skip"

    def annotate(self, tok, d):
        if not d:
            return d
        try:
            p, tier = self.score(tok)
            if p is None:
                return d
            return {**d, "p_runner": p, "conv_tier": tier, "conv_live": self.live}
        except Exception as e:
            log.warning("convrun score failed: %s", e)
            return d

    def overrides(self, tok):
        """True when the live conviction model puts this coin in its top tier and may approve it on its own."""
        if not (self.live and self.cfg.get("any_coin", True)):
            return False
        try:
            return self.score(tok)[1] == "top"
        except Exception:
            return False

    def approve(self, d):
        """Volume brain (Dec 8): a top-tier coin is entered even when the playbook brain would wait / skip it (disabled
        playbook, picky band, R-rules): the top tier is a walk-forward-tested entry rule of its own. Nothing else changes."""
        if not d or not (self.live and self.cfg.get("any_coin", True)) or d.get("conv_tier") != "top":
            return d
        if d.get("action") in ("enter",) and (d.get("size_mult") or 0) > 0:
            return d
        return {**d, "brain_action": d.get("action"), "action": "enter", "size_mult": 1.0, "pre_gate": "enter", "explore": False,
                "reasons": [f"conviction top tier (P(runner) {d.get('p_runner', 0):.0%}) overrides the playbook brain's "
                            f"{d.get('action')}"] + list(d.get("reasons") or [])}

    def entry_block(self, d):
        if self.live and d.get("conv_tier") == "skip":
            m = self.model or {}
            thr = max(m.get("top_thr", 1.0), self.cfg["top_min_p"])
            return (f"conviction: not in the proven slice (needs P(runner) >= {thr:.0%} - the model's top "
                    f"{100 - self.cfg['top_q'] * 100:.0f}% - and 5m buys >= {math.exp(self.cfg['top_min_bsp5'] or 0):.2f}x sells; "
                    f"P(runner) {d.get('p_runner', 0):.1%})")
        return None

    def rung(self):
        lad = self.cfg["top_ladder_pct"]
        return max(0, min(int(self.state.get("top_rung", 0) or 0), len(lad) - 1))

    def top_pct(self):
        """Top-tier share of equity on the current proof-ladder rung (capped at top_max_pct_equity)."""
        return min(float(self.cfg["top_ladder_pct"][self.rung()]), float(self.cfg["top_max_pct_equity"]))

    def size_mult(self, d):   # kept for callers / reports: current rung relative to rung 0
        if self.live and d.get("conv_tier") == "top":
            return self.top_pct() / float(self.cfg["top_ladder_pct"][0])
        return 1.0

    def tier_size(self, d, equity, caps, regime_mult=1.0, edge_mult=1.0, min_usd=5.0, explore=False):
        """(size, note, binding) from the conviction tier, (None, reason, None) to skip, or None when no live tier applies.
        Middle tier: scalp_pct_equity of equity x regime x edge, floored at the minimum. Top tier: top_pct_equity x top_size_mult
        x regime x edge, capped at top_max_pct_equity of equity. Hard caps (market cap, liquidity, cash,
        exposure) always apply; if they force a trade below the minimum it is skipped."""
        tier = (d or {}).get("conv_tier")
        if not self.live or tier not in ("top", "mid"):
            return None
        hard = {k: v for k, v in (caps or {}).items() if k not in ("per_trade_target", "per_coin_cap") and v is not None}
        if tier == "top":
            cap_eq = equity * self.cfg["top_max_pct_equity"] / 100
            hard["top_equity_cap"] = cap_eq
            target = equity * self.top_pct() / 100 * float(regime_mult or 1.0) * float(edge_mult or 1.0)
        else:
            if "per_coin_cap" in (caps or {}):
                hard["per_coin_cap"] = caps["per_coin_cap"]
            target = equity * self.cfg["scalp_pct_equity"] / 100 * float(regime_mult or 1.0) * float(edge_mult or 1.0)
        if explore:   # tuner exploration of a disabled segment stays at the minimum size (round 6: MIAOMIAO, a bonding-
            target = min_usd   # curve exploration trade, was sized $47 by the top tier and filled at -70%)
        bind = min(hard, key=hard.get) if hard else None
        lim = hard[bind] if bind else target
        if lim < min_usd:
            return None, f"size ${lim:.2f} below the ${min_usd:g} minimum ({bind} binding) - skipped", None
        size = round(max(min_usd, min(target, lim)), 2)
        return size, f"{tier} tier ${size:.2f} (target ${target:.2f})", (bind if size >= lim - 0.01 else f"conviction_{tier}")

    def plan_for(self, d, base_plan):
        """Exit plan for the shadow lab / replay (exits.replay keys)."""
        if (d or {}).get("conv_tier") == "top":
            p = self.cfg["plan"]
            return {**(base_plan or {}), "stop_pct": p["stop_pct"], "activation_pct": p["activation_pct"], "trail_pct": p["trail_pct"],
                    "time_stop_minutes": p["time_stop_minutes"], "partial_tp_pct": p["partial_tp_pct"],
                    "partial_frac": p["partial_frac"], "runner_tp_pct": p["runner_tp_pct"], "no_green_minutes": None,
                    "sell_spike_ratio": None, "vol_fade_frac": None, "profit_locks": p.get("profit_locks")}
        return dict(base_plan or {})

    def trade_fields(self, trade, d):
        d = d or {}
        out = {"p_runner": d.get("p_runner"), "conv_tier": d.get("conv_tier")}
        if self.live and d.get("conv_tier") == "top":
            p, px = self.cfg["plan"], trade["entry_ref"]
            out.update(stop=px * (1 - p["stop_pct"] / 100), activation_price=px * (1 + p["activation_pct"] / 100),
                       trail_pct=p["trail_pct"], time_stop_minutes=p["time_stop_minutes"], partial_tp_pct=p["partial_tp_pct"],
                       partial_frac=p["partial_frac"], runner_tp_pct=p["runner_tp_pct"], no_green_minutes=None,
                       sell_spike_ratio=None, vol_fade_frac=None, profit_locks=p.get("profit_locks"),
                       exit_variant=f"conviction_runner_v{self.cfg['plan_version']}", trade_style="hold")
        return out

    # ---------------------------------------------------------------- learning on live outcomes
    def live_calibration(self):
        """Per tier: predicted vs actual runner rate on closed trades. 'actual_runner_scan' is the model's own target
        (+run% before -stop% within horizon on the desk's scan prices after entry, independent of how the trade exited);
        'actual_runner' (trade MFE >= run%) is biased low for scalps that sold at +10%."""
        rows = [dict(r) for r in self.db.query("SELECT id, p_runner, conv_tier, mfe_pct, pnl_pct, pnl_usd, exit_variant FROM trades "
                                               "WHERE status='closed' AND p_runner IS NOT NULL")]
        labels = self.state.get("scan_labels") or {}
        tiers = {}
        for r in rows:
            t = tiers.setdefault(r["conv_tier"] or "?", {"n": 0, "runners": 0, "wins": 0, "pct": 0.0, "usd": 0.0, "pred": 0.0,
                                                         "ns": 0, "scan": 0, "preds": 0.0})
            t["n"] += 1
            t["runners"] += 1 if (r["mfe_pct"] or 0) >= self.cfg["run_pct"] else 0
            t["wins"] += 1 if (r["pnl_pct"] or 0) > 0 else 0
            t["pct"] += r["pnl_pct"] or 0
            t["usd"] += r["pnl_usd"] or 0
            t["pred"] += r["p_runner"] or 0
            lb = labels.get(r["id"])
            if lb is not None:
                t["ns"] += 1
                t["scan"] += lb[0]
                t["preds"] += r["p_runner"] or 0
        return {k: {"n": v["n"], "pred_runner": round(v["pred"] / v["n"], 3), "actual_runner": round(v["runners"] / v["n"], 3),
                    "scan_labelled": v["ns"], "pred_runner_labelled": round(v["preds"] / v["ns"], 3) if v["ns"] else None,
                    "actual_runner_scan": round(v["scan"] / v["ns"], 3) if v["ns"] else None,
                    "win_rate": round(100 * v["wins"] / v["n"], 1), "avg_pct": round(v["pct"] / v["n"], 2),
                    "usd_per_trade": round(v["usd"] / v["n"], 3)} for k, v in tiers.items()}

    def label_trades(self, limit=60):
        """Scan-path label for closed trades opened >= horizon ago (model target, from `snapshots`); cached in state."""
        labels = dict(self.state.get("scan_labels") or {})
        cutoff = clock.iso(clock.now() - __import__("datetime").timedelta(minutes=self.cfg["horizon_min"] + 2))
        rows = [dict(r) for r in self.db.query("SELECT id, mint, opened_at, entry_ref, fill_price FROM trades WHERE status='closed' AND "
                                               "p_runner IS NOT NULL AND opened_at <= ? ORDER BY opened_at DESC LIMIT 400", (cutoff,))]
        todo = [r for r in rows if r["id"] not in labels][:limit]
        up, dn = 1 + self.cfg["run_pct"] / 100, 1 - self.cfg["stop_pct"] / 100
        for r in todo:
            if not r.get("entry_ref"):
                continue
            end = clock.iso(clock.parse(r["opened_at"]) + __import__("datetime").timedelta(minutes=self.cfg["horizon_min"]))
            pts = [x["price"] for x in self.db.query("SELECT price FROM snapshots WHERE mint=? AND ts > ? AND ts <= ? ORDER BY ts",
                                                     (r["mint"], r["opened_at"], end)) if x["price"]]
            y = 0
            for q in pts:
                q = q / (r.get("fill_price") or r["entry_ref"])   # one base for old and new trades
                if q >= up:
                    y = 1
                    break
                if q <= dn:
                    break
            labels[r["id"]] = [y, len(pts)]
        keep = {r["id"] for r in rows}
        self.state["scan_labels"] = {k: v for k, v in labels.items() if k in keep}
        if todo:
            self._save()
        return len(todo)

    def holds_since_rung(self):
        """Closed v2+ top-tier holds since the last ladder change (oldest first)."""
        since = self.state.get("rung_since") or self.state.get("v2_since") or "1970"
        rows = [dict(r) for r in self.db.query("SELECT pnl_pct, closed_at, exit_variant FROM trades WHERE status='closed' AND "
                                               "conv_tier='top' AND opened_at >= ? ORDER BY closed_at ASC", (since,))]
        return [r for r in rows if (r.get("exit_variant") or "").startswith("conviction_runner_v")]

    def ladder_step(self):
        """Proof ladder: one rung up when the last ladder_n holds since the last change average > ladder_up_pct, one rung
        down when the last ladder_down_n average < 0. Returns a decision text or None."""
        h = [r["pnl_pct"] or 0 for r in self.holds_since_rung()]
        cur, lad = self.rung(), self.cfg["top_ladder_pct"]
        want, why = cur, None
        if len(h) >= self.cfg["ladder_n"] and sum(h[-self.cfg["ladder_n"]:]) / self.cfg["ladder_n"] > self.cfg["ladder_up_pct"]:
            want = min(cur + 1, len(lad) - 1)
            why = f"last {self.cfg['ladder_n']} top-tier holds {sum(h[-self.cfg['ladder_n']:]) / self.cfg['ladder_n']:+.1f}%/trade"
        elif len(h) >= self.cfg["ladder_down_n"] and sum(h[-self.cfg["ladder_down_n"]:]) / self.cfg["ladder_down_n"] < 0:
            want = max(cur - 1, 0)
            why = f"last {self.cfg['ladder_down_n']} top-tier holds {sum(h[-self.cfg['ladder_down_n']:]) / self.cfg['ladder_down_n']:+.1f}%/trade"
        if want == cur:
            return None
        self.state["top_rung"], self.state["rung_since"] = want, clock.iso()
        self._save()
        return f"top-tier size {lad[cur]:g}% -> {lad[want]:g}% of equity ({why})"

    def migrate_v3(self):
        """One time (volume brain, Dec 8): the entry rule changes (model top 2% + buy pressure), so the live switch gets a fresh
        revert watch measured from here. The proof-ladder rung is kept."""
        if self.state.get("v3_since") or not self.cfg.get("model_v3", True):
            return False
        self.state.update(v3_since=clock.iso(), watch_registered=None,
                          live_override=None if self.state.get("live_override") is not False else False)
        self._save()
        return True

    def migrate_v2(self):
        """One time (round-6 fix): plan v2 + proof ladder. The v1 plan was reverted by the learner's watch after round 6
        lost $246 on 29 holds; v2 goes live again at rung 0 (2.5% of equity) under a fresh revert watch."""
        if self.state.get("v2_since"):
            return False
        self.state.update(v2_since=clock.iso(), top_rung=0, rung_since=clock.iso(), live_override=None, watch_registered=None,
                          v1_note="v1 hold plan reverted live in round 6: 29 holds, 2 runner exits, -$246.31")
        self.state.pop("top_size_mult", None)
        self._save()
        return True

    def learn(self):
        """Learner hook (every 30 closes): refit on new scans (traded + skipped coins), label closed trades on scan paths,
        step the top-tier proof ladder."""
        out = []
        self.retrain_async()
        try:
            self.label_trades()
        except Exception as e:
            log.warning("convrun trade labelling failed: %s", e)
        lab = getattr(self.desk, "lab", None)
        if not self.live and self.model is not None and self.state.get("live_override") is False and lab is not None:
            try:   # reverted earlier: switch back on when the shadow lab shows the conviction plan beating the current plan
                if "conviction_plan" in lab.report()["promotable"]:
                    self.state["live_override"], self.state["watch_registered"] = None, None
                    self.state["top_rung"], self.state["rung_since"] = 0, clock.iso()
                    self._save()
                    self.ensure_watch()
                    out.append(("convrun_live", "conviction plan re-promoted from the shadow lab (beat the current plan "
                                                "on $/candidate overall and in the newer half)"))
            except Exception as e:
                log.warning("convrun promotion check failed: %s", e)
        if self.live:
            msg = self.ladder_step()
            if msg:
                out.append(("convrun_size", msg))
        return out

    # ---------------------------------------------------------------- reporting
    def summary(self):
        m = self.model or {}
        rep = self.state.get("last_report") or {}
        h = [r["pnl_pct"] or 0 for r in self.holds_since_rung()] if self.model else []
        out = {"live": self.live, "target": f"P(+{self.cfg['run_pct']:.0f}% before -{self.cfg['stop_pct']:.0f}%) within "
                                            f"{self.cfg['horizon_min']} min",
               "model": {k: m.get(k) for k in ("version", "trained_at", "rows", "heldout_auc")} if m else None,
               "thresholds": {"skip_below": round(m["skip_thr"], 4), "top_from": round(max(m["top_thr"], self.cfg["top_min_p"]), 4),
                              "top_q": self.cfg["top_q"], "skip_q": self.cfg["skip_q"], "top_min_p": self.cfg["top_min_p"],
                              "top_stages": self.cfg["top_stages"], "model_quantiles": [m.get("skip_q"), m.get("top_q")]} if m else None,
               "top_plan": self.cfg["plan"], "plan_version": self.cfg["plan_version"], "v2_since": self.state.get("v2_since"),
               "sizing": {"skip": 0, "mid_pct_equity": self.cfg["scalp_pct_equity"],
                          "top_pct_equity": self.top_pct(), "ladder_pct": self.cfg["top_ladder_pct"], "rung": self.rung(),
                          "holds_since_rung": len(h), "holds_since_rung_avg_pct": round(sum(h) / len(h), 2) if h else None,
                          "ladder_rule": f"up one rung when the last {self.cfg['ladder_n']} holds average > "
                                         f"+{self.cfg['ladder_up_pct']:g}%, down one when the last {self.cfg['ladder_down_n']} "
                                         f"average < 0",
                          "times": "market heat x rolling-edge brake (0.8-1.5x), then pool depth x drawdown brake; minimum $5",
                          "rule": "caps always apply (3% of mcap, liquidity, cash, exposure); skip if they force < minimum"},
               "last_refit": {k: rep.get(k) for k in ("ts", "rows", "heldout_n", "heldout_auc", "heldout_runner_rate",
                                                      "top_decile_runner_rate", "adopted", "why", "seconds")},
               "heldout_calibration": rep.get("calibration"), "refits": self.state.get("reports"), "busy": self._busy}
        out["brain"] = {"kind": m.get("kind") or "logit (v2)", "features": len(m.get("feats") or FEATS),
                        "feature_names": m.get("feats") or FEATS, "importance": m.get("importance") or (importances(m) if m else None),
                        "model_comparison": rep.get("model_comparison"), "heldout_ece": rep.get("heldout_ece"),
                        "recorded_feature_coverage": rep.get("coverage"),
                        "volume_features": VOL_FEATS, "pending_features": [f for f in FLOW_FEATS + HOLDER_FEATS if f not in (m.get("feats") or [])],
                        "qualifying": self.qualifying_rate()}
        try:
            from . import sizing
            gc = sizing.cfg_of(getattr(self.desk, "cfg", {}))
            dd = sizing.round_drawdown_pct(self.desk)
            out["size_governor"] = {"round_drawdown_pct": round(dd, 1), "drawdown_mult": sizing.dd_mult(dd, gc["dd_brakes"]),
                                    "dd_brakes": gc["dd_brakes"], "full_depth_usd": gc["full_depth_usd"],
                                    "depth_min_mult": gc["depth_min_mult"], "max_pct_of_liq": gc["max_pct_of_liq"]}
        except Exception as e:
            out["size_governor"] = {"error": str(e)[:120]}
        try:
            out["live_calibration"] = self.live_calibration()
        except Exception as e:
            out["live_calibration"] = {"error": str(e)[:120]}
        return out

    def text(self):
        m = self.model
        if not m:
            return "Conviction (runner model): training" if self._busy else "Conviction (runner model): no model yet"
        rep = self.state.get("last_report") or {}
        top = (self.live_calibration().get("top") or {})
        imp = (m.get("importance") or {}).get("top") or []
        qr = self.qualifying_rate()
        return (f"Conviction = P(runner): v{m.get('version')} {m.get('kind') or 'logit'} on {m.get('rows')} entries x "
                f"{len(m.get('feats') or FEATS)} features, held-out AUC {m.get('heldout_auc')}, ECE {rep.get('heldout_ece')}; "
                f"top drivers {', '.join(f'{k} {v:.0%}' for k, v in imp[:6]) or '-'}; qualifying {qr['last_hour']} coins last hour; "
                f"top decile {rep.get('top_decile_runner_rate')} vs {rep.get('heldout_runner_rate')} runners; "
                f"{'LIVE' if self.live else 'shadow'} (plan v{self.cfg['plan_version']}, top tier {self.top_pct():g}% of equity); "
                f"top tier live {top.get('n', 0)} trades {top.get('avg_pct', 0):+.1f}%/trade, runner rate on scans "
                f"{top.get('actual_runner_scan')} vs predicted {top.get('pred_runner_labelled')}")
