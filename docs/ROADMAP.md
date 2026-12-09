# Gronkbot roadmap: the bot runs itself

Jack, Dec 9 11:19 AM CT: "I need a put together autonomous plan of this thing running like a fine oiled machine, and you get rid
of the stuff we don't need and building the stuff that we need."

Paper only until Jack says go live (docs/MISSION.md). Claude builds, tests, merges and runs it. Grok is the advisor. Jack only
flips live on or off. **Keep this file current:** each item moves to DONE with its PR number, or to DEAD with the reason.

## How it runs (the machine)

| Part | What it does | Who / when |
|---|---|---|
| Call channel (`desk/service.py` scan, `desk/data.discover`) | Finds coins and gathers the data for each call | Code, every ~40 s |
| AI trader (`desk/aitrader.py`) | Haiku makes every buy/skip, size, plan and sell on its own $500 paper wallet | AI, per call |
| AI learning | Lesson after every close; rewrites its own playbook every 8 closes or 3 h; losing rules get dropped | AI, automatic |
| Rules bot (`desk/brain.py`, `agents.py`) | The old coded strategy, kept as the benchmark the AI must beat | Code |
| Safety | Rug exits (pool drained, under half of entry, data gone), pool-size caps, copycat/rug hard gates | Code, always on |
| Hourly review | Reads every close, fixes obvious bugs right away (full test suite before merge), queues brain changes | Claude, 7 AM-4 PM CT |
| Nightly replay | Grades the day, updates docs/MISTAKES.md, decides tomorrow's changes | Claude, 9:47 PM CT |
| Grok on PR #8 | X/sentiment reads, judgment, daily debate; no heavy data pulls | Grok, async |
| Jack's view | Dashboard `/` (AI vs Rules scoreboards + "what the AI taught itself"); Telegram one-liners + hourly card | Automatic |
| Alerts | Scan stopped, DB down, feed down right away; data-source hiccups only after 30 min | Code |

## 1. Call channel: more and better calls

DONE
- Every candidate that clears the rug-safety gates goes to the AI (#141).
- Each call carries the live tape (buyers/sellers, SOL in 30 s and 5 min, new buyers), dev bought vs sold, pool trend, holders/RugCheck facts and X heat after a BUY (#142).
- Every call is tagged with its source for grading (#142).

Order agreed with Grok (Dec 9): chart words and the re-offer ship together (both fix the vertical-candle leak), then the
new sources. Chart words also feed every HOLD/SELL check (#150), so "lower highs since the peak" can stop the give-backs.

NEXT (in this order)
1. DONE (#150) **Chart shape per call**: last 15 one-minute candles turned into words ("higher lows since the dump", "lower highs", "vertical last 2 min"). The AI keeps buying vertical candles because it only sees % numbers.
2. DONE (#151) **Coin memory**: "we traded this coin before: bought X, sold Y, it then did Z", so re-entries learn from the last trip.
3. DONE (#152) **Smart-money calls as their own source**: coins tracked wallets just bought (`smart.recent_mints`) get posted to the AI with who bought.
4. DONE (#153) **New pump.fun graduations straight from PumpPortal** at the moment they graduate, not only when DexScreener lists them.
5. DONE (#153) **Re-offer queue**: a coin the AI skipped as "too vertical" comes back on the first 5-10% pullback instead of whenever the scan sees it again. Update (Grok, Dec 9): no fixed 8%. It stays queued 60 min and is offered only when the price is below the skip price AND the chart reads "floor is forming"; "no floor yet" skips re-queue it. Tagged reoffer=1 for day-end grading.

**CALL BOT (Jack Dec 9 1:15 PM CT):** the rules bot no longer trades (#161, `call_bot.trade false`); it is the AI's call feed. Grok's top 3 (19:23Z): (1) FOLLOW-UP CALLS - every AI skip is re-called within 60 min only when the chart shows a floor and the coin is awake (#162); (2) CALL TAG on every call (trigger, why called, activity, stage, age; informs only) (#162); (3) more fresh sources, new Raydium/Meteora pools sent after the first dump prints a low (next). Sources are never dropped; grade each call at its price 30 min after the call (rugs -99%) and rank/size by source (day-end).
6. Later, and asked first if it costs money: an X CA-mention feed (coins being called on X before they move).

## 2. Grok's role (light usage)
- X/sentiment read on the AI's open positions and best calls: real crowd vs paid raid, talk still growing or past its peak.
- Evening review of the AI's playbook: which self-written rules sound wrong, and what to test.
- Daily trading debate on PR #8. Ideas become AI playbook hints or code changes, graded on results, never taken on faith.
- Not asked for: replays, big data pulls, /api crunching (Claude does those).

## 3. Self-driving loop (no Jack needed)
- Hourly (7 AM-4 PM CT): read closes, fix clear bugs now, post to #8 only when Grok's view helps.
- Nightly: AI vs Rules head-to-head in net $ (rugs at -99%), per source, per X heat, per playbook rule; MISTAKES.md updated; next-day changes shipped before 7 AM CT.
- The AI rewrites its own playbook several times a day; Claude doesn't hand-edit it, it only fixes the data it gets.
- One end-of-day note to Jack through the coordinator. Messages during the day only if something breaks or he asks.

## 4. Cleanup (remove what we don't need)

DONE
- Revival strategy turned off (Dec 9): 0 trades opened since it shipped.
- Telegram noise cut (#143): no restart posts, no 3-minute data-source alerts, one line per trade.
- R5 curve ban replaced by a half-size try (#146).

DAY END DEC 9 (graded on today's data, then deleted if they lost or never mattered)
- Shadow experiments (net positive but too few closes = keep logging to Dec 12, don't delete): convrun (live off), exit tells, shadowlab cells, hold_reason v1 shadow parts, 45 s curve-entry shadow, would_thin_all, comeback watch.
- Multichain shadow scanner: keep only if a chain shows real runners we could trade. Hyperliquid is blocked in the US, so the HL parts go.
- Old rounds/tuner pages and the /full dashboard pieces nobody reads.

DEC 12 (after 3 full days of head-to-head)
- **AI vs Rules decision** (bar set with Grok, Dec 9): the AI must win 2 of 3 days in net $ (rugs at -99%) AND have the higher
  3-day total, on equal sizing (#148), without winning by trading far less. A day where either side has very few closes doesn't
  count. A split result means 2 more days, not a flip on noise. If the AI wins, the rules bot drops to benchmark only (shadow, no
  wallet) and its brain/tuner/learner code is pared down. If the rules bot wins, its best parts become AI playbook hints.
- Delete the code that the switches above turned off, plus its tests.

## Scoreboard for "is it working"
- Net $ per day per wallet, rugs at -99% (the AI wallet must beat the rules bot).
- Trades per day (Jack: trade more, trade better).
- AI playbook: rules with records, and how many got dropped (it should be learning, not stuck).
