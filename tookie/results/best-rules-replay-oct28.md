# Best-rules replay, Oct 26 12:06 PM CT to Oct 28 6:40 AM CT (Jack's "past 3 days" ask)

## How it was run
- **Data:** grad_follow reads every ~5 min on 735 coins. These reads only start Oct 26 12:06 PM CT, so this covers about 42 hours, not a full 3 days.
- **Coins:** clean only. Pool $10k+, cap $25k+, liq/mcap 3-90%, $20+ a trade, and at least 30 min after graduation.
- **Sizing and results:** 3 SOL a trade, before fees.
- **Fills:** honest. Each exit fills at the next read's price, so a gap through the stop is booked at the gapped price.
- **Gates:** runup60 (no buy at 2x+ the 60-min low), crash block (no buy 30%+ under the 15-min high), gone_early bundle.
- **Entries:**
  - floor_bounce: floor tested 2+ times over 20+ min, price in the bottom third of the hour's range and turning up, buys at least 1.25x sells, $50+ a trade.
  - flow_dip tuned: 10% dip, higher low, buys at least 1.5x sells.
- **Exits:** -25% rug stop. Once a trade is up 8%, a 40% trail from the peak. 8 h cap.
- **Not replayable on 5-min reads:** bb_bounce, pullback and rsi_bounce, which trade 1-second chart patterns.

## Results

| Set | Trades | SOL | Win | 2x+ | -top3 | Halves | Oct 26 (from noon) | Oct 27 | Oct 28 (to 6:40 AM) |
|---|---|---|---|---|---|---|---|---|---|
| floor_bounce only, no re-buy after a loss | 21 | **+31.2** | 48% | 3 | -8.3 | +6.5 / +24.7 | +8.2 (6) | +25.7 (11) | -2.7 (4) |
| floor_bounce + flow_dip, no re-buy after a loss | 70 | +24.0 | 30% | 6 | -15.2 | -3.5 / +27.5 | +4.4 | +25.9 | -6.3 |
| floor_bounce + flow_dip, re-buys allowed | 107 | **+35.7** | 34% | 8 | -6.4 | +15.5 / +20.2 | +12.4 | +27.4 | -4.1 |
| Paper actual (each trade scaled to 3 SOL) | 21 | about -4.7 | 33% | 0 | | | -1.3 | -3.2 | about -0.1 |

Paper actual for Oct 28 includes the overnight CbFQ -13.4% and MzUx -3.8% trades.

## Fees
Graduated coins cost about 1% a side, so roughly 2% a round trip:
- floor_bounce only: about 1.3 SOL in fees;
- both tools with re-buys: about 6.4 SOL in fees.

## Gate checks (both tools, no re-buy)
- Without gone_early: +19.1 SOL. With it: +24.0.
- Without the runup cap: +23.6. With it: +24.0.
- Without the crash block: +24.3. With it: +24.0. The crash block is flat in this window.
- Without the no-re-buy rule: +35.7. With it: +24.0. That rule costs about 11.7 SOL here.

## Top trades (hand-checked)
| Coin | Tool | Bought | In | Out | Result | Exit |
|---|---|---|---|---|---|---|
| HAsT | floor_bounce | Oct 27 10:14 PM | $105k | $1.01M | +867% | trail (peak $1.87M; pool only $17k, so the real buy is about 2 SOL at the 2.5% pool cap) |
| APLP | floor_bounce | Oct 26 9:26 PM | $46k | $177k | +287% | 8 h cap |
| CbFQ | flow_dip | Oct 27 11:10 AM | $72k | $253k | +250% | 8 h cap |
| 9v4a | flow_dip | Oct 26 8:15 PM | $2.1M | $6.1M | +188% | 8 h cap |
| 28vW | flow_dip | Oct 27 11:23 AM | $72k | $205k | +184% | 8 h cap |
| Fssj | floor_bounce | Oct 27 10:02 PM | $99k | $259k | +161% | trail |

Worst trades: 3yM6 and 2cRh at -99%. Both were floor_bounce entries that rugged through the stop (honest gap fills).

## Read
- Jack's floor trade is the clean edge in this window: both halves green, and half its trades won.
- flow_dip adds only about +3 SOL over 91 trades in the longer window, so it stays in practice.
- Every set is negative without its top 3 trades. The profit comes from catching runners.

## Re-run with the shipped #628 exits (7:00 AM CT)

The first run above used a -25% stop on every trade. This re-run uses the exits that went live in #628.

**Exits used:**
- flow_dip:
  - evidence stop: sell at -10% when sellers lead on that read;
  - -50% rug stop;
  - 40% trail once the trade is up 8%;
  - 8 h cap;
  - no 2 h timer.
- floor_bounce: -25% stop and a 30% trail.
- Protect (both tools): once a trade has been up 8%, sell at about +3% gross, which is about +1% net.

**Gates and limits:**
- runup60 is off on paper. Paper uses its own late/top blocks, which were not modelled here.
- Crash block and gone_early are on.
- No re-buy after a loss.
- band_top is not modelled.

| Set | Trades | SOL | Win | 2x+ | -top3 | Halves | Oct 26 pm / Oct 27 / Oct 28 am |
|---|---|---|---|---|---|---|---|
| **Shipped set (floor_bounce + flow_dip)** | 95 | **+45.4** | 34% | 6 | -5.8 | +9.3 / +36.0 | +16.2 / +34.9 / -5.7 |
| Shipped set + flow_flip (sellers lead and 10% off the peak) | 107 | +37.4 | 43% | 7 | **+9.4** | +14.2 / +23.2 | +15.9 / +21.4 / +0.0 |
| flow_dip alone, shipped exits | 88 | +16.8 | 30% | 5 | -10.8 | +9.1 / +7.7 | |
| floor_bounce alone, shipped exits | 22 | +36.6 | 59% | 2 | -2.1 | -0.4 / +37.0 | |
| Shipped set with re-buys after a loss | 174 | +36.4 | 33% | 9 | -14.7 | +12.9 / +23.5 | |
| Paper actual (3 SOL a trade) | 21 | about -4.7 | 33% | 0 | | | -1.3 / -3.2 / -0.1 |

**What changes:**
- With the evidence stop, flow_dip is green in both halves (+16.8 SOL), so it should stay on paper.
- The flow_flip version is the only set that is still positive without its top 3 trades.
- With these exits, re-buys after a loss no longer help.
