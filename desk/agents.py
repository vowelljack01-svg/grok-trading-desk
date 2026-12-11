"""The six-role pipeline. Each role is a separate class with a narrow interface:

  SCOUT    finds candidates. It cannot approve, size, or execute (Candidate has no size; it holds no book/executor).
  ANALYST  re-checks the signal on fresh data and sets the initial stop / trail activation.
  SKEPTIC  tries to kill the trade: hard filters + RugCheck mint/freeze authority, holders, creator history.
  RISK     the only role that can create a Ticket. It can only shrink size or reject; it locks the desk at the daily loss limit.
  EXECUTOR accepts only Risk-sealed tickets and makes SIMULATED fills (slippage + fees). No real orders exist.
  LOGGER   (logger.AuditLog) append-only hash-chained audit of every decision.
"""
import collections, datetime, re, time
from dataclasses import dataclass, field
from . import clock, copycat, costs, exits, strategy

_RISK_SEAL = object()  # only RiskAgent holds this; Executor refuses tickets without it


@dataclass(frozen=True)
class Candidate:
    mint: str
    symbol: str
    stage: str
    token: dict
    signal: dict
    proposed_at: str


@dataclass(frozen=True)
class Analysis:
    candidate: Candidate
    verdict: str            # SUPPORTED | NOISE
    token: dict
    stop: float
    activation_price: float
    checks: dict
    reasons: list


@dataclass(frozen=True)
class SkepticReport:
    verdict: str            # CLEARED | CHALLENGED | REJECTED
    hard: list
    soft: list
    holders: dict


@dataclass(frozen=True)
class Ticket:
    trade_id: str
    analysis: Analysis
    skeptic: SkepticReport
    token: dict
    size_usd: float
    stop: float
    caps: dict
    binding: str
    risk_at_stop_usd: float
    slippage_pct: float
    fee_pct: float
    expires_at: str
    seal: object = field(repr=False, compare=False, default=None)
    tuner: dict = field(default=None, compare=False)


class _Agent:
    name = "?"

    def __init__(self, desk):
        self.cfg, self.md, self.db, self.audit = desk.cfg, desk.md, desk.db, desk.audit
        self.cycle = lambda: desk.cycle_no
        self.desk = desk

    def log(self, mint, symbol, verdict, reasons, data=None, ref=None):
        if verdict == "NOT_FILLED":   # REJECT_SUMMARY shows the executor's real reason (Dec 9: was "executor/tape said no")
            self.last_reject = "executor: " + str((list(reasons) or ["?"])[0])
        self.db.insert("signals", {"ts": clock.iso(), "cycle": self.cycle(), "trade_ref": ref, "mint": mint, "symbol": symbol,
                                   "agent": self.name, "verdict": verdict, "reasons": list(reasons), "data": data or {}})
        self.audit.append(self.name, verdict, ref or mint, {"symbol": symbol, "reasons": list(reasons)})


class Scout(_Agent):
    """Ranks the universe. Returns (candidates, snapshot_rows). Bonding-curve coins are watched + logged, never proposed."""
    name = "SCOUT"

    def _awake(self, tok):
        w = (self.cfg.get("scout") or {}).get("wide_calls") or {}
        if not w.get("on", True):
            return False
        b, s = tok.get("buys_5m") or 0, tok.get("sells_5m") or 0
        return ((tok.get("vol_5m") or 0) >= float(w.get("min_vol_5m", 1500)) and b + s >= int(w.get("min_txns_5m", 20))
                and b >= s * float(w.get("min_buy_ratio", 0.9)) and (tok.get("liq_usd") or 0) >= float(w.get("min_liq", 8000)))

    def scan(self, tokens, held_mints, recent_mints):
        rows, cands = [], []
        cr = getattr(self.desk, "convrun", None)
        conv_any = bool(cr is not None and cr.live and cr.cfg.get("any_coin", True))
        sm_ = getattr(self.desk, "smart", None)
        try:   # SMART-MONEY CALLS (ROADMAP call channel #3): coins tracked wallets just bought go to the AI as their own source
            smart_set = set(sm_.recent_mints()) if sm_ is not None else set()
        except Exception:
            smart_set = set()
        smart_cands = []
        from . import data as data_
        grad_max = float((self.cfg.get("scout") or {}).get("graduation_call_min", 30))
        for tok in tokens:
            sig, why = strategy.signal(tok, self.cfg)
            fails = strategy.filters(tok, self.cfg)
            if tok["mint"] in held_mints:
                verdict, reasons = "holding", ["already in a trade"]
            elif tok["mint"] in recent_mints:
                verdict, reasons = "cooldown", [f"traded/proposed in last {self.cfg['scout']['cooldown_minutes']}m"]
            elif fails:
                verdict, reasons = ("watch only" if tok["stage"] == "bonding_curve" else "skip"), fails
            elif conv_any and tok.get("conv_tier_scan") == "top":
                # volume brain (Dec 8): the conviction model can approve ANY scanned coin, not only the momentum-signal /
                # active-playbook ones, so trade flow never depends on one strategy
                sig = {**(sig or {}), "strength": 100.0 + float(tok.get("p_runner_scan") or 0) * 100, "source": "conviction",
                       "text": f"conviction top tier: P(runner) {float(tok.get('p_runner_scan') or 0):.0%}, 5m buys "
                               f"{tok.get('buys_5m')} / sells {tok.get('sells_5m')}, 5m vol ${tok.get('vol_5m') or 0:,.0f}"}
                verdict, reasons = "candidate", [sig["text"]]
            elif not sig and tok["mint"] in smart_set:
                sig = {"strength": 0.0, "source": "smart_money", "text": "tracked smart wallets just bought and still hold"}
                verdict, reasons = "candidate", [sig["text"]]
            elif not sig and data_.LAST_SRC.get(tok["mint"]) == "pumpportal:migration" \
                    and float(tok.get("pair_age_min") or 999) <= grad_max:
                # GRADUATION CALLS (ROADMAP call channel #4): fresh pump.fun graduations from PumpPortal go to the AI
                sig = {"strength": 0.0, "source": "graduation", "text": f"just graduated from pump.fun "
                                                                         f"({float(tok.get('pair_age_min') or 0):.0f}m ago)"}
                verdict, reasons = "candidate", [sig["text"]]
            elif not sig and data_.LAST_SRC.get(tok["mint"]) == "stream:hot":
                # STREAM HOT CALLS (Jack Dec 11 10:29 PM CT "can the call bot feed more coins?"): one of the busiest coins
                # on our own pump.fun stream (real-size wallets). These used to ride in as fake 'migrations'.
                sig = {"strength": 0.0, "source": "stream_hot", "text": f"busiest on the pump.fun stream: 5m vol "
                       f"${tok.get('vol_5m') or 0:,.0f}, 5m buys {tok.get('buys_5m')} / sells {tok.get('sells_5m')}, "
                       f"1h {tok.get('chg_1h') or 0:+.0f}%"}
                verdict, reasons = "candidate", [sig["text"]]
            elif not sig and self._awake(tok):
                # WIDE CALLS (Jack Dec 9 6:45 PM CT "we need way more calls"): an awake coin with buyers in front goes to
                # the AI even when the 1h/5m momentum lines say no; dips and bases were never called before.
                sig = {"strength": -1.0, "source": "awake", "text": f"awake: 5m vol ${tok.get('vol_5m') or 0:,.0f}, "
                       f"5m buys {tok.get('buys_5m')} / sells {tok.get('sells_5m')}, 1h {tok.get('chg_1h') or 0:+.0f}%, "
                       f"5m {tok.get('chg_5m') or 0:+.1f}% ({why})"}
                verdict, reasons = "candidate", [sig["text"]]
            elif not sig:
                verdict, reasons = "waiting", [why]
            else:
                verdict, reasons = "candidate", [sig["text"]]
            rows.append({"tok": tok, "sig": sig, "verdict": verdict, "reasons": reasons})
            if verdict == "candidate":
                (smart_cands if sig.get("source") in ("smart_money", "graduation", "stream_hot") else cands).append(
                    Candidate(tok["mint"], tok["symbol"], tok["stage"], tok, sig, clock.iso()))
        cands.sort(key=lambda c: -c.signal["strength"])
        cands = cands[: self.cfg["scout"]["max_candidates_per_cycle"]] + smart_cands[:6]
        try:   # FUNNEL + MOVERS: what the scout saw and why the biggest movers were or weren't called
            import json as _j, logging as _lg
            fun = collections.Counter(r["verdict"] for r in rows)
            fun["called"] = len(cands)
            mv = sorted(rows, key=lambda r: -(r["tok"].get("chg_1h") or 0))[:8]
            _lg.getLogger("desk.scout").info("SCOUT_FUNNEL %s", _j.dumps({"n": len(rows), **fun, "movers": [
                {"sym": r["tok"].get("symbol"), "c1h": r["tok"].get("chg_1h"), "c5": r["tok"].get("chg_5m"),
                 "v": r["verdict"], "why": str((r["reasons"] or [""])[0])[:60],
                 "called": any(c.mint == r["tok"]["mint"] for c in cands)} for r in mv]}))
        except Exception:
            pass
        for c in cands:
            self.log(c.mint, c.symbol, "PROPOSE", [c.signal["text"]], {"signal": c.signal})
        return cands, rows


