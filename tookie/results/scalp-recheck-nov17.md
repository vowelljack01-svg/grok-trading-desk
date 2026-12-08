# Scalp re-check, own-pool reads only (Nov 17, Jack: "You need to reassess the data")

Data: follow logs Oct 27-Nov 1 (5.1M reads, 2,815 coins), DexScreener rows and unknown-source rows dropped (src pool/curve only),
single-read 2.5x spikes removed. Extra hold-out: safety rows Nov 2 03-14Z (1,359 coins).
Sim: buy at the read after the signal, 1 SOL each with price push vs the pool's SOL side both ways (SOL $93, from curve launch
mcap), fees curve 1.0%/side, pool 0.4%/side (generous; full-fee run 1.75/1.0 is ~1 pt worse). Take booked at exactly the target, stops at the crossing read,
price under 10% of entry = -99% (checked by hand: these are real LP pulls/dumps that stay dead). One trade per coin per hour.
Grid: random, momentum (5/15/30 min, +10/20/40%, with/without buyers>sellers, with/without first-90-min), dip (15/30/60 min high, -15/25/40%),
breakout (new 15/30/60 min high) x exits (take 8-50%, 10-60 min, stop none/10/20). 72 entries x 72 exits x 6 cap bands.
Judged: pick best on Oct 28-30, grade on Oct 31-Nov 1, then the reverse; top 3 coins removed.

## Random entries (the market itself), after costs
| cap | %/trade | zero-cost %/trade |
|---|---|---|
| $5-20k | -8.5 | -2.5 |
| $20-50k | -7.5 to -9.3 | -3.9 to -6.0 |
| $50-100k | -4.8 to -5.5 | -2.0 to -2.8 |
| $100-200k | -5.3 to -7.0 | -3.2 to -5.0 |
| $200-500k | -3.5 | -1.7 |
| $500k-1M | -2.9 to -3.2 | -1.5 to -1.8 |
Even with zero cost, buying followed coins loses: they drift down and $100k+ coins rug often (77 of 992 random $100-200k entries hit -99%).

## Best setups on held-out days (low fees)
- Every band's training winner turned negative on the other days. Best held-out: $20-50k dip (60-min high -25%) -1.4%/trade (116 tr, ex3 -3.0); $200-500k dip -0.9% (50 tr, ex3 -4.3).
- $100-200k momentum (+20% in 5 min, buyers lead, first 90 min, take 50%/15 min, stop 20%): train +6.7%/tr, test -8.0%/tr. By day +3.9, +8.0, -2.3, -19.6. All 5 days: -2.0%/tr, 52 rugs of 330.
- "+15% in 15 min early" (+10% in 15 min, first 90 min, take 15% or 15 min): every band negative, -5.7% ($100-200k) to -20%.
- $200-500k dip with buyers (60-min high -15%, take 50%/30 min, stop 10%): best overall, -0.8%/tr all days, ex3 -2.7%, 124 trades in 5 days. Not profitable.
- Nov 2 slice: no setup positive with 50+ trades.

## Verdict
No scalp in the saved data makes money after costs on unseen days. Bigger caps cut the cost (1 SOL push is ~0.2-1% at $100k+) but the coins themselves fall and rug.
Side note: older studies used SOL $180; this data implies ~$93, so their 1 SOL push cost was about 2x too high. Rerun with the right cost still loses.
