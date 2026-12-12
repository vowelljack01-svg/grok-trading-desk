# Outside research for the brain (Dec 12)

Jack, Dec 11 6:35 PM CT: "Study up. Google and research on X and all over, build a solid brain, beef it up big time."

This file is what outside research (papers, on-chain studies, trader guides, Grok's X research) says about how
profitable pump.fun / Solana meme traders pick coins and time entries and exits. Nothing here is PROVEN for us
until it is graded on both halves of our own data (docs/BRAIN.md statuses). Section A is the testable list;
section B is the short prompt block for the AI trader; section C is the evidence.

## A. Testable signals (call-time, data we already have)

Each is a feature to grade on both halves (n >= 30 per half, B exits, $20, 5% cost, rugs -99). Keep only what
separates in $ or in "+20 before floor" rate on both halves.

| # | Signal | How to measure from our data | Direction / cut to try | Source |
|---|---|---|---|---|
| S1 | **Money speed**: SOL into the curve per trade | curve SOL now / trades since launch (or SOL per buy over last 3 min) | try both tails: top vs bottom third. Paper: trades needed to reach a given curve level is the strongest graduation predictor | arXiv 2602.14860 |
| S2 | **Bot share** | share of trades from wallets that buy and sell within 30 s, or repeat the same size, or dust (<0.05 SOL) | high bot share = lower odds past mid curve; cut at top third | arXiv 2602.14860 |
| S3 | **Early-buyer bag still held** | % of supply the first 10 / first 20 buyers still hold at call time | high-risk launches: first 10-20 buyers hold +17-19 pts more; cut ~25% / 35% | MELT, arXiv 2602.13480 |
| S4 | **Crowd shape**: many small buys vs few big buys | unique buyers and median buy SOL in last 5 min | high risk = fewer buys, bigger average buy, shorter life. Good = buyers up, median buy small | MELT |
| S5 | **Bundle-merged top 10** | top10_pct after merging wallets funded from one source or that bought in the launch slot | high-risk tokens gain ~24 pts after merging vs ~6 for low-risk; skip if merged top10 > ~40% and rising | MELT, Bitquery |
| S6 | **Supply spreading** | holders rising while top10_pct falls over 5-10 min | spread = good, holders up with top10 flat/up = fake breadth | trader guides, Grok Dec 10 |
| S7 | **Curve-position math** | curve SOL (vSol) at entry | buy-and-hold on the curve only pays if P(graduate) > (vSol/115)^2; late-curve entries (~70%+) have little left. Grade $ by vSol band | arXiv 2602.14860 |
| S8 | **First minutes belong to insiders** | age at entry | 65% of devs sell within 1 min; following the earliest buyer groups loses out of sample in 32/32 setups; each second late costs ~1 pt. Already have the 8-min hide; keep it | Bitquery, arXiv 2610.39458 |
| S9 | **Fast-wallet teams** | count of wallets that bought within the first 15 s and that we have seen early on other coins | 2-4x more likely to reach 20 SOL, but adds nothing beyond curve state once you see it: info, not a buy trigger | arXiv 2610.39458 |
| S10 | **Picture quality** | the image the AI already gets (#384): original drawing vs stock/AI-generic/copied; perceptual-hash match to an earlier coin's image | image alone predicted "made it to the DEX" 79% (better than text 72%); grade $ by meme_score and by "image seen before" | CoinCLIP, arXiv 2412.07591 |
| S11 | **Copy vs original** | same name/ticker/image seen earlier (idea_history); is this the first deploy or the one with most volume? | copies of a running coin = skip or quick flip only | trader guides, Jack |
| S12 | **Fake move on older coins** | 1 h price +100% with flat volume, or >90% of buy SOL from <=10 wallets | thin-pool pump by a few wallets (median buy ~$54, median coin age 209 days) = do not chase | arXiv 2507.01963 |
| S13 | **Wash volume** | volume up >5x with price move <5%, or most volume from wallets that both buy and sell | fake volume = ignore the volume reason | arXiv 2507.01963 |
| S14 | **Market regime** | pump.fun launches and graduations per hour, share of our calls that ran in the last 2 h | hot vs cold trenches; grade our $/trade by regime and size down when cold | trader guides |
| S16 | **Dev launch count** | dev wallet's lifetime pump.fun launches (we see dev on create; count launches we've seen, or pumpdata.fun free tier) | 1-launch devs graduate 2.57%, 2-9: 1.43%, 10-99: 1.03%, 1,000+: 0.82% (15.4M launches). Serial devs = smaller size | pumpdata.fun via Grok |
| S15 | **Distribution** | early holders' net sell while price makes highs; sell-side share rising | exit tell (already in BRAIN.md 5); test as an entry veto: skip if top holders net selling in the last 5 min | Bitquery, trader guides |

## B. Prompt block for the AI trader (draft, for the trading thread to add once graded)

> OUTSIDE KNOWLEDGE (papers and on-chain studies, Dec 12). Use as weights, never as blocks.
> 1. The first minutes belong to insiders: most devs sell within a minute and following the earliest wallets loses. Our edge is minutes 5-30, after the launch pop, when a real crowd shows up.
> 2. Real demand looks like many small buyers arriving and supply spreading out (holders up, top-10 share down). Danger looks like a few big buys, the first 10-20 buyers still holding a big bag, and a top-10 that jumps once linked wallets are merged.
> 3. Bots are not buyers. Trades that buy and sell within seconds, repeat the same size or are dust don't count as crowd.
> 4. The picture matters more than the description. An original, clear, funny image with an idea people can repeat is a real plus; a stock, generic AI or copied picture is a copy at best.
> 5. On the curve, the later you buy, the more it has to graduate to pay. Late-curve buys need a stronger story.
> 6. A big move on an old coin with flat volume, or driven by 10 or fewer wallets, is fake. Don't chase it.
> 7. Winners in this game win 35-45% of trades and make it on a few big runs: take the stake back when it's there, let the rest ride while the crowd grows.

## C. Evidence notes

- **Predicting success of new tokens** (arXiv 2602.14860; 655,770 pump.fun tokens Sep 2025; 0.63% graduate,
  median 4.4 min). Order of predictive power: speed of liquidity (trades to reach a given curve level), bot-like
  trade share (lower odds past mid curve), successful-trader presence (modest, non-monotonic), creator history,
  curve level. vSol alone is below the break-even line P > (vSol/115)^2.
- **Early-buyer groups and fast-wallet teams** (arXiv 2610.39458; 200,443 launches, 88 h). Base rates: 7.7% reach
  20 SOL, 2.4% reach 60 SOL, 2.8% graduate. Group members buy ~11 s after creation. Copying the earliest group
  signal loses in all 32 out-of-sample setups, no better than random; ~1 pt lost per second of delay.
  Buyer-only signals reach 20 SOL 28-32%; creator-linked signals are below base rate. Fast-wallet teams add
  nothing beyond early curve state.
- **Bitquery bundle study** (to June 2026). Dev bundles on 21% of launches (median 10% of supply); 65% of devs sell
  first tokens within a minute; on 98% of bundled launches 90%+ of the money in was out within 3 days; the best
  1% of bundled launches made 65% of bundle profit. First minute is priced by insiders.
- **MELT high-risk launch dataset** (arXiv 2602.13480). Best feature groups: market activity (tx count, time span,
  traders, holders, buys/sells), then bundle stats (bundle_hold_pct, bundle count), then holding concentration
  (dev %, early top-k %, top-k %). High risk: first 10/20 buyers hold +17/+19 pts more; top-10 rises ~24 pts after
  bundle merge vs ~6; fewer buys, bigger average buy, shorter life. Model top-100 picks lost 27% on average vs
  61% for random picks (the base rate is brutal; risk screens cut losses, they don't find runners).
- **CoinCLIP** (arXiv 2412.07591; 6,231 pump.fun coins). Logo image alone 79% accuracy for "listed on Raydium",
  text 70-72%, image + text + community comments 85%. The picture carries real signal.
- **Meme manipulation study** (arXiv 2507.01963). 82.6% of 707 tokens with >100% gains showed manipulation signs.
  Thin-pool inflation: 100%+ in 24 h on flat volume, >90% of buy volume from <=10 entities, median buy ~$54,
  targets old coins (median 209 days). Pump-and-dump: median pump +144%, median dump -56%.
- **Trader guides** (Pangolith report, trench playbooks, DEXTools/CoinGecko guides). Realistic win rate 35-45% with
  profits from the right tail; take the stake out at ~2x, scale at 3x/5x; size 1-2% on micro caps; daily loss stop;
  ground-floor entries $7-15k mcap, $50k is where early buyers take profit, avoid $200k+ without a catalyst;
  check the date of any news; copy-trade filters use 7 d and 30 d PnL, hold time and funding source. Only ~5% of
  pump.fun wallets cleared $1k realized profit in April 2026.

- **Grok's X pass (PR #8 comment 7640254290, Dec 12 00:38Z).** X has very few verifiable trader rules; most "rules"
  posts are shills or tool lists. Top pump.fun PnL wallets are mostly bots; the one human standout (Cupsey) trades
  ~900 times a day, ~3 SOL, out in seconds to minutes, ~68% wins (PANews via Trenchwiki): a speed game we can't copy.
  Traders' exit rule that repeats: "take initials at 2x". Meme quality is opinion only: recognizable, pfp-able,
  "makes sense within seconds", clean distribution. Grok ranks pace (S1) first to grade, then bot share (S2).
  Graduation base rate Dec 10: 1.80% (793 / 43,936). Meta this week (small sample): Christmas coins and
  "Bitcoin Runes on Solana" coins (the ...ETCH WBTC-quoted curves).

### What this says about our numbers
- Our +20 take / -35 floor / 5% cost needs ~73% wins. The traders who make money run 35-45% wins with a ladder
  (stake back at ~2x, ride the rest). Our hold replays were red, but they held our current (bad) entries on a
  clock, not a ladder on good picks. Worth one replay: stake back at +100%, rest rides on the crowd tells, -35 floor.
- Risk screens cut losses but don't find runners (MELT, and our own 5-reason result). The finder signals the
  research points at are money speed (S1), crowd shape (S4/S6) and the picture (S10).

Sources: arxiv.org/html/2602.14860v1, arxiv.org/html/2610.39458v1, bitquery.io/investigations/pump-fun-snipers-bundles,
arxiv.org/html/2602.13480, arxiv.org/html/2412.07591v2, arxiv.org/html/2507.01963v1,
pangolith.substack.com/p/memecoin-trading-strategy-market, threadingontheedge.substack.com/p/the-ultimate-trenches-playbook-and.