class Analyst(_Agent):
    name = "ANALYST"

    def review(self, c: Candidate):
        tok = self.md.lookup([c.mint]).get(c.mint)
        reasons = []
        if not tok:
            a = Analysis(c, "NOISE", c.token, 0, 0, {}, ["price data vanished"])
            self.log(c.mint, c.symbol, a.verdict, a.reasons)
            return a
        sig, why = strategy.signal(tok, self.cfg)
        drift = abs(tok["price_usd"] - c.token["price_usd"]) / c.token["price_usd"] * 100
        s = self.cfg["strategy"]
        stage_cfg = self.cfg["filters"][tok["stage"]]
        checks = {"signal_still_present": sig is not None or (c.signal or {}).get("source") in ("waitlist", "conviction", "second_wave", "higher_low", "manual", "desk_call"),
                  "price_drift_ok": drift <= s["max_entry_drift_pct"],
                  "stage_tradeable": tok["stage"] in s["trade_stages"],
                  "still_trading": tok["buys_5m"] + tok["sells_5m"] >= stage_cfg["min_txns_5m"]}
        if not checks["signal_still_present"]:
            reasons.append(f"signal gone: {why}")
        if not checks["price_drift_ok"]:
            reasons.append(f"price moved {drift:.1f}% since scout")
        if not checks["stage_tradeable"]:
            reasons.append(f"stage {tok['stage']} not traded")
        if not checks["still_trading"]:
            reasons.append("trading dried up")
        px = tok["price_usd"]
        a = Analysis(c, "SUPPORTED" if all(checks.values()) else "NOISE", tok,
                     stop=px * (1 - s["stop_pct"] / 100), activation_price=px * (1 + s["activation_pct"] / 100),
                     checks=checks, reasons=reasons or [(sig or c.signal)["text"]])
        self.log(c.mint, c.symbol, a.verdict, a.reasons, {"checks": checks, "price": px, "stop": a.stop, "activation": a.activation_price})
        return a


class Skeptic(_Agent):
    name = "SKEPTIC"

    @staticmethod
    def _soft_flags(hc, sk):
        f = []
        if hc.get("rugged"):
            f.append("flagged rugged by RugCheck")
        if hc.get("danger_risks"):
            f.append("RugCheck danger: " + ", ".join(hc["danger_risks"][:3]))
        if hc.get("top1_pct") is not None and hc["top1_pct"] > sk["max_top1_pct"]:
            f.append(f"top holder owns {hc['top1_pct']}%")
        if (hc.get("top10_pct") or 0) > sk["max_top10_pct"]:
            f.append(f"top 10 holders own {hc['top10_pct']}%")
        if hc.get("creator_pct") is not None and hc["creator_pct"] > sk["max_creator_pct"]:
            f.append(f"creator still holds {hc['creator_pct']}%")
        if (hc.get("creator_tokens") or 0) > sk["max_creator_tokens"]:
            f.append(f"serial launcher: creator made {hc['creator_tokens']} tokens")
        if hc.get("warn_risks"):
            f.append("RugCheck warnings: " + ", ".join(hc["warn_risks"][:3]))
        if hc.get("insider_holders"):
            f.append(f"{hc['insider_holders']} insider-flagged holder(s)")
        return f

    @staticmethod
    def rug_hard(hc, sk):
        """Rug hard skips (Dec 7). Checked on 368 closed trades: RugCheck 'Single holder ownership' / top holder > 30% /
        flagged rugged hit 20 trades: 3 of the 13 -50%..-100% blowups (MUSK WOW -97%, Taylor -96%, PISS -77%), 4 winners
        (TESLA SI +98%, GOV WASTE +20%, GTA6 +5%, ANSEM +5%), -17%/trade, -$3.57 net; since round 3: 8 trades, -34%/trade,
        2 of 4 blowups, 1 winner. Milder flags (top-10 > 50%, LP unlocked, holder correlation, RugCheck score >= 40) did
        BETTER than clean coins (30 trades, 57% WR, +$0.67) so they stay logged flags, not skips or penalties."""
        if not sk.get("rug_hard_enabled", True):
            return []
        out = []
        if hc.get("rugged"):
            out.append("rug: flagged rugged by RugCheck")
        top1 = hc.get("top1_pct")
        if any("single holder" in (r or "").lower() for r in (hc.get("danger_risks") or [])) or \
                (top1 is not None and top1 > sk.get("rug_max_top1_pct", 30)):
            out.append(f"rug: one wallet holds {top1}% of supply")
        return out

    def review(self, a: Analysis):
        sk = self.cfg["skeptic"]
        hard = list(strategy.filters(a.token, self.cfg))
        cc = copycat.check(a.candidate.mint, a.token, cfg=self.cfg.get("copycat"))
        if cc:
            hard.append(cc)
        soft = []
        if a.verdict != "SUPPORTED":
            hard.append("analyst called it noise")
        # the AI trader gets analyst-"noise" calls too (call channel), so those still get the RugCheck holder/authority read:
        # only a real hard filter (copycat, liquidity...) skips it (Dec 9: noise calls reached the AI without rug gates)
        real_hard = [h for h in hard if h != "analyst called it noise"]
        hc = self.md.holder_check(a.candidate.mint) if not real_hard else {"available": False, "error": "skipped (already rejected)"}
        if not hc.get("available"):
            if not real_hard:
                (hard if sk.get("require_rugcheck", True) else soft).append(f"RugCheck unavailable ({hc.get('error')}) - holders/authorities unchecked")
        elif sk.get("hard_only"):
            # Learning mode: only reject coins that may be unsellable. Everything else is logged as a flag on the trade.
            for key, label in (("mint_authority", "mint authority not revoked"), ("freeze_authority", "freeze authority not revoked")):
                if hc.get(key):
                    hard.append(label)
            kws = [k.lower() for k in sk.get("hard_risk_keywords", ["honeypot"])]
            hits = [r for r in (hc.get("danger_risks") or []) + (hc.get("warn_risks") or []) if any(k in (r or "").lower() for k in kws)]
            if hits:
                hard.append("honeypot risk: " + ", ".join(hits[:3]))
            hard += self.rug_hard(hc, sk)
            soft += self._soft_flags(hc, sk)
        else:
            if hc["mint_authority"]:
                hard.append("mint authority not revoked")
            if hc["freeze_authority"]:
                hard.append("freeze authority not revoked")
            if hc["rugged"]:
                hard.append("flagged rugged by RugCheck")
            if hc["danger_risks"] and sk["reject_on_danger_risks"]:
                hard.append("RugCheck danger: " + ", ".join(hc["danger_risks"][:3]))
            if hc["top1_pct"] is not None and hc["top1_pct"] > sk["max_top1_pct"]:
                hard.append(f"top holder owns {hc['top1_pct']}%")
            if (hc["top10_pct"] or 0) > sk["max_top10_pct"]:
                hard.append(f"top 10 holders own {hc['top10_pct']}%")
            if hc["creator_pct"] is not None and hc["creator_pct"] > sk["max_creator_pct"]:
                hard.append(f"creator still holds {hc['creator_pct']}%")
            if (hc.get("creator_tokens") or 0) > sk["max_creator_tokens"]:
                hard.append(f"serial launcher: creator made {hc['creator_tokens']} tokens")
            if hc["launchpad"] not in (None, "pump_fun") and not a.candidate.mint.endswith("pump"):
                hard.append("pump.fun origin not confirmed")
            if hc["warn_risks"] and sk["challenge_on_warnings"]:
                soft.append("RugCheck warnings: " + ", ".join(hc["warn_risks"][:3]))
            if hc["insider_holders"]:
                soft.append(f"{hc['insider_holders']} insider-flagged holder(s)")
        verdict = "REJECTED" if hard else "CHALLENGED" if soft else "CLEARED"
        r = SkepticReport(verdict, hard, soft, hc)
        self.log(a.candidate.mint, a.candidate.symbol, verdict, hard + soft or ["no objections"], {"holders": hc})
        return r


