# Jack's master rule, cap bands and 9Pq7 (Oct 27 evening)

Data: grad_follow 10-min DexScreener reads, Oct 26 12:06 PM CT to Oct 27 6:38 PM CT. That covers 612 graduated or called coins and 1,642 reads.
- Clean filter: pool $10k+, liq/mcap 3-90%, $20+ per trade.
- Sizing: 3 SOL a trade, results before fees.
- Missing: bundle reads, X data, and any coin shorter than 30 min of follow.
- Scripts: scratchpad master.py / bands.py / grid.py (copied to this folder).

## 1. Master rule ("dip, comes back, flow is real")

The rule buys when all of these hold:
- the coin dipped 15%+ off its 1-hour high;
- the current read is 8%+ off the 30-min low and above the previous read;
- that low is a higher low than the hour before;
- buys are at least 1.5x sells, at $50+ per trade, on 10+ trades;
- 5-min volume is not falling.

Exit: the runner hold. That is a -25% stop, then a 30% trail once the trade is up 8%, with an 8 h cap.

| Set | Trades | SOL @3 | Halves | -top1 | -top3 |
|---|---|---|---|---|---|
| Buy first clean read, quick take (+50/-25/4h) | 137 | -33.4 | -13.9 / -19.5 | | |
| Buy first clean read, runner hold | 137 | +17.9 | +29.2 / -11.2 | -15.0 | -30.1 |
| Master rule, quick take | 190 | -21.4 | -2.7 / -18.8 | | |
| **Master rule (buys 1.5x+, higher low), runner hold** | **104** | **+11.2** | **+7.2 / +4.1** | -8.6 | -19.8 |

16 variants were tried. The pattern that held across them:
- Requiring a higher low and buys at least 1.5x sells is what keeps both halves positive.
- Quick takes lose in every version.
- Without the top 3 winners every version is negative, so the edge comes from catching runners.

### Per coin (best set)

| Coin | Peak | Master rule |
|---|---|---|
| 9Pq7 | $1.35M | Bought $268k at 3:28 PM CT Oct 27; +404%, still riding at end of data |
| 51Sf | $1.75M | Bought $280k at 7:13 PM CT Oct 26; +55% (trail) |
| APLP | $310k | 6 trades: one +76% (bought $83k at 12:59 AM), four stops or flat, net about -5 SOL |
| 2BJD | $1.19M | No entry (ran straight up from launch, no dip on 10-min reads) |
| FYUy | $300k | No entry (same) |
| 2bQ2 | $321k | No entry (same) |
| E73m | $384k | No entry (good: it rugged to $2k) |
| DEZr | - | Not in the follow data |

Rugs let in: **none of the 9 named rugs** (5fYB, FWQx, FEGX, BFXY, 8Md9, GurP, 4ALE, HWsZ, E73m).

**Verdict:** a real-flow filter keeps rugs out and catches dip-and-go runners. It is positive in both halves, but the sample is small (30 h) and it was picked from 16 variants. Ship it as a practice-only A/B tool first and promote it to paper once it has 30+ trades.

## 2. 9Pq7 entry near the top

- Paper never bought 9Pq7.
- Practice bought it about 14 times, from 3:13 PM CT ($193k) to 5:58 PM CT ($1.18M, big_trades), and that last trade is still open.
- Practice takes every candidate (PRACTICE_RANK_MIN=0) with no check on how far the coin has already run. That is how it buys at tops; paper has the late block.
- Its trades were mostly +5-15% pump_sells with -15 to -24% stops, plus one +33.6% peak_trail.
- The bundle: 10 equal wallets of about 8.8 SOL (79 SOL in total) bled out steadily over about 15 min, down to 1 SOL held by 3:13 PM. It was a slow chunk-sell that buyers absorbed.

## 3. Cap bands: where are the safe X's?

First clean read in each band, then the next 24 h (612 coins).

| Entry band | Coins | 2x | 3x | 5x | 10x | Fell 60% before 2x |
|---|---|---|---|---|---|---|
| $25k-100k | 405 | 26% | 16% | 7% | 1% | 52% |
| $100k-300k | 147 | 29% | 9% | 5% | 3% | 61% |
| $300k-1M | 32 | 25% | 19% | 9% | 3% | 62% |
| $1M-3M | 8 | 12% | 12% | 12% | 0% | 38% |
| $3M-10M | 1 | - | - | - | - | - |

- In 30 h, **8 coins of 612 passed $1M, 2 passed $2M, and 1 passed $5M** (9v4a $6.9M).
- Jack is right that $2M+ coins are rare. The $1M-10M band has almost no trades to take.
- The 2x odds are about the same (25-29%) at every band under $1M, and over half of all coins fall 60% first.
- So the band doesn't decide it; the flow filter does.

**Recommendation:** keep paper on $100k-1M graduated coins with real flow and a higher low, and let the runner hold do the work. Don't wait for $1M+ coins; there are too few of them.

## 4. Hold longer / get in earlier (Oct 27 7:55 PM CT, Jack ask)

Same 612 coins, clean, 3 SOL, before fees, same halves split. Scripts: longer.py, longer2.py, longer_wu.py.

| Variant | Trades | SOL | Halves | -top3 |
|---|---|---|---|---|
| Current (dip 15%, rec 8%, 30% trail) | 104 | +11.2 | +7.2 / +4.1 | -19.8 |
| Earlier: dip 10% | 117 | +15.4 | +6.4 / +9.0 | -15.6 |
| Earlier: rec 3% | 111 | +12.6 | +6.7 / +6.0 | -18.4 |
| Earlier: buy without waiting for an up-read | 118 | +1.7 | +5.7 / -4.0 | -29.3 (loses) |
| Longer: 40% trail | 93 | +23.9 | +14.2 / +9.7 | -8.9 |
| Longer: 50% trail | 89 | +13.1 | +10.7 / +2.4 | -20.4 |
| Longer: 40% trail, 24h cap | 92 | +6.1 | -4.4 / +10.5 | -21.7 (loses) |
| Longer: evidence exit (flow flip / lower low) | 108-110 | +6 to +10 | | worse |
| **Combined: dip 10% + 40% trail** | **101** | **+30.5** | **+14.0 / +16.5** | **-2.3** |
| Combined + rec 3% | 105 | +34.6 | +17.6 / +17.0 | +1.8 |

Neighbours (dip 10-12%, trail 35-45%) all land +24 to +35 SOL with both halves green.
Warm-up check (10/30/60 min): the combo beats the current rule at every setting (+36.5 / +30.5 / +23.9 vs +27.5 / +11.2 / +10.1).
The 10-min warm-up second half is still red (-3.2 vs -5.3).

Verdict: get in at a 10% dip (not 15%) and give it a 40% trail (not 30%), with the 8 h cap kept. Send it to practice flow_dip.
