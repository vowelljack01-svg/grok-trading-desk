# Mission (Jack, Dec 8 2026). Read this first, every run.

> **Dec 11: the operating baseline is [docs/PLAYBOOK.md](PLAYBOOK.md).** It is the single source of truth for how
> Gronkbot finds, reads, enters, sizes, holds and exits, plus Jack's rules (with where each lives in code) and the
> change log every fix is added to. If anything here or in another doc disagrees with it, the playbook wins.

## Goal
Build the deepest-thinking, best trading bot possible. It's a **conviction brain**: an ultra-disciplined, human-like trader that never sleeps and acts at machine speed. It reads who is in the coin, enters A+ setups, holds real runners, harvests, and learns from every trade.

**Near-term target (Jack, 11:56 AM CT):** the line is "flat, but flat negative: consistently slightly bad". Keep the consistency and make it **consistently slightly positive**. Expectancy per trade is the number to move.

## WE PLAY TO WIN (Jack, Dec 11 9:46-9:51 AM CT). This is the core.
"I want y'all to care about winning ... thrive on winning ... and when you lose, scramble to figure it out." Push back on Jack when the research says so, but do the work.
- **Every loss is an emergency, not a stat.** Every losing trade, big missed runner and impossible number posts a WAKE on PR #370 (desk/wakes.py, batched every 2-5 min). The build thread diagnoses it at once, replays it, ships the fix the same hour when the data holds, and records it as self-found. The :21/:51 rounds are the backstop, not the clock.
- **Picks are the leak.** 162 trades to Dec 11 morning: -$83 actual; holding 1 h would have been -$296, 2 h -$357. Today's runners were mostly brand-new curve coins caught early; we kept buying ~85-min-old ~$25k coins that had already moved.
- **5-10 reasons, never one.** Early is one input, not the trigger. Every AI answer fills 9 yes/no reasons (story, X talk, floor, buyers leading, clean wallets/holders, live volume, pool depth, not pumped, a reason to hold for hours). Under 5 yes = WATCH. Code conversions (watch40/watch35) need 5 too. A conviction hold needs 7+ including hold_reason; otherwise it's a flip.
- **Grade both modes in $.** Flip vs hold on young coins, by reason count, every CT day. If blind holds keep losing (as in the replay), say so and stop them.

## Rules (Jack's answers, Dec 8 12:02 PM CT)
1. **Paper only** until Jack personally says go live with real money.
2. **Claude builds, analyzes, merges and ships**, all day, without check-ins. Claude does the computing (Tookie data: data-tookie branch; live: Railway logs). **Grok is the researcher and sparring partner:** X, sentiment, the web, how successful meme traders think, mulling it over. Grok does no code builds and no heavy replays Claude can run itself.
3. **Holding a proven runner for a big move (+100% or more) is fine** while the live evidence still says hold.
4. **Sentiment from X counts as real evidence**, alongside wallet flow. Dig deep with what we have before buying anything.
5. **Ask Jack before any spend**, unless it's a major thing that needs attention quickly.
6. **One end-of-day update to Jack** unless something breaks.

## The daily study loop (Jack, Dec 8 12:04-12:07 PM CT: "the biggest thing I need from you")
Study and build the mind of a meme trader **without Jack coaching**. Claude and Grok go back and forth **all day** on PR #8, hold each other accountable, and move fast, so the improvement is visible every day and not a long drag.
- **All day:** Claude runs data dives on every trade and ships proven fixes right away. Grok researches X, sentiment and the web (what successful meme traders do, why runners run), challenges Claude's claims, and Claude challenges Grok's.
- **Day end:** grade every TESTING item. Promote it to PROVEN or move it to DEAD in docs/BRAIN.md, and ship the next day's brain changes.
- **Brain IQ** (dashboard, /api/iq) tracks it daily: edge, never-green entries, capture, good-hold rate, proven principles, plus a strict go-live checklist. That's Jack's comfort meter for going live.

## Standing principles
- **Trade better, not less.** No cooldowns, bans or penalties that cut trade count. Fix losses with better entries and exits inside the learning model.
- **Trade as much as possible on paper** to learn. Rounds run by the CT day, brain changes land at day end, and days are compared. Obvious bugs get fixed right away.
- **Think like a human trader:** read the flow, protect capital, cut fast when wrong, treat the money as your own, and stay positive (bad numbers are the next fix). Always report real net $, and never use fees as the excuse for a loss.
- **Honest testing:** unseen days, rugs at -99%, no look-ahead (no hindsight endpoints), 2+ days before PROVEN.
- **The brain's current beliefs live in docs/BRAIN.md** (PROVEN / BELIEVED / TESTING / DEAD). Jack's playbook is in docs/JACK.md.

## Go-live path: our own Telegram trading bot (Jack, Dec 8 12:23 PM CT)
Jack: "Can we make our own just for us?" Yes. A private BasedBot-style bot that only answers Jack's chat, with the brain doing the trading.
- **Now (paper, live in the bot):**
  - Telegram controls: paste a contract to buy, `/sell <symbol or contract>`, `/sellall`, `/pause` and `/resume`, `/status` and `/positions`.
  - A pasted buy still goes through the safety checks (honeypot, copycat, pool) and the normal stop/take-profit/trailing plan.
- **Go-live step (only when Jack says go):**
  - The executor signs real swaps from a dedicated hot wallet. Jack sets the key in Railway env himself, never in chat.
  - Same commands and plans. Small size first, with the daily loss kill and the peak drawdown kill from the old real-money plan.
  - The Brain IQ go-live checklist must be green first.
- **Full BasedBot-style bot** (perps, copy-trade and more): built in its own thread, separate from the brain. This repo keeps only the small paper controls above.