class Risk(_Agent):
    name = "RISK"

    def __init__(self, desk):
        super().__init__(desk)
        self.book = desk.book

    def pump_cash(self):
        """Cash the pump.fun strategy may use (revival install may override to reserve revival's budget share)."""
        return self.book.cash

    def review(self, a: Analysis, sk: SkepticReport):
        c = a.candidate
        self.last_reject = None
        reject = lambda reasons: (setattr(self, "last_reject", "risk: " + str((reasons or ["?"])[0])),
                                  self.log(c.mint, c.symbol, "REJECTED", reasons), None)[2]
        if sk.verdict == "REJECTED" or a.verdict != "SUPPORTED":
            return reject(["upstream rejection"])
        if self.book.enforce_daily_loss():
            return reject([self.book.lock_state()[1] or "desk locked"])
        if self.book.loss_streak()["paused"]:
            return reject(["paused after loss streak"])
        tok = self.md.lookup([c.mint]).get(c.mint)
        if not tok:
            return reject(["price data vanished"])
        st = self.cfg["filters"][tok["stage"]]
        slip, fee = st["slippage_pct"] / 100, st["fee_pct"] / 100
        entry = tok["price_usd"] * (1 + slip)
        stop = a.stop
        if tok["price_usd"] <= stop:
            return reject(["price already through the stop"])
        loss_frac = (entry - stop * (1 - slip)) / entry + 2 * fee
        r = self.cfg["risk"]
        eq = self.book.equity()
        caps = {"per_coin_cap": eq * r["per_coin_cap_pct"] / 100,
                "total_exposure": max(0.0, eq * r["max_total_exposure_pct"] / 100 - self.book.exposure()),
                "cash": max(0.0, self.pump_cash() / (1 + fee))}
        if r.get("per_trade_pct_of_equity"):
            caps["per_trade_target"] = eq * r["per_trade_pct_of_equity"] / 100
            # first tune (2026-12-07): bonding-curve trades lose via gap-through stops (24/29 stop-outs, avg -27%);
            # halve their size. RISK still applies every cap, so this can only shrink.
            caps["per_trade_target"] *= float((r.get("stage_size_mult") or {}).get(tok["stage"], 1.0))
        if r.get("risk_per_trade_check_enabled", True):
            caps["risk_per_trade"] = eq * r["max_risk_per_trade_pct"] / 100 / loss_frac
        # hard cap (owner, Dec 7): no paper position above 3% of the coin's market cap at entry -- keeps sizes realistic as
        # the wallet scales to $100 trades. Skip if the capped size is below the minimum trade size (checked below).
        mcap_pct = float(r.get("max_pct_of_mcap", 3.0) or 0)
        if mcap_pct and tok.get("mcap"):
            caps["mcap_cap"] = tok["mcap"] * mcap_pct / 100
        mult = st.get("min_liq_multiple_of_size") or 0
        if mult:
            caps["liquidity"] = (tok.get("liq_usd") or 0) / mult
        # pool cap (Dec 8, old-bot rule + Grok): never more than max_pct_of_liq % of the pool, so a fill and an exit stay
        # realistic as sizes grow (round 6: 17 trades of $40+ in thin pools, 1 win, -$170). Applies when a pool is known.
        liq_pct = float(r.get("max_pct_of_liq", 2.5) or 0)
        if liq_pct and (tok.get("liq_usd") or 0) > 0:
            caps["pool_cap"] = tok["liq_usd"] * liq_pct / 100
        tuner_info = {}
        tuner = getattr(self.desk, "tuner", None)
        if tuner is not None:
            base = float((r.get("stage_size_mult") or {}).get(tok["stage"], 1.0))
            tmult, skip, tuner_info = tuner.entry_adjust(tok, base=base)
            cr_ = getattr(self.desk, "convrun", None)
            if skip and cr_ is not None and cr_.overrides(tok):
                # the tuner disabled this segment for the old strategies; the conviction model's top tier is its own,
                # walk-forward-tested entry rule and is sized by its proof ladder, so it is not blocked here
                tmult, skip, tuner_info = base, None, {**(tuner_info or {}), "tuner_skip_overridden": True}
            if skip:
                return reject([skip])
            if "per_trade_target" in caps:
                caps["per_trade_target"] *= tmult   # auto-tuner multiplier on top of the config stage multiplier
            tuner_info = {**tuner_info, "tuner_mult": tmult}
        binding = min(caps, key=caps.get)
        size = round(caps[binding], 2)          # start at the largest allowed and only ever shrink
        if size < r["min_trade_usd"]:
            if binding == "per_trade_target" and min(
                    v for k, v in caps.items() if k != "per_trade_target") >= r["min_trade_usd"]:
                size = r["min_trade_usd"]          # a soft size target (stage / tuner shrink) never drops a trade below the minimum
            else:
                return reject([f"size ${size:.2f} below minimum ({binding} binding)"])
        fails = strategy.filters(tok, self.cfg, size_usd=size)
        if fails:
            return reject(fails)
        brain = getattr(self.desk, "brain", None)
        decision = None
        if brain is not None:
            decision = brain.decide(tok, c.signal, flags=len(sk.soft or []))
        sm = getattr(self.desk, "smart", None)
        if decision and sm is not None:   # smart-money + live trade-flow inputs (no API calls), recorded for traded AND skipped
            try:
                decision = {**decision, "inputs": {**(decision.get("inputs") or {}), **sm.features(tok)}}
            except Exception as e:
                __import__("logging").getLogger("desk.smartmoney").warning("smart-money features failed: %s", e)
        r5 = getattr(self.desk, "r5", None)
        if decision and r5 is not None:   # round-5 upgrades: narrative tags, entry-model prediction, spike flag
            decision = r5.annotate(tok, decision)
        cr = getattr(self.desk, "convrun", None)
        if decision and cr is not None:   # learned conviction: P(runner) + tier (top: hold, middle: scalp, bottom: skip)
            decision = cr.annotate(tok, decision)
            decision = cr.approve(decision)   # top tier enters whatever the playbook brain said (any coin, any strategy)
        lab = getattr(self.desk, "lab", None)
        if decision and lab is not None:
            try:
                lab.observe(tok, decision)   # shadow lab: every rule variant decides on this coin too (no money)
            except Exception as e:
                __import__("logging").getLogger("desk.shadowlab").warning("observe failed: %s", e)
        if decision and decision["size_mult"] > 0:
            # consistency sizing: market heat x rolling edge (both bounded; RISK caps still apply after)
            rg, ed = getattr(self.desk, "regime", None), getattr(self.desk, "edge", None)
            rmult, paused, heat = rg.entry() if rg is not None else (1.0, None, None)
            emult, einfo = ed.mult(decision.get("playbook")) if ed is not None else (1.0, {})
            if paused:
                return reject([f"market regime: {paused} - new entries paused"])
            blk = (cr.entry_block(decision) if cr is not None else None) or \
                (r5.entry_block(decision) if r5 is not None else None)   # r5: only flags switched on at a round start
            if blk:
                return reject([blk])
            tuner_info = {**tuner_info, "regime_heat": heat, "regime_mult": rmult, "edge_mult": emult, "edge": einfo}
        if decision:
            # multi-factor entry brain: enter / enter small / wait for pullback or confirmation / skip / explore
            tuner_info = {**tuner_info, "brain": decision}
            if decision["size_mult"] <= 0:
                sh = getattr(self.desk, "shadow", None)
                if sh is not None:
                    sh.add(tok, decision)     # counterfactual: follow what this skipped/waited setup does next
                self.last_reject = f"brain {decision['action']}: " + str((decision.get("reasons") or ["?"])[0])
                self.log(c.mint, c.symbol, "WAITING" if decision["action"].startswith("wait") else "REJECTED",
                         [f"brain: {decision['action']} ({decision['playbook']}, score {decision['ev']:+.1f})"] + decision["reasons"],
                         {"brain": {k: decision[k] for k in ("action", "playbook", "ev", "reasons", "version")}})
                return None
            others = min([v for k, v in caps.items() if k != "per_trade_target"] or [size])
            conv_mod = getattr(self.desk, "conviction", None)
            conv = conv_mod.evaluate(decision, tok, sk.holders) if conv_mod is not None and conv_mod.cfg["sizing"] else None
            if conv:
                # conviction sizing: level -> share of equity (high only goes above ~10% once its bucket proved itself);
                # never above RISK's caps or conviction.max_frac of equity
                eq = self.book.equity()
                target = eq * min(conv_mod.size_frac(conv["level"]), conv_mod.cfg["max_frac"])
                hard_caps = dict(caps)
                if conv["level"] == "high" and "per_coin_cap" in hard_caps:
                    hard_caps["per_coin_cap"] = max(hard_caps["per_coin_cap"], eq * conv_mod.cfg["max_frac"])
                others = min([v for k, v in hard_caps.items() if k != "per_trade_target"] or [target])
                cmult = tuner_info.get("regime_mult", 1.0) * tuner_info.get("edge_mult", 1.0)
                size = round(min(target * cmult, others) * decision["size_mult"], 2)
                decision = {**decision, "conviction": conv}
                tuner_info = {**tuner_info, "brain": decision}
                if size < r["min_trade_usd"] and others >= r["min_trade_usd"]:
                    size = r["min_trade_usd"]
                elif size < r["min_trade_usd"]:
                    return reject([f"size ${size:.2f} below minimum"])
            else:
                cmult = tuner_info.get("regime_mult", 1.0) * tuner_info.get("edge_mult", 1.0)
                size = round(min(size * decision["size_mult"] * cmult, others), 2)
                if size < r["min_trade_usd"]:
                    if others < r["min_trade_usd"]:
                        return reject([f"size ${size:.2f} below minimum"])
                    size = r["min_trade_usd"]    # brain shrink never drops below the minimum trade size
            tsz = cr.tier_size(decision, self.book.equity(), caps, tuner_info.get("regime_mult", 1.0),
                               tuner_info.get("edge_mult", 1.0), r["min_trade_usd"],
                               explore=bool(tuner_info.get("tuner_explore"))) if cr is not None else None
            if tsz is not None:   # learned conviction tier sets the size: scalp ~$5, proven top-tier holds $10-20 (caps still apply)
                if tsz[0] is None:
                    return reject([tsz[1]])
                size = tsz[0]
                binding = tsz[2] or binding
                decision = {**decision, "tier_size": tsz[1]}
                tuner_info = {**tuner_info, "brain": decision}
        # size governor (round-6 fix): pool depth x round drawdown brake, pool cap; only shrinks, $5 minimum kept
        from . import sizing
        gsize, gnote, gskip = sizing.govern(tok, size, r["min_trade_usd"], self.desk, self.cfg)
        if gskip:
            return reject([gskip])
        if gsize is not None and gsize < size:
            size, binding = gsize, "governor"
        if gnote:
            tuner_info = {**tuner_info, "size_note": gnote}
        smult = float((c.signal or {}).get("size_mult") or 1.0)
        if smult > 1.0:   # strong meta comeback (desk/metawave.py, 401K9): real size, still under the pool and coin caps
            d_ = sizing.depth_usd(tok, self.desk, self.cfg)
            pcap = d_ * sizing.cfg_of(self.cfg)["max_pct_of_liq"] / 100 if d_ else size
            new_ = round(min(size * smult, pcap, caps.get("per_coin_cap", size * smult), caps.get("cash", size * smult),
                           caps.get("total_exposure", size * smult) * 0.98), 2)
            if new_ > size:
                tuner_info = {**tuner_info, "size_note": f"{tuner_info.get('size_note') or ''}; meta comeback x{smult:g} -> ${new_:.2f}",
                              "pre_mult_size": size}
                size, binding = new_, "meta_comeback"
        # round guard: hard drawdown brake / cooldown / profit floor, and risk sized off the realistic (gapped) stop
        guard = getattr(self.desk, "guard", None)
        if guard is not None and guard.cfg["enabled"]:
            from . import roundguard
            blk, force_min = guard.check(decision, tuner_info.get("regime_heat"))
            if blk:
                return reject([blk])
            rcap = roundguard.risk_cap_usd(guard.cfg, self.book.equity())
            if force_min and size > r["min_trade_usd"]:
                size, binding = r["min_trade_usd"], "round_guard"
            elif size > rcap:
                size, binding = round(max(r["min_trade_usd"], rcap), 2), "risk_at_gapped_stop"
            tuner_info = {**tuner_info, "size_note": (tuner_info.get("size_note") or "") +
                          f"; guard {guard.state.get('mode')} (round down {guard.state.get('dd_pct', 0):.1f}%), risk cap ${rcap:.2f}"}
        # price impact against pool depth (bigger sizes on a $500 wallet walk the curve): added to the stage's flat slippage,
        # per side; the executor fills and every exit marks with this slippage
        imp = costs.impact_pct(tok, size, self.desk, self.cfg)
        slip_pct = round(st["slippage_pct"] + imp, 3)
        loss_frac += 2 * imp / 100
        tuner_info = {**tuner_info, "impact_pct": imp}
        tid = f"{re.sub('[^A-Za-z0-9]', '', c.symbol)[:8] or 'X'}-{c.mint[:4]}-{clock.now():%Y%m%d%H%M%S}"
        t = Ticket(tid, a, sk, tok, size, stop, {k: round(v, 2) for k, v in caps.items()}, binding,
                   round(size * loss_frac, 2), slip_pct, st["fee_pct"],
                   clock.iso(clock.now() + datetime.timedelta(seconds=60)), seal=_RISK_SEAL, tuner=tuner_info)
        why = []
        if decision:
            why = [f"brain: {decision['action']} as {decision['playbook']} (score {decision['ev']:+.1f})"] + decision["reasons"]
        if decision and decision.get("conviction"):
            cv = decision["conviction"]
            why = why + [f"conviction {cv['level']} ({cv['conviction']:+.1f}): " + ", ".join(cv["top"]) + f" -> {cv['style']}"]
        if caps.get("mcap_cap") is not None and (size >= caps["mcap_cap"] - 0.01 or binding == "mcap_cap"):
            why.append(f"size capped at {mcap_pct:g}% of market cap (${caps['mcap_cap']:.2f} of ${tok['mcap']:,.0f})")
            __import__("logging").getLogger("desk.risk").info("%s: market-cap cap binds, size $%.2f (mcap $%.0f)", c.symbol, size, tok["mcap"])
        if imp >= 0.5:
            why.append(f"price impact {imp:.1f}% per side vs pool depth (slippage {slip_pct:.1f}%)")
        self.log(c.mint, c.symbol, "APPROVED", [f"${size:.2f} ({binding} binding), risk ${t.risk_at_stop_usd:.2f}"] + why,
                 {"caps": t.caps, "stop": stop, "brain": {k: decision[k] for k in ("action", "playbook", "ev", "version")} if decision else None},
                 ref=tid)
        return t

    @staticmethod
    def shrink(t: Ticket, new_size):
        """Risk may only reduce a ticket, never grow it."""
        if new_size > t.size_usd:
            raise ValueError("RISK may only reduce size")
        return Ticket(**{**t.__dict__, "size_usd": round(new_size, 2), "seal": _RISK_SEAL})


