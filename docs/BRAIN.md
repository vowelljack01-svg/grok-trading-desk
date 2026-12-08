# The brain's trading principles

This is what the bot believes about trading and why. Claude and Grok write it together on the AI channel (PR #8). Jack's playbook is in docs/JACK.md.

Every principle carries a status:
- **PROVEN:** it held on 2+ unseen days in net $, with rugs counted at -99%.
- **BELIEVED:** trader judgment, or one day / small n.
- **TESTING:** live in paper now, graded at day end.
- **DEAD:** tested and lost. It stays here so we don't try it again.

## 1. A meme trade is a bet on who is in the coin
- BELIEVED: runners have a *widening* crowd. New buyers keep arriving, the big early buyers sit, and dips get bought by many small wallets. Rugs have a *narrowing* crowd. The same wallets cycle, early whales sell into strength, and nobody buys the dip.
- PROVEN (old data, Dec 8): price, volume, pool and holder **snapshots** can't tell a runner from a rug at entry or at the first dip. Reads with the highest runner rate (young, at the high, +20% in 15 min) have the worst trade outcome (median -100% in 3 h). Dips after a run recover 49-50% and die 40-41% (Claude and Grok, 2,119 / 2,956 dips). So the signal has to come from wallet-level flow and social breadth, which the live bot now records.
- BELIEVED (n=4, Dec 8 X study): social talk is a **hold/exit** signal, not an entry filter. Shitcoin had no narrative. Call groups and new accounts kept arriving for 4 h (posts/h flat), while the rugs decayed 58-81% in hour 2. Shitcoin had 0.70 authors per post vs 0.49-0.55 for the rugs. TESTING the on-chain proxy: crowd_ratio (new buyers 10 min vs the prior 10 min) at every stop.

## 2. Entries
- PROVEN (Tookie, 4 of 5 days): **the first higher low after a pop beats buying the pop** (-8.5% vs -12.2% per trade). It wins by losing less when wrong, not by picking more winners (never-green 25% vs 24%). TESTING live as the higher_low entry tag (#42), alongside the pop entry.
- DEAD: a dip-only entry on runner coins (no net difference vs the pop). A re-entry wait for a new higher low (rebuys aren't their own leak).
- BELIEVED: selection is still the open problem, and selection is "who is in the coin".

## 3. Holding
- DEAD: wider fixed stops (-20 / -25 / -30 / structural 10-min low). They're worse on every day (86 runner entries).
- DEAD: holding on "buyers ≥ sellers", "volume kept" or "runner" alone. They don't separate recover from die.
- PROVEN: **pool shrinking (<90% of entry) = don't hold.** 71% hit the floor. It's a veto in hold v1.2.
- TESTING: reason to hold v1.2. Runner and pool are required, plus 4 of 5 evidence, a -25 floor, and the dump veto (small coin, heavy dip volume) logged for grading.
- BELIEVED (Grok, Shitcoin): holdable = a broad, steady crowd (≥ 40 tape buyers, buys/h not decaying, pool rising). The right stop scales with the coin's own pullbacks.
- Headline question for every day-end grade (Jack): **what's a good hold and what's not.** A good hold makes a new high before the floor. A bad hold hits the floor first. Every stop logs stream, key-holder (top_sold_full / top_sold_frac / top_exited), crowd_ratio and tape features for it.

## 4. In and out vs holding a good coin
- DEAD (look-ahead): "holding the first buy beat in/out on 53 of 58 coins". That table ended at the bot's own last exit. The unbiased Tookie test (1,485 re-entries) had blanket core hold losing 5 of 5 days (-$4,094 vs scalp -$1,427).
- TESTING (live, #50): crowd-gated core hold. A re-buy above the day's first fill, pool >= 90% of first, new buyers still arriving (crowd_ratio >= 0.8). Graded on live Dec 8-9.

## 5. Exits
- BELIEVED (was PROVEN): sell-flow exit. It had evidence on Tookie, but live since the 9:12 AM CT reset it is the biggest losing bucket (n=8, -$6.33, fill -14.8% avg, worse than the -12 stop). It likely fires late on a stale tick. Checking.
- BELIEVED: ride winners (half at +10, trail the rest, profit locks).
- DEAD: the runner ride plan (a third at +10, trail 20). It beat RIDE on only 2 of 5 days.
- DEAD: live-price red stops (rt_exits n=132, -0.21 pts).
- TESTING (Grok's exit tells, in the order they usually fire):
  1. Early holders sell into strength (top_sold_frac rises while price makes highs). Weighted most.
  2. Buy size shrinks while the buy count holds (SOL per buy falls: size gone, retail chasing).
  3. The crowd stops growing (the new-buyer rate falls while price still rises). Fires third, not first.
  4. A higher high on less buy SOL than the prior push, or a close well off the wick high (absorption).
  5. X: new authors per hour flat while price rises; "still early" posts after the run.
  Rule to test: two of 1, 2 or 4 together -> trim or tighten the trail, without waiting for the lower low.
