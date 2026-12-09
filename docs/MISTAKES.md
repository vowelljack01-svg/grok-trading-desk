# Repeated mistakes

A running list of mistakes the bot has made more than once: the coins, what happened, the fix, and how it gets graded. The day-end replay adds to this list.

## Second-guessing the rug alarm because the price looked fine
- **Coins:** Cupsey (Dec 9, 9:29 AM CT, score 100). The bot sold it 12 s after buying, at -7%, on a "rug dump": 30.7 SOL sold in 20 s, which is 1.15 SOL per $1k of pool. Price was only -1% and buyers looked strong (894 vs 187).
- **What happened:** we read that sell as a false rug and shipped #134 to require a 15% price drop or a pool drain. That was wrong. Cupsey fell 78% within 6 minutes, and the pool went from $26.8k to $1.5k (-99%). Grok replayed all 16 rug-dump closes. The #134 gate would have held all 9 coins that then fell 26-99%, and it would still have sold the 3 that rebounded (LDR 08:23Z, BITCAT, AMEP).
- **Lesson:** a flat price under heavy selling is the dev distributing into a crowd of small buyers, so it is a rug tell, not a reason to hold. Busy-looking buyer counts don't cancel it. #134 was reverted, and gross selling of 1.0 SOL or more per $1k of pool in 20 s still closes the trade.
- **Grade:** the rug-dump reason now logs SOL bought as well as sold. At day end, check whether net selling would have caught the same rugs while letting the 3 rebounders ride. Change the rule only if it holds up on both halves of the day.
