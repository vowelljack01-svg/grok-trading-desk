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

## DEAD
(tested and lost on our data; kept so nobody re-tests them)

## NOT TESTABLE
(mindset / opinion; kept as context for humans, never fed to the trader)
