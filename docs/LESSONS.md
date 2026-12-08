# Lessons carried over from the old bot (Tookie, Oct-Nov 2026)

Each lesson is ported as code, one at a time, and kept only if it helps net $ on the next days.
Full source: the old bot's Bible (Tookie-Bible.md, Oct 30 2026).

| # | Old-bot lesson (evidence) | Status here |
|---|---|---|
| 1 | DexScreener quotes lag 25-30 s; buying on them buys coins already falling (fake dips/tops, Nov 1-3) | DONE PR #5: tape check on the live on-chain stream, buys fill at the live price |
| 2 | Stale price = no trade (safety gate) | DONE PR #5: stale / not-on-chain blocks the buy |
| 3 | Falling knives lose: -6.6% (2,341) vs +1.1% (Oct 25) | DONE PR #5: "already falling" and "sellers in control" block; the coin is re-checked next scan |
| 4 | Real buyers decide: buyers_lead (60%+ buys) n34 -0.3% vs n24 -16.9% (Oct 31) | DONE PR #5 (live: 2+ buyers, sells <= 1.5x buys in 30 s); next: buy-share weight in the brain |
| 5 | Faster "not green yet" exits lose on every variant, 1,617 + 58 trades (Oct 31) | DONE PR #6: time-only exit removed, exits on evidence |
| 6 | Judge in dollars, rugs at -99%, never an unweighted average | DONE PR #1 |
| 7 | Stops/fills match the chain once prices are live (Nov 1 backfill) | DONE: r5 real-time exits + PR #5 live fills |
| 8 | Not buying tops: not_top +7.5 pts both periods (Oct 30) | NEXT: pullback entry (wait for the higher low on live buyers), graded at day end |
| 9 | Letting runners run beat early takes on every replay (Oct 25, Oct 30) | NEXT: grade scalp +10% sell-all vs trail on the day's trades |
| 10 | Safety gates: fake pool (liq > cap or < 10% of cap), dev buyout, bundle sold before grad | NEXT: add the missing ones to strategy.filters |
| 11 | First minutes after graduation lost (5 of 5, Oct 30) | WATCH: post_migration trades graded by minutes since graduation |
| 12 | Re-buying far above our last sell: -5.6% (99 trades) | WATCH: graded at day end (no ban; Jack: trade better, not less) |