class Executor(_Agent):
    """Simulated fills only. There is no real-order code path (see desk/live.py)."""
    name = "EXECUTOR"

    def __init__(self, desk):
        super().__init__(desk)
        self.book, self.alerts = desk.book, desk.alerts

    def execute(self, t: Ticket):
        if not isinstance(t, Ticket) or t.seal is not _RISK_SEAL:
            raise PermissionError("EXECUTOR only accepts tickets created by RISK")
        c = t.analysis.candidate
        if clock.now() > clock.parse(t.expires_at):
            return self.log(c.mint, c.symbol, "NOT_FILLED", ["ticket expired"], ref=t.trade_id)
        locked, why = self.book.lock_state()
        if locked:
            return self.log(c.mint, c.symbol, "NOT_FILLED", [why], ref=t.trade_id)
        tok = self.md.lookup([c.mint]).get(c.mint)
        if not tok:
            return self.log(c.mint, c.symbol, "NOT_FILLED", ["price data vanished"], ref=t.trade_id)
        drift = abs(tok["price_usd"] - t.token["price_usd"]) / t.token["price_usd"] * 100
        if drift > self.cfg["strategy"]["max_entry_drift_pct"] or tok["price_usd"] <= t.stop:
            return self.log(c.mint, c.symbol, "NOT_FILLED", [f"price moved {drift:.1f}% since RISK"], ref=t.trade_id)
        r = self.cfg["risk"]
        eq = self.book.equity()
        if self.book.exposure() + t.size_usd > eq * r["max_total_exposure_pct"] / 100 * 1.0001:
            return self.log(c.mint, c.symbol, "NOT_FILLED", ["would breach max exposure"], ref=t.trade_id)
        rw = float(((self.cfg or {}).get("rebuy_wait") or {}).get("minutes", 0) or 0)
        if rw > 0 and (c.signal or {}).get("source") != "manual":
            # NO QUICK RE-BUYS (Jack, Dec 9 4:22 AM CT: "Why are we rebuying ... We need to buy and hold. Buy low sell high").
            # Re-buys within 60 min of closing the same coin lost in every slice (44 trades, -$39 of -$96 since the reset,
            # 11 of the 21 quick-exit rugs). The coin waits until rw minutes after our last close; manual buys are exempt.
            try:
                since = clock.iso(clock.now() - datetime.timedelta(minutes=rw))
                if self.desk.db.trades("mint=? AND status='closed' AND closed_at >= ?", (c.mint, since), limit=1):
                    return self.log(c.mint, c.symbol, "NOT_FILLED", [f"re-buy wait: sold this coin < {rw:.0f} min ago (buy and hold, no churn)"],
                                    ref=t.trade_id)
            except Exception:
                pass
        from . import tape   # last look at the live on-chain tape (desk/tape.py)
        pb_now = ((getattr(t, "tuner", None) or {}).get("brain") or {}).get("playbook")
        tape_ok, tape_why, tape_info = tape.check(self.desk, {**tok, "playbook": pb_now} if pb_now else tok, self.cfg)
        if not tape_ok:
            return self.log(c.mint, c.symbol, "NOT_FILLED", [f"tape: {tape_why}"], {"tape": tape_info}, ref=t.trade_id)
        try:   # early X read (score input, no gate): distinct accounts posting the CA since ~2 h before the pool opened
            from . import xread
            from . import plans as pl_
            pcx = pl_.conf(self.cfg)
            # read X only where +10 can change the plan (Grok #8 11:39Z: per-buy reads would blow the $10/month cap).
            # Scalps never wait on X; no read = no penalty.
            pre_ = pl_.score(tok, tape_info, None)["score"] if pcx["enabled"] else 999
            if xread.enabled() and pre_ >= float(pcx.get("x_min_score", pcx["day_at"] - 10)):
                age_ = float(tok.get("pair_age_min") or 0)
                # buy path stays fast (Grok #8 11:40/11:44Z): up to 5 pages inside ONE 6 s deadline (busy runners need
                # 3+ pages for growth_ok); slow reads stop at 6 s with growth_ok false. The study has no deadline.
                xc_ = {**self.cfg, "xread": {**((self.cfg or {}).get("xread") or {}), "max_pages": int(pcx.get("x_live_pages", 5)),
                                             "timeout_s": float(pcx.get("x_live_timeout_s", 3.0)),
                                             "deadline_s": float(pcx.get("x_live_deadline_s", 6.0))}}
                xr = xread.early_authors(c.mint, time.time() - (age_ + 120) * 60, xc_)
                if xr is not None:
                    tape_info = {**tape_info, "x_early": xr}
        except Exception:
            pass
        cbt = getattr(self.desk, "cbtrend", None)
        if cbt is not None:
            try:
                hit_ = cbt.hit(c.mint, c.symbol)
                if hit_:
                    tape_info = {**tape_info, "cb_trend": hit_}
            except Exception:
                pass
        px = tape.fill_ref(tok, tape_info, self.cfg)
        pay = tape.pay_px(tok, tape_info, self.cfg) if tape_info.get("live") else px
        if pay > px:
            tape_info = {**tape_info, "pay_px": pay}   # chasing: charged at the live price, stops stay on the quote
        fill = max(px, pay) * (1 + t.slippage_pct / 100)
        ffee = costs.fixed_fee_usd(self.desk, self.cfg)   # flat Solana tx cost (network + priority + tip) per swap
        s = self.cfg["strategy"]
        tuner_ = getattr(self.desk, "tuner", None)
        variant = tuner_.exit_variant(tok["stage"]) if tuner_ is not None else "baseline"
        vp = exits.variant_params(variant, s)
        dec = (getattr(t, "tuner", None) or {}).get("brain")
        if dec:   # the playbook's exit plan replaces the stage-level exit variant
            vp = {**vp, **{k: dec["plan"].get(k) for k in ("stop_pct", "activation_pct", "trail_pct", "time_stop_minutes",
                                                           "no_green_minutes")}}
            variant = f"playbook:{dec['playbook']}"
            cv0 = dec.get("conviction") or {}
            if cv0.get("style") == "hold":     # HOLD: wider trail, a third out at 2x, longer time stop
                from .conviction import Conviction
                vp = {**vp, **Conviction.HOLD_PLAN}
        # levels key off the price actually paid (Grok, Dec 8: the fill averaged +2.8% over the quote, so a -12% stop on the
        # quote was really ~-14.6% and +10% partials were ~+7%). Stop, targets, profit locks and %s all measure from the fill.
        base = fill if (self.cfg.get("strategy") or {}).get("levels_from_fill", False) else px
        tape_info = {**tape_info, "quote_px": px}
        trade = {"id": t.trade_id, "mint": c.mint, "symbol": c.symbol, "stage": tok["stage"], "pair": tok["pair"], "url": tok["url"],
                 "status": "open", "opened_at": clock.iso(), "entry_ref": base, "fill_price": fill, "qty": t.size_usd / fill,
                 "size_usd": t.size_usd, "slippage_pct": t.slippage_pct, "fee_pct": t.fee_pct,
                 "entry_fee": t.size_usd * t.fee_pct / 100 + ffee, "fixed_fee_usd": ffee, "stop": base * (1 - vp["stop_pct"] / 100), "activation_price": base * (1 + vp["activation_pct"] / 100),
                 "trail_pct": vp["trail_pct"],
                 "trail_armed": False, "trail_stop": None, "high_water": px, "low_water": px,
                 "last_mark": px, "last_mark_at": clock.iso(), "last_liq": tok.get("liq_usd"),
                 "liq_at_entry": tok.get("liq_usd"), "mcap_at_entry": tok.get("mcap"),
                 "signal": {**c.signal, "analyst_checks": t.analysis.checks, "skeptic": t.skeptic.verdict, "skeptic_soft": t.skeptic.soft,
                            "holders": t.skeptic.holders},
                 "ticket": {"caps": t.caps, "binding": t.binding, "risk_at_stop_usd": t.risk_at_stop_usd}}
        hc = t.skeptic.holders or {}
        flags = list(t.skeptic.hard) + list(t.skeptic.soft)
        trade.update(entry_chg_5m=tok.get("chg_5m"), entry_chg_1h=tok.get("chg_1h"), entry_vol_1h=tok.get("vol_1h"),
                     entry_pair_age_min=tok.get("pair_age_min"), entry_buys_5m=tok.get("buys_5m"), entry_sells_5m=tok.get("sells_5m"),
                     signal_strength=(c.signal or {}).get("strength"), entry_reason=(c.signal or {}).get("text"),
                     rugcheck_status=("ok" if hc.get("available") else "unavailable"), rugcheck_flags=flags,
                     exit_variant=variant, no_green_minutes=vp.get("no_green_minutes"),
                     profile=self.cfg.get("profile", "default"))
        if dec:
            trade.update(playbook=dec["playbook"], decision=dec["action"], entry_score=dec["ev"],
                         decision_reasons=dec["reasons"], entry_dist_high=dec.get("dist_high"), brain_version=dec["version"],
                         confirmed=bool(dec.get("confirmed")), time_stop_minutes=vp.get("time_stop_minutes"),
                         partial_tp_pct=dec["plan"].get("partial_tp_pct"), partial_frac=dec["plan"].get("partial_frac"),
                         partial_taken=False, realized_usd=0.0, sell_spike_ratio=dec["plan"].get("sell_spike_ratio"),
                         vol_fade_frac=dec["plan"].get("vol_fade_frac"), entry_candles=dec.get("candles"),
                         entry_flow=dec.get("flow"))
        trade["entry_vol_5m"] = tok.get("vol_5m")
        # never-green risk tag (Grok, Dec 7-8: never-greens have fewer 5m buys and lower mcap on both days); graded, not gated
        tape_info = {**tape_info, "ng_risk": bool((tok.get("buys_5m") or 0) < 100 and (tok.get("mcap") or 0) < 20000)}
        trade["entry_tape"] = tape_info
        sm_ = getattr(self.desk, "smart", None)
        if sm_ is not None and tape_info.get("top_buyers"):
            try:   # watch the entry's top buyers for the life of the trade (desk/holdreason.py key-holder signal)
                with (getattr(sm_, "lock", None) or __import__("threading").RLock()):
                    st_ = sm_.led.mints.get(c.mint)
                    if st_ is not None:
                        sols = tape_info.get("top_buyers_sol") or [0.0] * len(tape_info["top_buyers"])
                        st_["watch"] = {w: [0, 0.0, float(b)] for w, b in zip(tape_info["top_buyers"], sols)}
                        cr_ = st_.setdefault("crowd", {"seen": set(), "new": __import__("collections").deque(maxlen=5000)})
                        cr_["seen"].update(x[3] for x in st_.get("flow") or () if x[1])   # buyers already in at entry
            except Exception:
                pass
        if dec and dec["plan"].get("profit_locks") and not trade.get("profit_locks"):
            trade["profit_locks"] = dec["plan"]["profit_locks"]   # ride winners: stop ratchets up once a trade is green
        cv = (dec or {}).get("conviction")
        if cv:
            if cv.get("style") == "hold":
                from .conviction import Conviction
                trade.update(Conviction.hold_exits((dec or {}).get("plan") or {}, cv.get("level")))
            trade.update(conviction=cv["conviction"], conviction_level=cv["level"], conviction_top=cv["top"],
                         conviction_features=cv["features"], trade_style=cv["style"])
            cm = getattr(self.desk, "conviction", None)
            if cm is not None:
                trade["obs_key"] = cm.record_candidate(tok, {**dec, "size_mult": 1.0}, cv)
        from . import plans as plans_
        pc_ = plans_.conf(self.cfg)
        rh = runner_hold_plan(tok, self.cfg)
        if rh and pc_["enabled"]:   # conviction plans own the exits; the runner read is a score part
            trade["runner_tag"], rh = 1, None
        if rh:   # conviction hold on a coin that is already proving itself (Jack, Dec 8: "fumbled the bag on Shitcoin")
            trade.update(stop=base * (1 - rh["stop_pct"] / 100), activation_price=base * (1 + rh["activation_pct"] / 100),
                         trail_pct=rh["trail_pct"], time_stop_minutes=rh["time_stop_minutes"],
                         partial_tp_pct=rh["partial_tp_pct"], partial_frac=rh["partial_frac"],
                         profit_locks=rh["profit_locks"], trade_style="runner_hold")
        ch = core_hold_plan(self.desk, c.mint, tok, tape_info, self.cfg)
        if not ch and (c.signal or {}).get("style") == "meta_comeback":   # hold while the reasons hold (401K9)
            ch = {**CORE_HOLD, **((self.cfg or {}).get("core_hold") or {}), "why": (c.signal or {}).get("text", "meta comeback")[:200]}
        if ch and pc_["enabled"]:   # plans own the exits; the crowd-confirmed re-buy is kept as a note
            trade["entry_tape"] = {**trade["entry_tape"], "core": ch["why"]}
            ch = None
        if ch:   # re-buy on a coin whose crowd is still arriving: hold it as a core position (Jack, Dec 8: Shitcoin, HOE)
            trade.update(stop=base * (1 - ch["stop_pct"] / 100), activation_price=base * (1 + ch["activation_pct"] / 100),
                         trail_pct=ch["trail_pct"], time_stop_minutes=ch["time_stop_minutes"], partial_tp_pct=None,
                         partial_frac=None, profit_locks=ch["profit_locks"], sell_spike_ratio=None, vol_fade_frac=None,
                         trade_style="core_hold")
            trade["entry_tape"] = {**trade["entry_tape"], "core": ch["why"]}
        hs = hold_state(self.desk, trade, self.cfg)
        trade["hold_state"] = hs["state"]
        if pc_["enabled"]:   # CONVICTION PLANS (Jack, Dec 9): every trade = score -> fade / scalp / day hold / long hold
            plan_, pinfo_ = plans_.at_open(trade, tok, tape_info, tape_info.get("x_early"), self.cfg)
            if plan_ == "fade" and pc_["fade_live"] and (c.signal or {}).get("source") != "manual":   # only Jack's own Telegram buys skip fade
                return self.log(c.mint, c.symbol, "NOT_FILLED",
                                [f"fade: {pinfo_['why']} " if pinfo_.get("why") else f"fade: conviction score {pinfo_['score']} < {pc_['fade_below']} "
                                 f"({', '.join(f'{k} {v:+d}' for k, v in pinfo_['parts'].items() if v < 0) or 'weak'})"],
                                {"plan": pinfo_}, ref=t.trade_id)
            if plan_ == "fade":
                plan_ = "scalp"
            pre_ = float((t.tuner or {}).get("pre_mult_size") or 0)
            if plan_ not in ("day", "long") and 0 < pre_ < t.size_usd:
                # BIG SIZE ONLY ON HOLD PLANS (Jack, Dec 9 6:21 AM CT: UPDOG re-buy sized 3x, plan capped to scalp, -18% in 80 s).
                # A meta-comeback x size is for coins we mean to hold; a scalp (risk state, re-entry, low score) goes at normal size.
                t = Ticket(**{**t.__dict__, "size_usd": round(pre_, 2), "seal": _RISK_SEAL})
                trade.update(size_usd=t.size_usd, qty=t.size_usd / fill, entry_fee=t.size_usd * t.fee_pct / 100 + ffee)
                trade["entry_tape"] = {**(trade.get("entry_tape") or {}), "size_note": f"x size dropped: plan {plan_}"}
            plans_.stamp(trade, plan_, pinfo_)
            plans_.apply(trade, plan_, pc_, base=base)
            plans_.give_room(trade, pc_, base=base)
        try:   # CONVICTION BRAIN: write down the reasons to hold at the fill (desk/thesis.py)
            from . import thesis as thesis_
            thesis_.open_thesis(trade, tok, tape_info, self.cfg)
        except Exception:
            __import__("logging").getLogger("desk.thesis").exception("thesis open failed")
        dh = None if pc_["enabled"] else (deep_hold_plan(trade, self.cfg) if hs["state"] == "safe" or not hs["gate"] else None)
        if not dh and hs["state"] == "safe" and not pc_["enabled"]:
            dh = seasoned_hold_plan(trade, self.cfg)
            if dh:
                trade["trade_style"] = trade.get("trade_style") or "seasoned_hold"
        if dh:   # DEEP HOLD (Jack, Dec 8 6:48 PM CT): conviction coins ride 40-70% drawdowns; exits on thesis break only
            trade.update(stop=base * (1 - dh["floor_pct"] / 100), activation_price=base * (1 + dh["activation_pct"] / 100),
                         trail_pct=dh["trail_pct"], time_stop_minutes=dh["time_stop_minutes"], partial_tp_pct=None,
                         partial_frac=None, profit_locks=dh["profit_locks"], sell_spike_ratio=None, vol_fade_frac=None,
                         deep_hold=1, deep_floor_pct=dh["floor_pct"])
        ti = getattr(t, "tuner", None) or {}
        trade.update(tuner_version=ti.get("tuner_version"), tuner_mult=ti.get("tuner_mult", 1.0),
                     tuner_explore=1 if ti.get("tuner_explore") else 0, regime_heat=ti.get("regime_heat"),
                     regime_mult=ti.get("regime_mult"), edge_mult=ti.get("edge_mult"), size_note=ti.get("size_note"))
        from .r5 import R5
        trade.update(R5.trade_tags(dec))
        cr = getattr(self.desk, "convrun", None)
        if cr is not None:   # top conviction tier: hold plan (1/3 at +15%, rest to the runner target)
            trade.update(cr.trade_fields(trade, dec))
        rounds = getattr(self.desk, "rounds", None)
        if rounds is not None:
            trade["round"] = rounds.current()
        trade["stop0"] = trade.get("stop")   # the real stop, kept when profit locks raise trade["stop"] (early lock guard)
        self.book._open(trade)
        rec = getattr(self.desk, "paths", None)
        if rec is not None:
            rec.record(trade, px, event="open")
        self.log(c.mint, c.symbol, "PAPER_FILL", [f"bought ${t.size_usd:.2f} @ {fill:.10g}"], {"fill": fill}, ref=t.trade_id)
        self.alerts.send("trade_open", {"trade_id": t.trade_id, "symbol": c.symbol, "mint": c.mint, "url": tok["url"],
                                        "size_usd": t.size_usd, "fill_price": fill, "stop": t.stop,
                                        "trail_arms_at": trade["activation_price"], "equity": round(self.book.equity(), 2)})
        return trade

    def partial(self, trade, raw_price, frac, reason):
        """Sell a fraction of an open paper position (partial take-profit); the rest keeps its exits."""
        fill = raw_price * (1 - trade["slippage_pct"] / 100)
        got = self.book._partial(trade, fill, frac)
        self.log(trade["mint"], trade["symbol"], "PAPER_PARTIAL", [reason, f"sold {frac:.0%} for ${got:+.2f} net"],
                 {"fill": fill, "frac": frac}, ref=trade["id"])
        rec = getattr(self.desk, "paths", None)
        if rec is not None:
            rec.record(trade, raw_price, event="partial")
        return got

    def close(self, trade, raw_price, reason):
        fill = raw_price * (1 - trade["slippage_pct"] / 100)
        trade["mfe_pct"], trade["mae_pct"] = strategy.excursions(trade)
        trade["hold_minutes"] = round(clock.minutes_since(trade["opened_at"]), 2)
        rec = getattr(self.desk, "paths", None)
        if rec is not None:
            rec.record(trade, raw_price, event="close")
            rec.finish(trade)
        trade["exit_reason"] = reason
        t = self.book._close(trade, fill, reason)
        cm = getattr(self.desk, "conviction", None)
        if cm is not None and (t.get("strategy") or "pump") == "pump":
            cm.record_outcome(t)          # structured cause + brain-table row
            try:
                self.db.upsert_trade(t)
            except Exception:
                pass
        self.log(t["mint"], t["symbol"], "PAPER_CLOSE", [reason, f"P&L ${t['pnl_usd']:+.2f}"] +
                 ([t["outcome_cause"]] if t.get("outcome_cause") else []),
                 {"exit": fill, "pnl": t["pnl_usd"], "mfe_pct": t["mfe_pct"], "mae_pct": t["mae_pct"]}, ref=t["id"])
        self.alerts.send("trade_close", {"trade_id": t["id"], "symbol": t["symbol"], "reason": reason, "exit_price": fill,
                                         "pnl_usd": round(t["pnl_usd"], 2), "pnl_pct": t["pnl_pct"], "mfe_pct": t["mfe_pct"],
                                         "mae_pct": t["mae_pct"], "equity": round(self.book.equity(), 2)})
        rounds = getattr(self.desk, "rounds", None)
        if rounds is not None:
            try:
                rounds.on_close(t)
            except Exception:
                import logging; logging.getLogger("desk").exception("round check failed (trading continues)")
        return t


