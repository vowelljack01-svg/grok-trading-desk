# Rug-check log scoring (one_safety_row, Nov 1 21:48Z - Nov 2 03:01Z)

Data: 296 follow rounds (~every minute), 1,222 coins, 312k rows. Scripts here; rows.pkl = (cols, {mint: rows}).

Collapse = cap falls 90%+ between reads <=3 min apart from $5k+. 70 coins collapsed, 68 stayed dead (all pump.fun
mints; median cap before $89k, liq $23k, then ~$40-60 cap and ~$100 liq: pools drained).

Gate on each coin's first tradeable row ($5k+ cap, $3k+ liq), 272 coins, 70 collapsed (25.7%):
- bundle (launch bundle still holding): 54 coins, 44 collapsed (81%)
- bundle_selling 10 -> 5 (50%), bundle_buyout 6 -> 3 (50%)
- passed every gate ('none'): 96 -> 15 (15.6%)
- tiny_pool: 91 -> 1
- 51 of 70 collapses carried a non-tiny-pool gate on the row before the crash; 17 carried none.
Top wallet at first tradeable row was unknown for 68 of 70 collapses (rug check not read yet). Known <7%: 54 coins, 0 collapsed.
Repeating fingerprints on collapsed coins (top wallet 14.4-14.7% with bundle held 27.0-27.8%, 6 coins) look like one
rug recipe. Caveats: bundle_bought reads 79.31% on most coins (the pump.fun curve's share), so the bundle fields need
a check before they become rules; top_wallet on pool-priced follow coins counted the pool vault until #751.

Floor dip (30%+ under 30-min high, within 10% of low, +20% take, 4 h) on live wallet grades: 181 grades / 43 coins,
110 with a price at grade time. Only 5 were dips: avg -20.3% (1 rug). With the top_buyer<30% skip: 4 left, avg -0.6%,
rug removed. Far too few to judge.
