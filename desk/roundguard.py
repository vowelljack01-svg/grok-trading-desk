"""Round-level capital protection (paper only). Owner, Dec 8: "every round should move forward, not backward".

Evaluated on every entry decision against the CURRENT round's start balance and its peak equity:
  defensive   round down >= soft_dd_pct (10%)  OR  equity at/below the profit-lock floor
              -> every new trade at the $5 minimum, and only setups with P(runner) >= defensive_min_p (0.45; walk-forward
                 slice P >= 0.45 with buyers >= 1.65x sellers: train +12.95%, test +9.89%/trade after costs)
              ends when the round is back within recover_dd_pct (5%) of its start and above the floor
  paused      round down >= hard_dd_pct (15%) -> no new entries for cooldown_min (60); after that, entries resume (in
              defensive mode) only when market heat >= resume_min_heat (35); the next pause needs a further
              repause_step_pct (5 pts) of drawdown, so one bad stretch can't lock the desk for the rest of the round
  profit lock once the round is up >= lock_arm_pct (3%), the floor = start + lock_frac (50%) x peak gain; equity at the
              floor -> defensive (minimum size)
Risk per trade (always): size <= equity x max_risk_pct (2.5%) / realistic_stop_pct (25%) = 10% of equity ($50 on $500,
$100 on $1,000). Round 6: stops set at -12% / -15% filled at -23.3% on average (47 stop exits)."""
import logging, time

from . import clock

log = logging.getLogger("desk.roundguard")

DEFAULTS = {"enabled": True, "soft_dd_pct": 10.0, "hard_dd_pct": 15.0, "recover_dd_pct": 5.0, "cooldown_min": 60,
            "resume_min_heat": 35.0, "repause_step_pct": 5.0, "defensive_min_p": 0.45, "lock_arm_pct": 3.0, "lock_frac": 0.5,
            "max_risk_pct": 2.5, "realistic_stop_pct": 25.0,
            # owner, Dec 8: "in paper mode the desk must NEVER stop trading". With paper_allow_pause false (default) the
            # hard-drawdown state is defensive (minimum size, strictest setup filter) instead of paused; the pause + cooldown
            # + heat-resume path is kept for a future live mode only (risk.round_guard.paper_allow_pause = true).
            "paper_allow_pause": False}


def cfg_of(cfg):
    return {**DEFAULTS, **(((cfg or {}).get("risk") or {}).get("round_guard") or {})}


def allow_pause(c):
    return bool(c.get("paper_allow_pause", False))


def step(st, c, start, eq, heat=None, now=None):
    """Pure state machine (also used by the replay). st: dict(peak, mode, pause_until, last_pause_dd). Mutates st and
    returns it with dd_pct / floor / mode."""
    now = time.time() if now is None else now
    st.setdefault("peak", start)
    st.setdefault("mode", "normal")
    st["peak"] = max(st["peak"], eq)
    dd = max(0.0, (1 - eq / start) * 100) if start else 0.0
    gain_peak = (st["peak"] / start - 1) * 100 if start else 0.0
    floor = start * (1 + c["lock_frac"] * gain_peak / 100) if gain_peak >= c["lock_arm_pct"] else None
    at_floor = floor is not None and eq <= floor
    mode = st["mode"]
    if mode == "paused":
        if not allow_pause(c):
            mode = "defensive"
        elif now >= (st.get("pause_until") or 0) and (heat is None or heat >= c["resume_min_heat"]):
            mode = "defensive"
    nxt = max(c["hard_dd_pct"], (st.get("last_pause_dd") or 0) + c["repause_step_pct"]) if st.get("last_pause_dd") else c["hard_dd_pct"]
    if mode != "paused" and dd >= nxt:
        if allow_pause(c):
            mode, st["pause_until"], st["last_pause_dd"] = "paused", now + c["cooldown_min"] * 60, dd
        else:
            mode = "defensive"
    elif mode == "normal" and (dd >= c["soft_dd_pct"] or at_floor):
        mode = "defensive"
    elif mode == "defensive" and dd <= c["recover_dd_pct"] and not at_floor:
        mode = "normal"
    st.update(mode=mode, dd_pct=round(dd, 2), floor=round(floor, 2) if floor else None, at_floor=at_floor,
              peak_gain_pct=round(gain_peak, 2))
    return st


def risk_cap_usd(c, equity):
    return equity * c["max_risk_pct"] / 100 / (c["realistic_stop_pct"] / 100)