RUNNER_HOLD = {"enabled": True, "stage": "graduated", "min_chg_1h": 80.0, "min_vol_1h": 150000.0, "min_liq": 16000.0,
               "min_age_min": 10.0, "stop_pct": 12.0, "activation_pct": 25.0, "trail_pct": 20.0, "time_stop_minutes": 120,
               "partial_tp_pct": 10.0, "partial_frac": 0.33, "profit_locks": [[25.0, 5.0], [50.0, 25.0], [100.0, 60.0]],
               "flow_dd_pct": None}
# Dec 8 12:30 PM CT (Grok's replay, Tookie own-pool graduated reads, 86 first runner entries, 5 days): -25% stop -14.6%/trade
# vs -12% -11.4% (worse every day; -20/-30/structural also worse). Stop back to -12 from fill and the normal sell-flow exit;
# the runner plan keeps the ride side (third at +10, trail 20, wide locks, 120 min).


def runner_hold_plan(tok, cfg):
    """RUNNER HOLD (Dec 8, Jack: "Yall fumbled the bag hard multiple times on shitcoin"). Shitcoin ran $38k -> $300k mcap
    and the desk bought it 11 times for -$8.81: every loss was a -12% stop (filled -16..-27%) on a normal dip of a coin
    that kept running (POST_EXIT +21%/+37% after two of them). Wider stops tested worse (see RUNNER_HOLD note), so the
    hold is on the winning side: a graduated coin already up 80%+ in the hour on $150k+
    volume with a $16k+ pool is a proven runner: bank a
    third at +10%, trail the rest 20% off the high, wider profit locks. Graded at day end as trade_style runner_hold."""
    c = {**RUNNER_HOLD, **((cfg or {}).get("runner_hold") or {})}
    if not c["enabled"] or tok.get("stage") != c["stage"]:
        return None
    try:
        ok = (float(tok.get("chg_1h") or 0) >= c["min_chg_1h"] and float(tok.get("vol_1h") or 0) >= c["min_vol_1h"]
              and float(tok.get("liq_usd") or 0) >= c["min_liq"] and float(tok.get("pair_age_min") or 0) >= c["min_age_min"])
    except (TypeError, ValueError):
        return None
    return c if ok else None


