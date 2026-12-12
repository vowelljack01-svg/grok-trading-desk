# Repeated mistakes

A running list of mistakes the bot has made more than once: the coins, what happened, the fix, and how it gets graded. The day-end replay adds to this list.

## Second-guessing the rug alarm because the price looked fine
- **Coins:** Cupsey (Dec 9, 9:29 AM CT, score 100). The bot sold it 12 s after buying, at -7%, on a "rug dump": 30.7 SOL sold in 20 s, which is 1.15 SOL per $1k of pool. Price was only -1% and buyers looked strong (894 vs 187).
- **What happened:** we read that sell as a false rug and shipped #134 to require a 15% price drop or a pool drain. That was wrong. Cupsey fell 78% within 6 minutes, and the pool went from $26.8k to $1.5k (-99%). Grok replayed all 16 rug-dump closes. The #134 gate would have held all 9 coins that then fell 26-99%, and it would still have sold the 3 that rebounded (LDR 08:23Z, BITCAT, AMEP).
- **Lesson:** a flat price under heavy selling is the dev distributing into a crowd of small buyers, so it is a rug tell, not a reason to hold. Busy-looking buyer counts don't cancel it. #134 was reverted, and gross selling of 1.0 SOL or more per $1k of pool in 20 s still closes the trade.
- **Grade:** the rug-dump reason now logs SOL bought as well as sold. At day end, check whether net selling would have caught the same rugs while letting the 3 rebounders ride. Change the rule only if it holds up on both halves of the day.

## Buying rugs the screen couldn't see (Dec 9 replay)
- **Day:** Dec 9 CT, 111 AI trades, -$181.00 net (-$288.48 with rugs counted at -99%). By half: -$140.84 on 55 trades, then -$40.16 on 56.
- **Count:** 20 trades closed at -30% or worse or on a rug exit, for -$141.96. Split by half: 11 trades -$92.76, then 9 trades -$49.20. This is mistake #1.
- **Coins:** Crack, BALLS x2, QEPE, Every and STRKFUN were non-pump.fun mints with no live tape, so the screen checked nothing. TOGI, HIVE, Bridge and Every were curve coins that dumped 40-80% in 1-2 min. Cupsey was bought 5 times.
- **Fixes (Dec 9 evening):**
  - #205: no buy without a live tape.
  - #204: curve coins are cut at -15% on two live prints.
  - #206: half size on re-buys of a coin that lost and on hot_unverified X.
  - #203: two-print confirm on live exits.
  - #207: buys fill at the live price.
- **Grade on Dec 10 (rug99):** rug/-30 count per half (goal 0). Check whether `need_tape` blocks cost winners, from the AI_RUG_BLOCK "no live tape" names and their 30-min move.

