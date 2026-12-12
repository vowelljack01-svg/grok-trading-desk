# Experiment log (meme AI trader)

The persistent record Jack asked for on Dec 12 (7:10 PM CT, "Trading Bot Improvement Master Prompt"). Each entry has the
hypothesis, how it was tested, the pass/fail rule set BEFORE the test, the result, and what it taught. Failed experiments
stay here so nobody re-runs them. Newest milestone first. Paper only: nothing here authorizes live orders.

## How the research loop runs (Jack Dec 12 9:08 PM CT "Why isn't it truly automatic", 9:13 PM CT "don't make it that arbitrary, make it nuanced")
**When it works: when evidence is ready, not on a clock.** A scheduled check wakes every hour only to look; it does real
work when one of these is true, and otherwise does nothing:
- enough new matured outcomes arrived for the top open question that its answer could change (the uncertainty interval on
  the effect it is waiting for would shrink meaningfully: roughly, the new data adds 25%+ to what the last read used);
- something notable happened: a losing streak beyond what the day's own spread explains, a missed runner, a regime shift
  (market-wide volume/breadth from the regime snapshots moving out of its recent range), an `AI_RECONCILE_GAP`, a learner
  whose forecasts just got clearly worse.

**How an idea is judged: effect size and how sure we are, in context.** Before pulling data, each test writes the effect
it is looking for ($/trade or take rate), the comparison (idea vs current baseline), and what result would change a
decision. The read is `desk/reconcile.diff_ci`: the effect with a 90% bootstrap interval and the chance it is really
better. Then:
- the interval must clear zero by more than the extra cost/risk the idea adds, and the effect must point the same way in
  each half of time AND in each market condition we have data for (busy vs quiet tape, curve vs graduated, young vs old);
  an idea that only works in one condition is kept for that condition only, never as a blanket rule;
- a wide interval is not a fail: it says "keep collecting", and the loop moves to the next question meanwhile;
- a result that would have been the opposite at a slightly different cutoff is reported as fragile, not as a finding.

**Promotion.** Evidence-backed ideas go to SHADOW first (logged decision only). Shadow is graded the same way on data that
did not find the idea; once its interval clears zero there, it ships to paper trading as one tested PR with a rollback
line. Instrumentation, logging and docs ship directly. Never: live orders, new spend, bigger size or risk limits.

