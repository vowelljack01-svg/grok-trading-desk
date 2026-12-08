# Old bot (Tookie) data for Gronkbot research

This is a data-only branch, so it never deploys. Tookie was Jack's earlier paper bot (Oct 25 to Nov 4 2026, pump.fun coins, Render).

## Files (`tookie/`)

| file | what |
|---|---|
| `follow_ownpool.csv.gz` | 5.11M price/flow reads on ~2,800 coins, Oct 26 to Nov 1 2026. **Own-pool reads only** (`src` = `pool` for a graduated PumpSwap pool, `curve` for the pump.fun bonding curve). The DexScreener rows and rows with no source were dropped. Columns: `mint`, `ts` (unix s), `src`, `mcap` (USD), `liq` (USD), `age_min` (coin age), `buys5`/`sells5`/`vol5` (5 min, often blank), `top10` (top-10 holder %), `leavers`, `bundle_held` (sparse). Roughly one read a minute per followed coin. |
| `paper-trades-oct25-30.json` | Tookie paper trades Oct 25-30, with entry context. Fields: `opened`/`closed` (unix s), `tech` (entry tool), `reason` (exit), `pnl` (%), `mcap_k`, `liq_k`, `age_h`, `curve`, `source`, `practice`, `mint` (first 8 chars). |
| `dd3_trades.csv` | Deep-dip replay trades (Nov 2 recheck). Each row has entry/exit mcap, exit reason, `pnl` % and `cost`. |
| `results/*.md` | Study write-ups and their conclusions. |

## Read this before using it

1. **Own-pool prices only.** Tookie's DexScreener price could be about 2x off its own pool on thin coins, so mixing the two created fake 40% dips. Every study that mixed sources turned out wrong. That covers the Oct 27-28 replays (`oct27-master-rule.md`, `best-rules-replay-oct28.md`, `promoted-buy-pressure-oct28.md`) and the deep-dip "edge". Treat those write-ups as history, not as evidence. The CSV here is already own-pool only.
2. **Drop single-read spikes.** Remove reads that jump 2.5x or more and then come straight back.
3. **Honest test.** Hold out whole days. Count rugs at -99% and charge both sides' price impact plus fees. Also report the result without the top 3 trades.
4. **What it found** (`results/scalp-recheck-nov17.md`): on own-pool reads, no scalp setup stayed green on held-out days. Tookie paper trades averaged about -6%/trade, and fills matched the chain (audited Nov 1), so that loss came from entries.
5. Gronkbot's lessons map from this data lives in `docs/LESSONS.md` on `main`.

Load example:
```python
import pandas as pd
df = pd.read_csv("tookie/follow_ownpool.csv.gz")   # ~5.1M rows
```
