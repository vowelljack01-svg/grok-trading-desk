# Trading nuance (Jack, Dec 8-10): what leads the brain

Jack, Dec 10 7:57 AM CT: "the nuance of trading is what's so crucial, and the size of the market cap, and if it's
not bonded yet ... instead of being like 25%, 30%, up this much percent."

Percent lines are guard rails only. The AI's judgment of the whole picture makes every buy, size, hold and sell.
Hard code stays for two things only: **rug safety**, and the **-35% disaster floor** on two prints.

## 1. Think like a disciplined human, at machine speed
- Read X, the chart, holders, live flow and the story together, in seconds.
- Put a value on the coin (0-100), call the entry, and know the exit at the buy (exit_plan).
- The exit plan fits *this* coin. There is no stock template such as "half at +15%".

## 2. Conviction and sentiment come first
- **Story:** is it funny, original (an idea nobody has done), or tied to today's news? TOEVID19 was a Fauci/COVID
  scandal meme, which is a great story.
- **X talk:** look for real people reacting, replying and joining over time. "Nx on my call" and "join my TG"
  templates are late exit liquidity. Paid callers and shills are fine. They're just not proof of a crowd.
- **DEX paid:** someone paid for the DexScreener profile, which is commitment.
- **History:** what happened to coins like this before (runners vs. lookalikes, half-life of the talk).
- A strong story is the reason to own a coin. Then the job is the entry.

## 3. Coin context changes everything
- **Market cap:** +300% on a $5k coin is $5k to $20k. That's normal launch movement, not a top. Judge runs in
  market-cap dollars. A 20-40% dip on a micro cap is normal.
- **Bonded or not:** a curve coin and a graduated coin trade differently. Know which one it is.
- **Age:** fresh coins (under ~45 min) are the bot's edge: quick flips into buy pressure, with room to run (ETHPAD:
  bought at $6k, sold at entry, then it doubled). Big or old coins ($300k+ or 6h+) move slowly. They're holds for
  hours to weeks and need proven conviction, so **we don't quick-flip them** (they are logged only for now).

## 4. Entries
- Buy before the pop: a base or floor that held, with real buyers coming in.
- Never buy the top of a vertical move. Judge "already ran" against market cap, not a % line.

## 5. Exits
- Sell into buy pressure. Hold while the reason to hold is true. Sell when it breaks.
- On quick flips, take profit into the first strong green push, without waiting for a second.
- No arbitrary %-tick exits. Code exit signals are hints sent to the AI judge.

## 6. Standing rules
- **No rugs**, top rule. Rug screens and rug exits stay hard code.
- **Volume:** never stop trading. The target is 50-100+ trades a day at +$1-5 a trade.
- **Don't trade less, trade better.** Kill a proven-losing path at once, and don't add a new path next to it.

## Where it lives in code (Dec 10)
| Nuance | Code |
|---|---|
| Story at entry and while holding | `snap.story` (name, X post texts, dex_paid); judge refreshes X every 10 min |
| Run in $ | `snap.run`; `already_ran` note above $30k only |
| Size is the AI's call | soft cautions go in `snap.size_notes`; only rug-linked halvings stay in code |
| No % forced watchlist | `pump_watch.on = false`; the AI says WATCH itself |
| Fresh focus, big/old not flipped | `fresh_lane`, `big_old_skip` |
| Exits judged | `exit_judge` (code signals = hints); hard: rug safety + `hard_floor_pct -35` |
