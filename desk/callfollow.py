"""CALL FOLLOW-UP TRACKER (Jack Dec 10 9:04 AM CT: "are we following these coins that the callbot's sending? Are we
monitoring if these coins are sending, if we're missing, making changes and fixes? ... I want this all autonomous").

Every coin the call bot hands the AI trader (bought or not, asked or held back) is followed for 2 hours from its first
call: peak, low, end price, what happened to it on our side (the last gate it hit or the AI's answer and reason) and our
trade if we bought. At 2 h it logs one CALL_FOLLOW line with a verdict:
  big_miss   not bought, ran +100% or more off the call price
  miss       not bought, ran +50..100%
  sold_early bought, and after our last sell the coin went 2x the sell price or more
  bad_buy    bought and closed -15% or worse (rugs count)
  dodged     not bought and fell 50%+ (a good pass)
  unseen     never priced in the 2 h (coverage gap, not a grade)
  pass_ok / buy_ok otherwise
CALL_FOLLOW_DAY every 30 min tallies the CT day. The improvement loop reads these to pick the next fix.
"""
import collections
import json
import logging
import threading
import time

log = logging.getLogger("desk.callfollow")

FOLLOW_S = 7200
WATCH_EVENTS = ("AI_SHADOW_PATH", "AI_FRESH_WAIT", "AI_SKIP", "AI_WATCH", "AI_LOW_CONVICTION", "AI_OPEN", "AI_CLOSE",
                "AI_FRESH")


FEAT_KEYS = ("price_usd", "mcap", "liq_usd", "vol_5m", "vol_1h", "chg_5m", "chg_1h", "buys_5m", "sells_5m", "buys_1h",
             "sells_1h", "pair_age_min", "stage", "flow_buy_sol", "flow_sell_sol", "flow_n", "flow_buyers", "sm_n", "sm_q",
             "sm_out", "top1_pct", "top10_pct", "holders", "dex_paid", "p_runner_scan", "dev_launches", "pace_sol",
             "early10_hold", "early20_hold", "micro_share", "dup_share", "dev_sold_frac")


def _feat(tok, src):
    """Call-time facts kept with the follow record (call book): what the call bot knew when it made the call."""
    t, s = tok or {}, src or {}
    f = {k: t.get(k) for k in FEAT_KEYS if t.get(k) is not None}
    for k in ("call_score", "score_parts", "found_by", "lane", "tape", "brain_shadow"):
        if s.get(k) is not None:
            f[k] = s.get(k)
    f["called_ts"] = time.time()
    return f


