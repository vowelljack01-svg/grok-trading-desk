"""Progress scorecard: is the paper desk getting better?

- Every trade is tagged with a config version: "<profile>-<settings hash 6>+<git short sha 7>", so results can be
  compared across setting changes. The tag is stamped when the book opens a trade (wrapper around Book._open), so the
  trading code itself is untouched.
- Metrics over closed trades: expectancy ($ and % per trade), win rate, avg win vs avg loss, profit factor,
  max drawdown of the realized P&L curve, trades count.
- Windows: last 10 / 25 / 50 / all-time, per Chicago day, per config version, by coin type, by exit reason.
- Trend: last 25 closed trades vs the 25 before, only when both have >= 20 trades; otherwise "not enough trades yet".
"""
import copy, hashlib, json, logging, os, subprocess
from pathlib import Path

from . import clock

log = logging.getLogger("desk.progress")

TREND_MIN_N = 20
TREND_WINDOW = 25
ROLLING_N = 25
UNTAGGED = "untagged (before versioning)"
_GIT_SHA = None


def git_sha():
    """Short git sha of the running code: Railway injects RAILWAY_GIT_COMMIT_SHA; fall back to a local git checkout."""
    global _GIT_SHA
    if _GIT_SHA is not None:
        return _GIT_SHA
    sha = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or os.environ.get("GIT_SHA") or "").strip()
    if not sha:
        try:
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent.parent, capture_output=True,
                                 text=True, timeout=3).stdout.strip()
        except Exception:
            sha = ""
    _GIT_SHA = sha[:7] if sha else "nogit"
    return _GIT_SHA


def settings_hash(cfg):
    c = copy.deepcopy(cfg)
    c.pop("_readme", None)
    return hashlib.sha256(json.dumps(c, sort_keys=True, default=str).encode()).hexdigest()[:6]


def config_version(cfg):
    return f"{cfg.get('profile', 'default')}-{settings_hash(cfg)}+{git_sha()}"


def install_version_tag(desk):
    """Stamp desk.config_version on every trade the book opens."""
    ver = config_version(desk.cfg)
    desk.config_version = ver
    book = desk.book
    if getattr(book, "_version_tag", False):
        return ver
    orig = book._open

    def _open(t, *a, **kw):
        t.setdefault("config_version", ver)
        return orig(t, *a, **kw)

    book._open = _open
    book._version_tag = True
    log.info("config version for new trades: %s", ver)
    return ver


# ------------------------------------------------------------------ metrics
def _exit_bucket(reason):
    r = (reason or "").lower()
    for key, label in (("trailing", "trailing stop"), ("time stop", "time stop"), ("liquidity", "liquidity collapsed"),
                       ("no price", "no price data"), ("stop", "stop loss")):
        if key in r:
            return label
    return reason or "unknown"


def _r(x, n=2):
    return None if x is None else round(x, n)


def max_drawdown(pnls):
    """Largest peak-to-trough drop of the cumulative realized P&L (returned as a positive $ amount)."""
    cum = peak = dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


def metrics(trades):
    """trades: closed trades in chronological order."""
    n = len(trades)
    pnls = [float(t.get("pnl_usd") or 0) for t in trades]
    pcts = [float(t["pnl_pct"]) for t in trades if t.get("pnl_pct") is not None]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gw, gl = sum(wins), -sum(losses)
    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "pnl_usd": _r(sum(pnls)),
        "expectancy_usd": _r(sum(pnls) / n) if n else None,
        "expectancy_pct": _r(sum(pcts) / len(pcts)) if pcts else None,
        "win_rate": _r(len(wins) / n * 100, 1) if n else None,
        "avg_win_usd": _r(gw / len(wins)) if wins else None,
        "avg_loss_usd": _r(-gl / len(losses)) if losses else None,
        "profit_factor": _r(gw / gl) if gl > 0 else (None if not wins else "inf"),
        "max_drawdown_usd": _r(max_drawdown(pnls)),
    }


