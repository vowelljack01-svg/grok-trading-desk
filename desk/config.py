"""One config file (config.json) + env overrides (DESK__a__b=value)."""
import copy, json, os
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.json"


def _parse(v):
    try:
        return json.loads(v)
    except (ValueError, TypeError):
        return v


def apply_overrides(cfg, env=None, prefix="DESK__"):
    env = os.environ if env is None else env
    for k, v in env.items():
        if not k.startswith(prefix):
            continue
        path = [p for p in k[len(prefix):].lower().split("__") if p]
        node = cfg
        for p in path[:-1]:
            node = node.setdefault(p, {})
        node[path[-1]] = _parse(v)
    return cfg


def set_path(cfg, dotted, value):
    node = cfg
    parts = dotted.split(".")
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = _parse(value) if isinstance(value, str) else value


def load(path=None, env=None):
    p = Path(path or os.environ.get("DESK_CONFIG") or DEFAULT_PATH)
    cfg = json.loads(p.read_text())
    cfg = apply_overrides(cfg, env)
    validate(cfg)
    return cfg


def validate(cfg):
    if cfg.get("live_trading_enabled") or cfg.get("mode") != "paper":
        raise SystemExit("REFUSING TO START: this service is paper only (mode must be 'paper', live_trading_enabled false).")
    s = cfg["strategy"]
    if s.get("leverage", 1) != 1 or not s.get("long_only", True):
        raise SystemExit("REFUSING TO START: strategy must be long only, 1x.")
    r = cfg["risk"]
    for k in ("max_risk_per_trade_pct", "per_coin_cap_pct", "max_total_exposure_pct", "daily_loss_limit_pct"):
        if not (0 < float(r[k]) <= 100):
            raise SystemExit(f"bad risk.{k}={r[k]}")


def stage_cfg(cfg, stage):
    return copy.deepcopy(cfg["filters"][stage])
