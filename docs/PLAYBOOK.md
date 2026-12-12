# Gronkbot trading playbook (the operating baseline)

Written Dec 11 2026 by Claude and Grok after a study Jack asked for: "a good baseline of how you're going to operate
instead of one-off quips ... the holistic approach to trading instead of one facet, one lane."

**This is the single source of truth.** The AI trader's prompt, the call bot and both Claude threads follow it.
Every fix from now on is checked against it and added to the change log at the bottom with its $ effect.
If a fix contradicts this page, this page changes first, with evidence, or the fix doesn't ship.

---

## 0. The short version

1. **Finding entries is the job.** Our buys are the weak spot, not the coins we're shown. The coins the AI looked at
   and passed ran far more often than the coins it bought. Today no entry path is green in $ yet; this page says
   what is proven, what cuts the damage, and what we're testing next.
2. **A trade is a read of the whole coin, never one number.** Story, X talk, chart, flow, holders, dev, volume, pool,
   safety and "has it already run" are weighed together. One reason alone is never a trade.
3. **The backbone is who's winning the live flow right now.** Buyers leading the 1-second flow at the buy is the
   only reason that separates in $ in both halves (Grok, 2,980 coins). Everything else sets the size.
4. **Only rug mechanics are hard stops.** Everything else is a weight the AI balances.
5. **Young coins are flipped into the first strong push. Holds need a live reason.** Blind holding lost ~4x more.
6. **We never buy rugs, never buy the top of an old move, and never chase a busy tape after the crowd is in.**

---

## 1. What the data says (evidence for everything below)

Data: 435 real AI trades (403 of them with Gecko 1-min prices for 2 h after entry, from Grok) (Dec 9 16:46Z to Dec 11 15:51Z, fakes removed, rug floor or -50% counted at -99%) and
891 called coins followed for 2 h after the call (CALL_FOLLOW, Dec 10 17:09Z onward). "Both halves" = the first and
second half of the data by time each show the same thing.

| Finding | Numbers | Holds both halves? |
|---|---|---|
| Our entries get one small push, then fade | 411 entries priced on Gecko 1-min candles: median best +14% about 16 min after the buy, median -16% two hours later; +20% came before -20% only 148 times vs 176 | yes |
| We often own the right coin and get shaken out | 88 entries went +50% within 2 h after we bought; we lost -$85.80 on them and 45 closed red (median sold at -17% after ~2 min, their median dip before the run was -15%) | yes (22 of 42 / 23 of 46 closed red) |
| Coins the AI looked at but passed ran more than the ones it bought | went +100% after the call: AI WATCH 42% / 39%, AI SKIP 40% / 43%, AI BUY 18% / 22% | yes |
| The call bot's finding works on micro caps | Calls that reached the AI at under $5k: 57% / 41% went +100% | yes |
| "Too vertical" is the biggest miss on young coins | Young (<15 min) coins passed as vertical/spiked/pumped: 63% (n30) / 52% (n44) went +100%; only 7% / 18% never reached +20% | yes |
| Same words on older coins are a fair warning | coins 15 min+ passed as vertical: 35% / 48% went +100%, and our own buys of 1 h+ coins up 50%+ lost (25 tr -$20.31) | yes |
| A busy tape at entry is late, not strong | 'awake/busy' at entry -$2.51 vs -$1.70 and -$1.69 vs -$0.77 per trade; 40+ new buyers or 10+ SOL in 5 min were no better than a quiet tape | yes (awake); flat (crowd size) |
| Sellers light over 5 min is the best single entry reason | 5m SOL sold < half of bought: -$0.99 vs -$1.81 and -$0.77 vs -$1.05 per trade | yes |
| More reasons agreeing = less loss and no rugs | 0-1 of 5 reasons -$2.30 / -$0.67 per trade; 4+ reasons -$0.55 / -$0.31, zero rugs | yes (still not green) |
| Rugs are the biggest single $ leak | 16 rug-floor trades = ~40% of the -$671 rug99 loss | |
| Never-green trades are the other leak | 114 trades never above +2%: -$474 (56 tr -$244 / 58 tr -$230) | yes |
| First strong push sells win | first-green sells 42 trades, 95% win; AI red sells 180 trades, 19% win | yes |
| Holding longer loses | 162 trades replayed: actual -$83, held +1 h -$296, +2 h -$357 (Grok, Gecko 1-min) | yes |
| AI "value" score doesn't rank winners | went +100% after the call: value under 35: 32% / 32%; 35-44: 39% / 34%; 45+: 27% / 19% | yes |

**What that means:** the call bot is finding the right neighbourhood. The AI then buys the calm, already-moved,
safer-looking coins (which go nowhere) and passes the young volatile ones (which run, then crash). The fix is
**entry timing on young coins** and **reading the whole picture**, not more filters.

---

## 2. How coins are found (call bot)

The call bot's job is to put the right coins in front of the AI **early**, and it mostly does. Coins that reached
the AI at under $5k ran +100% 57% / 41% of the time after the call. The leak is later, in which ones we buy and when.

**Where good entries came from** (403 of our own entries with Gecko prices after entry, both halves):

| How we got the coin | Went +20% before -20% | Reached +50% within 2 h | Read |
|---|---|---|---|
| AI watched it first, then bought on a re-look (watch_entry) | 48% / 43% | 36% / 27% | best path: keep it the main one |
| Raw scan straight to a buy | 19% / 30% | 16% / 9% | worst path: a scan is a reason to **watch**, not to buy |
| Paid DexScreener profile (token-profiles), n14 / n8 | 36% / 62% | 36% / 62% | someone paid to promote it: real commitment |
| Our own pump.fun stream "hot" list, n16 (since Dec 10 night) | 50% | 38% | live money, seen first-hand |
| DexScreener search | 31% / 37% | 13% / 14% | finds coins after they moved |
| Gecko trending pools | 8% / 30% | 0% / 10% | trending = already late |

**Coin age at our buy:**