def _ct_day(ts=None):
    try:
        from zoneinfo import ZoneInfo
        import datetime as dt
        return dt.datetime.fromtimestamp(ts or time.time(), ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
    except Exception:
        return time.strftime("%Y-%m-%d", time.gmtime(ts or time.time()))


class CallFollow:
    def __init__(self, db=None, follow_s=FOLLOW_S, max_open=1500):
        self.db = db
        self.follow_s = follow_s
        self.max_open = max_open
        self.lock = threading.RLock()
        self.recs = {}            # mint -> record
        self.day = {"day": _ct_day(), "n": 0, "verdicts": {}}
        self._saved = 0.0
        self._day_log = 0.0
        self._looked = {}         # mint -> last lookup time (rotate the lookups)
        self.called_t = {}        # mint -> first call time, kept 24 h (COVERAGE: did the call bot ever call a runner?)
        self.labels = collections.deque(maxlen=4000)   # resolved first-passage labels (see anchor())
        self.exit_reviews = collections.deque(maxlen=50)   # our sells whose 30-min after-exit path is complete (EXIT BOOK)
        if db is not None:
            try:
                st = db.get_meta("call_follow") or {}
                self.recs = dict(st.get("recs") or {})
                self.labels.extend(st.get("labels") or [])
                if (st.get("day") or {}).get("day") == _ct_day():
                    self.day = st["day"]
            except Exception:
                log.exception("call follow load failed")

    # ------------------------------------------------------------------ intake
    def called(self, tok, src=None, now=None):
        """A call reached the AI trader. Opens a 2 h follow window on first sight; later calls only count."""
        m = (tok or {}).get("mint")
        px = (tok or {}).get("price_usd")
        if not m or not px:
            return
        now = time.time() if now is None else now
        with self.lock:
            self.called_t.setdefault(m, now)
            if len(self.called_t) > 20000:
                cut = now - 86400
                self.called_t = {k: v for k, v in self.called_t.items() if v >= cut}
            r = self.recs.get(m)
            if r:
                r["calls"] = r.get("calls", 1) + 1
                return
            if len(self.recs) >= self.max_open:
                return
            self.recs[m] = {"mint": m, "symbol": tok.get("symbol"), "t0": now, "px0": px, "mcap0": tok.get("mcap"),
                            "stage": tok.get("stage"), "age0": tok.get("pair_age_min"),
                            "signal": (src or {}).get("signal"), "score": (src or {}).get("call_score"),
                            "feat": _feat(tok, src), "calls": 1, "hi": 0.0, "hi_min": 0.0, "lo": 0.0, "last": 0.0, "fates": {}, "fate": None,
                            "ai": None, "bought": False}

    # ------------------------------------------------------------------ first-passage labels
    LABEL_UP, LABEL_DN, LABEL_S = 20.0, -35.0, 1800.0
    LABEL_GAP_S = 300.0   # COVERAGE (ChatGPT P1, 04:31Z Dec 12): 'neither' needs no gap > 5 min, tail to the window end included

    def anchor(self, mint, px, kind=None, p_take=None, feats=None, now=None, src=None):
        """FIRST-PASSAGE TARGET (ChatGPT review on PR #8, 02:00Z Dec 12): p_take asks for P(+20% before -35% within 30 min)
        from the moment of the AI's answer. The label is taken from the coin's own price path after that moment, never
        from our position (an early sell no longer turns a later +20% into a 'miss'). take = +20 first, floor = -35 first
        (or a confirmed rug), neither = neither in 30 min with the price seen, unknown = not enough prices (excluded).
        Prices are sampled with the call follow (~every 1-2 min), so a spike between samples can be missed."""
        if not mint or not px:
            return
        now = time.time() if now is None else now
        with self.lock:
            r = self.recs.get(mint)
            if not r:
                return
            an = r.setdefault("anchors", [])
            if an and now - an[-1]["t"] < 60:
                return None   # one anchor per minute per coin (the caller logs anchor_t null = no label for this look)
            an.append({"t": now, "px": float(px), "src": src, "kind": kind, "p_take": p_take, "feats": feats or {}, "hi": 0.0,
                       "lo": 0.0, "n": 0, "last_px_t": now, "gap_max": 0.0})
            for a in an[:-31]:   # never drop silently (Grok 02:04Z): an anchor pushed out is counted as unknown
                if not a.get("label"):
                    self._resolve(mint, r, a, "unknown", now)
            del an[:-31]
            return now

    def _resolve(self, m, r, a, label, now):
        a["label"] = label
        row = {"mint": m, "symbol": r.get("symbol"), "t": a["t"], "kind": a.get("kind"), "p_take": a.get("p_take"),
               "feats": a.get("feats"), "label": label, "hi": a.get("hi"), "lo": a.get("lo"), "n": a.get("n"),
               "res_min": round((now - a["t"]) / 60, 1), "px0": a.get("px"), "src": a.get("src"),
               "gap_max_s": round(a.get("gap_max") or 0.0), "end_pct": a.get("last_pct"),
               "last_obs_min": round((float(a.get("last_px_t") or a["t"]) - a["t"]) / 60, 1),
               "tail_gap_s": a.get("tail_gap_s")}
        fe = row.get("feats") if isinstance(row.get("feats"), dict) else {}
        if fe.get("bf"):   # TRADE BRAIN (desk/tradebrain.py): the look's full facts go to brain_rows, not the meta deque
            from . import tradebrain
            tradebrain.store_row(self.db, row)
            row["feats"] = {k: v for k, v in fe.items() if k not in ("bf", "tb_pre", "tb_post")}
            row["tb"] = {k: fe.get(k) for k in ("tb_pre", "tb_post") if fe.get(k)}
            a["feats"] = row["feats"]
        self.labels.append(row)
        log.info("CALL_LABEL %s", json.dumps(row, default=str))

    def _end_label(self, a, now):
        """No barrier yet. A full 30-min window SEEN all the way (3+ prices, no gap > LABEL_GAP_S, the tail from the last
        price to the window end included) = neither; a cut-short or poorly covered window = unknown (ChatGPT P1 04:31Z:
        3 early quotes then 27 min unseen used to say 'neither'). A coin whose price vanished INSIDE the window after
        falling 20%+ (pool pulled / dead, not just a missed lookup) = floor. Nothing after t0+30 min can set a label."""
        end = a["t"] + self.LABEL_S
        gone = a.get("gone_since")
        if gone and gone <= end and now - gone >= 300 and float(a.get("last_pct") or 0) <= -20:
            return "floor"
        tail = max(0.0, min(now, end) - float(a.get("last_px_t") or a["t"]))
        a["tail_gap_s"] = round(tail)
        a["gap_max"] = max(float(a.get("gap_max") or 0.0), tail)
        if now - a["t"] >= self.LABEL_S and a.get("n", 0) >= 3 and a["gap_max"] <= self.LABEL_GAP_S:
            return "neither"
        return "unknown"

    def _label_tick(self, m, r, px, now):
        """Only the coin's own price path decides a label. Our heuristic close flags (AI_CLOSE rug=True from a
        'safety: rug...' exit) never do (ChatGPT P1 04:31Z): a label must not depend on how we exited."""
        for a in r.get("anchors") or []:
            if a.get("label"):
                continue
            end = a["t"] + self.LABEL_S
            if px is None:
                if now <= end:
                    a.setdefault("gone_since", now)
                g = a.get("gone_since")
                if now - a["t"] > self.LABEL_S or (g and now - g >= 300 and float(a.get("last_pct") or 0) <= -20):
                    self._resolve(m, r, a, self._end_label(a, now), now)
                continue
            if now - a["t"] > self.LABEL_S:
                self._resolve(m, r, a, self._end_label(a, now), now)
                continue
            a.pop("gone_since", None)
            a["gap_max"] = max(float(a.get("gap_max") or 0.0), now - float(a.get("last_px_t") or a["t"]))
            a["last_px_t"] = now
            pct = (px / a["px"] - 1) * 100
            a["n"] = a.get("n", 0) + 1
            a["last_pct"] = round(pct, 1)
            a["hi"], a["lo"] = round(max(a.get("hi", 0.0), pct), 1), round(min(a.get("lo", 0.0), pct), 1)
            if pct >= self.LABEL_UP:
                self._resolve(m, r, a, "take", now)
            elif pct <= self.LABEL_DN:
                self._resolve(m, r, a, "floor", now)

    def fate(self, mint, why):
        """The gate that held a call back (AITrader._nope while handling that coin)."""
        if not mint or not why:
            return
        with self.lock:
            r = self.recs.get(mint)
            if r:
                r["fate"] = why
                r["fates"][why] = r["fates"].get(why, 0) + 1

    def event(self, name, d):
        """An AI_* decision line for a followed coin: keep the AI's last answer and our trade."""
        m = (d or {}).get("mint")
        with self.lock:
            r = self.recs.get(m)
            if not r:
                return
            r["fates"][name] = r["fates"].get(name, 0) + 1
            r["fate"] = name
            if d.get("meme_score") is not None:   # MEME READ (#384): first and best AI meme read per call, graded vs runners
                r.setdefault("meme_first", d.get("meme_score"))
                r["meme_max"] = max(int(d.get("meme_score") or 0), int(r.get("meme_max") or 0))
            if name in ("AI_SKIP", "AI_WATCH", "AI_LOW_CONVICTION"):
                r["ai"] = {"action": name[3:].lower(), "value": d.get("value"), "story": d.get("story_score"),
                           "meme": d.get("meme_score"),
                           "why": str(d.get("reason") or d.get("watch_for") or d.get("why") or "")[:200]}
            elif name == "AI_OPEN":
                r["bought"] = True
                r["ai"] = {"action": "buy", "value": d.get("value"), "meme": d.get("meme_score"), "why": str(d.get("why") or "")[:200],
                           "setup": str(d.get("setup") or "")[:120]}
            if name in ("AI_SKIP", "AI_WATCH", "AI_LOW_CONVICTION", "AI_OPEN") and r.get("ai") and not r.get("ai_first"):
                # FROZEN FIRST ANSWER (ChatGPT 05:34Z / trade brain): `ai` is overwritten by later answers, so the first one
                # is kept with its own time; a model may use it only from ai_first.t on
                r["ai_first"] = dict(r["ai"], t=round(time.time(), 1), since_call_s=round(time.time() - float(r.get("t0") or time.time()), 1))
            elif name == "AI_CLOSE":
                r["exit_px"] = d.get("exit_px") or r.get("exit_px")
                # HOLD LONGER? (Jack Dec 10 6:20 PM CT "Are we not holding long enough?"): after every sell, the coin's
                # price vs our exit at 5/15/30 min and the best/worst by then -> CALL_FOLLOW after_exit
                r["exit_t"], r["after_exit"], r["ax_hi"], r["ax_lo"] = time.time(), {}, None, None
                r["exit_id"] = d.get("id")
                for k_ in ("xb_hi", "xb_lo", "xb_n", "xb_first_s", "xb_last_s", "xb_at", "xb_done"):
                    r.pop(k_, None)   # a re-buy's sell gets its own window
                if d.get("pnl_pct") is not None:
                    r["pnl_pct"] = -99.0 if d.get("rug") else d.get("pnl_pct")
                # no label from our own close: a heuristic rug exit is not the coin's path (ChatGPT P1 04:31Z Dec 12)
                r["exit_why"] = str(d.get("exit_reason") or "")[:120]

    # ------------------------------------------------------------------ prices
    def tick(self, toks, lookup=None, now=None, max_lookup=60):
        now = time.time() if now is None else now
        toks = toks or {}
        with self.lock:
            live = [m for m, r in self.recs.items() if now - r["t0"] < self.follow_s]
        miss = [m for m in live if m not in toks]
        if miss and lookup is not None:
            with self.lock:   # coins with an open first-passage label get priced first (Grok 02:04Z)
                hot = {m for m in miss if any(not a.get("label") for a in (self.recs.get(m) or {}).get("anchors") or [])}
            miss.sort(key=lambda m: (m not in hot, self._looked.get(m, 0)))
            ask = [m for m in miss if now - self._looked.get(m, -1e12) >= 110][:max_lookup]
            if ask:
                for m in ask:
                    self._looked[m] = now
                try:
                    toks = dict(toks)
                    toks.update(lookup(ask) or {})
                except Exception:
                    pass
        with self.lock:
            for m in live:
                r = self.recs.get(m)
                px = (toks.get(m) or {}).get("price_usd")
                if r and r.get("anchors"):
                    self._label_tick(m, r, px or None, now)
                if not r or not px:
                    continue
                pct = (px / r["px0"] - 1) * 100
                if pct > r["hi"]:
                    r["hi"], r["hi_min"] = round(pct, 1), round((now - r["t0"]) / 60, 1)
                    r["hi_mcap"] = (toks.get(m) or {}).get("mcap")
                r["lo"] = round(min(r["lo"], pct), 1)
                r["last"], r["last_t"] = round(pct, 1), now
                r["n_px"] = r.get("n_px", 0) + 1
                if r.get("exit_px"):
                    xp = (px / float(r["exit_px"]) - 1) * 100
                    r["after_exit_hi"] = round(max(r.get("after_exit_hi", -100.0), xp), 1)
                    if r.get("exit_t") is not None:
                        r["ax_hi"] = round(xp if r.get("ax_hi") is None else max(r["ax_hi"], xp), 1)
                        r["ax_lo"] = round(xp if r.get("ax_lo") is None else min(r["ax_lo"], xp), 1)
                        ax = r.setdefault("after_exit", {})
                        for w in (5, 15, 30):
                            if str(w) not in ax and now - float(r["exit_t"]) >= w * 60:
                                ax[str(w)] = {"at": round(xp, 1), "hi": r["ax_hi"], "lo": r["ax_lo"]}
                    if r.get("exit_t") is not None and r.get("bought"):
                        self._exit_window(m, r, xp, now)
        self._log_day(now)
        self._persist(now)

    XB_WIN_S, XB_MIN_N, XB_FIRST_S, XB_LAST_S = 1800, 4, 300, 1200

    def _exit_window(self, m, r, xp, now):
        """EXIT BOOK window (Jack Dec 12 9:07 AM CT "please learn from bad exits"; ChatGPT P1 7654452560): only prices seen
        within exit_t..exit_t+30 min count; the review is emitted once the window has passed and only with coverage (4+
        prices, one in the first 5 min, one after minute 20). Otherwise nothing is booked and no lesson is written."""
        dt = now - float(r["exit_t"])
        if dt <= self.XB_WIN_S:
            r["xb_hi"] = round(xp if r.get("xb_hi") is None else max(r["xb_hi"], xp), 1)
            r["xb_lo"] = round(xp if r.get("xb_lo") is None else min(r["xb_lo"], xp), 1)
            r["xb_n"] = int(r.get("xb_n") or 0) + 1
            r["xb_first_s"] = round(dt if r.get("xb_first_s") is None else min(r["xb_first_s"], dt), 1)
            r["xb_last_s"], r["xb_at"] = round(dt, 1), round(xp, 1)
            return
        if r.get("xb_done"):
            return
        r["xb_done"] = True
        ok = (int(r.get("xb_n") or 0) >= self.XB_MIN_N and r.get("xb_first_s") is not None
              and r["xb_first_s"] <= self.XB_FIRST_S and float(r.get("xb_last_s") or 0) >= self.XB_LAST_S)
        if ok:
            self.exit_reviews.append({"mint": m, "id": r.get("exit_id"), "symbol": r.get("symbol"), "t": now,
                                      "exit_t": r["exit_t"], "pnl_pct": r.get("pnl_pct"), "exit_why": r.get("exit_why"),
                                      "hi": r["xb_hi"], "lo": r["xb_lo"], "at30": r["xb_at"], "n": r["xb_n"],
                                      "first_s": r["xb_first_s"], "last_s": r["xb_last_s"]})

    # ------------------------------------------------------------------ verdicts
    @staticmethod
    def verdict(r):
        if r.get("bought"):
            if r.get("pnl_pct") is not None and float(r["pnl_pct"]) <= -15:
                return "bad_buy"
            if r.get("after_exit_hi") is not None and r["after_exit_hi"] >= 100:
                return "sold_early"
            return "buy_ok"
        if not r.get("n_px") and r.get("last_t") is None:
            return "unseen"      # never priced in 2 h: not a pass we can grade (Grok #8 15:10Z)
        if r["hi"] >= 100:
            return "big_miss"
        if r["hi"] >= 50:
            return "miss"
        if r["lo"] <= -50 or (r.get("last") is not None and r["last"] <= -50):
            return "dodged"
        return "pass_ok"

    def finish(self, closed=None, now=None):
        """Logs CALL_FOLLOW for every record past its 2 h window. closed = the AI trader's closed trades (for pnl)."""
        now = time.time() if now is None else now
        by_mint = {}
        for c in (closed or [])[-400:]:
            by_mint[c.get("mint")] = c
        out = []
        with self.lock:
            due = [m for m, r in self.recs.items() if now - r["t0"] >= self.follow_s]
            for m in due:
                r = self.recs.pop(m)
                self._looked.pop(m, None)
                for a in r.get("anchors") or []:
                    if not a.get("label"):
                        self._resolve(m, r, a, self._end_label(a, now), now)   # a cut-short window -> unknown, never neither
                c = by_mint.get(m)
                if c and r.get("bought"):
                    if r.get("pnl_pct") is None:
                        r["pnl_pct"] = c.get("pnl_pct")
                    if c.get("rug"):
                        r["pnl_pct"] = -99.0
                v = self.verdict(r)
                g = {"symbol": r["symbol"], "mint": m, "verdict": v, "signal": r.get("signal"), "score": r.get("score"),
                     "stage": r.get("stage"), "age0": r.get("age0"), "mcap0": r.get("mcap0"), "peak_pct": r["hi"],
                     "peak_min": r["hi_min"], "peak_mcap": r.get("hi_mcap"), "low_pct": r["lo"],
                     "end_pct": r["last"] if r.get("last_t") else None, "calls": r.get("calls"), "n_px": r.get("n_px", 0), "fate": r.get("fate"),
                     "fates": r.get("fates"), "ai": r.get("ai"), "ai_first": r.get("ai_first"), "meme_first": r.get("meme_first"), "meme_max": r.get("meme_max"), "bought": r.get("bought"), "pnl_pct": r.get("pnl_pct"),
                     "after_exit_hi": r.get("after_exit_hi"), "after_exit": r.get("after_exit"), "exit_why": r.get("exit_why")}
                try:   # X SOURCE LEDGER (desk/xsources.py): who posted this coin on X, and when vs the call
                    from . import xread
                    xs = xread.sources_for(m, r["t0"])
                    if xs:
                        g["x_src"] = xs
                except Exception:
                    pass
                if self.day.get("day") != _ct_day(now):
                    self.day = {"day": _ct_day(now), "n": 0, "verdicts": {}}
                self.day["n"] += 1
                self.day["verdicts"][v] = self.day["verdicts"].get(v, 0) + 1
                if v in ("big_miss", "sold_early", "bad_buy", "miss"):
                    ex = self.day.setdefault("examples", {}).setdefault(v, [])
                    ex.append({"symbol": r["symbol"], "peak": r["hi"], "fate": r.get("fate"), "pnl": r.get("pnl_pct")})
                    del ex[:-8]
                out.append(g)
                log.info("CALL_FOLLOW %s", json.dumps(g, default=str))
                self._book(dict(g, t0=r.get("t0"), hi_mcap=r.get("hi_mcap"), feat=r.get("feat")), now)
        if out:
            # SAVE AT ONCE (research loop 05:16Z Dec 12: doge64 logged 3x, ELON 2x around deploys): a finished record left
            # in the saved state up to 60 s comes back on restart and is logged, booked and labelled again
            self._saved = 0.0
            self._persist(now)
        return out

    def _book(self, row, now):
        """CALL BOOK: the finished call with its call-time features, stored for the call-score fit (/api/export call_book)."""
        if self.db is None:
            return
        try:
            self.db.insert("call_book", {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "mint": row.get("mint"),
                                         "symbol": row.get("symbol"), "verdict": row.get("verdict"),
                                         "data": json.dumps(row, default=str)})
        except Exception:
            log.exception("call book insert failed")

    def _log_day(self, now):
        if now - self._day_log < 1800:
            return
        self._day_log = now
        with self.lock:
            d = dict(self.day, following=len(self.recs))
        log.info("CALL_FOLLOW_DAY %s", json.dumps(d, default=str))
        if self.db is not None and now - getattr(self, "_srcb_log", 0.0) >= 3 * 3600:
            self._srcb_log = now
            try:
                from . import sourceboard
                sourceboard.log_board(self.db, now=now)
            except Exception:
                log.exception("source board failed")
        if self.db is not None and now - getattr(self, "_xsrc_log", 0.0) >= 6 * 3600:
            self._xsrc_log = now
            try:
                from . import xsources
                xsources.log_board(self.db, now=now)
            except Exception:
                log.exception("x source board failed")

    def _persist(self, now):
        if self.db is None or now - self._saved < 60:
            return
        self._saved = now
        try:
            with self.lock:
                st = {"recs": dict(self.recs), "day": dict(self.day), "labels": list(self.labels)}
            self.db.set_meta("call_follow", st)
        except Exception:
            log.exception("call follow save failed")


class EventTap(logging.Handler):
    """Feeds AI_* decision lines (already logged by desk.aitrader) into the tracker, so every exit/skip path is seen
    without threading the tracker through each one."""

    def __init__(self, follow):
        super().__init__(level=logging.INFO)
        self.follow = follow

    def emit(self, record):
        try:
            msg = record.getMessage()
            head, _, body = msg.partition(" ")
            if head not in WATCH_EVENTS or not body.startswith("{"):
                return
            self.follow.event(head, json.loads(body))
        except Exception:
            pass
