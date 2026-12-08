# Deep dip vs buy/sell flow, graded on the saved follow logs (Nov 2, Jack: "Why don't you grade against back log?")
Data: follow-oct26-nov1 (A, 2,752 coins) and follow-nov1b (B, 1,418 coins). Flow = 5-min buys/sells/volume on each follow read
(DexScreener/GeckoTerminal counts; the backlog has no on-chain SOL buy vs sell). Deep dip rule as live; booked at exactly +30%
(-2 cost) or 4 h, rugs -99%, 1-SOL push charged. Script g.py.

| split | A n | A avg | A rugs | B n | B avg | B rugs |
|---|---|---|---|---|---|---|
| all signals | 993 | -1.0 | 39 | 154 | -4.0 | 9 |
| buys5 > sells5 | 249 | -6.2 | 30 | 57 | -4.5 | 7 |
| buys5 <= sells5 | 257 | -2.1 | 6 | 66 | -2.9 | 1 |
| 15m buys > sells | 351 | -5.7 | 32 | 76 | -3.4 | 8 |
| 15m buys <= sells | 300 | -0.7 | 5 | 62 | -5.3 | 1 |
| vol5 >= median | 253 | -11.5 | 34 | 62 | -7.5 | 7 |
| vol5 < median | 253 | +3.2 | 2 | 61 | +0.3 | 1 |

Finding: more buying at the dip does not pick winners; heavy buying/volume at the dip marks the rugs (34 of 36 A rugs, 7 of 8 B).
Quiet dips are the better half in both stretches but still ~0 in B (ex top 3: +1.0 A, -8.3 B). No edge proven; no gate shipped.
