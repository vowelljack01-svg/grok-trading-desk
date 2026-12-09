# Repeated mistakes

A running list of mistakes the bot has made more than once. Each entry gives the coins, what happened, the fix, and how it gets graded. The day-end replay adds to this list.

## Selling a busy coin as a "rug" on gross selling volume
- **Coins:** LDR (Dec 9 10:44Z, sold -6.6%) and Cupsey (Dec 9 9:29 AM CT, scored 100, sold -7% after 12 s).
- **What happened:** the rug-dump exit counted only SOL *sold* in 20 s per $1k of pool. Busy coins trade big in both directions. Cupsey had 30.7 SOL sold in 20 s (1.15 per $1k), but buyers matched it, 894 buyers vs 187 sellers over 5 minutes, and price was only -1%.
- **Fix (Dec 9):** a rug now needs NET selling (sold minus bought) of at least 1.0 SOL per $1k of pool. It also needs real damage: price at least 15% below the high (or the entry), or the pool drained 30% beyond what the price move explains. The settings are `r5.rug_drop_pct` and `r5.rug_pool_drain`.
- **Grade:** count deep-hold and scalp-room closes with a "rug dump" reason, and check where each coin traded 30 minutes later (POST_EXIT). A real rug should still be down 50% or more.
