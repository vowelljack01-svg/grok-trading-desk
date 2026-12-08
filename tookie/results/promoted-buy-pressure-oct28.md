# Buy-pressure entry test on promoted paper tools (Oct 28, 3:50 AM CT)

Ask: after the CbFQ and MzUx paper losses (bought at buys 1.1x and 1.4x sells), should the promoted bb_bounce, pullback and rsi_bounce entries require 5-min buys of at least 1.25-1.5x sells?

## Data
- Live practice trades, Oct 27 7 AM CT to Oct 28 2 AM CT.
- Each trade's first one_trade_path row (5-min buys and sells at entry) joined to its tech from the one_trades dumps: 1,078 trades joined.
- Clean coins only: pool $10k+, cap $25k+, liq/mcap 3-90%, $20+ a trade. For the three promoted tools that leaves 102 clean trades; 51 were removed by the filter.
- pnl is the practice result.

## Results by buys/sells at entry (bb_bounce + pullback + rsi_bounce)

| Buys / sells at entry | Trades | Avg | Halves | Win rate |
|---|---|---|---|---|
| under 1.0 | 24 | +12.2% | +7.8 / +15.9 | 62% |
| 1.0 to 1.25 | 23 | -0.7% | -1.0 / -0.0 | 65% |
| 1.25 to 1.5 | 14 | -3.4% | -4.4 / -2.3 | 50% |
| 1.5 to 2.0 | 24 | +1.5% | -2.3 / +6.0 | 62% |
| 2.0 and up | 17 | -5.9% | +1.9 / -8.3 | 35% |

What each proposed rule would do:
- **Require buys at least 1.25x sells:** the 55 trades kept average -2.0% (halves -2.2 / -1.9). The 47 trades it would skip average +5.9% (halves +2.6 / +10.3).
- **Require buys at least 1.5x sells:** the 41 trades kept average -1.6%. The 61 trades it would skip average +3.8%.
- **No rule (all 102 trades):** +1.6%.

Across all tools (633 clean trades), the ratio makes no difference: both thresholds keep and skip trades at about -4.4% to -5.1%.

## Verdict
Not shipped. On these bounce and pullback tools, a buy-pressure floor cuts the best entries. The dips bought while sellers still led (under 1.0x) did best, at +12.2% in both halves, which fits what these tools are built to do: buy the dip.

CbFQ (1.1x) and MzUx (1.4x) fall in the weak 1.0-1.5x middle, but that band is only 37 trades. A middle-band block would be fitting the noise.

The two losses look more like entry-location problems (bought mid-range, not at the floor) than flow problems; this should be checked against grad_follow reads at noon.