DEEP_HOLD = {"enabled": True, "styles": ["core_hold", "runner_hold"], "floor_pct": 70.0, "activation_pct": 50.0,
             "trail_pct": 30.0, "time_stop_minutes": 1440, "profit_locks": [[50.0, 15.0], [100.0, 50.0], [200.0, 120.0]],
             "dead_vol_frac": 0.1, "dead_after_min": 20.0,
             # Dec 9: "3 key holders sold out" closed 5 deep holds (ASML x3, LDR x2) that were +8..+182% higher 30 min later:
             # on hot coins early buyers rotate. Deep holds only log it (t.holders_out) unless this is turned back on.
             "key_holder_exit": False}


def deep_hold_plan(trade, cfg):
    """DEEP HOLD (Jack, Dec 8 6:48 PM CT): "Why are you only holding these trades for like 5 or 10 minutes? ... hold through a
    big drawdown if you have conviction ... 40% or heck, even a 70% drawdown on a crypto meme coin is nothing" (he held 401K9
    through its dip and came back). Conviction trades (crowd-confirmed core re-buys, proven runners, meta comebacks) drop the
    tight % stops: no -12/-25 stop, no sell-flow / sell-spike / volume-fade / smart-money exits. They close only when the
    THESIS breaks: rug (liquidity collapsed / pool pulled beyond what price explains / dev out), 3+ key holders sold out,
    the coin goes dead (5m volume < 10% of entry for 20+ min while red), or the -70% catastrophe floor. Winners ride a
    wide ladder from +50 and a 30% trail. Paper; graded daily as deep_hold vs the same coins' plain stops."""
    c = {**DEEP_HOLD, **((cfg or {}).get("deep_hold") or {})}
    if not c["enabled"] or trade.get("trade_style") not in c["styles"]:
        return None
    # STATE CHECK (Grok #8, Dec 8 night): right after a rug-size dump (>= 1 SOL sold per $1k pool in the 30 s tape) the
    # trade still goes, but as a normal core/runner with normal exits; the -40..-70% ride waits for proof (Whopper x2).
    tp = trade.get("entry_tape") or {}
    liq = float(trade.get("liq_at_entry") or 0)
    # NET selling (Dec 9, LDR 10:41Z: 46.7 SOL sold vs 49.8 bought in 30 s = a busy two-sided tape, not a dump, but the gross
    # count called it a rug-size dump and dropped the deep hold)
    if liq > 0 and (float(tp.get("sell_sol") or 0) - float(tp.get("buy_sol") or 0)) / (liq / 1000) >= float(c.get("dump_ratio", 1.0)):
        return None
    return c


