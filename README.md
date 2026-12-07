# Grok Trading Desk (paper)

Always-on **paper** trading service for graduated pump.fun coins. One Python process scans, simulates trades,
stores everything in Postgres (or SQLite locally), and serves a phone-friendly dashboard.

> **Paper only.** No wallet, keys, exchange account or real orders exist in this code. `desk/live.py` is a
> deliberately unimplemented, disabled interface, and the service refuses to start if config asks for live mode,
> shorts or leverage.

## Pipeline (each role is a separate class in `desk/agents.py`)

SCOUT -> ANALYST -> SKEPTIC -> RISK -> EXECUTOR -> LOGGER

| Role | Does | Cannot |
|---|---|---|
| SCOUT | ranks the universe every ~45s, proposes max 2 per cycle, 15-min per-coin cooldown; curve coins are watched + logged only | approve, size, execute |
| ANALYST | re-fetches price, re-checks signal, drift <= 5%, sets 12% stop / +30% trail activation | size, execute |
| SKEPTIC | hard filters + RugCheck: mint/freeze authority, rugged, danger risks, top1/top10/creator %, serial-launcher creator history; RugCheck down = reject | size, execute |
| RISK | the only role that can create a Ticket; starts at the largest allowed size and only shrinks (per-coin 40%, risk 10%, exposure 50%, cash, liquidity/100) or rejects; daily loss lock (30%) until the next America/Chicago day | grow a size |
| EXECUTOR | accepts only Risk-sealed tickets; simulated fills with slippage + fees; re-prices open trades every ~4s | place real orders |
| LOGGER | append-only, sha256 hash-chained `audit_log` (`/api/audit/verify`) | edit history |

Exits: 12% initial stop; at +30% a 10% trailing stop arms off the high-water mark; 45-min time stop only while the
trail is unarmed. Gap-through is conservative: if the price is already below the stop, the fill is at that (worse)
price; a 1-minute candle wick below the stop (GeckoTerminal, checked every 60s) fills at the stop. Every fill pays
the stage slippage + fee (graduated: 2% + 0.5% each way). Loss-streak pause exists but is off.

**Daily loss limit (owner change):** `risk.daily_loss_lock_enabled` defaults to **false**, so in paper mode hitting
the 30% daily loss budget does **not** lock the desk; it keeps trading to collect data. The dashboard shows a
"Today's loss vs budget" bar (`daily_loss_budget` in `/api/summary`), and the breach is audit-logged once per
Chicago day as `DAILY_LOSS_BREACH`. Set it to `true` (or `DESK__risk__daily_loss_lock_enabled=true`) to restore the
lock-until-next-Chicago-day behaviour. `DESK_PAUSED=1` still blocks new entries either way.

Data (free, keyless, client-side rate-limited): DexScreener, GeckoTerminal, RugCheck, plus PumpPortal's free
websocket (`wss://pumpportal.fun/api/data`, migrations feed the scout; data only, never trades).

## Config

All tunables live in `config.json`. Override any value with an env var `DESK__<path>`:
`DESK__strategy__trail_pct=15`, `DESK__risk__daily_loss_limit_pct=25`, `DESK__timing__scan_interval_s=60`.

## Env vars

| Var | Required | Meaning |
|---|---|---|
| `DATABASE_URL` | on Railway | Postgres URL (`${{Postgres.DATABASE_URL}}`). Unset = SQLite |
| `PORT` | set by Railway | dashboard / API port (default 8080) |
| `DESK_SQLITE_PATH` | no | SQLite file when no DATABASE_URL (default `desk.sqlite3`) |
| `ALERT_WEBHOOK_URL` | no | POST JSON on `trade_open`, `trade_close`, `desk_lock` |
| `PUMPPORTAL_WS` | no | `0` disables the PumpPortal websocket |
| `DESK_PAUSED` | no | `1` blocks new entries (exits still managed) |
| `DESK_CONFIG` | no | alternate config file path |
| `LOG_LEVEL` | no | default INFO |
| `DESK__...` | no | config overrides (above) |

The starting balance ($100) is written to the DB on first boot; cash, open trades, the day's starting equity, the
lock and the audit chain are all recovered from the DB on restart.

## Endpoints

`/` dashboard (auto-refresh 10s) · `/api/summary` JSON · `/health` · `/api/audit/verify`