**Learning check.** `AI_LEARNING` (per CT day, kept in state): Brier score of p_take, said vs real take rate, top-half vs
bottom-half real take rate, BUY real rate, net/trade, dead share, 15-min entry move. A learner is called broken when we are
confident it is not improving: the trend of its Brier score and top-vs-bottom spread across the days we have, with its
interval, says "flat or worse" (not "we only have 2 days"). Then feeding it matured outcomes or fixing it goes to the top.
What learns today: the call brain (refits on matured call outcomes, #396), the AI's lookalike memory (#395), the live loss
memory (#349).

**Hunt for profit, not just fix losses** (Jack Dec 12 9:23 PM CT: every brain should "yearn" to maximize profit, "research
it, seek it out"). Every working run spends real effort on the upside: where money was available and we didn't take it.
Hunting grounds: runners we never called or skipped (CALL_FOLLOW big_miss/miss, COVERAGE), the trades that did run after
our buy (what they had in common, how much more was there), setups and coin types we don't trade yet, sizing up where the
forecast is genuinely sharp (the top half of p_take takes ~47% vs ~29% bottom on Dec 11), and other markets the desk can
paper-trade. Each hunt names the $ it could add if it holds, and goes through the same evidence rules.
**The backlog is ranked by expected profit upside** ($/day it could add if true x how likely it is true, minus effort),
not by how bad a loss looks.

**Failed ideas** are written up with what they taught. Coordination: the 30-min improvement loop owns live trader fixes; this loop owns experiments; changes to
desk/aitrader.py are announced to that loop's thread first. Grok/ChatGPT review shipped versions on PR #8.
**Posting:** one results message a day (first look at or after 7 AM CT), plus a post when something notable happens.

---

## Milestone 1 (Dec 12): baseline audit, break-even attribution, reconciliation + entry-path instrumentation

### Data and method
- Source: every `AI_CLOSE` line in Railway logs, Dec 9 16:46Z to Dec 11 20:43Z (no closes after that by Dec 12 01:12Z).
  458 lines, 455 unique ids (3 logged twice), 5 known fake prints voided (+$480.87 fake), 450 real closes.
- Costs: the paper fills charge 1.5% slippage + 1% fee on each side (`ai_trader.slippage_pct/fee_pct`). The cost of each
  close is computed exactly from its booked size and proceeds (`desk/reconcile.py:costs_of`), 4.89% for a flat round trip.
- These are modeled costs, not measured on real fills (paper only). Wallet cash is not in any log, so the balance check
  could not be run from logs; that is what `AI_RECONCILE` now does every 30 min inside the bot.

### Where the money went (450 closes, $7,561 bought)
| | $ | per trade |
|---|---|---|
| Net booked | -592.76 | -1.32 (38% won) |
| Modeled costs (both sides) | -369.52 | -0.82 |
| Gross price move before costs | -223.24 | -0.50 (-2.95% of size) |
| With rugs at -99% on what was still held | -922.63 | |

By CT day: Dec 9 -$220.09 (147), Dec 10 -$297.80 (208), Dec 11 -$74.87 (95). It never broke even; it lost every day.

By the best price a trade reached after the buy (`high_pct`, the bot's own marks):
| best after buy | n | net $ | gross $ | won |
|---|---|---|---|---|
| under +3% ("dead on entry") | 140 | -524.41 | -404.54 | 1% |
| +3 to +15% | 151 | -278.43 | -156.44 | 26% |
| +15 to +50% | 137 | +145.81 | +255.65 | 82% |
| +50% or more | 22 | +64.27 | +82.09 | 82% |

By exit: AI sells -$410 (213, 23% won), rug floor -$123 (12), cuts -$113 (32), catastrophe floor -$52 (9), rug dump -$52
(25); first green +$103 (36, all won), runner trail +$52 (86), push fading +$7 (26).

Ledger arithmetic: 198 closes carry entry/exit prices. Re-pricing them from those prices and the cost model matches the
booked P&L within $0.50 on 170; the 28 others are explained by earlier trims or moon-bag stake sales at other prices.
No booking bug found in the rows. 252 closes (56%, Dec 9-10) have no prices and can't be re-checked.

### Live reconciliation (first AI_RECONCILE, main 4f3d9f6, Dec 12 01:18Z)
- **Balance: OK.** Cash $376.26 vs expected $376.22 (start $500 + top-ups $472.58 + closed P&L -$596.36 - $0 open), gap
  $0.04. Every cash move has a ledger row.
- In-bot ledger all time: 450 real closes, -$596.36 (-$1.33/trade), exact modeled costs $363.74 (4.81%), gross -$232.62
  (-3.08%), 140 dead entries -$524.41, 252 unauditable, 5 voided (+$480.87 fake), rug99 -$732.72.
- Log rebuild vs ledger: -$592.76 vs -$596.36. Traced (ChatGPT review, PR #8 comment 7641855503): the 3 ids logged twice
  (iPay, BAIT, POTLUCK) are revised closes; keeping the LATEST row per id reproduces -$596.36 exactly. Rule for every log
  rebuild: dedupe AI_CLOSE by id, keep the latest.
- The daily wallet top-ups ($472.58 so far) put the wallet back to $500 each morning, so the wallet balance alone never shows
  the running loss. Judge the bot on closed P&L, not the balance.
- Today (CT day from 8 AM Dec 11): 20 trades -$44.34, 60% dead on entry, gross -6.95%.

### Top 3 evidenced bottlenecks
1. **Entries have no measured edge.** Gross is negative before any cost (-2.95%/trade), and 31% of buys never get above
   +3% (-$524 net, 88% of the total loss). 13 entry features split into quartiles (5m/1h change, 30s and 5m net SOL and
   buy share, 30s buyers, AI value, surge, watch high, call score, story score), halves split at Dec 10 11:42Z: every
   quartile of every feature is red in both halves. No logged feature picks better entries.
   - Missing evidence: the only post-buy price we keep is the bot's own high until it sells, so "bad entry" and "exit
     shook us out" can't be told apart, and there is no exit-independent measure of entry edge.
   - Hypothesis H1 (falsifiable): the average AI entry is not above its fill price 15 and 30 min later (mid, before costs).
   - Test: `AI_ENTRY_PATH` (shipped this milestone) logs the mid price 1/5/15/30 min after every buy, whether or not we sold.
   - Pass/fail, set now: after 150 entry paths (one per mint per day, live-pool marks read within 1.5x of their slot), if
     the mean 15-min AND 30-min moves are both under +2% (less than half the round-trip cost) AND under 40% of entries
     reach +20% before -35% within 30 min (CALL_LABEL first-passage, #413), H1 holds: entry selection has no edge. If the
     fixed marks are flat but most entries hit the +20% barrier first, the edge is there early and exit timing is the
     lever. If the mean 30-min move is +5% or more, entries are fine and exits are giving it away.
   - Review note (ChatGPT, #8 7641855503): fixed-horizon marks alone can't settle entry vs exit (a +15% at 30 s that fades
     is red at every mark but a green take). Each mark now logs its read time and source (`obs`).
2. **Costs are bigger than the edge we have.** At ~$17 average size and ~3 min median hold, the modeled 4.9% round trip
   is $0.82/trade, 62% of the loss. The winners we do catch (+15% first take) net ~+9% after costs, while dead entries lose
   ~18% median in ~2 min. This is math, not an excuse: any entry rule must beat ~5% to be green.
   - Uncertainty: 5% is a model. Real pump.fun curve fees are ~1.25%/side and impact at $17 in a $20k+ pool is small, but
     priority fees, failed swaps and route changes are not modeled. Paper can't measure them; it needs decision-time
     executable quotes (backlog B3).
3. **The books were not checkable.** No balance reconciliation existed (cash was never compared with the ledger); 56% of
   history has no prices; 5 fake prints (+$481) were only caught after the fact; 4 of 43 dead entries with a tape showed
   -22..-34% at second 0-2 (filled at a stale quote above the pool, partly fixed by #390).
   - Fix shipped: `AI_RECONCILE` every 30 min + `/api/reconcile`: cash vs start + closed P&L - open stakes (gap > $0.50 logs
     `AI_RECONCILE_GAP`), gross vs costs, dead-entry share, unauditable rows, voided $. Each `AI_ENTRY_PATH` also keeps the
     quote and live price the fill was chosen from, so fill quality vs the pool can be measured per trade.

### Experiments already run and failed (do not re-run without new data)
- Exit grid, 16,896 combos (Dec 11): no exit set profitable out of sample. Exits are not the main lever while entries are red.
- Hold longer (Dec 11, 162 trades): +1 h -$296 and +2 h -$357 vs -$83 actual. Holding losers loses more.
- Hold young-curve red sells 15 min (Grok, Dec 11, 173 sells): not green in both halves.
- Buy at call / first held pullback on young calls (Grok, Dec 11): red in both halves.
- Sell half vs sell all at first take (Dec 10, 134 trades): sell-all +$226 vs half +$33. Kept: sell all on flips.
- Conviction slices (story/value/meme/X): no slice of trades or watched coins is green; AI value never above 59.
- Call score v1/v2 (Dec 11, 792 calls): runner share ~20% at every score. v3 (#389) ranks curve coins only.
- 5 reasons to buy (#372): cuts rugs, does not find runners.
- Entry feature quartiles (this milestone, 13 features): none green in both halves.

### B1 result (Dec 12, quick read, NOT deduped): the AI picks better coins than the feed
CALL_GRADE (every call priced for 30 min after the call; win = +15% before -15%), Railway counts per 12 h window:
| window (UTC) | bought calls: win / loss / n | win share of decided | skipped calls: win / loss / n | win share |
|---|---|---|---|---|
| Dec 9 12-24 | 322 / 214 / 966 | 60% | 276 / 332 / 956 | 45% |
| Dec 10 0-12 | 276 / 239 / 1,333 | 54% | 775 / 1,124 / 2,314 | 41% |
| Dec 10 12-24 | 429 / 291 / 1,539 | 60% | 1,756 / 2,385 / 5,510 | 42% |
| Dec 11 0-12 | 160 / 127 / 818 | 56% | 1,251 / 1,628 / 4,119 | 43% |
Coins the AI bought won the +15/-15 race 54-60% of the time from the CALL, against 41-45% for coins it skipped, in all
4 windows. Caveats: rows are calls, not mints (a bought coin gets called many times), "bought" means bought at any time,
and bought coins were calmer (more "neither"). So the AI's coin choice does carry signal, but our trades still lose.
**What it taught:** the leak is probably between the call and our fill (entry delay / chasing), not the coin choice.
That makes B5 the next test.

### B5 result (research loop run 1, Dec 12 03:15Z): FAIL. Chasing the call price is not the leak
Join: each AI close (deduped, latest per id, 5 voids out) to its CALL_FOLLOW record (bought=true, Dec 10 17:09Z on; call
time = log time - 2 h; price gap = market cap at our buy / market cap at the call). 169 of 450 closes matched (CALL_FOLLOW
only exists from Dec 10 17:09Z). Median lag call -> buy 33 min, median gap +10%. Halves split at Dec 11 06:49Z.
| | H1 n | H1 $/tr | H1 dead | H2 n | H2 $/tr | H2 dead |
|---|---|---|---|---|---|---|
| filled 10%+ above the call | 48 | -0.83 | 35% | 36 | -0.66 | 39% |
| filled under +10% | 36 | -0.44 | 25% | 49 | -0.94 | 37% |
| filled at or below the call | 23 | -0.63 | 26% | 32 | -1.12 | 34% |
| bought under 15 min after the call | 27 | -1.31 | 44% | 26 | -1.05 | 38% |
| bought 15+ min after the call | 57 | -0.35 | 25% | 59 | -0.72 | 37% |
Rule was "10%+ above the call loses 2x+ per trade in both halves": it doesn't (H2 is the other way). **Taught:** buying
higher than the call is not what kills trades; buying at or below the call loses just as much. Unplanned side finding
(NOT a result, it was not pre-registered): fast buys (< 15 min after the call) lost more in both halves -> B6, to be tested
on fresh data only. Caveat: market caps at call and buy may come from different sources.

### T1 (registered Dec 12 03:30Z, running): the trade brain, our own learned model (desk/tradebrain.py)
Jack Dec 12 9:20 PM CT: "These brains need to be ultra smart and learning ... making advanced decisions"; "I don't want it to
be scared ... build conviction ... educated decisions instead of decisions based on fear".
- **What:** gradient-boosted trees (desk/gbt.py) trained on every AI look (BUY, WATCH and SKIP alike), ~60 decision-time
  facts per look (pool, volume, 5m/1h moves, tape 30s/5m, new buyers, holders, dev, research tells, call score, entry
  flags, X read, hour) plus, in the "post" model, the AI's own answer (action, value, p_take, meme, story, reasons, size).
  Targets: +20% before -35% (take) and -35%/rug first (floor), 30 min, from callfollow.anchor. Read = calibrated p_take,
  p_floor, EV after costs, rank among recent looks. Missed runners count: a WATCH/SKIP that hit +20% first is a positive
  look the brain learns to rank high, graded on the same EV yardstick as our buys.
- **Data:** table brain_rows (one row per labelled look, written as labels resolve). Refits every 2 h on the last 7 days in
  a child process; walk-forward (fit oldest 60% -> grade next 20%; fit oldest 80% -> grade last 20%) = the two unseen halves.
- **Pre-registered pass/fail (judged by effect + 90% bootstrap interval, no fixed n):**
  - ADVISE (brain read shown to the AI on every ask): EV of the brain's top 20% looks minus EV of all looks has its
    interval above zero in BOTH unseen halves (pre or post model). Else shadow.
  - LIVE (conviction sizing on BUYs, x0.6 bottom 30% .. x1.5 top 10%, never a block): ADVISE holds, AND paired per-look
    Brier gain over the AI's own p_take has its interval above zero, AND the brain's top 20% beats the AI's BUY looks in EV
    with p_better >= 0.8.
  - Steps back down on any refit that no longer clears its bar. Daily live grade (TRADEBRAIN_DAY): the reads it actually
    gave (tb_pre/tb_post on each anchor) vs the AI's p_take, per CT day, today vs yesterday.
- **Where to read it:** TRADEBRAIN_FIT / TRADEBRAIN_DAY logs, /api/tradebrain, src.tbrain on AI_OPEN/AI_WATCH/AI_SKIP.
- **First fit:** once ~300 labelled looks with brain facts exist (about 6 h at the Dec 12 label pace).
- **Leak fixes (ChatGPT review #8 7645499217 + Grok 7645509065, Dec 12):** every row carries t_label (when its label was
  known), horizon and target version (own looks 30m/fp20_35_v1, label at t + res_min; call-book boot rows 2h/
  boot_callbook_v1, label at t0 + 2 h). Boot rows use call-time facts only (the call book's later AI answer and bought flag
  are no longer inputs) and carry h2=1 so the trees keep the 2 h boot label apart from the 30-min target (live reads h2=0).
  Each fold trains only on rows whose label was known before the fold's first test decision (purge). H2 is graded with a
  Platt calibration fit on H1's unseen reads only (H1 graded raw). The replay uses PRE facts and the same purge and was
  re-run as tradebrain_replay_v3; v2's +10 pts (CI 6-14) is superseded by v3. BUY_BACKFILL seed rows are not in brain
  training; if they are ever added, they take label_available_at = t0 + 1800 s, and realized-exit $ stays out of Brier
  and promotion evidence.
- **Replay v3 (05:44Z Dec 12, leak-free):** only 2 blocks had enough purged training (Dec 11 7:15-9:43 PM CT). Brain
  picks n46 -13.8%/call vs all calls n257 -18.1%: +4.3 pts, 90% CI -0.4..+8.8, p_better 0.94. v2's +10 pts (CI 6-14)
  was partly leakage. The picks also counted deploy re-writes of the same call twice, so v4 dedupes call-book rows by
  mint + call time and re-runs.
- **Replay v4 (05:50Z, deduped):** brain picks n44 -11.1%/call vs all calls n217 -18.6%: +7.4 pts, 90% CI +2.0..+12.6,
  p_better 0.99 (2 blocks, Dec 11 7-9:49 PM CT). Still negative on the 2 h yardstick. The edge survives the leak fixes.
- **First leak-free fit (05:48Z, n825, 633 boot):** shadow. Pre H1 top-vs-all +4.3 (CI -1.6..+10.2); H2 -8.7 (CI
  -14.9..-2.8): on the most recent looks the brain's top 20% did WORSE than average. Pre vs the AI's p_take on paired
  Brier: -0.034 (CI -0.046..-0.022, AI better; AUC 0.50 vs 0.71). Post = pre exactly: purged folds train almost only on
  boot rows, which no longer carry AI fields, so there is nothing to learn from the AI's answer yet (call book needs a
  frozen call-time answer, ai_first). Top split now eflags (entry flags), then age. Earlier "post beats AI" (n24) and
  the advise status came from the leaky boot inputs. force_live is still on (Jack 9:32 PM CT), so brain buys continue
  as a tagged paper experiment; read TRADEBRAIN_BOARD brain_buy $ before keeping them.

### G1 (registered Dec 12 08:10Z, LIVE paper; corrected 08:40Z after ChatGPT #8 7648211505 + Grok 7648229833)

Why: U4 read 1 (CALL_LABEL 02-06Z Dec 12, n371): graduated BUY answers hit +20% before -35% 22% of the time (n37) vs
curve BUYs 77% (n13). The trade brain's read (tb_post p_take split at its median) took 56% top half vs 26% bottom half.
(Correction: the 59% "unbought high-p" figure in the U4 table is the AI's own p_take, not the brain; the deployed gate
ranks on the brain's raw EV 20*p_take - 35*p_floor, which U4 did not test directly.) Jack (Dec 12 1:57 AM CT): "So
we're buying the wrong thing". Paper, so it ships live as a tagged experiment, not a shadow.

Change: a BUY on a graduated coin whose brain raw EV is below the fit's median (ev_p50 once refit, else interpolated)
becomes a WATCH. Curve BUYs are never gated. Every BUY with a read logs AI_GRAD_BRAIN_GATE {decision gate/pass/
curve_low/curve_pass, path ai_buy/watch40/watch35, ai_action, action_after, anchor_t (null = one-per-minute throttle,
no label), fit_at, var, ev_raw, thr, thr_src}. Brain buys can't re-buy a gated look (they need top10/top20, always top
half). Main 2a1238f (#473), logging fix in the follow-up PR.

Pass (Dec 12 CT session; label = CALL_LABEL joined on mint + anchor_t; $ = same-cohort first-passage at executable cost
4.89%, Dec 11 graduated $/trade descriptive only); graded separately by path and stage:
- gated graduated looks take less often than passed graduated looks, 90% bootstrap interval of the difference below 0.
Fail / rollback: interval above 0 (gated take as often or more) -> cfg ai_trader.grad_brain_gate false.
Too few (<10 gated with labels) = keep running, no verdict.
Open question for Jack (Grok, under "don't trade less, trade better"): buy low-read graduated coins at half size instead
of WATCH, which keeps trade count and gives realized $ on both arms.

### Backlog (ranked by expected profit upside, next first)
- **X1 (from X, docs/IDEAS.md X20261212-2): deployer first-block bag.** Since pump.fun's Dec 4 1% block-0 fee, block-0
  snipers fell (24.3% -> 17.3% of launches) and deployers' block-0 share rose (8.41% -> 10.69%). Effect: calls whose dev
  launch bag (dev_bag_sol / dev_pct, bundle_s) is in the top third vs the rest, 2x-before-rug rate and $ at B exits (-35
  floor, +20 take, 5% cost, rug -99, $20), diff_ci by half. Pass = big dev bag clearly worse on both halves (n>=30/half) ->
  becomes a weighed feature for the call score / trade brain, never a block. Sent to Grok PR #8 Dec 12.
- **U1 (hunt): size by forecast sharpness.** Dec 11 AI_LEARNING: top-half p_take coins took +20%-first 47% vs 29% bottom
  half (n71). If that spread holds with a tight interval over more days and in both conditions, more size on the top half
  and less on the bottom adds $ without adding trades. Upside: biggest lever we can see now. Read when AI_LEARNING has
  ~3x Dec 11's labels.
- **U1 read 2 (Dec 12 04:16Z look, labels for CT day Dec 11, n=156):** top half 50.0% vs bottom 21.8% (+28 pts, rough
  90% interval about +/-12 pts): the forecast ranks well on one day. BUT the AI's BUY answers took only 38.5% (n=13), below
  its own top half. Not acted on (one day, no time halves or conditions yet, 13 buys). It raises U4.
- **U4 read 1 (Dec 12 06:16Z look; CALL_LABEL 02:08-06:16Z, deduped mint+time, 371 resolved: 50 BUY, 205 WATCH, 116 SKIP;
  median p_take 22). Clear effect, early data (one night session):**
  | | BUY answers | unbought, p_take above median | unbought, at/below median |
  |---|---|---|---|
  | all | 36% (n50) | 59% (n112) | 27% (n209) |
  | H1 | 36% (n14) | 47% (n17) | 30% (n154) |
  | H2 | 36% (n36) | 61% (n95) | 20% (n55) |
  | curve coins | 77% (n13) | 62% (n92) | |
  | graduated coins | 22% (n37) | 45% (n20) | |
  Take = +20% before -35% within 30 min of the answer, coin's own path. Unbought high-p minus BUY: +23 pts, 90% interval
  +9..+37, p_better 0.996 (H1 same sign but wide, n17/n14). By condition it splits: on CURVE coins the AI's BUYs are its
  best calls (77%); on GRADUATED coins its BUYs are its worst (22%, below even its low-p passes). The trade brain's own
  forecast is calibrated (said 42%, real 41%, Brier 0.225, n228) and ranks (top half 56% vs bottom 26%); the AI's p_take is
  underconfident (said 23%, real 38%, Brier 0.237).
  **Taught (provisional):** the money left on the table is graduated-coin buying: the AI buys the wrong graduated coins and
  passes the right ones; curve buys are fine. Next: (1) same read on the Dec 12 day session (fresh data, both halves) before
  anything changes; (2) $ version: what these labels are worth at the real exits (a +20%-first label is not a +20% trade).
  If it holds, the shadow is "graduated BUY needs the trade brain's top half" (log only), owned with the learning-brain thread.
- **U4 (hunt): does the AI buy its own best forecasts?** Effect: take rate of high-p_take answers the AI did NOT buy
  (WATCH/SKIP) vs its BUY answers, diff_ci by half and condition, plus what those unbought high-p coins would have made at
  the same size. If unbought high-p coins clearly beat BUYs, the buy decision is ignoring a sharper signal it already has:
  shadow a "p_take leads" buy read (log only). Read when there are ~3 days of labels and 40+ BUYs.
- **L1 (learner to grade): the trade brain's own buys** (#446-#460, trading thread: "BRAIN BUY" when the AI said
  WATCH/SKIP). Look 05:16Z Dec 12: 6 closes 04:18-05:05Z net about +$4.4; brain-buy overrides SESAME -$6.17 (AI said SKIP)
  and frog64 -$7.96 (AI WATCH) vs Sunwind +$5.41, PUMPCAT +$0.75. Effect to read: brain-buy $/trade and real take rate vs
  its stated p_take (post 0.65-0.76 on these) and vs AI-only buys, diff_ci by half and condition. Its stated odds run far
  above what Dec 11 coins did (36% real), so calibration is the first thing to check.
- Data note (05:16Z): the same CALL_FOLLOW record is logged more than once around deploys (doge64 3x 05:04-05:06Z, ELON
  2x). Dedupe CALL_FOLLOW by mint + call time before any count.
- **U2 (hunt): what the runners we held had in common.** 22 buys ran +50% after entry (+$64) and 137 ran +15-50%: compare
  them to dead entries on everything logged at the buy (diff_ci per feature, by condition). Upside: finds the buy we want
  more of, instead of only the one to avoid.
- **U3 (hunt): missed runners.** CALL_FOLLOW big_miss/miss and COVERAGE never-called runners: which were callable (minutes
  of runway after the call) and what the AI said about them. Upside: profit we never had a chance at.
- **B7 (next): are BUY answers right on the coin's own path?** From CALL_LABEL (#413, +20% before -35% within 30 min of
  the AI's answer, exit-independent). Effect: BUY take rate minus WATCH/SKIP take rate (diff_ci), by half and by
  condition (curve/graduated, young/old). Decision: if BUY clearly beats the rest while our trades on the same coins lose,
  exits are the lever; if the interval sits on zero, the AI's buy call adds nothing and entries stay the lever.
- **B6: how soon after the call we buy.** Fresh data from Dec 12 03:15Z on. Treat delay as a continuous read (minutes
  since first call, and what the coin did in between), not a 15-min cutoff: $/trade and dead share vs delay, diff_ci of
  early vs late halves, same direction in both time halves and in curve vs graduated. Clear effect -> shadow a "wait for
  the first pullback after the call" read (log only).
- **B5 (done, FAIL, see above): call-to-fill delay.** For each AI buy, the time and price of the first call vs our fill (AI_OPEN src + the
  CALL_FOLLOW/ call_book row). Hypothesis: we fill later and higher than the call, and the gap explains the dead entries.
  Pass: buys filled 10%+ above the first call price lose 2x+ per trade vs the rest, in both halves. Then the fix is
  entry timing (buy at the call or on the first pullback toward it), tested in shadow first.
- **B1 (done, see above; redo deduped per mint-day when B5 runs): does the AI pick better than the call feed?** `CALL_GRADE` already prices every call 30 min later, bought or
  not. Compare 30-min moves of calls the AI bought vs calls it skipped vs all calls, deduped per mint per day, both halves.
  Pass: AI-bought beats skipped by 3+ pts in both halves. Fail: the AI's pick adds nothing, and the $ spent on Haiku/Sonnet
  calls should be judged against a plain rule (spec section 4: an LLM must show value after its costs).
- **B2: grade H1 from `AI_ENTRY_PATH`** once 150 paths exist (about 2 trading days at Dec 9-11 pace).
- **B3: decision-time executable cost.** For curve coins compute the exact curve buy/sell impact at our size at the decision
  second and log it next to the modeled 5%; for graduated pools use pool reserves. Pass: modeled cost within 1 pt of computed.
- **B4: fill quality.** From `AI_ENTRY_PATH` quote_px/live_px: share of fills more than 5% above the live pool price.
  Pass: under 2% of buys.