HOLD_STATE = {"enabled": False, "min_age_min": 45.0, "reentry_min": 60.0}

# SEASONED HOLD (Jack, Dec 9 4:00 AM CT: "stop jumping in and out ... learn to hold ... have a reason to hold").
# Study (Claude + Grok #8, 130 trades held <10 min since the Dec 8 reset, 30 min after exit): 77/98 losers traded back above
# our fill, but blind holding lost more (-$151 vs -$62) because 21 rugged. Every rug was a NEW pair (<45 min old) or a
# RE-ENTRY within 60 min of closing the same coin. Safe state (pair >= 45 min, not a re-entry): 34 trades, 0 rugs, hold-to-+5
# -$6.11 vs -$13.73 actual (better both halves, Grok). So safe-state trades get the deep-hold exits (no -12 stop, no
# sell-flow / spike / fade / smart-money exits; rug dump, LP pulled, dev out and dead coin still close) with a -40 floor and
# an early rung that banks the recovery: +10% seen -> stop at +6% (safe state: +10 target -$2.34 vs +5 -$6.11 vs -$13.73).
SEASONED_HOLD = {"enabled": False, "floor_pct": 40.0, "activation_pct": 50.0, "trail_pct": 25.0, "time_stop_minutes": 240,
                 "profit_locks": [[10.0, 6.0], [20.0, 12.0], [35.0, 22.0], [50.0, 30.0], [100.0, 50.0], [200.0, 120.0]]}