| Age | Median best price after entry | Reached +50% | Read |
|---|---|---|---|
| under 5 min | +2-3% | 11% / 10% | buying the launch pop: the spike is already over |
| 5-15 min | +24-32% | 33% / 28% | after the launch pop: best young window |
| 15-60 min | +9-17% | 30% / 25% | most went -20% first (59% / 61%) |
| 1-3 h | +28% | 39% / 36% | second-wave window |
| 3-24 h | +16-21% | 26% / 23% | ok |
| 1 day+ | +9-12% | 0% / 14% | old coins rarely move inside a flip window |

**How finding works from now on:**
1. **Every source feeds the watchlist, not the buy button.** A call starts a watch. The buy comes from a re-look
   when the read is good (section 3).
2. **Rank sources by what they deliver:** our own stream (hot/smart) and paid profiles first; graduations/migrations
   next; DexScreener search and Gecko trending last (they report coins that already moved).
3. **Young coins are watched from minute 1 but not bought on the launch pop.** They're bought when buyers clearly
   win the live flow (section 4). Old coins (1 day+) are not flip candidates; they're hold candidates only with a story (section 6).
4. **Ticker swarms:** call the leader, drop the copies (leaders ran ~2x as often, GOOD_COIN.md).
5. **Grade the call bot daily** with CALL_FOLLOW: runners missed, duds dodged, by source and by fate.

---

## 3. The conviction read: ten reasons, weighed together

A human trader doesn't buy because one number crossed a line. They look at the whole coin and ask: **who is in
it, why would more people come, and am I early or late?** The AI answers ten questions on every look and the answers
are weighed together. None of them is a gate on its own (only rug mechanics are, section 8).

| # | Question | What "yes" looks like | Evidence |
|---|---|---|---|
| 1 | **Is the idea new and tradeable?** | name/meme not done in 14 days, a story people get in one line (news, a person, an animal, an AI agent, a funny phrase) | Jack's playbook; Eisenkot (news) ran +1,000%; copies of a meta that already ran lost (n5 -$6.54/tr) |
| 2 | **Is X talk real?** | small accounts in their own words, replies, growth over time. Caller templates ("$26K -> $504K 19x", "5 smart wallets bought", CA-only, vote spam, drainer links) don't count either way | X does not lead price: runners' first posts land at the busy minute and 82 of 125 sampled runner posts were bots/templates. Runners had some X 9/12 vs duds 3/12, but 3/12 runners had none, so **zero X never counts against a coin** (Grok, 12 matched pairs) |
| 3 | **Has it already run?** | judged in market cap and age: +300% at 5 min old is the launch; +200% at 1 h+ is a top | 1 h+ curve coins up 50%+ in the hour: 25 tr -$20.31, both halves |
| 4 | **Is there a floor?** | a base or higher low that held, price flat to slightly up over 5 min (0 to +15%) | 5m 0..+15% at entry: +20% came first 38% / 48% vs -20% first 28% / 33%; 5m +50%+ was the worst bucket (-$4.99/tr, n17) |
| 5 | **Who is winning the flow?** | buyers lead over 5 min and sellers are light (5m SOL sold under half of bought) | best single entry reason: -$0.99 vs -$1.81 and -$0.77 vs -$1.05 per trade |
| 6 | **Is the crowd still arriving, or already in?** | new buyers growing at a steady pace; not a busy burst where everyone just piled in | a busy tape at entry went -20% first 60% / 51%; steady climbs beat pops (Grok, n576) |
| 7 | **Are holders, dev and bundle clean?** | top 10 under ~40%, dev not dumping, bundle not selling, no fresh-wallet dust churn | dev-sold coins hit -15% first 23/30; dust buyers (PQC) and flagged-wallet shares were the losers |
| 8 | **Is there real money and a real pool?** | $50+ trades, pool 10%+ of market cap, a few SOL a minute | GOOD_COIN.md (pool < 10% of mcap almost never ran 2x) |
| 9 | **Where did it come from?** | watched first and re-looked, our stream, a paid profile | table in section 2 |
| 10 | **Is it safe?** | live tape, pump.fun origin or a known launchpad, no rug tells | rugs were ~40% of the loss |

**How the answers combine**
- **Question 5 (live flow) is the backbone.** Grok tested all ten at 2,980 coins' first busy minute (Dec 10 12Z-Dec 11
  15Z, $10 sim, +20% take, -35% floor, 30 min, vanished = -99): buyers leading the 1 s flow ran +50% 31% / 32% vs
  17% / 16% and lost -$1.59 / -$1.67 vs -$4.93 / -$4.85 per trade. No other single reason held in both halves.
- **Counting reasons adds little on top of that.** 6+ reasons was no better than 4-5. So the other nine questions set
  the **size** and the **story**, not the yes/no. Sellers leading means smaller size or a short wait for buyers to
  lead, never an automatic skip.
- Each answer is a lean, not a vote with a fixed weight. The AI writes the 3 strongest reasons for and against.
- **Many agreeing reasons cut the damage:** 4+ of the flow/chart/X reasons agreeing lost -$0.55 / -$0.31 per trade
  with zero rugs, vs -$2.30 / -$0.67 at 0-1.
- **But agreeing safety reasons don't find runners.** Coins with the most "safe" boxes ticked often went nowhere.
  The runs came from small, young, two-way coins with a story. So the read has two halves:
  - **Upside:** idea, real talk, early (not run), steady crowd arriving.
  - **Safety:** floor, flow, holders/dev, pool, rug checks.
  - A buy needs both. Upside with no safety is a gamble. Safety with no upside is a dead coin (old, calm, big coins
    went nowhere: median best +9-12% in 2 h for 1-day-old coins).

---

## 4. Entry

**The entry is about timing on a coin we already like, not about finding a reason to buy.**