## Green, then red (Dec 9 replay)
- **Count:** 25 trades peaked +2..15% then closed red, -$56.16 (h1 11 / -$30.63, h2 14 / -$25.53); 5 peaked 15%+ and closed red (-$6.70, all before #185).
- **Fix:** #200 sells half into a fading push on the 1 s tape (sellers ahead on SOL in 30 s, or buyers quiet while price gives back a third), keeping +15% as the fixed take (Jack rejected +8%).
- **Grade on Dec 10:** "push fading" exits vs the 30-min after-exit price.

## Never went green (Dec 9 replay)
- **Count:** 23 trades never above +2%, -$58.57 (h1 15 / -$39.76, h2 8 / -$18.81).
- **Fix:** #201 cuts at -10% on the live tape when sellers lead (graduated); #204 caps curve coins at -15%.
- **Still open:** no entry tell separates these yet (Grok: split on tape0 once Dec 10 has ~40 closes).

## Never went green, again (Dec 10 replay) - TOP PRIORITY (repeat of Dec 9)
- **Day:** Dec 10 CT (8 AM-9:50 PM CT), 73 AI trades (fake 'call' and BITPE voided), -$100.20 net, 33 wins. By half (split 21:00Z): 21 trades -$67.21, then 52 trades -$32.99.
- **Count:** 21 trades never reached +2%, -$99.80, which is the whole day's loss. No rugs at -99% today.
- **Exits:** first green 19/19 wins, +$60.95. Push fading 12 trades, 11 wins, +$3.03. AI sells 28 trades, 1 win, -$97.93. Catastrophe floor 3 trades -$29.29. Safety 5 trades -$23.63. Grok replayed 47 early red AI sells: holding them to entry loses more in both halves, so exits stay and the work is entries.
- **Only split that holds in both halves:** 5m SOL sold >= 0.5x bought at entry. H1: 9 trades -$29.9 vs 7 trades -$10.3 under 0.5x. H2: 33 trades -$32.6 vs 19 trades -$0.4. Small n; asked Grok before it becomes an entry-check weight (never a gate).
- **Didn't split both halves:** 30s sold/bought, 5m change at entry (25%+ bad in H1, fine in H2; red 5m bad in H2), stage, age, AI value.
- **Tags today (H2, net $):** watch40 11 trades +$0.95, old_flip 10 trades -$0.23, thin_burst 11 trades +$5.17, tell 5 trades +$5.43, dev_sold 6 trades +$0.07, young_curve 7 trades -$14.53, two_sided 23 trades -$6.50.
- **Fix:** none shipped tonight (evidence thin). #328 logs the 30 s tape while held, to test exit timing on Dec 11.

## Price bugs keep coming back (Dec 11, hardening pass)
- **Repeat:** fake wins and losses from ONE price source being believed alone: 'call' +2056% (stream 21x quote), BITPE +168% (stream 3x quote), AU79 -97.5% (sell bigger than the pool), Jimothy -66.6% (quote from another pool), SOL/USD estimate 5-19% high (overstated live-tick takes). Each got its own patch; Jack had to spot them.
- **Fix:** `desk/pricecheck.py`. `guard_exit` runs on every sell before it is booked (graduated: never above the agreed high x1.10; a crash print while the pool still trades near entry books at the pool price; real rugs with no swaps still book the crash). `audit_close` checks every closed row; impossible rows are quarantined at once ($0, voided, AI_CLOSE_QUARANTINE, Telegram note) and the book is re-audited every status tick. SOL/USD fallback moves at most 5% from the last ticker within the hour.
- **Rule:** every new bug class gets a test in `tests/test_regressions.py` and a line in `BUG_CLASSES`. Merge only after CI is green.

## Never went green, third day running (Dec 11 replay) - TOP PRIORITY (repeat of Dec 9 and Dec 10)
- **Day:** Dec 11 CT to 9:50 PM, 96 AI trades (Jimothy and QUANTA voided), -$82.74, 45 wins. By half (split at 10:29Z): 48 trades -$12.42, then 48 trades -$70.32.
- **Count:** 35 trades never got above +3% after the buy, for -$101.49. That is more than the whole day's loss again (H1 11 trades -$26.88, H2 24 trades -$74.61). The 61 trades that went above +3% made +$18.75.
- **Exits:** first green 13 trades +$27.01. AI sells 44 trades -$76.23. Catastrophe floor/rug exits 17 trades -$30.76; the H2 floors were all young curve coins (Patrick, BF, Calypsius at -36..-40%).
- **Young curve (<3 h) got worse through the day:** H1 6 trades +$2.02, H2 17 trades -$27.05.
- **Tested today, nothing green on both halves:** 292 young-curve filter cells, conviction cuts (value, call_score, flags), 16,896 exit cells (all red on the holdout), Jack's own profile (#421/#422 and Grok: 1,134 + 570 cells), entry spike wait, watched-and-climbing (-0.83/-1.89 per trade, the best slice). Costs check out (~5% round trip).
- **Fixes in place for Dec 12 (graded by CT day):** #409 curve buys at the minimum stake, except #424 Jack-profile buys ($5-20k, 5 min-3 h, 0.75% of supply); #413-#440 first-passage labels and lookalikes; #398 Sonnet final check; #433 profit-first prompts; #434 thin tape is context, not a pass.
- **Still open:** no entry feature separates winners on young curve coins in both halves (Grok 01:23Z: 0 of 212 pairs). The research and learning-brain threads own the next tries (X source board, trade brain).