class RoundGuard:
    def __init__(self, desk, cfg):
        self.desk, self.db = desk, desk.db
        self.cfg = cfg_of(cfg)
        self.state = self.db.get_meta("round_guard") or {}

    def reset(self, rnd, start):
        """New round: fresh peak, no floor, normal mode."""
        self.state = {"round": rnd, "peak": start, "mode": "normal"}
        self.db.set_meta("round_guard", self.state)

    def _round(self):
        r = getattr(self.desk, "rounds", None)
        return (r.current(), r.start_balance) if r is not None else (0, 500.0)

    def update(self, heat=None):
        rnd, start = self._round()
        if self.state.get("round") != rnd:   # new round: fresh peak, no pause carried over
            self.state = {"round": rnd, "peak": start, "mode": "normal"}
        prev = self.state.get("mode")
        if heat is not None:
            self.state["heat"] = heat
        step(self.state, self.cfg, start, self.desk.book.equity(), self.state.get("heat"))
        if prev != self.state["mode"]:
            self.state.setdefault("events", [])
            self.state["events"] = self.state["events"][-9:] + [{"ts": clock.iso(), "from": prev, "to": self.state["mode"],
                                                                  "dd_pct": self.state["dd_pct"]}]
            log.info("round guard: %s -> %s (round down %.1f%%)", prev, self.state["mode"], self.state["dd_pct"])
            try:
                self.desk.tuner._notify(f"🛡️ round guard: {self.text()}")
            except Exception:
                pass
        try:
            self.db.set_meta("round_guard", self.state)
        except Exception as e:
            log.warning("round guard save failed: %s", e)
        return self.state

    def check(self, decision, heat=None):
        """(block_reason | None, force_min_size: bool)."""
        if not self.cfg["enabled"]:
            return None, False
        st = self.update(heat)
        if st["mode"] == "paused":
            left = max(0, (st.get("pause_until") or 0) - time.time()) / 60
            return (f"round guard: paused (round down {st['dd_pct']:.1f}% >= {self.cfg['hard_dd_pct']:g}%), "
                    f"{left:.0f} min cooldown left" + (" then waits for market heat" if left <= 0 else "")), False
        if st["mode"] == "defensive":
            p = (decision or {}).get("p_runner")
            if allow_pause(self.cfg) and p is not None and p < self.cfg["defensive_min_p"]:
                # setup filters are not pauses; setups without a conviction score still trade, at the minimum size
                return (f"round guard: defensive - only P(runner) >= {self.cfg['defensive_min_p']:.0%} setups "
                        f"(this one {p:.1%})"), True
            return None, True
        return None, False

    def view(self):
        """Current state without waiting for the next entry check (read-only copy; summary / headline)."""
        rnd, start = self._round()
        st = dict(self.state) if self.state.get("round") == rnd else {"round": rnd, "peak": start, "mode": "normal"}
        return step(st, self.cfg, start, self.desk.book.equity(), st.get("heat"))

    def summary(self):
        st = self.view()
        c = self.cfg
        eq = self.desk.book.equity()
        if st.get("mode") == "paused" and not allow_pause(c):
            st["mode"] = "defensive"
        return {**st, "thresholds": c, "pauses_enabled": allow_pause(c), "risk_cap_usd": round(risk_cap_usd(c, eq), 2),
                "pause_left_min": round(max(0, (st.get("pause_until") or 0) - time.time()) / 60, 1) if st.get("mode") == "paused" else 0,
                "text": self.text(st)}

    def text(self, st=None):
        st = st if st is not None else self.view()
        mode = st.get("mode", "normal")
        if mode == "paused" and not allow_pause(self.cfg):
            mode = "defensive"
        bits = {"normal": "🟢 normal", "defensive": ("🟡 defensive ($5 min, best setups only)" if allow_pause(self.cfg)
                                                    else "🟡 defensive ($5 min, keeps trading)"), "paused": "🔴 paused"}.get(mode, mode)
        s = f"{bits} · round down {st.get('dd_pct', 0):.1f}%"
        if mode == "paused":
            s += f" · cooldown {max(0, (st.get('pause_until') or 0) - time.time()) / 60:.0f}m"
        if st.get("floor"):
            s += f" · profit floor ${st['floor']:.2f} (peak +{st.get('peak_gain_pct', 0):.1f}%)"
        return s
