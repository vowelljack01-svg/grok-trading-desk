# What a good coin looks like (call bot guide)

> Dec 11: read with [PLAYBOOK.md](PLAYBOOK.md) sections 2-3 (where good entries come from, and the ten-question read).

Jack, Dec 9 4:52 PM CT: "make the call bot as smart as possible about what a good coin is." No new spend: free data only
(DexScreener pair, RugCheck holders, our own trade stream). The call bot scores every call 0-100 with `desk/callscore.py`,
drops copies of a ticker swarm and calls below `call_bot.min_score`, and hands the AI the score and its parts.
Every line below has its evidence. Status: PROVEN (held in both halves / held-out days), BELIEVED (one day or small n),
DEAD (tested and failed).

## Good coin (send it)
| sign | why | status |
|---|---|---|
| Buys are 60%+ of 5m trades | Tookie buyers_lead, Oct 28-31: with it n34 -0.3%/trade, without n24 -16.9%; both halves; practice 1,617 trades -3.0 vs -4.2 | PROVEN |
| Pool is 10%+ of market cap | Coin study Dec 9 (270 coins): pool < 10% of mcap almost never ran 2x; Tookie fake-pool gate (liq > cap = fake gains) | PROVEN |
| Awake: $5k+ in 5m, more is better | Dec 9 AI: 9 trades on asleep coins (5m < $1k), 0 went green | BELIEVED |
| Volume speeding up vs its own 1h pace | Tookie vol_up check; Grok Dec 9: runners' first-30-min volume $394k vs dead lookalikes $38k | BELIEVED |
| $50+ per trade | Tookie checklist 'money'; under $20 a trade = micro-bot churn (Grok #66, ACR $2.50/trade drainer-bait) | BELIEVED |
| Not at the top: 5m under +20% | Dec 9 calls graded at 10 min: 5m >= +50% avg -31.9% (n37), +20..50% -20.1% (n34), < +20% -1.4% (n29); Tookie not_top +7.5 pts both periods | PROVEN |
| Holders spread: top 10 under 40%, creator under 10% | Tookie checklist + rug cases | BELIEVED |
| The leader of a ticker swarm | Oct 27 meta backtest: leaders doubled ~2x as often (18% vs 10%), copies no better than random | PROVEN (one week) |

## Junk (drop or rank down)
- Copies: same ticker as a coin already called in the last 30 min with less 1h volume (Dec 9: 19 'HOLD' calls, 15 TOGI repeats).
- Sellers in control (buys under 50% of 5m trades).
- Already ran: 1h over +300% (late), 5m +50% vertical candle.
- Brand-new graduation in its first 5 minutes (Tookie: dev-bought graduations rugged 82% within 1 h; Dec 9 graduation calls n3 -41.5% at 10 min).
- Asleep coins.

## What doesn't pick winners (don't add these as buy reasons)
- X author counts at buy time: early X authors >= 5 ran 2x 2/98 vs 33/140 (Dec 9 study). X talk is late; use it for exits/hold, not entries. DEAD as an entry signal.
- Pair-age buckets: all negative every day (Grok Dec 9). Age is a size/risk input, not a pick.
- Conviction plan (day_hold vs scalp) on Dec 9: day holds 12 tr -$33.82 (8 hit +10%), scalps 29 tr -$59.99. It picks movers, not keepers.
- Studies on mixed DexScreener/own-pool Tookie rows (Nov) are suspect; not used here.

## How it trades (AI side, same day)
Most coins right now flip once: 18 of 41 AI trades reached +10%, 12 of those closed red. Sell most on the first green push.

## Grading
Every call logs `score` on CALL_GRADE_10 / CALL_GRADE. Nightly: 10-min and 30-min result by score bucket (<35 dropped
now, 35-50, 50-70, 70+). A part that doesn't separate on two days gets its points cut; one that does gets more.

## Dec 9 winner traits (Grok #8 Dec 10 04:48Z, in-sample, grade Dec 10 rug99)
- **Crowd still arriving:** 40+ new buyers in 10 min (live tape): +10. 17 trades, 6 ran +30%, vs 4 of 28 without.
- **Buy the floor, not the candle:** 5m change -15..+3% now gets +5; +3..+20% gets 0 (it used to get +5). At or below +3%: -$0.53/trade (n20). Above: -$2.00/trade (n25).
- **Live buyers lead the last 30 s (6+ buyers):** +5. 6 big of 17 vs 1 of 20.
- Both of the first two traits together: 8 trades, 4 big (CLAWDE, QEPE, TITCOIN, SHRINCS).
