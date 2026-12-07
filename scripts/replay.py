#!/usr/bin/env python3
"""Replay / backtest the strategy over stored coin snapshots (DATABASE_URL or DESK_SQLITE_PATH).

  python scripts/replay.py                          # current config
  python scripts/replay.py --set strategy.trail_pct=15 --set scout.min_chg_1h_pct=20
  python scripts/replay.py --since 2026-12-07T00:00 --trades

Approximations (be honest about them): fills use the snapshot price (~scan interval resolution), so stops are
checked only at snapshot times and gap-through is modelled at the next snapshot; RugCheck is not re-queried, so
the skeptic's holder checks are skipped (live results will reject some of these trades)."""
import argparse, collections, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from desk import clock, config, strategy
from desk.db import DB


def row_to_tok(r):
    return {"mint": r["mint"], "symbol": r["symbol"], "stage": r["stage"], "pair": r["pair"], "url": r["url"], "price_usd": r["price"],
            "mcap": r["mcap"], "liq_usd": r["liq"], "vol_5m": r["vol_5m"], "vol_1h": r["vol_1h"], "chg_5m": r["chg_5m"],
            "chg_1h": r["chg_1h"], "buys_5m": r["buys_5m"], "sells_5m": r["sells_5m"], "buys_1h": r["buys_1h"],
            "sells_1h": r["sells_1h"], "pair_age_min": r["pair_age_min"]}


def run(cfg, rows):
    s, rk = cfg["strategy"], cfg["risk"]
    cash = float(cfg["starting_balance_usd"])
    openp, closed, last_seen = {}, [], {}
    by_ts = collections.OrderedDict()
    for r in rows:
        by_ts.setdefault(r["ts"], []).append(r)
    day, day_start, locked_day = None, cash, None
    proposed = {}
    scout_cd = cfg["scout"].get("cooldown_basis", "proposals_and_closed") != "closed_trades"

    def equity(prices):
        return cash + sum(p["qty"] * prices.get(m, p["last"]) * (1 - p["slip"]) * (1 - p["fee"]) for m, p in openp.items())

    for ts, snaps in by_ts.items():
        now = clock.parse(ts)
        toks = {r["mint"]: row_to_tok(r) for r in snaps if r["price"]}
        prices = {m: t["price_usd"] for m, t in toks.items()}
        d = clock.local_day(cfg, now)
        if d != day:
            day, day_start = d, equity(prices)
        for m, p in list(openp.items()):
            if m not in prices:
                continue
            p["last"] = prices[m]
            reason, px = strategy.check_exit(p, prices[m], (now - p["opened"]).total_seconds() / 60, cfg)
            if reason:
                fill = px * (1 - p["slip"])
                proceeds = p["qty"] * fill
                cash += proceeds * (1 - p["fee"])
                mfe, mae = strategy.excursions(p)
                closed.append({"symbol": p["symbol"], "opened": p["opened"].isoformat(), "closed": ts, "reason": reason,
                               "pnl": proceeds * (1 - p["fee"]) - p["size"] * (1 + p["fee"]), "mfe": mfe, "mae": mae})
                last_seen[m] = now
                del openp[m]
        eq = equity(prices)
        if rk.get("daily_loss_lock_enabled", False) and eq - day_start <= -day_start * rk["daily_loss_limit_pct"] / 100:
            locked_day = d
        if locked_day == d:
            continue
        cands = []
        for m, t in toks.items():
            if m in openp:
                continue
            if scout_cd and m in proposed and (now - proposed[m]).total_seconds() / 60 < cfg["scout"]["cooldown_minutes"]:
                continue
            if m in last_seen and (now - last_seen[m]).total_seconds() / 60 < cfg["scout"]["cooldown_minutes"]:
                continue
            sig, _ = strategy.signal(t, cfg)
            if sig and not strategy.filters(t, cfg):
                cands.append((sig["strength"], t))
                proposed[m] = now
        for _, t in sorted(cands, key=lambda x: -x[0])[: cfg["scout"]["max_candidates_per_cycle"]]:
            st = cfg["filters"][t["stage"]]
            slip, fee = st["slippage_pct"] / 100, st["fee_pct"] / 100
            px = t["price_usd"]
            entry, stop = px * (1 + slip), px * (1 - s["stop_pct"] / 100)
            loss = (entry - stop * (1 - slip)) / entry + 2 * fee
            expo = sum(p["size"] for p in openp.values())
            caps = [eq * rk["per_coin_cap_pct"] / 100, eq * rk["max_total_exposure_pct"] / 100 - expo, cash / (1 + fee)]
            if rk.get("per_trade_pct_of_equity"):
                caps.append(eq * rk["per_trade_pct_of_equity"] / 100)
            if rk.get("risk_per_trade_check_enabled", True):
                caps.append(eq * rk["max_risk_per_trade_pct"] / 100 / loss)
            if st.get("min_liq_multiple_of_size"):
                caps.append((t["liq_usd"] or 0) / st["min_liq_multiple_of_size"])
            size = min(caps)
            if size < rk["min_trade_usd"] or strategy.filters(t, cfg, size_usd=size):
                continue
            cash -= size * (1 + fee)
            last_seen[t["mint"]] = now
            openp[t["mint"]] = {"symbol": t["symbol"], "opened": now, "entry_ref": px, "qty": size / entry, "size": size, "slip": slip,
                                "fee": fee, "stop": stop, "activation_price": px * (1 + s["activation_pct"] / 100),
                                "trail_pct": s["trail_pct"], "trail_armed": False, "high_water": px, "low_water": px, "last": px}
    final = equity({})
    wins = [c for c in closed if c["pnl"] > 0]
    return {"snapshots": len(rows), "scan_times": len(by_ts), "trades": len(closed), "still_open": len(openp),
            "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
            "net_pnl_usd": round(final - cfg["starting_balance_usd"], 2), "final_equity": round(final, 2),
            "avg_mfe_pct": round(sum(c["mfe"] for c in closed) / len(closed), 2) if closed else None,
            "avg_mae_pct": round(sum(c["mae"] for c in closed) / len(closed), 2) if closed else None}, closed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", action="append", default=[], help="config override a.b=value")
    ap.add_argument("--since")
    ap.add_argument("--trades", action="store_true")
    a = ap.parse_args()
    cfg = config.load()
    for kv in a.set:
        k, v = kv.split("=", 1)
        config.set_path(cfg, k, v)
    db = DB()
    q, args = "SELECT * FROM snapshots", ()
    if a.since:
        q, args = q + " WHERE ts >= ?", (clock.iso(clock.parse(a.since)),)
    rows = db.query(q + " ORDER BY ts, id", args)
    summary, trades = run(cfg, rows)
    for k, v in summary.items():
        print(f"{k:>16}: {v}")
    if a.trades:
        for t in trades:
            print(f"{t['closed']}  {t['symbol']:<10} {t['pnl']:+8.2f}  mfe {t['mfe']:>6}%  mae {t['mae']:>6}%  {t['reason']}")


if __name__ == "__main__":
    main()