1. **Watch first.** A call goes on the watchlist. The AI looks again every minute or so while the coin is in play.
2. **Young coins (under ~1 h): don't buy the launch pop; buy when buyers are clearly winning the live flow.**
   Buys in the first 5 min got a median of only +2-3% after entry (both halves). Buys at 5-15 min got +24-32%.
   Coins we passed as "too vertical" at under 15 min old went on to run +100% far more often (63% / 52%), so
   "vertical" on a fresh coin is **not a reason to skip**. But Grok tested two simple ways to buy them and both lost
   in both halves: buying at the call (-$0.88 / -$0.85 per $10 trade) and buying the first held 1-min pullback
   (-$1.43 / -$1.34). The higher-low shape shows up on runners and duds alike. What has to pick them is the tape at
   the moment: net 1 s flow to buyers (TESTING in #375: young curve, net flow 6+ SOL, 30+ flow buyers -> AI ask).
3. **Older coins (1-3 h): buy the second wave**: a base that held after the first run, flow turning back to buyers,
   the story still alive. Median best +28% after entry, +50% 39% / 36%.
4. **Never buy into a busy burst or a fresh 50%+ 5-min candle.** That's where we became exit liquidity.
5. **Old coins (1 day+) aren't flips.** They're only bought as holds, with a story and a reason to expect a new wave.
6. **Every buy names its reasons**: the 3 strongest yes answers from section 3, and what would prove it wrong.

---

## 5. Size

Size follows how many reasons agree and how much room the coin needs, never a single number.

| Read | Size (of the $500 paper wallet) | Why |
|---|---|---|
| Upside and safety both strong (story, real talk, floor, buyers, clean holders) | 10-12% | Jack: trade with confidence |
| Good setup with one or two things missing | 6% | normal |
| Interesting but thin, or a young curve coin that swings 15-25% | 4% (smallest) | young curve coins that later ran dipped ~15% first. Grok checked holding those red sells longer: not green in both halves. So the shakeout is a **size** problem, not a hold problem |
| Any rug tell, or the coin already ran | no buy | section 8 |

Rules of thumb: a young curve coin is sized so a 20% swing is a normal loss, not a disaster. A re-buy of a coin
that just lost for us is the smallest size.

---

## 6. Flip or hold

**Most coins today are one push and done.** Across 403 entries, the median coin peaked +15% about 16 min after we
bought, and was -16% two hours later. 56% of peaks came within 20 min.

- **Flip (default):** sell into the first strong push. First-green sells won 95% of the time (42 trades).
  Grok replayed 162 trades: holding +1 h turned -$83 into -$296, +2 h into -$357.
- **Hold only with a live reason**, re-checked every look: the crowd is still growing, the pool is growing, higher
  lows keep forming, buyers still lead. When the reason breaks, sell. This is the moon bag after the
  first take (stake already banked).
- **Old coins (2 h+) are patient holds, not flips**, but only with a story; a calm old coin with no story is a pass.
- **Coin type decides the size, not the hold:** small young curve coins with two-way flow often dip ~15% before they
  run (we were shaken out of 33 that later ran +50%). Old, big, calm coins just drift (109 red sells never got back to
  +15%). Holding the young red sells 15 min longer was +$4.75 / -$19.95 (Grok, n43): not green both halves.
  So: smallest size on young curve flips so the shake costs less, exits unchanged; cut dead old picks fast.
- **X talk is a sell-into signal, not a reason to keep holding.** In 9 runners with X talk, the busiest 5 min of
  posts came 0-22 min before the price top (Grok). When the post rate on the CA peaks, take profit or tighten.

---

## 7. Exits

1. **First strong push = take.** Sell enough to bank the stake plus costs. Quick flips that spike fast sell all.
2. **Moon bag rides on reasons** (buyers still arriving, new wallets). It's sold when the run is over: buyers fade,
   sellers take over, holders/bundle sell, a lower low after the run, or **the X post burst peaks** (X tops just
   before price).
3. **Red trades:** sell when the reason to own it is gone (buyers stop leading, sellers take over, holders dump),
   not on a % tick. Holding red sells longer was tested three times and lost each time, so red-trade exits stay as
   they are; the young-coin shake is handled by size.
4. **Hard exits (code, always):** rug tells (dump into the pool, LP pulled, price data gone) and the disaster floor
   (two prints at -35%; none of 46 trades past -35% came back green).
5. **The exit leak is real:** half of our entries whose coin ran +50% still closed red. Exits are graded on the
   price 15 / 30 / 60 min after each sell (CALL_FOLLOW after_exit).

---

## 8. What we never do

- **Never buy a rug.** No live tape, a non-pump mint we can't see, a dead curve price, a dev holding a big bag, a
  dev or bundle unloading into buyers, LP pulled, a fake pool. These are the only hard gates.
- **Never buy the top of an old move.** A 1 h+ coin already up big in the hour, or a 50%+ 5-min candle.
- **Never buy into a busy burst** after the crowd piled in.
- **Never buy a copy** of a ticker that already ran.
- **Never quick-flip an old coin** (2 h+). Old coins are holds with a story or a pass.
- **Never trade on one number.** Every buy and sell names its reasons.
- **Never hold blindly.** Holding without a live reason lost ~4x more.
- **Never trust one price.** Every close is audited; impossible numbers are voided (pricecheck.py).
- **Never answer a bad day by trading less.** Fix the read.

---

## 9. What profitable meme traders do (Grok, sources)

What consistently profitable pump.fun traders (not callers) say they do, and how it lines up with our data:

| Practice | Source | Our data |
|---|---|---|
| Very early, small, many trades; out in seconds to minutes | Cupsey ([trenchwiki](https://trenchwiki.com/w/cupsey)), Cented ([catchthebull](https://catchthebull.community/who-is-cented-the-7-second-memecoin-trader-explained/)) | runners were ~2 min old $3-15k curve coins at their first busy minute |
| Sell into the first wave of buyers; don't hold for the 100x | Cented (same) | median peak +14% ~16 min after our buys; X tops just before price |
| Size so a total loss doesn't matter; oversizing is the #1 leak | Wood/notanicecat69 ([fomo AMA](http://www.fomomeme.wtf/blog/learn/notanicecat69-memecoin-trading-strategy.html)) | young curve shakeouts are a size problem (section 6) |
| No double dip: re-entries are where you oversize and lose | Wood (same) | re-buys after a win lost 20 tr -$22.40 overnight Dec 11 |
| Take your initial first, let the rest ride | [blackhat.finance](https://blackhat.finance/v2/dyor/articles/take-your-initial-first-the-only-profit-strategy-that-works/) | our moon bag; steady-take bags +$1.45/tr vs fast +$0.66 both halves |
| Don't chase past ~half the curve | [TierZero](https://tierzero.dev/blog/pump-fun-bonding-curve-laddered-entry-exit-strategy) (tool vendor) | the $10-50k band is where 80% drops jump |
| Wait for many separate wallets and net SOL in, with a time limit | [quants.sh](https://quants.sh/strategy-library/pump-fun-launch) (vendor example) | our backbone: buyers leading the flow |
| Win rate isn't the point; net $ is | Kolscan top 46 win 40.9% ([RebateMax](https://rebatemax.trading/memecoins/traders)) | we grade net $ only |
| A one-sentence, memeable story, first mover | Wood (same) | new-name alone was flat in our data; story sets size, not yes/no |

Where we differ on purpose: scalpers often run no stop because they watch every second; our code keeps the -35%
disaster floor. Some pros wait 2 days on new pairs; that's a different style from this bot's quick flips.

---

## 10. Open tests (graded in $, both halves, before they become rules)

- **Young-coin entry:** buying at the call and buying the first held pullback both lost in both halves. Next: the
  live-flow filter at the buy (net 1 s flow 6+ SOL, 30-55+ flow buyers), #375. Pulled if red in both halves.
- **Story types:** which stories run (news, person, animal, AI agent, phrase) and whether first-on-the-idea matters.
  Grok is extending the X study from 12 to 30 matched pairs.
- **Exit leak:** half the coins that ran +50% after our buy still closed red for us. Size first (done), then exits
  graded on the price 15/30/60 min after each sell.
- **Rugs:** still ~40% of the loss. Every rug-floor trade gets its entry tells logged and compared with the rug screen.

---

## 11. How we learn every day

Every day (CT), without Jack coaching:
1. **Every 30 min:** read new closes and CALL_FOLLOW verdicts. Every loss gets a cause from this playbook's ten
   questions (which answer was wrong?) and a fix if one is proven.
2. **Every fix is graded in $ on both halves of the data, rugs at -99,** and logged in the change log below.
   A fix that loses is reverted; a path that loses is killed, not patched around.
3. **Daily headline numbers:** net $ and $/trade; entries that went +20% before -20% (target: above 50%);
   runners caught vs missed (CALL_FOLLOW); runners we owned but sold red (target: down); rugs (target: 0).
4. **Claude + Grok on PR #8:** Claude runs the trade numbers, Grok runs X/sentiment and Gecko price history.
   Either can challenge the other; disagreements go to data, not to Jack.
5. **This page changes when the evidence changes**, with the date and the numbers.

---

## 12. Jack's rules (compiled, with where each one lives)

Every standing rule Jack has given for Gronkbot, in one place, so he never has to say it twice. "Where" is the code
or prompt that enforces it. **Gap** means the bot doesn't fully follow it yet; the live-bot thread owns closing gaps.

### Safety and money
| # | Rule (Jack's words where short) | Where it lives | Status |
|---|---|---|---|
| 1 | **No rugs.** Top rule (Dec 9 8:14 PM CT). Rug losses give back all gains. | `aitrader.launch_block` (no live tape, non-pump mints, dead curve price, dev 10+ SOL bag, unloading), `rug_watch` (20 s dump exit), rug floor 0.5x, `pricecheck.guard_exit` | Built. **Gap:** 16 rug-floor trades Dec 9-11 = ~40% of the loss |
| 2 | Paper only until Jack says go live; only paper-trade what can 100% go live. | `trader/live.py` BROKER_BUILT=False + TRADER_LIVE_ARMED; Hyperliquid opens refused (US) | Built |
| 3 | Ask before any new spend. Approved: X reads $50/mo, AI (Haiku) $3/day cap. | `xread.monthly_usd` 50, `ai_trader.daily_usd` 3.00 | Built |
| 4 | Report real net $ after costs. Never use fees as an excuse. | dashboard / Telegram cards (`desk/simple.py`) | Built |
| 5 | Harden, don't patch: one trusted price, a regression test per bug, self-check for impossible numbers. | `desk/pricecheck.py`, `tests/test_regressions.py` BUG_CLASSES | Built (the 7:57 AM CT audit wrongly quarantined ~250 real old trades; undone in #373) |

### Finding and entering
| # | Rule | Where it lives | Status |
|---|---|---|---|
| 6 | **Entries are the problem; finding entries is the shining star** (Dec 10-11). | this playbook, sections 2-4 | In progress |
| 7 | **No tops.** Never buy coins that already pumped; catch them before the run. | `curve_ran` block (#368), `copy_ran` note, entry flag `ran_1h`, callscore not_top | Built. **Nuance:** on coins under 15 min old, "vertical" is the launch, not a top (section 4) |
| 8 | **No one-dimensional or fixed-% rules.** "Percentages are killing us." Read the whole picture. | prompt NUANCE block, `docs/TRADING_NUANCE.md` | **Gap:** code still has % guard rails (+15 first take, -15 curve cut, -10 red cut, -35 floor, +8 protect) |
| 9 | **4-5 checks agreeing** (chart, holders, buy/sell pressure, volume, momentum, bundle, X, story) = a trade. One trigger plus a % line is not. | `aitrader.REASON_KEYS` 9 yes/no reasons (#372); a buy needs 4 yes **including buyers leading** (#376); curve coins under $15k count tape reasons (#374) | Built Dec 11. Evidence says buyers-leading carries it and the count adds little (section 3), so watch that the count doesn't block good flow buys |
| 10 | Jack's entry: the idea, X sentiment, done before?, a little price action, good floor, good buying wallets. | prompt `JACK'S ENTRY PLAYBOOK`, `idea_history`, `buyer_wallets` | Built |
| 11 | Paid callers and shills are fine; don't penalize them. They aren't proof of a crowd either. | prompt X guidance | Built |
| 12 | Get in early, before the X talk builds. Conviction = story (news, funny, new, not run yet). | `story` schema, `_news_story`, `_meta_wave` | Built |
| 13 | **News coins:** big news outweighs dev stuff. | dev sold is a note, not a gate (#301); NEWS COIN note | Built |
| 14 | Skip copycat coins. | `desk/copycat.py`, loss memory `copy` kill, COPY THAT ALREADY RAN note | Built |
| 15 | Old coins (2 h+): no quick flips; they're patient holds. Quick flips = young coins with live volume. | `old_coin` {age_min 120} (#354), AI_OLD_NO_FLIP | Built |
| 16 | Look everywhere, old and new charts; trade more. | scan sources (DexScreener, Gecko, stream hot/smart, migrations) | Built |
| 17 | Watchlist: call bot calls early, AI watches the good ones and buys when momentum shows. | `watch_entry`, watch_looks 16, gap 60 s | Built |

### Volume and mindset
| # | Rule | Where it lives | Status |
|---|---|---|---|
| 18 | **Don't trade less, trade better.** No cooldowns or bans that cut trade count; never answer "trade fewer". | prompt confidence block | **Gap:** re-buy blocks (60 min after loss, 6 h after win) and loss-memory kills cut trades; keep only while graded green |
| 19 | Kill proven-losing paths at once; don't add a new path next to the old one. | `loss_memory` (#349) | Built |
| 20 | Trade with confidence: bigger size on stronger reads. | value 60+ = 10%, 70+ = 12% (`fresh_lane.confident_*`) | Built. Section 5 ties size to the reason count |
| 21 | Goal: +$1-5 per trade on 50-100+ trades a day. | dashboard | Target |
| 22 | My word isn't gospel, you have the data. | this page cites evidence for each part | Process |

### Holding and selling
| # | Rule | Where it lives | Status |
|---|---|---|---|
| 23 | Quick flips: take profit on the first green push (coins rarely go green twice). | `first_take_pct`, first green sell | Built |
| 24 | Moon bag: first take sells back the stake; the bag rides on judgment (buyers, new wallets, X), no fixed split. | `moon_bag`, `moon_steady` (#336/#337) | Built |
| 25 | Hold on reasons, not blindly; sell when the reason breaks. Conviction coins can ride deep dips (rug exits only). | `exit_judge`, story hold_min 70 | Partly: no conviction hold has proven yet |
| 26 | Sell into buy pressure; sell when buy pressure fades. | fade exits, push_fading | Built |
| 27 | No quick re-buys of a coin we just sold; fix entries instead. | rebuy blocks | Built (see #18) |
| 28 | Hold-a-little-longer experiment on early red sells (Dec 11 9:30 AM CT). | `hold_exp` (#369) | Testing |

### How we work
| # | Rule | Where it lives | Status |
|---|---|---|---|
| 29 | Fully autonomous: Claude + Grok find, fix and ship without coaching. Every loss gets a cause and a fix. | 30-min loop tasks, `docs/MISTAKES.md`, CALL_FOLLOW | Built |
| 30 | Post each round's result in project chat during the day; no pings 10 PM-7 AM CT unless broken. | loop prompts | Process |
| 31 | Plain words, Central time, no emoji-only replies. | process | Process |
| 32 | Daily scoreboard resets 8 AM CT. | `wallet_refill`, dashboard | Built |

---

## 13. Change log (append every fix here, with its $ effect)

| Date (CT) | Change | Why | $ effect (graded) |
|---|---|---|---|
| Dec 11 | PLAYBOOK.md written | Jack: one holistic baseline, stop repeating | baseline: Dec 9-11, 435 trades, -$553 net (-$671 rug99) |
| Dec 11 | #372 AI answers 9 yes/no reasons (REASON_KEYS); buy needs 5 yes | Jack: multi-reason entries | grading (live 15:4xZ) |
| Dec 11 | #374 call score adds live stream flow (net SOL, buyer share, buyers, spike sold); micro curve coins count tape reasons | Grok call-time study | grading vs CALL_FOLLOW from 16:10Z |
| Dec 11 | #375 fresh curve coins with 0 X but net flow 6+ SOL and 30+ buyers go to the AI | young-coin entry test | pulled if Grok's $ replay is red both halves |
| Dec 11 | #376 4 yes including buyers leading is enough | Grok 16:29Z: buyers-leading is the only reason green-leaning both halves | grading |
| Dec 11 | #378 raw scan BUY becomes a WATCH (re-look buys); SYSTEM prompt points at the playbook backbone | playbook section 2: scan buys +50% 16%/9% vs watch_entry 36%/27%; under-5-min buys +2-3% median | grading (count AI_SCAN_TO_WATCH vs later watch_entry buys) |
| Dec 11 | #379 PULLED #375 quiet-flow fresh call (fresh_lane.quiet_flow_ask off) | Grok $ replay 212 call moments: net flow >= 6 SOL red both halves (b>=30 -$1.55/-$1.63/tr, b>=55 -$1.27/-$1.51), red before costs; coins dip -35% first ~half the time | killed proven loser; re-test only with a sellers-ahead wait |
| Dec 11 | #380 hold window no longer sells on a 30s sell burst (hold_exp.takeover_x off) | Grok 17:07Z/17:25Z: room-to-breathe B (no takeover sell) beat actual both halves (-3.06/-1.76 -> -2.00/-1.70 per trade on 100 young curve entries); vertical 5m entries level with the rest under B; DONATEGG -4.41 actual vs -0.80 under B | grade hold_exp closes in $ |
| Dec 11 | #381 old coins (2 h+) bought only as conviction holds, never flips (closes the value-50 escape and #323 big/old flips); no re-buy of a coin that lost for us (was half size) | Jack 6:36 AM CT rule (PR 354) + Dec 9 no re-buys; Dec 11 mihao -1.68, JOB -1.31 (old value-50 flips, JOB a re-buy); overnight 2 h+ coins 55 tr -$31.16 red both halves; repeat buys 20 tr -$63.58 | count old_no_flip / rebuy_loser nopes; trade count |
| Dec 11 | #382 dev-bag rug block remembered per coin for 6 h when the dev drops out of the tape window (rug_screen.dev_bag_memory_h) | BF blocked 4x for a 25 SOL dev bag 18:07-18:10Z, passed at 18:25Z with 'no dev buy seen', -$8.46 at the -35% floor | count re-blocks |
| Dec 11 | #384 MEME READ: the AI sees the token picture (image) + creator description at every entry ask and scores meme_score 0-100 (picture, name, funny, dex paid, organic talk) next to story_score; input only, never a gate (ai_trader.meme_read) | Jack 2:20 PM CT "figure out what a good meme is: the name, the picture, Dex paid, people talking, funny"; Dec 11 MFE audit: 11 of 19 closes never above +3% after the buy (~-$36 of -$41) | grade net $ by meme_score at the buy (src.meme_score, src.meme_img); calm-entry replay pending with Grok |
| Dec 11 | #385 SPIKE WAIT: an AI BUY within 2 min of a +15% 1-min candle waits for the first calm higher low (close <= +8%, higher low, red candle since the high, under the high; 30 min max; rug screen re-run before the fill). Non-spike buys unchanged (ai_trader.spike_wait) | Grok #8 20:29Z, 429 AI entries since Dec 9 on Gecko 1-min: spike buys 21%/33% of entries, worse than the rest both halves; calm base on spike buys -10.5 -> -9.8 (H1) and -8.3 -> -4.3 (H2) per $100 vs actual, takes 96-98%. Calm on ALL buys was worse (not shipped). Story score never above 62 in the set, so the conviction split could not be graded | count AI_SPIKE_WAIT / _BUY / _END no_base; grade src.spike_wait $ by CT day (H1 edge thin: BELIEVED, not proven) |
| Dec 11 | #387 held spike buys saved with the state (resume after a deploy, AI_SPIKE_WAIT_RESUME); no base in 30 min buys anyway at the held size, tagged src.spike_wait.expiry (cfg spike_wait.expiry_buy) | Grok #8 20:36Z: ~1 deploy/h silently dropped held buys; no-base leg was $0 in the replay (2-4% of spike buys) | grade expiry leg on its own |
| Dec 11 | #390 curve buys fill at the live curve price whenever it sits below the quote (0.3x sanity floor, any swap count); QUANTA voided | QUANTA 20:43Z: quote 1.55x the curve, one swap in 15 s, booked -38.8% (-$7.76) in 2 s on the floor | count AI_FILL_LIVE_BELOW on curve coins; instant (<10 s) floor closes should be 0 |
| Dec 11 | #392 pump.fun curves quoted in WBTC/USDC/USDT/USD1 (399-byte TradeEvent, sol fields 0) are converted to SOL (Coinbase BTC-USD ticker) so they get a live tape, bars and flow; ledger st.quote tags them | ECASH (+172%, slow 77 min) and QBADGER rug-blocked 16-19x as "no live tape" 20-21Z; Grok #8 21:24Z decoded the layout on-chain | count quoted-curve asks/buys; grade st.quote trades on their own |
| Dec 11 | #393 quoted-curve sanity: converted virtual reserve must be 5-600 SOL, real reserve <= 600, trade <= curve, else skipped (QUOTED_CURVE_SKIP) | COVERAGE 23:01Z listed non-pump runners at $635M mcap / 3.17M SOL volume; guard so #392 can never feed a fake price | count QUOTED_CURVE_SKIP |
| Dec 12 | #394 WATCH_CLIMB_SHADOW log (3rd+ watch answer, price above first-watch price, 30s not sell-led), once per mint, never a buy | Grok #8 00:01Z: 95 graded, -0.83/-1.89 per trade, take 57%/46% (break-even ~73%) = best slice so far but red both halves | grade WATCH_CLIMB_SHADOW rows at CT day end; ship as a buy only if green both halves |
| Dec 12 | #395 BRAIN DIAL-IN: p_take (calibrated % chance of +20 before -35 in 30 min, full 0-100 range, base rate ~30%, break-even ~73%) on every entry answer + PAST LOOKALIKES note (closed trades with the same age/stage/mcap/5m/30s-lead shape and how many reached +20) | Grok 00:33Z: AI value never above 59, no conviction cut green either half (value>=50 -1.51/-1.48) | grade p_take calibration and +20 rate by p_take band and by src.look_hit, both halves; becomes a size/gate input only if it ranks |
| Dec 12 | #398 FINAL CHECK on Sonnet 5.5 (Jack approved ~+$2/day): every non-manual buy Haiku clears is re-asked once on Sonnet with the same picture + snapshot; Sonnet BUY = buy (src.final), else WATCH (final_veto). Own budget final_check.daily_usd 2.5 / monthly 75, booked apart from Haiku | Jack 6:35 PM CT "make both bots brain 10 times bigger and smarter" | AI_FINAL rows: grade Sonnet-confirmed buys vs vetoed coins (CALL_FOLLOW fates) in $, both halves; Sonnet spend/day |
| Dec 12 | #400 SHADOW BRAIN FIELDS on every AI ask (src.brain + AI_WATCH): bot_share_30s, first20_hold_pct/first20_n, dev_launches (since process start), img_seen (same picture hash on an earlier coin) | Grok 00:44Z: pace and crowd shape red both halves, +100% stake-out exit worse (-5.38/-4.77 vs -3.44/-2.89); the other 4 research signals could not be graded without logging | grade by tercile at day end, score/size only, never a gate |
| Dec 12 | #409 CURVE MIN STAKE: non-manual bonding-curve buys open at small_size_pct (4); src.curve_min_stake = asked size; cfg curve_min_stake | Grok 01:20-01:23Z: 161 curve buys 30-min median -20% (graduated -2%); 0 of 212 feature pairs green after cost both halves; signal_strength top tercile and p_runner high are worst on curve | keeps trade count + labels for p_take/look_hit/brain.*; re-grade curve at n>=30/half |
| Dec 12 | #413 FIRST-PASSAGE LABELS (ChatGPT review P1): every AI answer anchors a label on the coin own path (callfollow.anchor: take = +20 before -35 within 30 min, floor = -35 first or confirmed rug, neither, unknown = <3 prices); CALL_LABEL rows, persisted; PAST LOOKALIKES now uses these labels (same target as p_take), not closed-trade mfe while held | ChatGPT 02:00Z: old note counted mfe>=20 only while held, so 291/354 early exits read as misses and anchored p_take low | grade p_take calibration against CALL_LABEL take rate by band, both halves |
| Dec 12 | #416 label fixes (Grok 02:04Z review of #413): 31 anchors kept, pushed-out ones logged unknown; cut-short windows unknown not neither; price gone 5+ min after a 20%+ fall = floor (watched/skipped rugs count); anchored coins priced first; CALL_LABEL rows carry px0, src, gap_max_s | removes label survivorship and censoring bias | Grok compares Gecko 1-min labels per anchor at day end (agreement %) |
| Dec 12 | #418 LABEL BACKFILL: Grok 438 first-passage buy labels (Dec 9-11, Gecko 1-min, rugs = floor: take 147/floor 114/neither 156/unknown 21) in docs/data/label_backfill_438.csv, seeded once as kind=BUY_BACKFILL with features from our closed rows; PAST LOOKALIKES shows looks and past buys as separate lines (src.look_buy_n/look_buy_hit) | old mfe-while-held said 20% take, first passage says 35% | grade p_take vs both base rates |
| Dec 12 | PROFILE FIT (Jack 8:13 PM CT profile): desk/profilefit.py replays $5-20k entries at 0.75% of supply (size-based impact + 1.25% fee + 0.5% per side), -40% floor, DCA half at -20/-30, partial take +20/30/50 (1/2, 2/3, all) with trail 25/40 or none, 2 h max, on 90-s snapshot paths; band (every coin first read in band) + our AI trades; H1/H2 + newest-20% holdout; PROFILE_ROW/TOP/DONE logs | study only, no live change |
| Dec 12 | JACK PROFILE SIZE (Jack 8:13-8:48 PM CT "5k-20k ... .5-1%", "at least 5-30 mins old", "It's paper!"): AI buys of $5-20k coins 5 min-3 h old size at 0.75% of supply ($25-200, pool cap still applies) instead of the $20 curve minimum (#409 stays for other curve buys); src.jack_profile, AI_JACK_SIZE; cfg ai_trader.jack_profile. Replays (#421/#422, Grok 02:41Z) were red at this size, so this is a live paper test graded by CT day | live size change |
| Dec 12 | PROFIT MISSION (Jack 9:23 PM CT "all the brains ... the desire to maximize profit ... seek it out"): every AI prompt (Haiku entries/judge via SYSTEM, Sonnet final check, shadow judge) opens opportunity-first: find how the coin pays, what proves it wrong, decide on expected net $ after cost; a skipped runner costs as much as a loss | prompt only |
| Dec 12 | THIN IS NOT DEAD (Jack 9:27 PM CT "Don't be scared of a coin if it's trading too thin. Things can slow moon"; doge64 vetoed by Sonnet for a 4-trade tape): SYSTEM + final check say thin tape alone never passes a coin (slow steady buying = slow-moon base); asleep and rug mechanics unchanged; src.thin_tape (30s trades <= 6) graded apart. Backfill import contract v2 (ChatGPT 03:27Z): 14 rug=1/take rows unordered -> not seeded, neither tagged relaxed_25m, v1 seed replaced | prompt + label data |
| Dec 12 | Backfill contract v3 (Grok 03:30Z per-row check of the 14 rug/take rows + ChatGPT): CSV labels authoritative, rug column info only; 6 rug-forced floors, FOOL (same-bar take/exit) and 32 short-coverage neither -> unknown (take 146 / floor 108 / neither 124 / unknown 60); 13 rug/take rows kept as take (coin path +20 first, our exit is not a rug); re-seeded as rev 3 | label data |
| Dec 12 | Backfill rev 4 (Grok 03:37Z): CSV gains pool/px0/take_t/floor_t/exit_t/cover_min/gap_max_s/nbars per row, self-checked (take bar first, floor bar first, neither >= 30 min coverage); 2 same-bar take+floor rows -> unknown: take 146 / floor 106 / neither 124 / unknown 62 | label data |
| Dec 12 | DAY-END Dec 11 replay in docs/MISTAKES.md: 96 tr -$82.74, never above +3% after buy 35 tr -$101.49 (3rd day running), H2 young curve -$27.05; no fix green on both halves today | docs only |
| Dec 12 | ENTRY TELLS log (Grok 03:52Z on the 35 never-green Dec 11 buys): src.tells on every AI ask/trade = holders/top10/top1, 30 s buys vs unique buyers, price position in the last 2-min range (range2m_pos/pct), fresh/flagged/smart share of 10-min buyers, x_recap_late (X posts bragging "$18K -> $361K", "Nx gain", "from my call"); grade by CT day both halves | log only |
| Dec 12 | UNBLOCK (Jack 10:02 PM CT "Wow it's dead": ~2 buys since 2:43 PM while the AI gave 84 WATCHes at 40-45 in 4 h): the 5-reasons rule no longer blocks watch40/watch35 conversions (src.reasons_loose tags the short ones; cfg reasons_watch_gate), and smallest-stake watch conversions skip the Sonnet final check (Sonnet still checks AI BUYs and Jack-profile size). Earlier grade (Grok 22:27Z) had refused 40+ watches red both halves: paper experiment, graded by CT day | live, more buys |
| Dec 12 | LABEL COVERAGE (ChatGPT P1s 04:31Z on PR #8): our AI_CLOSE rug flag no longer labels anchors (only the coin's own path does), a price vanish only counts as floor inside the 30-min window, and 'neither' needs 3+ prices with no gap > 5 min including the tail to the window end (else unknown); CALL_LABEL rows gain last_obs_min/tail_gap_s | label data |
| Dec 12 | Backfill rev5_closedbar (Grok 04:34Z, ChatGPT P1 3): px0 = last fully closed 1-min bar, events only from full bars inside the window, partial head/tail bars -> unknown when they could flip it: take 176 / floor 71 / neither 123 / unknown 68 (with the 5-min gap rule, Grok 04:38Z). Saved as data only, NOT seeded: on fast entries the closed bar sits ~19% under our fill (31 floor->take flips), so rev 4 stays in learning until a fill-anchored rev 6 | label data |
| Dec 12 | Backfill rev 6 seeded (Grok 04:53Z): causal anchors only. Uses rev5_closedbar labels, overlaid by fill-anchored labels (px0 = our entry_px) on the 196 rows that have one; a fill more than 50% off the closed bar -> unknown. Fill vs closed bar: median +3.7%, 62/196 >10% off (we pay up into the move, so 15 take->floor). rev 4 (unfinished-bar px0) retired | label data |
| Dec 12 | FILL PREMIUM (Grok 04:59Z, 184 fill-anchored buys): a fill more than +10% over the close of the last fully closed 1-min stream bar = paying up into the move (-$1.97/-$1.70 per trade, 47%/62% never green on Dec 10/11 vs -$0.58 for the rest) -> half size, never a skip; src.fill_premium_pct on every buy (cfg fill_premium). Grade Dec 12 by both halves | live, smaller size on chases |
| Dec 12 | Fill premium bar age (Grok 05:05Z): halve only when the reference closed bar is <= 300 s old (as in the study); older bars are logged (src.fill_premium_bar_age_s) at full size. Grade quarter-size stacks (watch half x premium half) apart | live |
| Dec 12 | CALL_FOLLOW dedupe (research loop 05:16Z: doge64 logged 3x, ELON 2x around deploys): finish() saves the follow state at once, so a finished call is never restored, re-logged, re-booked or re-labelled after a restart | data quality |
| Dec 12 | Audit log seq retry (05:05Z: a new container crashed at start on a duplicate audit_log seq while the old one was still appending during a deploy overlap): append re-reads the chain head and retries on a unique-key clash | stability |
| Dec 12 | CALL_FOLLOW / call_book keep ai_first = the first AI answer frozen with its time (t, since_call_s) next to the latest ai, for leak-free trade-brain boot rows | data quality |
| Dec 12 | COVERAGE junk filter (wake 07:01Z: '6aaa...' +929% at $304M peak mcap on 3.97M SOL = mis-scaled feed): curve 'runners' over coverage_max_mcap $2M or coverage_max_vol_sol 100k are counted as junk, not misses | data quality |
| Dec 12 | Stale watch tags (ChatGPT 09:28Z: 6/17 G1 events were fresh AI BUYs tagged watch40): watch40/watch35/reasons_loose are cleared at the start of each AI answer (kept as prev_*), so a genuine AI BUY on a watch re-look no longer skips the Sonnet final check and few-reasons check | entries |
| Dec 12 | LOSS MEMORY RELATIVE (09:51Z round: 0 buys 07:39-09:51Z while ~120 AI answers/h flowed; with the whole book red, 9 common shapes incl. small_value/young_curve/two_sided were "red both halves" so every G1-passed BUY died as repeat_loser): a shape is killed only when it is red AND worse than trades without it by kill_margin_usd $0.50 in both halves. always_kill unchanged | volume restore; grade killed list + buys/h |
| Dec 12 | Loss memory needs real controls (ChatGPT 10:29Z): a relative kill needs at least min_controls trades (3, raised to 10 on Grok 10:30Z: small_value H1 had 2 controls) without the shape in each half; none = no comparison, never a $0 baseline. stats show controls per half | correctness |
| Dec 12 | SPOOFED POOL launch block (Grok 13:39Z: NBR pumpswap pools at mcap 147-720x liquidity, 534 buys/0 sells): a graduated pool with market cap >= rug_screen.spoof_mc_liq (100x) its liquidity is blocked as a fake pool | no fake paper wins |
| Dec 12 | LOOSE CONVERSIONS STAY SMALLEST (Grok 14:23Z: 3 of 7 reasons_loose buys opened at $30-75 via jack_profile/brain size-ups, though the rule promised the smallest stake): reasons_loose skips jack_profile and brain size-ups; size-downs still apply | smaller bets on 1-2 reason buys |
| Dec 12 | SPOOF RISK = WEIGHT, NOT BLOCK (ChatGPT 14:24Z: a 100x constant-product pool still sells $20 at ~0.4% impact; Grok 14:25Z: AU79 at 113x sold +10.5%): #484 block removed; a graduated pool at mcap >= 100x liquidity buys at the smallest stake, tagged src.spoof_risk | keeps trade count |
| Dec 12 | FRESH MIGRATION POOL FILLS AT THE POOL + EXIT BOOK (Jack 9:07 AM CT "Sold no swaps early please learn from bad exits"): NOSWAPS graduated 1.4 min before the buy, filled at a DexScreener quote ~1.6x the new PumpSwap pool, floor -40% in 2 s, then ran +312% (voided). Graduated pools <= fill_fresh_pool_min (30) old with 2+ swaps in 15 s fill at the pool price (0.3x floor). EXIT BOOK: every sell's 30-min after path (callfollow) is booked sold_early (ran 30%+ past our exit) or good_sell (fell 20%+ more); the exit judge sees the newest 4 of each on every check-in, sold-early sells get an exit lesson (AI_EXIT_BOOK, cfg exit_book) | fake losses gone; judge learns both exit mistakes |
| Dec 12 | EXIT BOOK WINDOW (ChatGPT P1 7654452560): exit reviews use only prices inside exit..exit+30 min and need coverage (4+ prices, one in the first 5 min, one after minute 20); otherwise nothing is booked and no lesson; reviews carry the close id | no lessons from unseen paths |