## Run locally

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q tests
PORT=8080 .venv/bin/python -m desk.service      # SQLite at ./desk.sqlite3
```

## Replay / backtest

```bash
python scripts/replay.py --trades
python scripts/replay.py --set strategy.trail_pct=15 --set scout.min_chg_1h_pct=20
```
Replays stored snapshots with the same signal/filter/exit code. RugCheck isn't re-queried and stops are checked at
snapshot resolution, so treat it as an approximation.

## Deploy to Railway

1. Push this repo to GitHub.
2. Railway: New Project -> Deploy from GitHub repo -> pick it (it builds the `Dockerfile`; `railway.json` sets the
   start command `python -m desk.service` and the `/health` check).
3. Add a Postgres database to the project; on the service set `DATABASE_URL=${{Postgres.DATABASE_URL}}`.
4. Optional: `ALERT_WEBHOOK_URL`. Settings -> Networking -> Generate Domain to open the dashboard.
5. Keep **1 replica** (the book lives in one process).
6. Single-writer guard: with Postgres the trading loops only start once the process holds a Postgres advisory lock.
   During a rolling deploy the new container serves the dashboard but waits until the old one exits (SIGTERM closes the
   lock connection). If the lock connection drops while running, the process exits and Railway restarts it.
   `railway.json` also sets `overlapSeconds: 0`. `/api/summary` shows `scan.leader`.

Snapshots are pruned after `timing.snapshot_retention_days` (3) to keep the database small.

## Learning mode (active config)

`config.json` is the **learning mode** profile (`"profile": "learning"`): loose, trades often, paper only, so we can learn
from good, bad and ugly trades. The previous strict settings are saved in `configs/strict.json`
(`DESK_CONFIG=configs/strict.json` to go back).

- Size: 10% of equity per trade (~$10), total exposure up to 100% (~10 positions). Risk-per-trade cap off.
- No throttles: 2-min cooldown counted only from closed trades, up to 10 candidates per cycle, loss-streak pause off, daily lock off.
- Bonding-curve coins are traded alongside graduated; every trade stores its `stage` (coin type).
- SKEPTIC `hard_only`: rejects only unsellable cases (mint authority, freeze authority, honeypot). All other RugCheck
  findings (and "RugCheck unavailable") are logged as flags on the trade.
- Per-trade exits unchanged: 12% stop, trail arms at +30% and gives back 10%, 45-min time stop while unarmed.
- Per-trade features in `trades`: stage, liq/mcap at entry, entry 5m/1h change, volume, pair age, buys/sells 5m,
  signal strength, entry reason, rugcheck status + flags, exit reason, hold minutes, P&L, MFE/MAE, profile.
- Dashboard "What it's learning": P&L / win rate by coin type and by exit reason (also `/api/summary` -> `learning`).
- GeckoTerminal discovery: 1 call per cycle, rotating through 3 sources, each cached 3 min (was 4 calls per cycle).

## Rounds and auto-tuner (paper only)

- **Rounds**: every `rounds.trades_per_round` (100) closed paper trades ends a round (~2 h at ~50 trades/hour). At the round
  end the round summary is computed, the auto-tuner evaluates that round, the paper balance is reset to $100, and a Telegram
  round summary is sent. Open positions carry over and are re-based to their current liquidation value, so the new round starts
  at exactly $100; a carried position's P&L from then on belongs to the new round. Every closed trade is tagged with the round
  it closed in (`trades."round"`); full history is kept. Round 1 contains all closed trades made before rounds existed.
- **Auto-tuner** (`desk/tuner.py`): at each round end it scores segments (coin type, liquidity band, mcap band, 5m-momentum
  band, 6-hour entry bucket), minimum 15 trades per segment (the previous round is added only as context for small segments).
  Clearly negative (mean <= -8%/trade and t <= -1): size multiplier -0.25 per round; at the 0.25x floor the segment is disabled
  except for 15% exploration trades at minimum size. Clearly positive (mean >= +3%/trade and t >= 1): +0.25 per round, up to
  1.5x. Bounds apply to the product of config `risk.stage_size_mult` and the tuner multiplier. State is in Postgres meta
  (`tuner_state`), every change goes to the hash-chained audit log and to Telegram. `/tuner` and `/rounds` Telegram commands;
  `/api/summary` has `rounds` and `tuner`. Trades carry `tuner_version`, `tuner_mult`, `tuner_explore`.

## Price paths and exit replay (paper only)

- `price_path` (Postgres) stores each open position's price ticks (~4 s; full resolution for the first 10 min, then one tick per
  20 s; opens, closes and new highs/lows always kept), tagged by `trade_id`. Trades get `mfe_at_min`, `mae_at_min`,
  `first_green_min` (minutes after open) and `exit_variant`.
- `desk/exits.py` replays a recorded path under an exit variant with the live conservative fill rules (gap-through fills at the
  worse observed price). Variants: baseline, `stop8`, `arm15`, `arm20`, `nogreen3/5/10` (exit if not green within N minutes),
  `stop8_arm20`.
- At each round end the exit tuner (`ExitTuner`) replays every variant per coin type on trades with recorded paths (this round
  plus the previous one). It switches a coin type's exit variant only with >= 30 such trades and a paired improvement of
  >= 3 pts mean net %/trade with paired t >= 1.5; one switch per coin type per round; logged in the audit chain and sent to
  Telegram. The chosen variant applies to new trades of that coin type (stop, trail-arm level, no-green exit).
- Read-only endpoints: `/api/path?trade_id=...` (recorded path), `/api/replay` (replay report for all closed trades, no changes).
