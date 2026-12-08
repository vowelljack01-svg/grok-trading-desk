# Deep floor dip: why my +8-12% did not hold (Nov 2 03:30Z)

Same rule, same data (C_oos_clean NEW, C_fresh FRESH), liq $3k+, pool impact -400*90/liq, 2% cost, 10-min cooldown:

| exit booking | NEW avg | NEW ex top 3 | FRESH avg | FRESH ex top 3 |
|---|---|---|---|---|
| first read >= +30%, booked at that read's price (my loop6) | +18.4 | +1.5 | +10.4 | +3.9 |
| booked at exactly +30% (what a bot reading every 2 s gets) | -4.0 | -8.4 | -4.0 | -8.4 |
| needs 2 reads >= +30%, booked at 2nd | +8.5 | -11.5 | -2.2 | -8.7 |

The edge was the sim booking one-read jumps far past +30% on 1-5 min follow reads (e.g. +150% on a single read), which
a live bot that sells at the first +30% never gets. Deep study's independent re-sim (exact +30%, flat costs) got +0.1%.
Realistic: about -4%/trade, -8% without the top 3 coins. Market-wide (SOL/USD) moves had no effect on these stretches.