def hold_state(desk, trade, cfg):
    """'safe' = pair >= min_age_min old and not a re-entry within reentry_min of closing the same coin; else 'risk'.
    gate: when on, deep holds (core/runner/meta) also need the safe state (11 of 21 quick-exit rugs were re-entries)."""
    c = {**HOLD_STATE, **((cfg or {}).get("hold_state") or {})}
    age = trade.get("entry_pair_age_min")
    reentry = False
    try:
        since = clock.iso(clock.now() - datetime.timedelta(minutes=c["reentry_min"]))
        rows = desk.db.trades("mint=? AND status='closed' AND closed_at >= ?", (trade.get("mint"), since), limit=1)
        reentry = bool(rows)
    except Exception:
        pass
    safe = age is not None and float(age) >= c["min_age_min"] and not reentry
    return {"state": "safe" if safe else "risk", "gate": bool(c["enabled"]), "reentry": reentry}


def seasoned_hold_plan(trade, cfg):
    c = {**SEASONED_HOLD, **((cfg or {}).get("seasoned_hold") or {})}
    if not c["enabled"] or trade.get("stage") != "graduated":
        return None
    d = {**DEEP_HOLD, **((cfg or {}).get("deep_hold") or {})}
    tp = trade.get("entry_tape") or {}
    liq = float(trade.get("liq_at_entry") or 0)
    if liq > 0 and (float(tp.get("sell_sol") or 0) - float(tp.get("buy_sol") or 0)) / (liq / 1000) >= float(d.get("dump_ratio", 1.0)):
        return None   # just after a rug-size dump: normal exits
    return c


CORE_HOLD = {"enabled": True, "stop_pct": 25.0, "activation_pct": 50.0, "trail_pct": 30.0, "time_stop_minutes": 240,
    # Dec 8 2:30 PM CT: every core hold today ran green then closed -23..-30% (NOTHING +35 -> -28, HOE +27 -> -23, SHITCAT +30 -> -23):
    # the ladder started at +50. Early rungs from Grok (#8); wide trail still rides real runners past +50.
             "profit_locks": [[20.0, 10.0], [35.0, 22.0], [50.0, 30.0], [100.0, 50.0], [200.0, 120.0]], "min_crowd_ratio": 0.8, "min_new_buyers": 10,
             "liq_keep": 0.9, "flow_dd_pct": 18.0}


def core_hold_plan(desk, mint, tok, tape_info, cfg):
    """CORE HOLD on a re-buy (Jack, Dec 8 12:05 PM CT: "this HOE coin, you have bought it and sold it for a loss and bought it
    and sold it for a loss, when if you would have just held it ... you would be up 50%. That's a major flaw").
    In/out on re-traded coins lost on Dec 7-8 while holding won on most of them, but a BLANKET core hold lost on every
    Tookie day (1,485 re-entries: -$4,094 vs scalp -$1,427; 13% rugs). So the core is gated on the crowd still arriving:
      - we already traded this coin today (this is a re-buy),
      - price is above our first fill of the day (the coin proved us right),
      - the pool is at least 90% of what it was at our first buy,
      - new buyers are still arriving (new buyers last 10 min >= 0.8x the 10 min before, or 10+ new when none before).
    Core exits: -25% floor, sell flow only past -18%, pool < 90% of entry, 3+ key holders out, then wide locks/trail.
    Paper experiment, graded daily as trade_style core_hold vs the scalp re-buys."""
    c = {**CORE_HOLD, **((cfg or {}).get("core_hold") or {})}
    if not c["enabled"] or tok.get("stage") != "graduated":
        return None
    try:
        from zoneinfo import ZoneInfo
        z = ZoneInfo((cfg or {}).get("timezone", "America/Chicago"))
        day0 = clock.now().astimezone(z).replace(hour=0, minute=0, second=0, microsecond=0)
        prior = desk.db.query("SELECT fill_price, liq_at_entry, opened_at FROM trades WHERE mint=? AND opened_at >= ? "
                              "ORDER BY opened_at ASC", (mint, clock.iso(day0)))
    except Exception:
        return None
    prior = [dict(r) for r in prior]
    if not prior:
        return None
    first = prior[0]
    px, liq = tok.get("price_usd") or 0, tok.get("liq_usd") or 0
    if not first.get("fill_price") or px <= first["fill_price"]:
        return None
    if first.get("liq_at_entry") and liq < first["liq_at_entry"] * c["liq_keep"]:
        return None
    a, b = tape_info.get("new_buyers_10m"), tape_info.get("new_buyers_prev_10m")
    if a is None:
        return None
    crowd_ok = (a >= c["min_crowd_ratio"] * b) if b else (a >= c["min_new_buyers"])
    if not crowd_ok:
        return None
    return {**c, "why": f"re-buy #{len(prior) + 1}: {(px / first['fill_price'] - 1) * 100:+.0f}% over first fill, "
                        f"new buyers {a} vs {b} prior 10m, pool ${liq:,.0f}"}
