"""One compact log line per closed trade (paper only), so trades can be studied from the Railway logs alone.

Each line starts with TRADE_CLOSED followed by JSON. On the first boot after this was added, every closed trade already
in the DB is written once (TRADE_HISTORY lines), guarded by a meta flag so redeploys don't repeat it."""
import json, logging

log = logging.getLogger("desk.trades")

FIELDS = ("id", "symbol", "mint", "stage", "strategy", "playbook", "round", "opened_at", "closed_at", "size_usd",
          "pnl_usd", "pnl_pct", "fees_usd", "entry_ref", "fill_price", "exit_price", "exit_reason", "mfe_pct", "mae_pct",
          "liq_at_entry", "mcap_at_entry", "p_runner", "conv_tier", "trade_style", "deep_hold", "hold_state", "tuner_explore",
          # entry features (entry study): what the coin looked like when the bot bought
          "entry_chg_5m", "entry_chg_1h", "entry_vol_5m", "entry_vol_1h", "entry_pair_age_min", "entry_buys_5m",
          "entry_sells_5m", "entry_dist_high", "entry_score", "decision", "confirmed", "conviction", "conviction_level",
          "regime_heat", "signal_strength", "hold_minutes", "mfe_at_min", "mae_at_min", "first_green_min",
          "exit_buys_5m", "exit_sells_5m", "went_green", "entry_tape", "hold_reason", "entry_reason", "rt_cov", "exit_tells", "sf_pool_ratio", "flow_held", "flow_grace", "pullback", "holders_out", "plan", "plan_start", "plan_score", "plan_score_now", "plan_path", "room", "thesis", "judge")
DUMP_FLAG = "tradelog_history_dumped_v2"   # v2 adds entry features: dumps once more


def compact(t):
    out = {}
    for k in FIELDS:
        v = t.get(k)
        if v is None:
            continue
        if isinstance(v, float):
            v = float(f"{v:.6g}") if k in ("entry_ref", "fill_price", "exit_price") else round(v, 3)
        out[k] = v
    return out


def closed(t):
    try:
        log.info("TRADE_CLOSED %s", json.dumps(compact(t), separators=(",", ":"), default=str))
    except Exception as e:
        log.warning("trade log failed: %s", e)


def dump_history_once(db):
    try:
        if db.get_meta(DUMP_FLAG):
            return 0
        rows = [dict(r) for r in db.query("SELECT * FROM trades WHERE status='closed' ORDER BY closed_at")]
        for r in rows:
            log.info("TRADE_HISTORY %s", json.dumps(compact(r), separators=(",", ":"), default=str))
        db.set_meta(DUMP_FLAG, {"n": len(rows)})
        return len(rows)
    except Exception as e:
        log.warning("trade history dump failed: %s", e)
        return 0
