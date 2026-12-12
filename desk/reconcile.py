"""RECONCILE + ENTRY EDGE (Jack Dec 12 7:10 PM CT: "prove why the current system breaks even, using actual decisions, fills,
exits, balances, and costs ... if the evidence is missing, make instrumentation and reconciliation the first improvement").

Two read-only instruments, no trading change:

  reconcile(state, cfg)  - the AI wallet's books checked against themselves every 30 min (AI_RECONCILE, /api/reconcile):
      * BALANCE: cash must equal start (incl. top-ups) + every closed P&L - money still tied up in open positions.
        Any gap = a booking bug (a cash move with no ledger row, or a row with no cash move).
      * COSTS: every close split into gross price move vs the modeled costs (slippage + fee on the buy and on the sell),
        computed exactly from the booked size/proceeds, so 'is it the coins or the costs' is a number, not an argument.
      * ENTRY QUALITY: share of buys that never got above +3% after the buy ('dead on entry') and their $.
      * AUDITABILITY: rows without entry/exit prices (can't be re-priced vs the chain) and voided/quarantined rows.

  entry paths (aitrader._grade_entries) - every buy's price 1, 5, 15 and 30 min after the fill, kept running after we sell
      (AI_ENTRY_PATH), with each mark's real read time and source (live pool / quote). Fixed-horizon moves describe the
      entry but cannot settle entry vs exit alone: a coin can hit +15% at 30 s and fade, red at every mark yet a green
      +15% take. Pair them with first-passage labels (CALL_LABEL, #413) before judging exits.

Baseline it was built on (Railway AI_CLOSE log, Dec 9 16:46Z - Dec 11 20:43Z, 450 closes, 5 fake prints voided):
net -$596.36 (-$1.33/trade, 38% won; latest row per id), exact modeled costs $363.74, gross before costs -$232.62; 140 buys (31%) never got above
+3% and lost -$524.41 net. Recorded in docs/EXPERIMENTS.md.
"""

DEAD_PCT = 3.0      # a buy whose best price after the fill stayed under +3% never gave an exit a chance
FWD_MIN = (1, 5, 15, 30)


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def costs_of(row, cfg):
    """(buy_cost, sell_cost) in $ for one closed row, exact for the AI trader's paper fills:
    buy: size S pays fee S*f, the rest buys at mid*(1+s) -> value at mid = S*(1-f)/(1+s); cost = S - that.
    sell: proceeds P = V*(1-s)*(1-f) for mid value V -> cost = V - P = P/((1-s)(1-f)) - P. P = pnl + S (all sells)."""
    s = _f(cfg.get("slippage_pct"), 1.5) / 100
    f = _f(cfg.get("fee_pct"), 1.0) / 100
    size = _f(row.get("size_usd"))
    if size <= 0:
        return 0.0, 0.0
    buy = size - size * (1 - f) / (1 + s)
    if row.get("voided"):
        return buy, 0.0
    proceeds = max(0.0, _f(row.get("pnl_usd")) + size)
    sell = proceeds / ((1 - s) * (1 - f)) - proceeds if (1 - s) * (1 - f) > 0 else 0.0
    return buy, sell


def _book(rows, cfg):
    live = [r for r in rows if not r.get("voided")]
    n = len(live)
    net = sum(_f(r.get("pnl_usd")) for r in live)
    size = sum(_f(r.get("size_usd")) for r in live)
    bc = sc = 0.0
    for r in live:
        b, s_ = costs_of(r, cfg)
        bc += b
        sc += s_
    dead = [r for r in live if _f(r.get("mfe_pct") if r.get("mfe_pct") is not None else r.get("high_pct")) < DEAD_PCT]
    wins = sum(1 for r in live if _f(r.get("pnl_usd")) > 0)
    return {"trades": n, "wins": wins, "net_usd": round(net, 2), "net_per_trade": round(net / n, 2) if n else None,
            "size_usd": round(size, 2), "cost_usd": round(bc + sc, 2), "gross_usd": round(net + bc + sc, 2),
            "gross_pct": round((net + bc + sc) / size * 100, 2) if size else None,
            "cost_pct": round((bc + sc) / size * 100, 2) if size else None,
            "dead_entries": len(dead), "dead_share": round(len(dead) / n, 3) if n else None,
            "dead_net_usd": round(sum(_f(r.get("pnl_usd")) for r in dead), 2),
            "unauditable": sum(1 for r in live if _f(r.get("entry_px")) <= 0 or _f(r.get("exit_px")) <= 0),
            "rug_rows": sum(1 for r in live if r.get("rug")),
            "rug99_usd": round(sum(_f(r.get("pnl_usd_rug99", r.get("pnl_usd"))) for r in live), 2)}