def trend(closed):
    """Compare the last 25 closed trades with the 25 before them."""
    last = closed[-TREND_WINDOW:]
    prev = closed[-2 * TREND_WINDOW:-TREND_WINDOW]
    out = {"last": metrics(last), "previous": metrics(prev), "min_trades_each": TREND_MIN_N}
    if len(last) < TREND_MIN_N or len(prev) < TREND_MIN_N:
        out.update(verdict="not enough trades yet",
                   detail=f"need {TREND_MIN_N}+ closed trades in each of the last two {TREND_WINDOW}-trade windows "
                          f"(have {len(last)} and {len(prev)})")
        return out
    e1, e0 = out["last"]["expectancy_usd"], out["previous"]["expectancy_usd"]
    delta = e1 - e0
    band = max(0.10, 0.20 * abs(e0))  # $/trade change that counts as a real move
    verdict = "improving" if delta > band else "worse" if delta < -band else "flat"
    out.update(verdict=verdict, delta_expectancy_usd=_r(delta),
               delta_win_rate=_r((out["last"]["win_rate"] or 0) - (out["previous"]["win_rate"] or 0), 1))
    return out


def _group(closed, keyfn, cfg=None):
    groups = {}
    for t in closed:
        groups.setdefault(keyfn(t), []).append(t)
    return groups


def build_progress(desk):
    db = desk.db
    closed = db.trades("status='closed'", order="closed_at ASC, opened_at ASC", limit=5000)
    ver = getattr(desk, "config_version", None) or config_version(desk.cfg)
    windows = {f"last_{n}": metrics(closed[-n:]) for n in (10, 25, 50)}
    windows["all_time"] = metrics(closed)
    by_day = _group(closed, lambda t: clock.local_day(desk.cfg, clock.parse(t["closed_at"])) if t.get("closed_at") else "?")
    by_ver = _group(closed, lambda t: t.get("config_version") or UNTAGGED)
    by_stage = _group(closed, lambda t: t.get("stage") or "unknown")
    by_exit = _group(closed, lambda t: _exit_bucket(t.get("exit_reason")))
    lst = lambda g, order=None: [{"group": k, **metrics(v)} for k, v in (sorted(g.items(), key=order) if order else
                                                                         sorted(g.items(), key=lambda kv: -len(kv[1])))]
    # rolling 25-trade expectancy after each closed trade
    rolling, cum_curve, cum = [], [], 0.0
    pnls = [float(t.get("pnl_usd") or 0) for t in closed]
    for i, t in enumerate(closed):
        cum += pnls[i]
        cum_curve.append({"n": i + 1, "ts": t.get("closed_at"), "cum_pnl_usd": _r(cum), "config_version": t.get("config_version") or UNTAGGED})
        w = pnls[max(0, i + 1 - ROLLING_N): i + 1]
        if len(w) >= 5:
            rolling.append({"n": i + 1, "ts": t.get("closed_at"), "expectancy_usd": _r(sum(w) / len(w)), "window": len(w)})
    eq = db.query("SELECT ts, equity FROM equity ORDER BY id DESC LIMIT 1500")[::-1]
    if len(eq) > 300:  # thin for the chart
        step = len(eq) / 300
        eq = [eq[int(i * step)] for i in range(300)] + [eq[-1]]
    return {
        "paper": True,
        "config_version": ver,
        "closed_trades": len(closed),
        "windows": windows,
        "trend": trend(closed),
        "by_day": lst(by_day, order=lambda kv: kv[0], ),
        "by_config_version": lst(by_ver),
        "by_coin_type": lst(by_stage),
        "by_exit_reason": lst(by_exit),
        "realized_curve": cum_curve,
        "rolling_expectancy": rolling,
        "equity_curve": [{"ts": e["ts"], "equity": _r(e["equity"])} for e in eq],
    }


