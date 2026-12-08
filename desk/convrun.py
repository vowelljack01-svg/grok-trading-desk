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

PLAN BY TIER (cutoffs = quantiles of the model's own training predictions; tuned on the older half of the history):
  top    (>= 80th pct): HOLD - sell a third at +15% (covers costs), let the rest run to +75%; -15% stop; 120 min; the
                         5-minute no-follow-through / volume-fade / sell-spike scalper exits are off. Size 15% of equity x
                         top_size_mult (1.0 until >= 20 live top-tier trades average > +2%, then +0.25 per learner run up to
                         1.34 = 20%), x market heat x rolling-edge brake, capped at 20% of equity, 3% of mcap and liquidity.
  middle (70-80th pct): the current scalp plan (+10% sell-all where the playbook has it) at 1% of equity ($5 minimum).
  bottom (< 70th pct):  skip.
Replay (held-out last 40% of scans, brain candidates, one entry per coin per 45 min, targets filled AT the target, gapped
stops at the observed price, 5% round-trip costs): current scalp n=165, -9.17%/trade (-$0.46 at $5) -> conviction plan
n=123, -6.20%/trade (-$0.31); better in both halves of the held-out window (-11.31 -> -9.68, -6.41 -> -2.62).

LIVING LOOP: refit on every learner run (every 30 closes) and at boot if the saved model is > 2 h old; each decision
carries p_runner + tier (trades, brain_obs, shadow lab); live calibration from closed trades; revert watch kind
"convrun_live" (next 30 trades >= 3 pts/trade worse -> back to the current plan)."""
import collections, json, logging, math, threading, time

from . import clock

log = logging.getLogger("desk.convrun")

DEFAULTS = {"enabled": True, "live": True, "run_pct": 30.0, "stop_pct": 12.0, "horizon_min": 60, "gap_min": 3,
            "window_h": 24, "max_rows": 10000, "min_rows": 1500, "l2": 10.0, "skip_q": 0.70, "top_q": 0.80,
            "min_auc": 0.65, "refit_age_h": 2.0, "top_size_mult_max": 1.34,
            # tier sizing (owner, Dec 7, $500 wallet): middle tier 1% of equity (= the $5 minimum), top tier 15% of equity
            # x top_size_mult (1.0 -> 1.34 as live top-tier trades prove out = 15% -> 20%, $75 -> $100), both x market heat
            # x rolling-edge brake (floor 0.8x), never above top_max_pct_equity or any hard RISK cap (3% of mcap, liquidity...)
            "scalp_pct_equity": 1.0, "top_pct_equity": 15.0, "top_max_pct_equity": 20.0,
            "plan": {"stop_pct": 15.0, "partial_tp_pct": 15.0, "partial_frac": 0.33, "runner_tp_pct": 75.0,
                     "time_stop_minutes": 120, "activation_pct": 500.0, "trail_pct": 25.0}}

NARR_KEYS = ("animal", "ai", "celebrity", "political", "crypto_meta", "meme_culture", "tech_brand")
FEATS = ["grad", "chg5", "chg1h", "bsp5", "bsp1h", "lv5", "lv1h", "vacc", "age", "lmcap", "liqr", "dd_hi", "up_lo", "chg6m",
         "dbsp", "act5", "nhist"] + ["n_" + k for k in NARR_KEYS]


def _l1p(x):
    try:
        return math.log1p(max(float(x or 0), 0.0))
    except (TypeError, ValueError):
        return 0.0


def features(r, h):
    """r: scan row / token (price, mcap, liq, vol_5m, vol_1h, chg_5m, chg_1h, buys/sells 5m+1h, pair_age_min, stage, symbol).
    h: history dict from History.ctx (dd_from_hi, up_from_lo, chg_6m, bsp_prev, n_hist)."""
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


def ctx_from(hist, t, px):
    """hist: list of (t, price, b5, s5) strictly before t (any order-preserving iterable)."""
    hh = [x for x in hist if t - x[0] <= 3600]
    hi = max([x[1] for x in hh] + [px])
    lo = min([x[1] for x in hh] + [px])
    prev = [x for x in hh if t - x[0] <= 360]
    return {"dd_from_hi": (px / hi - 1) * 100, "up_from_lo": (px / lo - 1) * 100, "n_hist": len(hh),
            "chg_6m": (px / prev[0][1] - 1) * 100 if prev else 0.0,
            "bsp_prev": math.log(((prev[0][2] or 0) + 1) / ((prev[0][3] or 0) + 1)) if prev else 0.0}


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
            d.append((now, t["price_usd"], t.get("buys_5m"), t.get("sells_5m")))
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
    """rows: dicts with ts (iso) / t (epoch), mint, price, ... sorted or not. Returns time-sorted [(t, x, y, mfe)]."""
    by = collections.defaultdict(list)
    for r in rows:
        if not r.get("price"):
            continue
        if "t" not in r:
            r["t"] = clock.parse(r["ts"]).timestamp()
        by[r["mint"]].append(r)
    out = []
    H = cfg["horizon_min"] * 60
    for m, rs in by.items():
        rs.sort(key=lambda r: r["t"])
        last = -1e18
        hist = []
        j0 = 0
        for i, r in enumerate(rs):
            if i:
                p_ = rs[i - 1]
                hist.append((p_["t"], p_["price"], p_.get("buys_5m"), p_.get("sells_5m")))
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
            y, mfe = label(fwd, cfg["run_pct"], cfg["stop_pct"], cfg["horizon_min"])
            out.append((r["t"], features(r, ctx_from(hist[j0:], r["t"], e)), y, mfe))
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
        ov = self.state.get("live_override")
        return bool(self.cfg["live"] if ov is None else ov) and self.model is not None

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
                "sells_5m", "buys_1h", "sells_1h", "pair_age_min")
        q = f"SELECT {', '.join(cols)} FROM snapshots WHERE ts >= ? ORDER BY id ASC"
        return [dict(r) for r in self.db.query(q, (since,))]

    def retrain(self, rows=None):
        """Build the dataset from the scan history, validate time-ordered, adopt if good. Returns the report."""
        with self.lock:
            t0 = time.time()
            data = build_dataset(rows if rows is not None else self._rows(), self.cfg)
            if len(data) > self.cfg["max_rows"]:   # keep time order, thin evenly
                step = len(data) / self.cfg["max_rows"]
                data = [data[int(i * step)] for i in range(self.cfg["max_rows"])]
            rep = {"ts": clock.iso(), "rows": len(data), "coins": None, "adopted": False}
            if len(data) < self.cfg["min_rows"]:
                rep["why"] = f"only {len(data)} labelled entries (< {self.cfg['min_rows']})"
                self.state["last_report"] = rep
                self._save()
                return rep
            cut = int(len(data) * 0.7)
            X = [d[1] for d in data]
            y = [d[2] for d in data]
            mfe = [d[3] for d in data]
            m_val = fit_logit(X[:cut], y[:cut], self.cfg["l2"])
            pv = [predict(m_val, x) for x in X[cut:]]
            a = auc(pv, y[cut:])
            dec = deciles(pv, y[cut:], mfe[cut:])
            base = sum(y[cut:]) / max(1, len(y) - cut)
            top = dec[-1]["actual"] if dec else 0
            rep.update(heldout_n=len(pv), heldout_auc=round(a, 3) if a is not None else None, heldout_runner_rate=round(base, 3),
                       top_decile_runner_rate=top, calibration=dec, train_runner_rate=round(sum(y[:cut]) / cut, 3))
            ok = a is not None and a >= self.cfg["min_auc"] and base > 0 and top >= 2 * base
            if ok:
                m = fit_logit(X, y, self.cfg["l2"])
                p_all = [predict(m, x) for x in X]
                m.update(skip_thr=quantile(p_all, self.cfg["skip_q"]), top_thr=quantile(p_all, self.cfg["top_q"]),
                         trained_at=clock.iso(), rows=len(data), heldout_auc=rep["heldout_auc"], feats=FEATS,
                         version=int((self.model or {}).get("version", 0)) + 1)
                self.state["model"] = m
                rep["adopted"] = True
                rep["thresholds"] = {"skip_below": round(m["skip_thr"], 4), "top_from": round(m["top_thr"], 4)}
            else:
                rep["why"] = "held-out check failed: kept the previous model"
            rep["seconds"] = round(time.time() - t0, 1)
            self.state["last_report"] = rep
            self.state["reports"] = (self.state.get("reports") or [])[-9:] + [{k: rep.get(k) for k in (
                "ts", "rows", "heldout_auc", "top_decile_runner_rate", "heldout_runner_rate", "adopted")}]
            self._save()
            log.info("convrun refit: %s entries, held-out AUC %s, top decile %s vs %s runners, adopted %s (%.0fs)",
                     rep["rows"], rep.get("heldout_auc"), rep.get("top_decile_runner_rate"), rep.get("heldout_runner_rate"),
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
        if age_h > self.cfg["refit_age_h"]:
            self.retrain_async()
        self.ensure_watch()
        return self

    def ensure_watch(self):
        learner = getattr(self.desk, "learner", None)
        if learner is None or not self.cfg["live"] or self.state.get("live_override") is False or self.state.get("watch_registered"):
            return
        trades = learner.closed_pump()
        base = sum(t["pnl_pct"] for t in trades[-30:]) / len(trades[-30:]) if trades else 0.0
        learner._pending("convrun_live", "conviction_plan", False, True, len(trades), base)
        learner._decide("convrun_live", "adopt", "conviction plan live: P(runner) tiers - top holds (1/3 at +15%, rest to "
                        "+75%), middle scalps, bottom skipped (held-out replay -9.17% -> -6.20%/trade)", {"key": "conviction_plan"})
        self.state["watch_registered"] = clock.iso()
        self._save()
        try:
            self.desk.tuner._save()
        except Exception:
            pass

    # ---------------------------------------------------------------- live scoring
    def on_scan(self, toks):
        self.hist.add(toks)

    def score(self, tok):
        m = self.model
        if not m or not tok.get("price_usd"):
            return None, None
        p = predict(m, features(tok, self.hist.ctx(tok["mint"], tok["price_usd"])))
        tier = "top" if p >= m["top_thr"] else ("mid" if p >= m["skip_thr"] else "skip")
        return round(p, 4), tier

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

    def entry_block(self, d):
        if self.live and d.get("conv_tier") == "skip":
            return (f"conviction: P(runner) {d.get('p_runner', 0):.1%} is below the skip cutoff "
                    f"{self.model['skip_thr']:.1%} (bottom {self.cfg['skip_q']:.0%})")
        return None

    def size_mult(self, d):
        if self.live and d.get("conv_tier") == "top":
            return max(1.0, min(float(self.state.get("top_size_mult", 1.0)), self.cfg["top_size_mult_max"]))
        return 1.0

    def tier_size(self, d, equity, caps, regime_mult=1.0, edge_mult=1.0, min_usd=5.0):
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
            target = equity * self.cfg["top_pct_equity"] / 100 * self.size_mult(d) * float(regime_mult or 1.0) * float(edge_mult or 1.0)
        else:
            if "per_coin_cap" in (caps or {}):
                hard["per_coin_cap"] = caps["per_coin_cap"]
            target = equity * self.cfg["scalp_pct_equity"] / 100 * float(regime_mult or 1.0) * float(edge_mult or 1.0)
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
                    "sell_spike_ratio": None, "vol_fade_frac": None}
        return dict(base_plan or {})

    def trade_fields(self, trade, d):
        d = d or {}
        out = {"p_runner": d.get("p_runner"), "conv_tier": d.get("conv_tier")}
        if self.live and d.get("conv_tier") == "top":
            p, px = self.cfg["plan"], trade["entry_ref"]
            out.update(stop=px * (1 - p["stop_pct"] / 100), activation_price=px * (1 + p["activation_pct"] / 100),
                       trail_pct=p["trail_pct"], time_stop_minutes=p["time_stop_minutes"], partial_tp_pct=p["partial_tp_pct"],
                       partial_frac=p["partial_frac"], runner_tp_pct=p["runner_tp_pct"], no_green_minutes=None,
                       sell_spike_ratio=None, vol_fade_frac=None, exit_variant="conviction_runner", trade_style="hold")
        return out

    # ---------------------------------------------------------------- learning on live outcomes
    def live_calibration(self):
        rows = [dict(r) for r in self.db.query("SELECT p_runner, conv_tier, mfe_pct, pnl_pct, pnl_usd FROM trades "
                                               "WHERE status='closed' AND p_runner IS NOT NULL")]
        tiers = {}
        for r in rows:
            t = tiers.setdefault(r["conv_tier"] or "?", {"n": 0, "runners": 0, "wins": 0, "pct": 0.0, "usd": 0.0, "pred": 0.0})
            t["n"] += 1
            t["runners"] += 1 if (r["mfe_pct"] or 0) >= self.cfg["run_pct"] else 0
            t["wins"] += 1 if (r["pnl_pct"] or 0) > 0 else 0
            t["pct"] += r["pnl_pct"] or 0
            t["usd"] += r["pnl_usd"] or 0
            t["pred"] += r["p_runner"] or 0
        return {k: {"n": v["n"], "pred_runner": round(v["pred"] / v["n"], 3), "actual_runner": round(v["runners"] / v["n"], 3),
                    "win_rate": round(100 * v["wins"] / v["n"], 1), "avg_pct": round(v["pct"] / v["n"], 2),
                    "usd_per_trade": round(v["usd"] / v["n"], 3)} for k, v in tiers.items()}

    def learn(self):
        """Learner hook (every 30 closes): refit on new scans (traded + skipped coins) and tune the top-tier size multiplier."""
        out = []
        self.retrain_async()
        lab = getattr(self.desk, "lab", None)
        if not self.live and self.model is not None and self.state.get("live_override") is False and lab is not None:
            try:   # reverted earlier: switch back on when the shadow lab shows the conviction plan beating the current plan
                if "conviction_plan" in lab.report()["promotable"]:
                    self.state["live_override"], self.state["watch_registered"] = None, None
                    self._save()
                    self.ensure_watch()
                    out.append(("convrun_live", "conviction plan re-promoted from the shadow lab (beat the current plan "
                                                "on $/candidate overall and in the newer half)"))
            except Exception as e:
                log.warning("convrun promotion check failed: %s", e)
        cal = self.live_calibration().get("top") or {}
        cur = float(self.state.get("top_size_mult", 1.0))
        if cal.get("n", 0) >= 20:
            want = min(self.cfg["top_size_mult_max"], cur + 0.25) if cal["avg_pct"] > 2.0 else (1.0 if cal["avg_pct"] < 0 else cur)
            if want != cur:
                self.state["top_size_mult"] = want
                self._save()
                out.append(("convrun_size", f"top-tier size x{cur:.2f} -> x{want:.2f} ({cal['n']} live top-tier trades, "
                                            f"{cal['avg_pct']:+.1f}%/trade)"))
        return out

    # ---------------------------------------------------------------- reporting
    def summary(self):
        m = self.model or {}
        rep = self.state.get("last_report") or {}
        out = {"live": self.live, "target": f"P(+{self.cfg['run_pct']:.0f}% before -{self.cfg['stop_pct']:.0f}%) within "
                                            f"{self.cfg['horizon_min']} min",
               "model": {k: m.get(k) for k in ("version", "trained_at", "rows", "heldout_auc")} if m else None,
               "thresholds": {"skip_below": round(m["skip_thr"], 4), "top_from": round(m["top_thr"], 4)} if m else None,
               "top_plan": self.cfg["plan"], "top_size_mult": self.state.get("top_size_mult", 1.0),
               "sizing": {"skip": 0, "mid_pct_equity": self.cfg["scalp_pct_equity"],
                          "top_pct_equity": round(self.cfg["top_pct_equity"] * self.size_mult({"conv_tier": "top"}), 2),
                          "top_max_pct_equity": self.cfg["top_max_pct_equity"],
                          "times": "market heat x rolling-edge brake (0.8-1.5x); minimum $5",
                          "rule": "caps always apply (3% of mcap, liquidity, cash, exposure); skip if they force < minimum"},
               "last_refit": {k: rep.get(k) for k in ("ts", "rows", "heldout_n", "heldout_auc", "heldout_runner_rate",
                                                      "top_decile_runner_rate", "adopted", "why", "seconds")},
               "heldout_calibration": rep.get("calibration"), "refits": self.state.get("reports"), "busy": self._busy}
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
        return (f"Conviction = P(runner): v{m.get('version')} on {m.get('rows')} entries, held-out AUC {m.get('heldout_auc')}, "
                f"top decile {rep.get('top_decile_runner_rate')} vs {rep.get('heldout_runner_rate')} runners; "
                f"{'LIVE' if self.live else 'shadow'}; top tier live {top.get('n', 0)} trades "
                f"{top.get('avg_pct', 0):+.1f}%/trade")
