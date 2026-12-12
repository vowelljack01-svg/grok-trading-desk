# Idea database (outside traders on X)

Jack, Dec 11 9:28 PM CT: "You should be looking at X, all over X, at top crypto influencers and traders, and learning
all this stuff and building a database of ideas and thought processes. That's the point of the brain. You need to be
growing the brain every day."

**How it grows (no coaching needed):**
1. Every day the bot (`desk/xlearn.py`) reads the accounts it follows (`desk/x_learn_accounts.json`, the X source
   board's best accounts, and accounts it discovered) plus high-engagement trader talk on X. Claude Haiku pulls out each
   idea, the trader's reasoning, a testable rule and the source posts. Raw ideas: `GET /api/ideas` (status `new`) and
   `XLEARN_IDEA` log lines.
2. A daily Claude task copies the new ideas here under NEW, sends the testable ones to the research loop
   (docs/EXPERIMENTS.md) and to Grok (PR #8) to grade on both halves, and moves each idea to PROVEN, DEAD or
   NOT TESTABLE when its grade is in.
3. Only lines under **PROVEN** reach the AI trader's context (`xlearn.proven_block()`, read on every ask).
4. The morning post carries one line: what the brain learned yesterday.

Entry format: `id · date · topic · idea — trader reasoning — testable rule — source handles — status/grade`.

## PROVEN
(graded green on both halves of our own data; these lines are fed to the AI trader)

## TESTING

## NEW
- X20261212-2 · 2026-12-12 · rug_tell · Deployer first-block buys are the thing to watch since pump.fun's Dec 4 1% block-0 fee — snipers in block 0 fell from 24.3% to 17.3% of launches while the deployer's own block-0 share rose from 8.41% to 10.69% (deployers pay no fee), so the first block is now more the dev than bots — rule: per curve coin, deployer's launch buy as a share of early curve volume (proxy fields dev_bag_sol / dev_pct / bundle_s at the call); grade calls with a big dev first-block bag vs the rest on 2x-before-rug and $ at B exits — 0xifreqs — strength 4, data have (proxy) · sent to Grok PR #8 Dec 12, backlog X1
- X20261212-4 · 2026-12-12 · early_signal · Pump.fun now pays callers on buyer volume and price run at 1h/4h/24h/48h, so early volume can be caller-bought, not organic — paid callers bring a burst then leave — rule: distinct X caller authors in the first hour (x_src on the call book) vs 1h/4h price change; do many-caller coins fade faster after 1h? (Jack Dec 9: paid callers are fine, so this is a hold/exit read, never a block) — Jampzey, ChemistDeFi — strength 3, data have · new
- X20261212-3 · 2026-12-12 · early_signal · A whale buy may be one leg of a wallet cluster, so read linked wallets as one buyer — merged with BRAIN_RESEARCH "bundle-merged top10" (same idea: group top buyers by funder before reading conviction) — rule: top early buyers sharing a funder = one entity; grade coins with linked early buyers vs independent ones — cottonxbt — strength 2, data have (funder trace partial) · new

## DEAD
(tested and lost on our data; kept so nobody re-tests them)

## NOT TESTABLE
(mindset / opinion; kept as context for humans, never fed to the trader)
- X20261212-1 · 2026-12-12 · rug_tell · Only buy coins you launched and bundled yourself — the deployer and bundlers control supply and exits — not usable: we don't launch coins (the rug side is covered by dev/bundle screens) — ansem
- X20261212-5 · 2026-12-12 · meme_quality · Dead-meme revivals (PUNCH after its creator's death) run on CTO and attention cycles and fade fast — timing beats the coin — data lack (no per-coin news record yet) — DaCryptoLady_, gem_detecter
