"""Long-running desk: scan loop (~45s), mark loop (~4s), equity snapshots, and the dashboard server."""
import collections, datetime, json, logging, os, re, sys, threading, time
from . import clock, config, copycat, data, strategy
from .agents import Analyst, Candidate, Executor, Risk, Scout, Skeptic
from .alerts import Alerts
from .book import Book
from .db import DB
from .logger import AuditLog

log = logging.getLogger("desk")


def plain_verdict(row):
    v, r = row["verdict"], row["reasons"]
    first = r[0] if r else ""
    return {"candidate": "Looks good - sent to the desk", "holding": "Holding it now", "cooldown": "Cooling down (traded recently)",
            "waiting": f"Waiting: {first}", "skip": f"Skip: {first}", "watch only": "Watching only (still on bonding curve)"}.get(v, v)


class Desk:
    def __init__(self, cfg=None, db=None, md=None, alerts=None, feed=None):
        self.cfg = cfg or config.load()
        self.db = db or DB()
        self.md = md or data
        self.audit = AuditLog(self.db)
        self.alerts = alerts or Alerts()
        self.feed = feed
        self.cycle_no = int(self.db.get_meta("cycle_no", 0))
        self.book = Book(self.cfg, self.db, self.audit, self.alerts)
        self.scout, self.analyst, self.skeptic = Scout(self), Analyst(self), Skeptic(self)
        self.risk, self.executor = Risk(self), Executor(self)
        self.watch, self.last_scan, self.scan_errors, self.universe_stats = [], None, [], {}
        self.last_mark_ok, self.candle_lows = None, {}
        self.started_at = clock.iso()
        self.is_leader = False
        self.stop_event = threading.Event()
        from .tuner import Tuner
        from .rounds import Rounds
        self.rounds = Rounds(self, self.cfg)
        self.tuner = Tuner(self, self.cfg)
        self.tuner_notify = None
        from .paths import PathRecorder
        self.paths = PathRecorder(self.db, self.cfg)
        from .brain import Brain
        self.brain = Brain(self, self.cfg)
        from .conviction import Conviction
        self.conviction = Conviction(self, self.cfg)
        from .shadow import ShadowTracker
        self.shadow = ShadowTracker(self, self.cfg)
        from .learner import Learner
        self.learner = Learner(self, self.cfg)
        # consistency upgrades (Dec 7): market heat sizing/pause, rolling-edge sizing, shadow lab of rule variants
        from .regime import Regime
        from .edge import EdgeSizer
        from .shadowlab import ShadowLab
        self.regime = Regime(self, self.cfg)
        self.edge = EdgeSizer(self, self.cfg)
        self.lab = ShadowLab(self, self.cfg)
        from .aitrader import AITrader
        self.aitrader = AITrader(self, self.cfg)   # AI trader: Haiku's own $500 paper wallet (Jack Dec 9 10:31 AM CT)
        from .r5 import R5
        self._mark_toks = {}   # last DexScreener quote per open trade (hold checks between marks)
        self.r5 = R5(self, self.cfg)
        from .postexit import PostExit
        self.postexit = PostExit(self, self.cfg)   # 'sold too early' watch: 30 min after every exit
        if os.environ.get("HOLD_CHECK", "1") != "0" and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                from . import holdcheck
                holdcheck.start_once(self, self.cfg)   # one-time "would holding have turned green?" backfill (Jack, Dec 9)
                holdcheck.start_entry_study_once(self)   # one-time entries/exits study on safe-state coins (Jack, Dec 9)
                from . import coinstudy
                coinstudy.start_once(self)   # one-time "why coins ran" study over all scanned coins (Jack, Dec 9)
                coinstudy.start_x_once(self)   # + early X authors per coin once the twitterapi.io key is set
                from . import prerun
                prerun.start_once(self)   # one-time "what did coins look like BEFORE a 300% run" study (Jack, Dec 10)
                prerun.start_x_once(self)   # + early X authors on young curve coins vs outcome (Jack 6:34 AM CT Dec 10)
                from . import profilefit
                profilefit.start_once(self)   # Jack's own profile replayed in $ ($5-20k, -40%, DCA, partial take; Jack Dec 11 8:13 PM CT)
                from . import callbrain
                callbrain.start(self, (self.cfg.get("call_bot") or {}).get("brain"))   # self-learning call brain (Jack Dec 11 6:35 PM CT)
                from . import tradebrain
                tradebrain.start(self, self.cfg.get("trade_brain"))   # the AI trader's learned brain (Jack Dec 12 9:20 PM CT)
                from . import callfit
                callfit.start_once(self)   # one-time call-score fit on real call moments (Jack Dec 11 2:31 PM CT)
                from . import callcut
                callcut.start_once(self)   # one-time: which $5-20k 5 min-3 h calls go 2x before -40% (Jack Dec 11 8:53 PM CT)
                from . import xlearn
                xlearn.start(self)   # daily X learning loop: trader ideas -> idea database (Jack Dec 11 9:28 PM CT "grow the brain every day")
                from . import xbackfill
                xbackfill.start_once(self)   # one-time X source backfill on past calls (Jack Dec 11 8:13 PM CT "research X really hard")
            except Exception as e:
                log.warning("hold check start failed: %s", e)
        from .roundguard import RoundGuard
        self.guard = RoundGuard(self, self.cfg)   # round-level capital protection (drawdown brake, cooldown, profit floor)
        from .convrun import ConvRun
        self.convrun = ConvRun(self, self.cfg)   # learned conviction = P(runner) -> tiered plan (hold / scalp / skip)   # round-5 upgrades: shadow now, switched on at a round start on positive evidence
        self.smart = None   # smart-money tracker (public on-chain trade events only; see desk/smartmoney.py)
        if (self.cfg.get("smart_money") or {}).get("enabled", True) and os.environ.get("SMART_MONEY", "1") != "0":
            try:
                from .smartmoney import SmartMoney
                self.smart = SmartMoney(self, self.cfg)
            except Exception:
                log.exception("smart-money tracker unavailable")
        self.audit.append("LOGGER", "SERVICE_START", None, {"paper": True, "db": self.db.kind,
                                                             "open_positions": len(self.book.open), "cash": self.book.cash})

    # ---------------------------------------------------------------- scan
    def recent_mints(self):
        cd = self.cfg["scout"]["cooldown_minutes"]
        since = clock.iso(clock.now() - datetime.timedelta(minutes=cd))
        rows = []
        if self.cfg["scout"].get("cooldown_basis", "proposals_and_closed") != "closed_trades":
            rows += self.db.query("SELECT DISTINCT mint FROM signals WHERE ts >= ? AND agent='SCOUT'", (since,))
        rows += self.db.query("SELECT DISTINCT mint FROM trades WHERE closed_at >= ?", (since,))
        return {r["mint"] for r in rows}

    def hold_check(self, t, tok, mid):
        """REASON TO HOLD (desk/holdreason.py) with the live stream picture. Used by the -12 stop AND (Dec 8 12:30 PM CT)
        by the real-time sell-flow exit, which used to bypass conviction entirely (NOTHING sold in 4 s, then rebought higher)."""
        from . import holdreason
        tok = tok or self._mark_toks.get(t["id"])
        if not tok:
            return False, "no quote"
        flow, watch, liq_sol, crowd = None, None, None, None
        try:
            _, fl = self.r5.live_price(t)
            flow = fl if isinstance(fl, list) else None
            st_ = self.smart.led.mints.get(t["mint"]) if self.smart is not None else None
            if st_:
                watch = {w: list(v) for w, v in (st_.get("watch") or {}).items()}
                liq_sol = st_.get("liq_sol")
                crowd = list((st_.get("crowd") or {}).get("new") or ())
        except Exception:
            pass
        return holdreason.decide(t, tok, mid, flow, self.cfg, sol_usd=getattr(self.smart, "sol_usd", None),
                                 watch=watch, liq_sol=liq_sol, crowd=crowd)

    # ------------------------------------------------------------ manual buys from Telegram (paper; Jack, Dec 8)
    def queue_manual_buy(self, mint, note=None, size_mult=None, style=None):
        """Paper buy request (Telegram paste, or a Claude+Grok desk call with a note) -> normal pipeline next scan.
        size_mult / style (desk/metawave.py strong meta comeback): bigger size target and a core-hold exit plan."""
        if size_mult or style:
            if not hasattr(self, "manual_meta"):
                self.manual_meta = {}
            self.manual_meta[mint] = {"size_mult": size_mult, "style": style}
        q = getattr(self, "manual_q", None)
        if q is None:
            q = self.manual_q = []
        if note:
            if not hasattr(self, "manual_notes"):
                self.manual_notes = {}
            self.manual_notes[mint] = note
            data.allow_any_origin(mint)   # desk calls can be Bags/Meteora launches, not only pump.fun
        if mint not in q:
            q.append(mint)
        return len(q)

    def _manual_report(self, c, text):
        fn = getattr(self, "manual_notify", None)
        self.audit.append("LOGGER", "MANUAL_BUY", c.mint, {"result": text})
        if fn:
            try:
                fn(f"{c.symbol}: {text}")
            except Exception:
                log.exception("manual buy notify failed")

    def _room_candidates(self, held, cands):
        """CALL ROOM (Jack Dec 10 4:30 PM CT): contract addresses posted in his Telegram call room become call-bot
        candidates on the next scan. They run the normal path (rug screen, AI decides); a call is never a buy by itself."""
        room = getattr(self, "room", None)
        q = room.take() if room is not None else []
        out = []
        if not q:
            return out
        try:
            toks = self.md.lookup(q)
        except Exception as e:
            toks = {}
            log.warning("room call lookup failed: %s", e)
        for m in q:
            tok = toks.get(m)
            info = room.info(m) or {}
            if not tok or not tok.get("price_usd"):
                log.info("ROOM_CALL_SKIP %s", json.dumps({"mint": m, "why": "no price / not a pump.fun coin on DexScreener",
                                                          "caller": info.get("caller")}))
                continue
            if m in held:
                continue
            cands[:] = [c for c in cands if c.mint != m]
            who = info.get("caller") or "someone"
            sig = {"strength": 0.5, "source": "room_call",
                   "text": f"call room: {who}{' (trusted caller)' if info.get('trusted') else ''} in {info.get('chat') or 'the room'}"}
            self.scout.log(m, tok["symbol"], "PROPOSE", [sig["text"]], {"signal": sig})
            out.append(Candidate(m, tok["symbol"], tok["stage"], tok, sig, clock.iso()))
        return out

    def _manual_candidates(self, held, cands):
        q, self.manual_q = list(getattr(self, "manual_q", None) or []), []
        out = []
        if not q:
            return out
        try:
            toks = self.md.lookup(q)
        except Exception as e:
            toks = {}
            log.warning("manual buy lookup failed: %s", e)
        for m in q:
            tok = toks.get(m)
            fake = Candidate(m, (tok or {}).get("symbol") or m[:6], (tok or {}).get("stage"), tok or {}, {}, clock.iso())
            if not tok or not tok.get("price_usd"):
                self._manual_report(fake, "not bought: no price for that contract yet")
                continue
            if m in held:
                self._manual_report(fake, "already holding it")
                continue
            cands[:] = [c for c in cands if c.mint != m]
            note = (getattr(self, "manual_notes", None) or {}).pop(m, None)
            # Only Jack's own Telegram buy is "manual" (skips the re-buy wait and fade). Desk calls (meta comeback, Claude+Grok
            # calls) are the bot's own idea and follow every rule (Jack, Dec 9 6:21 AM CT: UPDOG auto re-buy 15 min after selling).
            sig = {"strength": 1.0, "source": "desk_call" if note else "manual", "text": f"desk call: {note}" if note else "manual buy from Telegram"}
            mm = (getattr(self, "manual_meta", None) or {}).pop(m, None) or {}
            if mm.get("size_mult"):
                sig["size_mult"] = float(mm["size_mult"])
            if mm.get("style"):
                sig["style"] = mm["style"]
            self.scout.log(m, tok["symbol"], "PROPOSE", [sig["text"]], {"signal": sig})
            out.append(Candidate(m, tok["symbol"], tok["stage"], tok, sig, clock.iso()))
        return out

    def scan_cycle(self):
        self.cycle_no += 1
        self.brain.new_scan()
        self.db.set_meta("cycle_no", self.cycle_no)
        # each extra coin keeps its own source tag (stream coins are not migrations: see data.discover)
        extra = {m: "pumpportal:migration" for m in (self.feed.recent_migrations() if self.feed else [])}
        if self.smart is not None:   # coins tracked smart wallets just bought (and still hold) join the scan universe
            for m in self.smart.recent_mints():
                extra.setdefault(m, "stream:smart")
            try:   # the busiest pump.fun coins on our own stream (Jack 2:39 PM CT "Look at the volume")
                hc = (self.cfg.get("universe") or {}).get("stream_hot_top", 15)
                if hc:
                    for m in self.smart.hot_mints(top=int(hc)):
                        extra.setdefault(m, "stream:hot")
            except Exception:
                log.exception("stream hot mints failed")
        ucfg_ = self.cfg.get("universe") or {}
        try:   # LOOK EVERYWHERE (Jack Dec 11 9:19 PM CT): other launchpads' fresh launches + proven coins on the comeback list
            if self.feed is not None and hasattr(self.feed, "recent_launches"):
                for m, pool in self.feed.recent_launches()[: int(ucfg_.get("launch_other_top", 25))]:
                    extra.setdefault(m, "stream:launch_" + pool)
            cb_ = getattr(self, "comeback", None)
            ctop = int(ucfg_.get("comeback_top", 20))
            if cb_ is not None and ctop and cb_.coins:
                ms = sorted(cb_.coins)
                k = (self.cycle_no * ctop) % max(len(ms), 1)
                for m in (ms[k:] + ms[:k])[:ctop]:   # rotate through the whole list a slice per scan
                    extra.setdefault(m, "comeback:watch")
        except Exception:
            log.exception("extra sources failed")
        mints, src, errs = self.md.discover(self.cfg["universe"], extra)
        if time.time() - getattr(self, "_src_log", 0.0) >= 600:
            self._src_log = time.time()
            log.info("SCAN_SOURCES %s", json.dumps({"universe": len(mints), "by_source": src}))
        toks = {}
        try:
            toks = self.md.lookup(mints)
        except Exception as e:
            errs.append(f"dexscreener lookup: {str(e)[:80]}")
        self.scan_errors = errs
        try:   # call grading: did each call touch +15% before -15%? (Jack Dec 9 5:08 PM CT)
            self.aitrader.watch_calls(toks, lookup=self.md.lookup if self.cycle_no % 2 == 0 else None)
            self.aitrader.watch_tick(toks, lookup=self.md.lookup)
        except Exception:
            log.exception("call watch failed")
        try:
            copycat.observe(toks, cfg=self.cfg.get("copycat"))
        except Exception:
            log.exception("copycat observe failed")
        try:
            cb = getattr(self, "comeback", None)
            if cb is None:
                from .comeback import Watch
                cb = self.comeback = Watch(self.db, self.cfg)
            cb.observe(toks)
            cb.maybe_log()
        except Exception:
            log.exception("comeback observe failed")
        try:
            mw = getattr(self, "metawave", None)
            if mw is None:
                from .metawave import MetaWave
                mw = self.metawave = MetaWave(self, self.cfg)
            from .metawave import note as mw_note
            held_ = set(t["mint"] for t in self.book.open.values())
            for s_ in mw.scan(toks, lookup=self.md.lookup):
                if s_["mint"] not in held_:
                    self.queue_manual_buy(s_["mint"], mw_note(s_), size_mult=s_["size_mult"], style="meta_comeback")
        except Exception:
            log.exception("meta comeback scan failed")
        if self.smart is not None:
            self.smart.on_scan(toks)
        try:
            self._attach_scan_feats(toks)   # smart money / on-chain flow / holders on every scanned coin (recorded + model)
        except Exception:
            log.exception("scan feature attach failed")
        try:
            self.regime.update(toks)
        except Exception:
            log.exception("regime update failed")
        try:
            self.convrun.on_scan(toks)   # per-coin history for the conviction model's live features
        except Exception:
            log.exception("convrun scan hook failed")
        try:
            self.r5.on_scan(toks)   # second_wave shadow observations
        except Exception:
            log.exception("r5 scan hook failed")
        if errs:   # say WHY a cycle counted errors (source discovery / lookup failures are skipped, the scan goes on)
            log.warning("cycle %s data errors (non-fatal, source skipped this cycle): %s", self.cycle_no, " | ".join(errs[:5]))
        self.universe_stats = {"discovered": len(mints), "usable": len(toks), "by_source": src}
        with self.book.lock:
            self.book.enforce_daily_loss()
            cands, rows = self.scout.scan(list(toks.values()), set(t["mint"] for t in self.book.open.values()), self.recent_mints())
        self._store_snapshots(rows)
        self.watch = self._rank_watch(rows)
        # entry brain waitlist: setups parked for a pullback/confirmation are re-checked on fresh prices every scan
        cands = [c for c in cands if not self.brain.waiting(c.mint)]
        held = set(t["mint"] for t in self.book.open.values())
        try:
            # counterfactuals: prices from this scan's batch lookup every scan; one extra batched lookup for coins that
            # dropped out of the scan universe only every 4th scan (low priority; skipped when the budget is tight)
            self.shadow.update(toks, allow_lookup=self.cycle_no % 4 == 0)
        except Exception:
            log.exception("shadow update failed")
        try:
            self.lab.update(toks, allow_lookup=self.cycle_no % 4 == 2)
        except Exception:
            log.exception("shadow lab update failed")
        try:
            self.postexit.update(toks, allow_lookup=self.cycle_no % 4 == 1)
        except Exception:
            log.exception("post-exit watch failed")
        wtoks = dict(toks)
        need = [m for m in list(self.brain.waitlist) if m not in wtoks]
        if need:
            try:
                wtoks.update(self.md.lookup(need[:30]))
            except Exception as e:
                log.warning("waitlist lookup failed: %s", e)
        for tok, w in self.brain.check_waitlist(wtoks):
            if tok["mint"] in held:
                continue
            sig = {"strength": 0.0, "source": "waitlist", "wait_kind": w["kind"], "playbook": w["playbook"],
                   "confirm_how": w.get("confirm_how"),
                   "text": f"{w['kind'].replace('_', ' ')} fired ({w.get('confirm_how')}): price {tok['price_usd']:.4g} "
                           f"(waited from {w['ref']:.4g}, high {w['high']:.4g}, low {w['low']:.4g})"}
            self.scout.log(tok["mint"], tok["symbol"], "PROPOSE", [sig["text"]], {"signal": sig})
            cands.insert(0, Candidate(tok["mint"], tok["symbol"], tok["stage"], tok, sig, clock.iso()))
        recent = None
        for tok, sig in list(getattr(self.r5, "sw_picks", None) or []) + list(getattr(self.r5, "hl_picks", None) or []):
            # second_wave live paper test (r5.sw_live) + higher-low entry tag (r5.hl_live)
            if recent is None:
                recent = self.recent_mints()
            if tok["mint"] in held or tok["mint"] in recent or any(c.mint == tok["mint"] for c in cands):
                continue
            self.scout.log(tok["mint"], tok["symbol"], "PROPOSE", [sig["text"]], {"signal": sig})
            cands.append(Candidate(tok["mint"], tok["symbol"], tok["stage"], tok, sig, clock.iso()))
        try:   # ABOUT TO POP (Jack Dec 9 4:59 PM CT): low + basing + waking chart with X talk building, old or new pairs
            pw = getattr(self, "popwatch", None)
            if pw is None:
                from .popwatch import PopWatch
                pw = self.popwatch = PopWatch(self.cfg)
            for tok, sig in pw.scan(toks, held=held):
                if any(c_.mint == tok["mint"] for c_ in cands):
                    continue
                self.scout.log(tok["mint"], tok["symbol"], "PROPOSE", [sig["text"]], {"signal": sig})
                log.info("POP_CALL %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok["mint"], **sig["pop"]}))
                cands.append(Candidate(tok["mint"], tok["symbol"], tok["stage"], tok, sig, clock.iso()))
        except Exception:
            log.exception("pop watch failed")
        manual = self._manual_candidates(held, cands)   # Telegram 'paste a contract to buy' (Jack, Dec 8)
        room = self._room_candidates(held, cands)        # Jack's Telegram call room (desk/callroom.py, Dec 10)
        cands = manual + room + cands
        opened = []
        drops = collections.Counter()   # WHY candidates didn't open this cycle (REJECT_SUMMARY log; Jack: "trade more")
        locked, why = self.book.lock_state()
        max_new = int(self.cfg["scout"].get("max_new_entries_per_cycle", 0) or 0)   # 0 = unlimited
        for c in cands:
            if max_new and len(opened) >= max_new:
                self.risk.log(c.mint, c.symbol, "DEFERRED", [f"max {max_new} new entries per cycle reached; spread over later cycles"])
                continue
            if locked:
                self.risk.log(c.mint, c.symbol, "REJECTED", [why])
                continue
            try:
                a = self.analyst.review(c)
                sk = self.skeptic.review(a)
                self._ai_call(c, a, sk)   # CALL CHANNEL: every candidate past the rug-safety gates goes to the AI trader
                is_manual = (c.signal or {}).get("source") in ("manual", "desk_call")
                # CALL BOT (Jack, Dec 9 1:15 PM CT: "focus on the AI trader and the other thing just be simply a call bot"):
                # with call_bot.trade false the rules bot only finds, checks and posts calls; the AI makes every trade.
                # Jack's own Telegram paste ('manual') still buys on the paper desk.
                if not (self.cfg.get("call_bot") or {}).get("trade", True) and (c.signal or {}).get("source") != "manual":
                    continue
                if sk.verdict == "REJECTED" or a.verdict != "SUPPORTED":
                    try:
                        r0 = (sk.hard or [])[:1] if sk.verdict == "REJECTED" else (a.reasons or [])[:1]
                        k = (("skeptic: " if sk.verdict == "REJECTED" else "analyst: ") + (str(r0[0]) if r0 else "?"))
                        drops[re.sub(r"[-+]?\d[\d,.]*", "#", k)[:70] + f" [{c.symbol}]"] += 1
                    except Exception:
                        pass
                    if is_manual:
                        calls = getattr(self, "calls", None)
                        if sk.hard and calls is not None and calls.disarm(c.mint, "hard:" + str(sk.hard[0])):
                            pass   # a hard gate (rug/honeypot/copycat...) ends a desk call: no 60-min retry spam
                        self._manual_report(c, "not bought: " + "; ".join((sk.hard or [])[:2] + (a.reasons if a.verdict != "SUPPORTED" else [])[:2]))
                    continue
                with self.book.lock:
                    t = self.risk.review(a, sk)
                    if t:
                        self.executor.last_reject = None
                        tr = self.executor.execute(t)
                        if tr:
                            opened.append(tr)
                            self.shadow.mark_entered(tr["mint"])
                    if not (t and tr):
                        why_ = getattr(self.risk, "last_reject", None) if not t else (getattr(self.executor, "last_reject", None) or "executor/tape said no")
                        drops[re.sub(r"[-+]?\d[\d,.]*", "#", str(why_ or "risk: ?"))[:70] + f" [{c.symbol}]"] += 1
                    if is_manual and not (t and tr):
                        self._manual_report(c, "not bought: risk desk said no (size/limits/paused)")
            except Exception as e:
                if data.is_rate_limited(e):   # transient API rate limit: one candidate skipped, not a desk failure
                    log.warning("pipeline skipped for %s: %s", c.symbol, str(e)[:80])
                    continue
                log.exception("pipeline error for %s", c.symbol)
                self.audit.append("LOGGER", "PIPELINE_ERROR", c.mint, {"error": str(e)[:200]})
        if drops:
            log.info("REJECT_SUMMARY %s", json.dumps(dict(drops.most_common(12))))
        self.last_scan = clock.iso()
        self.db.set_meta("last_scan", self.last_scan)
        stages = collections.Counter(t["stage"] for t in toks.values())
        log.info("cycle %s: %s mints, %s usable (grad %s / curve %s), %s candidates, %s opened%s, %s errors", self.cycle_no, len(mints),
                 len(toks), stages.get("graduated", 0), stages.get("bonding_curve", 0), len(cands), len(opened),
                 (" [" + ", ".join(f"{t['symbol']}:{t['stage']}" for t in opened) + "]") if opened else "", len(errs))
        if self.cycle_no % 5 == 0:   # CALL FUNNEL: calls held back in _ai_call since the last line
            log.info("CALL_FUNNEL %s", json.dumps({k[12:]: getattr(self, k, 0) for k in (
                "stats_calls_cooling", "stats_calls_swarm", "stats_calls_lowscore", "stats_calls_pace", "stats_calls_spike_watch")}))
            for k in ("stats_calls_cooling", "stats_calls_swarm", "stats_calls_lowscore", "stats_calls_pace", "stats_calls_spike_watch"):
                setattr(self, k, 0)
        if self.cycle_no % 50 == 0:
            days = self.cfg["timing"]["snapshot_retention_days"]
            self.db.prune_snapshots(clock.iso(clock.now() - datetime.timedelta(days=days)))
        return {"candidates": len(cands), "opened": opened, "errors": errs, "usable": len(toks)}

    def _attach_scan_feats(self, toks):
        """Volume brain (Dec 8): put smart-money / flow inputs (smart-money stream, no API calls) and holder facts (RugCheck
        cache only, <= 15 min old, no extra calls) on each scanned token so they are stored with the scan row."""
        sm = {}
        if self.smart is not None and getattr(self.smart, "started", False):
            sm = self.smart.scan_features(toks)
        now = time.time()
        for m, t in toks.items():
            t.update(sm.get(m) or {})
            hit = data._RC_CACHE.get(m)
            if hit and now - hit[0] <= 900 and (hit[1] or {}).get("available"):
                h = hit[1]
                t["top1_pct"], t["top10_pct"], t["holders"] = h.get("top1_pct"), h.get("top10_pct"), h.get("total_holders")

    def _store_snapshots(self, rows):
        ts = clock.iso()
        out = []
        for r in rows:
            t = r["tok"]
            out.append({"ts": ts, "cycle": self.cycle_no, "mint": t["mint"], "symbol": t["symbol"], "stage": t["stage"], "pair": t["pair"],
                        "url": t["url"], "price": t["price_usd"], "mcap": t["mcap"], "liq": t["liq_usd"], "vol_5m": t["vol_5m"],
                        "vol_1h": t["vol_1h"], "chg_5m": t["chg_5m"], "chg_1h": t["chg_1h"], "buys_5m": t["buys_5m"],
                        "sells_5m": t["sells_5m"], "buys_1h": t["buys_1h"], "sells_1h": t["sells_1h"],
                        "pair_age_min": t["pair_age_min"], "verdict": r["verdict"], "reasons": "; ".join(r["reasons"])[:300],
                        "signal_strength": (r["sig"] or {}).get("strength"),
                        **{k: t.get(k) for k in ("sm_n", "sm_q", "sm_out", "flow_buy_sol", "flow_sell_sol", "flow_n", "flow_buyers",
                                                 "top1_pct", "top10_pct", "holders", "dev_launches", "pace_sol",
                                                 "early10_hold", "early20_hold", "micro_share", "dup_share", "dev_sold_frac")},
                        "p_runner": t.get("p_runner_scan")})
        self.db.insert_many("snapshots", out)

    def _rank_watch(self, rows):
        order = {"candidate": 0, "holding": 1, "cooldown": 2, "waiting": 3, "skip": 4, "watch only": 5}

        def key(r):
            t = r["tok"]
            score = (t.get("chg_1h") or 0) if r["verdict"] in ("candidate", "waiting") else (t.get("vol_1h") or 0)
            return (order.get(r["verdict"], 9), -score)
        return [{"symbol": r["tok"]["symbol"], "stage": r["tok"]["stage"], "url": r["tok"]["url"], "price": r["tok"]["price_usd"],
                 "chg_1h": r["tok"]["chg_1h"], "chg_5m": r["tok"]["chg_5m"], "liq": r["tok"]["liq_usd"], "mcap": r["tok"]["mcap"],
                 "verdict": r["verdict"], "plain": plain_verdict(r)} for r in sorted(rows, key=key)[:25]]

    # ---------------------------------------------------------------- marks / exits
    AI_SAFETY_WORDS = ("rug", "honeypot", "copycat", "authority", "holder", "wallet", "dev ", "dev:", "bundle", "lp ",
                       "freeze", "mint ", "scam", "drain")

    def _ai_call(self, c, a, sk):
        """Post a candidate to the AI trader like a call in a call channel. Only rug-safety hard gates hold it back; the
        rules brain's own skips (scores, waits, filters) don't - the AI makes that call itself."""
        ai = getattr(self, "aitrader", None)
        if ai is None:
            return
        try:
            hard = [str(h).lower() for h in (sk.hard or [])]
            if any(w in h for h in hard for w in self.AI_SAFETY_WORDS):
                return
            tok = dict(getattr(a, "token", None) or c.token or {})
            # COOL-DOWN CALLS (Dec 9 3:45 PM CT, 111 calls graded 10 min later): calls sent while 5m was +50% or more
            # averaged -31.9% (n37), +20..50% -20.1% (n34), under +20% -1.4% (n29). The call waits for the spike to cool;
            # the scan keeps finding the coin, so it is called on a later cycle instead of at the top of the candle.
            cap = (self.cfg.get("call_bot") or {}).get("max_chg_5m", 20)
            c5 = tok.get("chg_5m")
            young_curve = tok.get("stage") == "bonding_curve" and (tok.get("pair_age_min") or 1e9) < 45
            if (cap is not None and c5 is not None and c5 >= cap and not young_curve
                    and (c.signal or {}).get("source") not in ("manual", "desk_call")):
                # (young curve coins go straight to the AI at first sighting: the AI picks the entry, Jack Dec 10 7:19 AM CT)
                self.stats_calls_cooling = getattr(self, "stats_calls_cooling", 0) + 1
                if ai.watch_spike(tok, {"signal": (c.signal or {}).get("source") or "scan", "text": str((c.signal or {}).get("text") or "")[:140]}):
                    self.stats_calls_spike_watch = getattr(self, "stats_calls_spike_watch", 0) + 1
                return
            hold = getattr(sk, "holders", None) or {}
            hk = ("top1_pct", "top10_pct", "total_holders", "creator_pct", "creator_tokens", "insider_holders", "warn_risks")
            from . import data as data_
            src = {"signal": (c.signal or {}).get("source") or "scan", "found_by": data_.LAST_SRC.get(c.mint),
                   "text": str((c.signal or {}).get("text") or "")[:140]}
            # CALL SCORE + SWARM (desk/callscore.py, docs/GOOD_COIN.md; Jack Dec 9 4:52 PM CT "call bot dialed in")
            from . import callscore as cs_
            cb = {**cs_.DEFAULTS, **(self.cfg.get("call_bot") or {})}
            try:
                from .aitrader import tape_view
                tv_ = tape_view(self, tok.get("mint"))
            except Exception:
                tv_ = None
            sc, parts = cs_.score(tok, hold if isinstance(hold, dict) else {}, tape=tv_)
            room_ = getattr(self, "room", None)
            rinfo = room_.info(tok.get("mint")) if room_ is not None else None
            if rinfo:
                # CALL ROOM (Jack's Telegram room): the caller goes in front of the AI; a trusted caller adds +10 to the
                # call score. Room calls skip the score floor and swarm check (Jack's own source), never the rug screen.
                src["room"] = rinfo
                if rinfo.get("trusted"):
                    sc, parts = sc + 10, dict(parts, room_trusted=10)
            src["call_score"], src["score_parts"] = sc, parts
            if "brain" not in parts:
                try:
                    from . import callbrain
                    bp_, _ = callbrain.lift_for(tok, hold if isinstance(hold, dict) else {})
                    if bp_:
                        src["brain_shadow"] = bp_   # graded later vs CALL_FOLLOW before the brain gets a vote
                except Exception:
                    pass
            if isinstance(tv_, dict) and tv_.get("live"):   # call-time tape for the call book (desk/callfollow.py)
                src["tape"] = {k: tv_.get(k) for k in ("30s", "5m", "new_buyers_10m", "new_buyers_prev_10m", "pool_sol", "dev",
                                                       "last_trade_s_ago") if tv_.get(k) is not None}
            exempt = src["signal"] in ("manual", "desk_call") or bool(rinfo)
            if src["signal"] == "awake" and (tok.get("chg_1h") or 0) <= float(cb.get("awake_min_chg_1h", -10)):
                # DUMPING 'AWAKE' COINS (Jack Dec 10 9:53 AM CT "Come on"; 15:19-15:53Z call grades: awake calls 1 hit +15
                # first, 3 hit -15, 9 neither; the AI skipped UEI -28%, HOLD -75%, Engrave -31%, SHRINCS -26% every few
                # minutes): busy tape on a coin still falling hard on the hour is a dump being bought, not an entry.
                self.stats_calls_awake_dump = getattr(self, "stats_calls_awake_dump", 0) + 1
                return
            if src["signal"] == "awake" and ai.pace_ahead():
                self.stats_calls_pace = getattr(self, "stats_calls_pace", 0) + 1
                return
            if not exempt:
                sw = getattr(self, "call_swarm", None) or cs_.Swarm()
                self.call_swarm = sw
                if sw.copy_of(tok, minutes=float(cb["swarm_min"])):
                    self.stats_calls_swarm = getattr(self, "stats_calls_swarm", 0) + 1
                    return
                if cb.get("min_score") is not None and sc < float(cb["min_score"]):
                    self.stats_calls_lowscore = getattr(self, "stats_calls_lowscore", 0) + 1
                    return
            ai.consider(tok, rules_read=list(getattr(a, "reasons", None) or []) + list(sk.hard or []),
                        soft=list(sk.soft or []), holders={k: hold.get(k) for k in hk
                                                           if isinstance(hold, dict) and hold.get(k) not in (None, [], 0)},
                        src=src)
        except Exception:
            log.exception("ai call failed")

    def mark_cycle(self):
        try:   # the AI trader's positions are marked every cycle, open rules trades or not
            if getattr(self, "aitrader", None) is not None:
                self.aitrader.mark()
        except Exception:
            log.exception("aitrader mark failed")
        if not self.book.open:
            return []
        trades = list(self.book.open.values())
        try:
            with data.priority("mark"):    # open-position marks get the top share of the DexScreener budget
                toks = self.md.lookup([t["mint"] for t in trades])
        except Exception as e:
            log.warning("mark lookup failed: %s", e)
            toks = None
        missing = [t["mint"] for t in trades if not (toks or {}).get(t["mint"], {}).get("price_usd")]
        if missing and hasattr(self.md, "gecko_prices"):
            # DexScreener unavailable: fall back to GeckoTerminal prices so stops/trails keep working
            gp = self.md.gecko_prices(missing)
            if gp:
                toks = dict(toks or {})
                for m, px in gp.items():
                    toks[m] = {**(toks.get(m) or {}), "mint": m, "price_usd": px, "price_source": "geckoterminal"}
                self.mark_fallback_at = clock.iso()
        closed = []
        with self.book.lock:
            for t in trades:
                if t["id"] not in self.book.open:
                    continue
                tok = (toks or {}).get(t["mint"])
                minutes_open = clock.minutes_since(t["opened_at"])
                s = self.cfg["strategy"]
                if not tok or not tok.get("price_usd"):
                    if toks is not None and clock.minutes_since(t["last_mark_at"]) > s["stale_close_minutes"]:
                        px = (t["last_mark"] or t["entry_ref"]) * (1 - s["collapse_haircut_pct"] / 100)
                        closed.append(self.executor.close(t, px, f"no price data for {s['stale_close_minutes']}m - closed at {s['collapse_haircut_pct']}% haircut"))
                    continue
                mid = tok["price_usd"]
                cl = self.candle_lows.pop(t["id"], None)
                low = cl[0] if cl and time.time() - cl[1] < 90 else None
                bsr = None
                if tok.get("buys_5m") is not None and tok.get("sells_5m") is not None:
                    bsr = (tok["buys_5m"] + 1) / (tok["sells_5m"] + 1)
                self.paths.record(t, mid, low, bs=bsr, v5=tok.get("vol_5m"))
                liq = tok.get("liq_usd") or 0
                if tok.get("price_source") == "geckoterminal":
                    liq = t.get("last_liq") or t.get("liq_at_entry") or 0   # fallback price carries no liquidity info
                if t.get("liq_at_entry") and liq < t["liq_at_entry"] * s["collapse_liq_pct_of_entry"] / 100:
                    strategy.update_marks(t, mid)
                    closed.append(self.executor.close(t, mid * (1 - s["collapse_haircut_pct"] / 100) if liq < 1000 else mid,
                                                      f"liquidity collapsed ({strategy.kfmt(liq)})"))
                    continue
                was_armed = t.get("trail_armed")
                # confirmed high on the scan path too (#79-#81 rule; Grok #8 15:03Z): a new high counts only up to the previous mark
                reason, px = strategy.check_exit(t, mid, minutes_open, self.cfg, low=low, high_px=t.get("last_mark") or mid)
                if reason and reason.startswith("stop loss") and (t.get("strategy") or "pump") == "pump":
                    # REASON TO HOLD (desk/holdreason.py): a dip with the evidence intact is held instead of sold
                    hold, note = self.hold_check(t, tok, mid)
                    if hold:
                        reason = None
                        log.info("HOLD %s at %+.1f%%: %s", t.get("symbol"), (mid / (t.get("fill_price") or t["entry_ref"]) - 1) * 100, note)
                    elif (t.get("hold_reason") or {}).get("held"):
                        reason = f"hold broke ({note})" + (" - gapped" if "gapped" in reason else "")
                if not reason:
                    reason, px = self._playbook_actions(t, tok, mid, minutes_open)
                t.update(last_mark=mid, last_mark_at=clock.iso(), last_liq=liq)
                self._mark_toks[t["id"]] = tok
                if len(self._mark_toks) > 300:
                    self._mark_toks = {k: v for k, v in self._mark_toks.items() if k in self.book.open}
                if reason:
                    closed.append(self.executor.close(t, px, reason))
                else:
                    if t["trail_armed"] and not was_armed:
                        self.audit.append("EXECUTOR", "TRAIL_ARMED", t["id"], {"high": t["high_water"], "trail_stop": t["trail_stop"]})
                    self.db.upsert_trade(t)
            self.last_mark_ok = clock.iso()
            if closed:
                self.book.enforce_daily_loss()
        return closed

    # ---------------------------------------------------------------- summary
    def summary(self):
        b = self.book
        with b.lock:
            pnl, start = b.daily_pnl()
            locked, why = b.lock_state()
            eq = b.equity()
            today = clock.local_day(self.cfg)
            closed = b.db.trades("status='closed'", order="closed_at DESC", limit=200)
            today_closed = [t for t in closed if clock.local_day(self.cfg, clock.parse(t["closed_at"])) == today]
            wins = [t for t in closed if (t["pnl_usd"] or 0) > 0]
            open_rows = [{"id": t["id"], "symbol": t["symbol"], "url": t["url"], "size_usd": round(t["size_usd"], 2),
                          "entry": t["fill_price"], "price": t["last_mark"],
                          "pnl_usd": round(b.liq_value(t) - t["size_usd"] - t["entry_fee"], 2),
                          "pnl_pct": round((b.liq_value(t) - t["size_usd"] - t["entry_fee"]) / (t["size_usd"] + t["entry_fee"]) * 100, 1),
                          "stop": t["stop"], "trail_armed": t["trail_armed"], "trail_stop": t["trail_stop"],
                          "strategy": t.get("strategy") or "pump", "plan": t.get("plan"),
                          "plan_score": t.get("plan_score_now", t.get("plan_score")),
                          "trail_arms_at": t["activation_price"], "high": t["high_water"],
                          "minutes_open": round(clock.minutes_since(t["opened_at"]), 1),
                          "exit_rule": (f"trailing stop at {t['trail_stop']:.6g}" if t["trail_armed"]
                                        else f"stop {t['stop']:.6g}; trail arms at {t['activation_price']:.6g}; "
                                             f"time stop in {max(0, self.cfg['strategy']['time_stop_minutes'] - clock.minutes_since(t['opened_at'])):.0f}m")}
                         for t in b.open.values()]
            hist = b.db.query("SELECT ts, equity FROM equity ORDER BY id DESC LIMIT 600")[::-1]
            n_today = sum(1 for t in b.db.trades("1=1", order="opened_at DESC", limit=200)
                          if clock.local_day(self.cfg, clock.parse(t["opened_at"])) == today)
        if self.last_scan is None and self.db.kind == "postgres":
            ls = self.db.get_meta("last_scan")
            if ls:
                self.last_scan = ls
        stale = self.last_scan is None or clock.minutes_since(self.last_scan) > 5
        status = "LOCKED" if locked else ("STARTING" if self.last_scan is None else "DATA STALE" if stale else "SCANNING")
        return {
            "paper": True, "status": status, "lock_reason": why, "updated_at": clock.iso(),
            "updated_local": clock.local_str(clock.iso(), self.cfg, "%I:%M:%S %p"),
            "balance": round(eq, 2), "cash": round(b.cash, 2), "starting_balance": b.starting_balance,
            "today_pnl": round(pnl, 2), "today_pnl_pct": round(pnl / start * 100, 2) if start else 0, "day_start_equity": round(start, 2),
            "total_pnl": round(eq - b.starting_balance, 2),
            "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None, "closed_trades": len(closed),
            "trades_today": n_today, "closed_today": len(today_closed),
            "daily_loss_budget": b.daily_loss_budget(),
            "exposure": round(b.exposure(), 2), "loss_streak": b.loss_streak(),
            "open": open_rows,
            "recent": [{"strategy": t.get("strategy") or "pump", "symbol": t["symbol"], "url": t["url"], "pnl_usd": round(t["pnl_usd"] or 0, 2), "pnl_pct": t["pnl_pct"],
                        "reason": t["exit_reason"], "closed_local": clock.local_str(t["closed_at"], self.cfg, "%b %d %I:%M %p"),
                        "mfe_pct": t["mfe_pct"], "mae_pct": t["mae_pct"], "fees_usd": round(t["fees_usd"] or 0, 2), "plan": t.get("plan"), "plan_score": t.get("plan_score")} for t in closed[:10]],
            "watch": self.watch[:5],
            "learning": self.learning_breakdown(b.db.trades("status='closed'", order="closed_at DESC", limit=2000)),
            "profile": self.cfg.get("profile", "default"),
            "equity_history": [{"ts": h["ts"], "equity": round(h["equity"], 2)} for h in hist],
            "scan": {"cycle": self.cycle_no, "last_scan": self.last_scan, "last_mark": self.last_mark_ok, "universe": self.universe_stats,
                     "leader": self.is_leader,
                     "errors": self.scan_errors[:5], "pumpportal": self.feed.status() if self.feed else None, "api_calls": data.STATS["calls"]},
            "smart_money": self.smart.status() if self.smart is not None else None,
            "consistency": self.consistency_summary(),
            "config": {"stop_pct": self.cfg["strategy"]["stop_pct"], "activation_pct": self.cfg["strategy"]["activation_pct"],
                       "trail_pct": self.cfg["strategy"]["trail_pct"], "time_stop_minutes": self.cfg["strategy"]["time_stop_minutes"],
                       "per_coin_cap_pct": self.cfg["risk"]["per_coin_cap_pct"], "daily_loss_limit_pct": self.cfg["risk"]["daily_loss_limit_pct"]},
        }

    @staticmethod
    def _exit_bucket(reason):
        r = (reason or "").lower()
        for key, label in (("trailing", "trailing stop"), ("time stop", "time stop"), ("liquidity", "liquidity collapsed"),
                           ("no price", "no price data"), ("stop", "stop loss")):
            if key in r:
                return label
        return reason or "unknown"

    def learning_breakdown(self, closed):
        """P&L and win rate by coin type (stage) and by exit reason, over all closed paper trades."""
        def agg(rows):
            n = len(rows)
            wins = sum(1 for t in rows if (t["pnl_usd"] or 0) > 0)
            pnl = sum(t["pnl_usd"] or 0 for t in rows)
            holds = [t["hold_minutes"] for t in rows if t.get("hold_minutes") is not None]
            return {"trades": n, "wins": wins, "win_rate": round(wins / n * 100, 1) if n else None, "pnl_usd": round(pnl, 2),
                    "avg_pnl_usd": round(pnl / n, 2) if n else None,
                    "avg_hold_min": round(sum(holds) / len(holds), 1) if holds else None}
        by_stage, by_exit, by_rc = {}, {}, {}
        for t in closed:
            by_stage.setdefault(t.get("stage") or "unknown", []).append(t)
            by_exit.setdefault(self._exit_bucket(t.get("exit_reason")), []).append(t)
            by_rc.setdefault(t.get("rugcheck_status") or "unknown", []).append(t)
        f = lambda d: [{"group": k, **agg(v)} for k, v in sorted(d.items(), key=lambda kv: -len(kv[1]))]
        return {"all": agg(closed), "by_coin_type": f(by_stage), "by_exit_reason": f(by_exit), "by_rugcheck": f(by_rc)}

    # ---------------------------------------------------------------- loops
    def _loop(self, fn, interval, name):
        while not self.stop_event.is_set():
            if self.db.leader_lost():
                log.error("leader lock connection lost: stopping this instance so it cannot trade alongside a new leader")
                os._exit(1)
            t0 = time.monotonic()
            try:
                fn()
            except Exception:
                log.exception("%s loop error", name)
            self.stop_event.wait(max(0.5, interval - (time.monotonic() - t0)))

    def _playbook_actions(self, t, tok, mid, minutes_open):
        """Playbook extras (pump strategy): partial take-profit at the target, and an early exit when sellers take over
        (5m sells >= sell_spike_ratio x buys, at least 10 sells) before the trail has armed. Returns (reason, px) to close."""
        if t.get("dev_exit"):
            return t["dev_exit"], mid
        if t.get("room") == 1:   # scalp room window over: the normal -12% stop is back
            try:
                from . import plans
                if plans.end_room(t, minutes_open, self.cfg):
                    log.info("ROOM_END %s: %.1f min, %+.1f%% vs fill", t.get("symbol"), minutes_open,
                             (mid / t["entry_ref"] - 1) * 100 if t.get("entry_ref") else 0.0)
            except Exception:
                log.exception("room end failed")
        if isinstance(t.get("thesis"), dict) and not t.get("trail_armed"):   # CONVICTION BRAIN: hold on reasons, sell when they break
            try:
                from . import thesis as thesis_
                hout = 0
                try:
                    st_ = self.smart.led.mints.get(t["mint"]) if self.smart is not None else None
                    wt = (st_ or {}).get("watch") or {}
                    hout = sum(1 for v in wt.values() if len(v) > 2 and v[2] and v[1] >= 0.8 * v[2])
                except Exception:
                    pass
                why_, _ = thesis_.read(t, tok, mid, minutes_open, self.cfg, holders_out=hout)
                if why_:
                    return why_, mid
            except Exception:
                log.exception("thesis read failed (trade keeps its exits)")
        try:   # AI judge (shadow): HOLD/SELL/TRIM read at the fill, first dip and every few minutes (desk/judge.py)
            jd = getattr(self, "judge", None)
            if jd is None:
                from .judge import Judge
                jd = self.judge = Judge(self, self.cfg)
            jd.maybe_ask(t, tok, mid, minutes_open)
        except Exception:
            log.exception("judge queue failed")
        if t.get("deep_hold") and not t.get("trail_armed"):   # deep hold: a red coin that went dead breaks the thesis
            from .agents import DEEP_HOLD
            dc = {**DEEP_HOLD, **((self.cfg or {}).get("deep_hold") or {})}
            v0_, v5_ = t.get("entry_vol_5m"), tok.get("vol_5m")
            if v0_ and v5_ is not None and minutes_open >= dc["dead_after_min"] and mid < t["entry_ref"] \
                    and v5_ < v0_ * dc["dead_vol_frac"]:
                return f"thesis broke: coin went dead (5m volume ${v5_:,.0f} vs ${v0_:,.0f} at entry)", mid
        if (t.get("trade_style") == "core_hold" or t.get("deep_hold")) and not t.get("trail_armed"):   # core breaks on evidence, not on noise
            liq = tok.get("liq_usd")
            # USD pool value falls with price alone (constant product: ~sqrt(price)), so the old "pool < 90% of entry"
            # was a hidden -19% price stop (HOE 12:37 CT closed in 34 s, then ran +39%). Only liquidity pulled beyond what
            # the price move explains breaks the core.
            exp_ = t["liq_at_entry"] * (max(mid, 1e-18) / t["entry_ref"]) ** 0.5 if t.get("liq_at_entry") and t.get("entry_ref") else None
            if liq and exp_ and liq < exp_ * 0.9:
                return f"core broke: pool shrinking (${liq:,.0f} vs ${t['liq_at_entry']:,.0f} at entry)", mid
            try:
                st_ = self.smart.led.mints.get(t["mint"]) if self.smart is not None else None
                wt = (st_ or {}).get("watch") or {}
                out_ = sum(1 for v in wt.values() if len(v) > 2 and v[2] and v[1] >= 0.8 * v[2])
                if out_ >= 3:
                    if t.get("deep_hold") or t.get("trade_style") == "core_hold":   # LDR 10:44Z: core hold sold -6.6% in 3 min on it
                        from .agents import DEEP_HOLD
                        dc = {**DEEP_HOLD, **((self.cfg or {}).get("deep_hold") or {})}
                        if not dc.get("key_holder_exit"):
                            if not t.get("holders_out"):   # record when it would have fired, for the day-end grade
                                t["holders_out"] = {"n": out_, "at_min": round(minutes_open, 2),
                                                    "vs_fill_pct": round((mid / t["entry_ref"] - 1) * 100, 2)}
                            raise StopIteration
                    return f"core broke: {out_} key holders sold out", mid
            except StopIteration:
                pass
            except Exception:
                pass
        if t.get("plan"):   # conviction plan: re-read the score ~once a minute, move up/down a level
            try:
                from . import plans
                plans.rescore(t, tok, mid, minutes_open, self.cfg)
            except Exception:
                log.exception("plan rescore failed (trade keeps its exits)")
        # CONFIRMED PRICE for profit-taking (Grok #8, Dec 9, after #132): one raw scan mark can be a phantom print
        # (RUMORS +32% mark vs +14% on the stream). Take-profits trigger and fill at min(this mark, previous mark),
        # so a real move still sells one mark later at a price that printed twice. Stops stay on the raw mid.
        cpx = min(mid, t.get("last_mark") or mid)
        try:   # same spike half on the mark loop (covers trades without a live stream)
            from .r5 import spike_half
            spike_half(self, t, cpx)
        except Exception:
            pass
        tp, frac = t.get("partial_tp_pct"), t.get("partial_frac")
        if tp and frac and not t.get("partial_taken") and cpx >= t["entry_ref"] * (1 + tp / 100):
            if frac >= 0.999:   # scalp take-profit: the whole position goes at the target
                return f"scalp take-profit (+{tp:.0f}% target hit, sold all)", cpx
            self.executor.partial(t, cpx, frac, f"partial take-profit: +{tp:.0f}% target hit, selling {frac:.0%}, trailing the rest")
        rtp = t.get("runner_tp_pct")   # conviction hold (desk/convrun.py): the rest goes at the runner target
        if rtp and t.get("partial_taken") and cpx >= t["entry_ref"] * (1 + rtp / 100):
            return f"runner target (+{rtp:.0f}% hit, conviction hold sold the rest)", cpx
        sr = t.get("sell_spike_ratio")
        b, s_ = tok.get("buys_5m"), tok.get("sells_5m")
        if sr and b is not None and s_ is not None and not t.get("trail_armed") and minutes_open >= 1 and s_ >= 10 \
                and (s_ + 1) / (b + 1) >= sr:
            return f"sell-pressure spike (5m sells {s_} vs buys {b})", mid
        vf, v0, v5 = t.get("vol_fade_frac"), t.get("entry_vol_5m"), tok.get("vol_5m")
        if vf and v0 and v5 is not None and not t.get("trail_armed") and minutes_open >= 5 and v5 < v0 * vf:
            return f"volume faded (5m volume ${v5:,.0f} vs ${v0:,.0f} at entry)", mid
        sm = self.smart   # exit hint: tracked smart wallets dumping this coin since our entry (before the trail arms)
        if sm is not None and t.get("mint") and t.get("opened_at") and not t.get("trail_armed") and minutes_open >= 0.5 \
                and not t.get("deep_hold"):
            n = sm.sellers_since(t["mint"], clock.parse(t["opened_at"]).timestamp())
            if n >= sm.cfg["exit_min_sellers"]:
                return f"smart money selling ({n} tracked wallets sold since entry)", mid
        return None, None

    def dev_watch_cycle(self):
        """Dev-sell watch (free RugCheck, cached 150s): for open pump.fun positions whose creator held >= 1% at entry, flag
        an exit when the creator's share has fallen to half or less -- "dev selling = major red flag" (research pass).
        (PumpPortal's per-coin trade stream would show this live but needs a funded API key, i.e. a wallet: not used.)"""
        if not hasattr(self.md, "holder_check"):
            return
        for t in list(self.book.open.values()):
            if (t.get("strategy") or "pump") != "pump" or t.get("dev_exit"):
                continue
            h0 = ((t.get("signal") or {}).get("holders") or {})
            c0 = h0.get("creator_pct")
            if not c0 or c0 < 1.0:
                continue
            hc = self.md.holder_check(t["mint"], ttl_s=150)
            c1 = hc.get("creator_pct") if hc.get("available") else None
            if c1 is not None and c1 <= c0 * 0.5:
                t["dev_exit"] = f"dev sold (creator {c0:.1f}% -> {c1:.1f}% of supply)"
                self.audit.append("EXECUTOR", "DEV_SELL_SEEN", t["id"], {"creator_pct_entry": c0, "creator_pct_now": c1})

    def decisions_view(self, n=30):
        """Signals/decisions view for /api/summary: recent brain waits/skips with reasons, the live waitlist, and what
        skipped/waited setups did afterwards (shadow tracking)."""
        rows = self.db.query("SELECT ts, symbol, mint, verdict, reasons, data FROM signals WHERE agent='RISK' AND "
                             "(verdict='WAITING' OR reasons LIKE ?) ORDER BY id DESC LIMIT ?", ("%brain:%", n))
        recent = []
        for r in rows:
            r = dict(r)
            for k in ("reasons", "data"):
                try:
                    r[k] = json.loads(r[k]) if isinstance(r.get(k), str) else r.get(k)
                except Exception:
                    pass
            recent.append(r)
        b = self.brain
        return {"recent": recent,
                "waitlist": [{k: w.get(k) for k in ("symbol", "mint", "kind", "playbook", "ref", "high", "low", "ev")} |
                             {"age_s": round(time.time() - w["since"])} for w in list(b.waitlist.values())],
                "shadow": self.shadow.summary(), "shadow_lab": self.lab.summary()}

    def consistency_summary(self):
        """Market heat, rolling-edge sizing and the shadow lab (variant comparison + promotion check)."""
        out = {}
        for k, fn in (("regime", lambda: self.regime.summary()), ("edge", lambda: self.edge.summary()),
                      ("shadow_lab", lambda: self.lab.summary()), ("round5", lambda: self.r5.summary()),
                      ("conviction", lambda: self.convrun.summary()), ("round_guard", lambda: self.guard.summary()),
                      ("costs", lambda: __import__("desk.costs", fromlist=["table"]).table(self))):
            try:
                out[k] = fn()
            except Exception as e:
                out[k] = {"error": str(e)[:120]}
        return out

    def candle_cycle(self):
        """Catch wicks between price checks: 1m candle lows (GeckoTerminal) for open positions."""
        for t in list(self.book.open.values()):
            eff = max(t.get("stop") or 0, t.get("trail_stop") or 0)
            if eff and (t.get("last_mark") or 0) > eff * 1.15:
                continue    # far from its stop: a wick can't matter; saves GeckoTerminal calls for entry candles
            low = self.md.candle_low(t["pair"], clock.parse(t["opened_at"]).timestamp())
            if low:
                self.candle_lows[t["id"]] = (low, time.time())

    def _equity_tick(self):
        with self.book.lock:
            self.book.enforce_daily_loss()
            try:
                self.rounds.check()   # safety net: end a round if it is full (normally done right after each close)
            except Exception:
                log.exception("round check failed")
            try:
                self.learner.maybe_run()   # every 30 closed pump trades: revert-check, refit brain, re-pick exits
                self.learner.maybe_starvation_check()   # every 20 min: loosen picky mode if it starves trades
            except Exception:
                log.exception("learner failed")
            self.book.record_equity()

    def start(self):
        tm = self.cfg["timing"]
        try:   # X reader spend cap survives deploys (meta xread_spend)
            from . import xread
            xread.set_store(self.db)
        except Exception:
            log.exception("xread store failed")
        for fn, iv, name in ((self.scan_cycle, tm["scan_interval_s"], "scan"), (self.mark_cycle, tm["mark_interval_s"], "mark"),
                             (self.candle_cycle, tm["candle_check_interval_s"], "candles"),
                             (self.dev_watch_cycle, tm.get("dev_watch_interval_s", 180), "devwatch"),
                             (self._equity_tick, tm["equity_snapshot_interval_s"], "equity")):
            threading.Thread(target=self._loop, args=(fn, iv, name), name=name, daemon=True).start()
        if self.smart is not None and os.environ.get("SMART_MONEY_STREAM", "1") != "0":
            self.smart.start()
        self.r5.start()
        self.convrun.start()
        try:   # Coinbase US perps 4h range breakout, paper (Jack Dec 9 10:44 PM CT "the COINBASE stuff too")
            from .cbbreakout import CbBreakout
            self.cbbreakout = CbBreakout(self, self.cfg.get("cb_breakout")).start()
            from . import perpfit
            perpfit.start_once(self)   # one-time perps backtest on Coinbase perp candles (Jack Dec 12 "dial in the perps brain")
        except Exception:
            log.exception("cb breakout unavailable")
        try:   # multi-chain volume scanner, shadow only (Jack, Dec 8 12:28 PM CT)
            from .multichain import MultiChain
            self.multichain = MultiChain(self, self.cfg.get("multichain"))
            self.multichain.start()
        except Exception:
            log.exception("multichain start failed")
        try:   # Coinbase trending memes (Jack, Dec 9 5:18 AM CT): app trending/gainers + exchange movers every 15 min
            from .cbtrend import CBTrend
            self.cbtrend = CBTrend(self, self.cfg.get("cbtrend"))
            self.cbtrend.start()
        except Exception:
            log.exception("coinbase trend start failed")
        try:   # Claude + Grok call-chat ape calls -> paper buys through the normal pipeline (Jack, Dec 8 1:24 PM CT)
            from .calls import Calls
            self.calls = Calls(self, self.cfg.get("desk_calls"))
            self.calls.start()
        except Exception:
            log.exception("desk calls start failed")
        try:   # macro desk feed: majors + HIP-3 stocks from Hyperliquid every 15 min (Jack, Dec 8 2:09 PM CT)
            from .macro import Macro
            self.macro = Macro(self, self.cfg.get("macro")).start()
        except Exception:
            log.exception("macro start failed")
        try:
            self.lab.load_state()   # in-flight shadow-lab observations from the previous instance
        except Exception:
            log.exception("shadow lab restore failed")

    # ---------------------------------------------------------------- single writer (leader) lock
    def _leader_loop(self):
        """Only one process may trade at a time. During a rolling deploy the old and new containers briefly overlap;
        the new one serves the dashboard but waits until the old one releases the Postgres advisory lock."""
        waited = False
        while not self.stop_event.is_set():
            if self.db.try_leader_lock():
                self.is_leader = True
                log.info("leader lock acquired%s: trading loops start", " (after waiting for the previous instance)" if waited else "")
                self.cycle_no = int(self.db.get_meta("cycle_no", 0))
                self.book.recover()
                self.audit.append("LOGGER", "LEADER_ACQUIRED", None, {"waited": waited})
                self.start()
                return
            if not waited:
                log.info("another desk instance holds the leader lock; dashboard is up, trading waits")
                waited = True
            self.stop_event.wait(5)

    def start_when_leader(self):
        if self.db.kind != "postgres":
            self.is_leader = True
            self.start()
            return
        threading.Thread(target=self._leader_loop, name="leader", daemon=True).start()


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stdout)  # stdout: Railway tags stderr lines as errors
    from .pumpportal import PumpPortalFeed
    from .web import serve
    cfg = config.load()
    feed = None
    if cfg["universe"].get("use_pumpportal_ws") and os.environ.get("PUMPPORTAL_WS", "1") != "0":
        feed = PumpPortalFeed(cfg["universe"].get("pumpportal_recent_migrations", 60)).start()
    desk = Desk(cfg, feed=feed)
    log.info("PAPER desk up: db=%s balance=$%.2f open=%d", desk.db.kind, desk.book.equity(), len(desk.book.open))
    from . import tradelog   # one-time dump of closed trades to the logs (study data without dashboard access)
    tradelog.dump_history_once(desk.db)
    from . import ops   # one-time operator actions (guarded by a meta flag)
    ops.close_old_once(desk)
    ops.reset_scoreboard_once(desk)
    from .progress import install_summary_hook, install_version_tag  # progress scorecard + per-trade config version
    install_version_tag(desk)
    install_summary_hook(desk)
    _orig_summary_headline = desk.summary

    def _summary_with_headline():  # headline P&L = current round vs its $100 start; calendar-day P&L kept as today_*
        s = _orig_summary_headline()
        try:
            r = getattr(desk, "rounds", None)
            if r is not None:
                s["headline"] = r.headline()
                from .rounds import comparison
                s["round_comparison"] = comparison(desk)
        except Exception as e:
            s["headline"] = {"error": str(e)[:200]}
        return s
    desk.summary = _summary_with_headline
    from .revival import install as install_revival  # second PAPER strategy: older memecoins picking back up
    install_revival(desk)
    desk.start_when_leader()
    from .telegram import start_telegram  # Telegram live feed (no-op unless TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID are set)
    tg = start_telegram(desk)
    try:   # multi-chain execution engine (trader/): paper only, own daemon thread, leader only, never raises here
        from trader.service import start_trader
        start_trader(desk, tg)
    except Exception as e:
        log.warning("trader engine not started: %s", e)
    if tg is not None:  # auto-tuner / round summaries go to Telegram (queued, never blocks trading)
        import html as _html
        desk.tuner_notify = lambda text: tg.send(_html.escape(text, quote=False))  # Telegram parse_mode=HTML
    _orig_summary = desk.summary

    def _summary_with_rounds():  # expose round + tuner state in /api/summary (for the scorecard)
        s = _orig_summary()
        try:
            desk.rounds._tag_untagged()
            s["rounds"], s["tuner"] = desk.rounds.summary(), desk.tuner.summary()
            s["decisions"] = desk.decisions_view()
            try:
                from .conviction import learned_summary
                s["brain"] = learned_summary(desk.db)
            except Exception as e:
                s["brain"] = {"error": str(e)[:120]}
        except Exception as e:
            s["rounds"] = {"error": str(e)[:200]}
        return s
    desk.summary = _summary_with_rounds
    serve(desk, int(os.environ.get("PORT", "8080")))


if __name__ == "__main__":
    main()