def install_summary_hook(desk):
    """Add 'progress' to desk.summary() (served at /api/summary) without editing service.py."""
    if getattr(desk, "_progress_hook", False):
        return
    orig = desk.summary

    def summary():
        s = orig()
        try:
            s["progress"] = build_progress(desk)
        except Exception as e:
            log.warning("progress scorecard failed: %s", e)
            s["progress"] = {"error": str(e)[:200]}
        return s

    desk.summary = summary
    desk._progress_hook = True


# ------------------------------------------------------------------ text scorecard (Telegram)
def _usd(x, sign=False):
    if x is None:
        return "?"
    if isinstance(x, str):
        return x
    if sign:
        return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"
    return f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def _pf(x):
    if x is None:
        return "–"
    return "∞" if x == "inf" else f"{x:.2f}"


def trend_icon(v):
    return {"improving": "📈 improving", "worse": "📉 worse", "flat": "➡️ flat"}.get(v, "⏳ not enough trades yet")


def window_line(label, m):
    if not m["trades"]:
        return f"{label}: no closed trades"
    return (f"{label}: {m['trades']} trades · win {m['win_rate']}% · avg {_usd(m['expectancy_usd'], True)}/trade "
            f"({m['expectancy_pct']:+.1f}%) · PF {_pf(m['profit_factor'])}")


def digest_line(p):
    """One short line for the minute digest."""
    if not p or p.get("error"):
        return None
    m = p["windows"]["last_25"]
    if not m["trades"]:
        return "📊 Progress: no closed trades yet · /progress"
    return (f"📊 Last {m['trades']}: win {m['win_rate']}% · avg {_usd(m['expectancy_usd'], True)}/trade · "
            f"trend: {trend_icon(p['trend']['verdict'])}")


def _group_lines(rows, limit=6):
    out = []
    for r in rows[:limit]:
        out.append(f"• {r['group'].replace('_', ' ')}: {r['trades']} · win {r['win_rate']}% · avg {_usd(r['expectancy_usd'], True)} "
                   f"· total {_usd(r['pnl_usd'], True)}")
    return out


def scorecard_text(p, title="📈 <b>Progress scorecard</b>"):
    if not p or p.get("error"):
        return "Progress scorecard unavailable right now."
    w = p["windows"]
    t = p["trend"]
    lines = [f"{title} · PAPER", f"Settings version now: <code>{p['config_version']}</code>", ""]
    lines.append("<b>Trend:</b> " + trend_icon(t["verdict"]))
    if "delta_expectancy_usd" in t:
        lines.append(f"Last 25 avg {_usd(t['last']['expectancy_usd'], True)}/trade vs previous 25 "
                     f"{_usd(t['previous']['expectancy_usd'], True)}/trade ({_usd(t['delta_expectancy_usd'], True)})")
    else:
        lines.append(f"<i>{t['detail']}</i>")
    lines.append("")
    for key, label in (("last_10", "Last 10"), ("last_25", "Last 25"), ("last_50", "Last 50"), ("all_time", "All-time")):
        line = window_line(label, w[key])
        m = w[key]
        if m["trades"]:
            line += (f"\n   avg win {_usd(m['avg_win_usd'], True)} vs avg loss {_usd(m['avg_loss_usd'], True)} · "
                     f"max DD {_usd(m['max_drawdown_usd'])} · total {_usd(m['pnl_usd'], True)}")
        lines.append(line)
    if p["by_day"]:
        lines += ["", "<b>By day (Chicago)</b>"] + _group_lines(p["by_day"][::-1], 5)
    if p["by_config_version"]:
        lines += ["", "<b>By settings version</b>"] + _group_lines(p["by_config_version"], 5)
    if p["by_coin_type"]:
        lines += ["", "<b>By coin type</b>"] + _group_lines(p["by_coin_type"])
    if p["by_exit_reason"]:
        lines += ["", "<b>By exit reason</b>"] + _group_lines(p["by_exit_reason"])
    return "\n".join(lines)