def reconcile(state, cfg, day_of=None, today=None):
    """Books checked against themselves. day_of(row) -> day key (CT trading day); today = that key for today."""
    state = state or {}
    cfg = cfg or {}
    closed = list(state.get("closed") or [])
    opens = list((state.get("open") or {}).values())
    start = _f(state.get("start"), _f(cfg.get("start_usd"), 500.0))
    cash = _f(state.get("cash"))
    closed_pnl = sum(_f(r.get("pnl_usd")) for r in closed)   # voided rows carry 0 and their cash was taken back
    tied = sum(_f(p.get("size_usd")) - _f(p.get("realized_usd")) for p in opens)
    expect = start + closed_pnl - tied
    gap = round(cash - expect, 2)
    out = {"balance": {"cash": round(cash, 2), "start_incl_topups": round(start, 2),
                       "topups_usd": round(_f(state.get("topups_usd")), 2), "closed_pnl": round(closed_pnl, 2),
                       "open_tied_usd": round(tied, 2), "expected_cash": round(expect, 2), "gap_usd": gap,
                       "ok": abs(gap) <= 0.5, "closed_rows": len(closed), "open": len(opens),
                       # the ledger keeps the last 2000 closes; past that the identity can't hold and says so
                       "truncated": len(closed) >= 2000},
           "voided": {"rows": sum(1 for r in closed if r.get("voided")),
                      "fake_usd": round(sum(_f(r.get("fake_pnl_usd")) for r in closed if r.get("voided")), 2)},
           "all_time": _book(closed, cfg)}
    if day_of is not None and today is not None:
        out["today"] = _book([r for r in closed if _safe_day(day_of, r) == today], cfg)
    return out


def _safe_day(day_of, r):
    try:
        return day_of(r)
    except Exception:
        return None


def entry_edge(paths, cost_pct=None):
    """Summary of AI_ENTRY_PATH rows: average and median move 1/5/15/30 min after the buy (mid price, before costs), and
    the share of buys up at each mark. cost_pct (round trip) is shown next to it: an entry needs a move bigger than that."""
    out = {"n": len(paths), "cost_pct": cost_pct}
    for m in FWD_MIN:
        xs = sorted(_f(p["fwd"][str(m)]) for p in paths if (p.get("fwd") or {}).get(str(m)) is not None)
        if not xs:
            continue
        out[f"m{m}"] = {"n": len(xs), "avg": round(sum(xs) / len(xs), 2), "median": round(xs[len(xs) // 2], 2),
                        "up_share": round(sum(1 for x in xs if x > 0) / len(xs), 3)}
    best = [_f(p.get("best")) for p in paths if p.get("best") is not None]
    if best:
        out["best_avg"] = round(sum(best) / len(best), 2)
        out["best_over_cost_share"] = round(sum(1 for b in best if b > (cost_pct or 0)) / len(best), 3)
    return out


def learning_day(labels, day_of, day):
    """LEARNING SCORECARD (Jack Dec 12 9:08 PM CT: "We need learning"). Is the AI's own forecast getting better day over
    day? Uses the first-passage labels (CALL_LABEL, callfollow.anchor): take = +20% before -35% within 30 min of the AI's
    answer, from the coin's own path (not our exits). unknown labels are left out.
      brier          mean (p_take/100 - outcome)^2, lower = better (0.25 = coin flip at 50%)
      said / real    average forecast vs real take rate (calibration: should match)
      top / bottom   real take rate of the AI's higher-p half vs lower-p half (ranking: top should beat bottom)
      buy_real       real take rate on answers the AI turned into BUY"""
    rows = []
    for r in labels or []:
        if r.get("label") not in ("take", "floor", "neither") or r.get("p_take") is None:
            continue
        try:
            if day_of(r) != day:
                continue
            rows.append((float(r["p_take"]) / 100.0, 1.0 if r["label"] == "take" else 0.0, str(r.get("kind") or "")))
        except Exception:
            continue
    out = {"day": day, "n": len(rows)}
    if not rows:
        return out
    out["brier"] = round(sum((p - y) ** 2 for p, y, _ in rows) / len(rows), 4)
    out["said"] = round(sum(p for p, _, _ in rows) / len(rows) * 100, 1)
    out["real"] = round(sum(y for _, y, _ in rows) / len(rows) * 100, 1)
    srt = sorted(rows, key=lambda x: x[0])
    h = len(srt) // 2
    if h >= 5:
        out["bottom_real"] = round(sum(y for _, y, _ in srt[:h]) / h * 100, 1)
        out["top_real"] = round(sum(y for _, y, _ in srt[h:]) / (len(srt) - h) * 100, 1)
    b = [y for _, y, k in rows if k.upper() == "BUY"]
    if b:
        out["buy_n"], out["buy_real"] = len(b), round(sum(b) / len(b) * 100, 1)
    return out


def diff_ci(xs, ys, n_boot=2000, seed=7, level=0.90):
    """EFFECT SIZE WITH ITS UNCERTAINTY (Jack Dec 12 9:13 PM CT: "don't make it that arbitrary, make it nuanced").
    Mean(xs) - mean(ys) with a bootstrap confidence interval, so an idea is judged by how big its effect is and how sure we
    are, not by one fixed cutoff. Returns {diff, lo, hi, n_x, n_y, p_better} (p_better = share of resamples where xs
    beat ys). Small samples give wide intervals on their own; nothing here needs a hand-set minimum n."""
    import random
    xs, ys = [float(x) for x in xs], [float(y) for y in ys]
    if not xs or not ys:
        return {"diff": None, "lo": None, "hi": None, "n_x": len(xs), "n_y": len(ys), "p_better": None}
    rnd = random.Random(seed)
    m = lambda v: sum(v) / len(v)
    ds = sorted(m([rnd.choice(xs) for _ in xs]) - m([rnd.choice(ys) for _ in ys]) for _ in range(n_boot))
    a = (1 - level) / 2
    return {"diff": round(m(xs) - m(ys), 4), "lo": round(ds[int(a * n_boot)], 4), "hi": round(ds[int((1 - a) * n_boot) - 1], 4),
            "n_x": len(xs), "n_y": len(ys), "p_better": round(sum(1 for d in ds if d > 0) / n_boot, 3)}
