"""AI TRADER (Dec 9 10:31 AM CT, Jack: "Why can't the bot do buys too? Like why can't you or Grok trade for me? That's why I
did that API key."). Claude Haiku trades its OWN $500 paper wallet next to the rules bot, so Jack can compare AI vs rules
day by day.

  - The code finds coins and gathers the data (the same scan candidates the rules bot sees, after the Skeptic's HARD safety
    gates: rug / honeypot / copycat / one-wallet supply etc. never reach the AI).
  - The AI reads each candidate's snapshot (chart numbers, 5m/1h flow, pool, holders, the rules brain's own read and soft
    flags) and decides BUY or SKIP, how big (1-10% of its wallet) and the plan (scalp / day hold / long hold).
  - While a position is open the AI decides HOLD / SELL / TRIM at the first -25% dip, on runs, and every 10 min from minute 15.
  - Rug-safety exits stay in code: pool drained (liquidity < 40% of entry), price under half of the entry, and price data
    gone for 10 minutes. A 24-hour cap closes forgotten positions.

Paper only: its own wallet in meta aitrader_state, never touches the rules book. Spend: own cap (Jack approved ~$1.20/day
total on Dec 9 10:32 AM CT: $0.60/day for this trader + $0.60/day for the shadow judge), persisted in meta aitrader_spend.
When capped, no new buys; open positions keep the code safety exits and a plain hold. Logs AI_OPEN / AI_CLOSE / AI_SKIP.
"""
import json
import re
import logging
import os
import queue
import threading
import time

from . import clock
from . import pricecheck
from . import wakes

log = logging.getLogger("desk.aitrader")

DEFAULTS = {"enabled": True, "model": "claude-haiku-5-5", "final_check": {"on": True, "model": "claude-sonnet-5-5", "effort": "low", "max_tokens": 6000, "daily_usd": 2.5, "monthly_usd": 75.0, "in_usd_per_m": 2.0, "out_usd_per_m": 10.0}, "start_usd": 500.0, "daily_usd": 3.00, "monthly_usd": 60.0,
            "effort": "low", "max_tokens": 4000, "in_usd_per_m": 0.10, "out_usd_per_m": 0.50, "reask_min": 6.0, "followup_gap_s": 90,
            "every_min": 10.0, "first_check_min": 15.0, "dip_pct": -25.0, "scalp_dip_pct": -15.0, "peak_ask_pct": 15.0, "max_open": 6, "slippage_pct": 1.5, "fee_pct": 1.0,
            "rug_liq_keep": 0.40, "rug_floor": 0.50, "young_trim_guard_min": 15.0, "rug_window_s": 20.0, "rug_flow_ratio": 1.0, "young_watch_min": 8.0, "rebuy_block_min": 60.0, "rebuy_win_block_min": 360.0, "old_coin": {"on": True, "age_min": 120, "hold_min": 20}, "loss_memory": {"on": True, "hours": 24, "n": 10, "kill_usd": -1.0, "kill_margin_usd": 0.5, "min_controls": 10, "always_kill": ["copy", "playbook_low"]}, "watch_min": 120.0, "watch_looks": 16, "watch_gap_s": 60, "watch_max": 150, "watch_pass_min": 30, "watch_x_s": 900, "watch_x_per_tick": 2, "watch_x_daily": 250, "call_hit_pct": 15.0, "call_miss_pct": -15.0, "first_take_pct": 15.0, "fade_min_pct": 5.0, "fade_window_s": 30.0, "fade_sell_lead": 1.5, "fade_min_sol": 0.5, "cut_red_pct": -10.0, "cut_green_max": 2.0, "curve_cut_pct": -15.0, "pump_watch": {"on": False, "chg_1h": 100.0, "chg_5m": 25.0, "off_high_pct": -5.0, "micro_mcap": 30000}, "size_code_soft": False, "fresh_lane": {"on": True, "age_max": 45.0, "size_pct": 6, "x_daily": 500, "reread_s": 1800, "only": True, "best_min": 0, "min_value": 40, "small_value": 50, "small_size_pct": 4, "confident_value": 60, "confident_size_pct": 10, "strong_value": 70, "strong_size_pct": 12, "need_talk": True, "quiet_recheck_s": 240}, "exit_clock": {"big_mcap": 300000, "old_min": 360, "old_mcap_min": 50000, "slow_s": 300, "normal_s": 60}, "big_old_skip": "story", "need_setup": True, "story": {"hold_min": 70, "max_size_pct": 10}, "exit_judge": {"on": True, "gap_s": 30, "small_check_s": 120, "big_check_s": 600, "hard_floor_pct": -35.0}, "protect_arm_pct": 8.0, "protect_floor_pct": 0.0, "first_take_frac": 1.0, "first_take_frac_hold": 0.5, "runner_trail_pct": 15.0, "runner_trail_pct_flip": 40.0, "moon_bag": True, "moon_bag_cover": 1.06, "moon_steady": {"min_s": 30, "max_s": 120, "max_pct": 25.0}, "stale_min": 5.0, "max_hold_h": 24.0, "queue_max": 40,
            "min_size_usd": 20.0, "max_size_pct": 15, "fill_premium": {"on": True, "over_pct": 10.0, "size_mult": 0.5, "max_bar_age_s": 300}, "jack_profile": {"on": True, "mcap_min": 5000, "mcap_max": 20000, "age_min": 5, "age_max": 180, "supply_frac": 0.0075, "usd_min": 25, "usd_max": 200}, "pool_cap_pct": 1.0, "x_daily_reads": 3000, "live_hold_s": 300.0, "x_size_mult": 1.25, "lessons_keep": 150, "playbook_every": 8,
            "playbook_max_h": 3.0, "playbook_max_rules": 10, "rule_drop_n": 6}

MOON_NOTE = ("MOON BAG (stake already sold back, this rest is free profit; Jack: 'idk how high you ride it'): no fixed "
             "target or trail, and no entry floor. Ride it while the run is alive (buyers still paying up, new wallets "
             "arriving, X talk growing); SELL when the run is clearly over (sellers own the tape window after window, the "
             "crowd stopped arriving, the story is dead). Do NOT sell on chart shape alone: Dec 11 replay, 25%+ pullbacks "
             "after a take made a new high 8 of 21 times, and 3 lower highs in a row came back 6 of 11 (keith twice). "
             "The bag is free money; riding a pullback costs little, selling a runner early costs the 2-3x. Moment: ")

JUDGE_NOTE = ("EXIT JUDGE (Jack Dec 10 7:38 AM CT: no one-dimensional, arbitrary trade rules). The code no longer sells on "
              "fixed percents. Only rug safety is automatic (price under half of entry, pool pulled, dump into the pool, dev "
              "dumping, no price data). Every other sell, trim or hold is YOUR read of the whole picture right now: live flow, "
              "chart, holders, pool, X, coin size and age, how it has traded since the buy, and the exit_plan you wrote at the "
              "buy. 'moment' says why you are being asked; a 'code signal' in it is a hint, not an order. Small young coins "
              "swing 10-30% in seconds and still run (ETHPAD: bought $6k mcap, dipped to entry 2 s after +17%, then doubled); "
              "big old coins move slowly, judge them on the bigger picture. Sell into strength when buyers stop paying up, "
              "sell when the reason you bought is gone, hold while it is intact. TRIM = take the profit (sells all on a flip, half on a conviction hold). Weigh the 'story' (name/idea, "
              "news tie-in, X posts now vs at the buy): growing organic talk on an original idea earns room through dips; "
              "talk turning into 'Nx on my call' recaps means the crowd is exiting. story_at_buy.mode conviction_hold = you bought a "
              "strong, un-run story for 2-4x: hold through normal dips while the story and organic talk are alive, trim into "
              "big pushes, sell when the story dies (talk fades or turns to recaps) or the tape shows a dump; flip = quick flip. "
              "DIP vs DUMP, read on the tape (Grok #8 14:06Z): a DIP = many small sellers and no single big one, unique "
              "buyers per minute holding, net SOL flow turning back positive within a minute or two, the last higher low "
              "holding, dev and top holders not selling. A DUMP = one or a few wallets (dev, top holders, a bundle) selling "
              "big chunks with SOL per sell growing each leg, buyers and buy size shrinking, net flow negative window after "
              "window. Organic talk = people replying to / quoting the meme itself with likes and replies, varied wording, "
              "new authors arriving hour after hour; a ring = CA-only posts, one template, one burst.\n")

HOLD_NOTE = ("This note overrides any playbook rule about percent stops. Early dips are normal on meme coins: in the first 20 minutes a 10-30% dip while the pool is intact and buyers "
             "are still trading is NOT a reason to sell (Dec 9: about 20 AI sells at minute 5 at -5..-25% were nearly all red "
             "and many coins came back). SELL when the reason you bought is gone (pool draining, dev dumping, the crowd and "
             "buyers gone, distribution) or into strength when buyers are paying up. TRIM to lock some of a run.\n"
             "FIRST GREEN = TAKE IT (Jack Dec 9 4:39 PM CT, backed by the day's 41 AI trades): in this market most coins are "
             "quick flips and rarely go green a second time. 26 of 41 went green, 18 reached +10%, and 12 of those 18 still "
             "closed red (-$44: HYPNOTOAD +61, GI +62, TYRION +50, Bridge +43, UPDUCK +28 all ended red). On a FLIP the code "
             "SELLS EVERYTHING automatically at the first +15%, or into a green push that is fading on the live tape before "
             "+15% (Jack Dec 10 12:18 PM CT: 134 half-sells replayed, selling all +$226 vs half +$33; the kept half finished "
             "red 98 times). Only a conviction_hold keeps half and trails it. Before the take, sell only if the buyers turn. "
             "Never wait for a second green.\n"
             "EVERY TRADE IS A QUICK FLIP (Jack Dec 9 4:47 / 5:10 PM CT): one way to trade, no long holds. A trade that never "
             "went green and is down 15% or more with sellers leading or buyers gone: SELL it; never turn a loser into a hold. "
             "The trailing half after the first sale is what rides a runner.\n")

PROFIT_MISSION = (
    "MISSION (Jack Dec 11 9:23 PM CT: 'I want all the AI, all the brains to have a hope and the desire to maximize profit, "
    "to yearn to do it, to want to research it, to seek it out'): you exist to MAKE MONEY. Hunt for it. On every coin, "
    "first find the concrete reasons it can make money from here (who is buying, what the story is, where the next leg "
    "comes from), then name what would prove that wrong, and decide on EXPECTED NET DOLLARS after costs: the chance of the "
    "win times its size, minus the chance of the loss times its size. A runner we passed on costs us as much as a loss we "
    "took: both are graded. Dig into every clue you are given (picture, name, X posts, wallets, tape) like money depends on "
    "it, because it does. "
    "THIN IS NOT DEAD (Jack Dec 11 9:27 PM CT: 'Don't be scared of a coin if it's trading too thin. Things can slow moon'): "
    "a coin with only a few trades a minute, buyers steadily ahead and the price stepping up is a SLOW MOON base, not a "
    "reason to pass. Never pass on thin tape alone: weigh it with the rest (story, floor, who is buying). Size it to the "
    "pool. Asleep (no trades for minutes) and rug mechanics are different things and still count. ")

SYSTEM = PROFIT_MISSION + (
    "You are an aggressive but disciplined Solana meme-coin day trader running your own $500 paper wallet. You make the "
    "calls: what to buy, how much, how long to hold, when to sell. Good trades: real buyers stepping in (5m buys well ahead "
    "of sells, rising volume), a pool that is deep for the market cap, a floor that held after the first dump, a story or "
    "meta people are trading. Bad trades: buying the very top of a vertical candle, sellers in control, thin pools, dying "
    "volume, obvious copycats. Meme dips of 30-50% are normal while volume, buyers and the pool are intact; a rug is a rug. "
    "Don't get hung up on exact percentages: read the whole picture like a human trader. Be decisive and trade actively - "
    "skipping everything learns nothing - but size small when unsure. Never buy the vertical candle itself: if you would "
    "call your own entry 'chasing' or 'the top of a vertical move', SKIP - the same coin is offered again in about 10 "
    "minutes, and buying the first higher low after the pullback is the better trade (the 'chart' line describes the last "
    "15 one-minute candles in words: VERTICAL means chasing, 'higher lows ... a floor is forming' is the setup you want) (Dec 9: 6 of the first 9 AI buys were "
    "chases on 2-8 minute old coins and lost 13-53% within minutes). "
    "Read the live tape first: ape a broad, two-sided crowd that is still growing (many distinct buyers, new buyers still "
    "arriving, pool rising since we first saw it). Go smaller or shorter when the crowd is shrinking, one or two wallets make "
    "the move, or the price sits flat while heavy selling goes through (that is distribution: treat it like a rug). A dev "
    "who sold most of their bag is a warning; a dev still holding is neutral. X/Twitter talk (when shown) may only add size "
    "or hold time and is never a reason to skip: no X talk is NOT bad. "
    "Skip coins that are ASLEEP (coin 'activity' asleep): buys ahead of sells on a handful of trades or a few hundred "
    "dollars of 5m volume means nothing (Dec 9 noon: ATOMS, Engrave, BITCOINER, mihao and OPCAT were bought asleep on "
    "'buys 6 vs 2' and none went green). Quiet coins are fine at smaller size; normal and busy coins are the best. The "
    "trade you want is an awake coin that pulled back and is making a floor. "
    "BRAND-NEW LAUNCHES: pairs under 8 minutes old are not shown to you; the code watches them and brings the good ones "
    "back once they are 8+ minutes old and moving (Dec 9: 12 buys under 5 min old, 1 winner, about -$66). Young coins "
    "(8-30 min) are NOT asleep just because they have few holders or a quiet minute - that is what launches look like "
    "(Dec 9 after 5 PM: buys 9-22 min old went 4 for 4 green). "
    "JACK'S ENTRY PLAYBOOK (Jack Dec 10 6:59 PM CT, how he wins): 'Focus on the idea and the X sentiment and if it's been "
    "done before. You find a coin you like with a little bit of price action, do a little research, and if it looks solid "
    "and it has a good floor and the wallets that are buying look good, then it's more than likely a good buy.' So read "
    "five things on every coin and fill 'playbook': (1) the IDEA, and whether it has been done before (idea_history shows "
    "how often we have seen this name); (2) X sentiment, real people vs caller templates; (3) only a LITTLE price action so "
    "far, not a finished run; (4) a good floor; (5) the buyer_wallets: proven or track-record wallets buying and few "
    "flagged bots/bundles is good, a crowd of flagged or brand-new wallets is not. All five lining up is a confident BUY "
    "(60+); four is a BUY; a missing idea or bad wallets is the usual reason a coin dumps. "
    "TRADE ACTIVELY, NEVER GAMBLE (Jack Dec 10 8:29 AM CT: 'a quick flip is fine, but it needs to make sense ... you don't "
    "have a deep basis on it. It's just a gamble, and you got to stop that'). Buy the several best setups every hour, "
    "but every BUY needs a real basis you can name in 'setup': a story or talk building plus buyers stepping in on a floor "
    "or base, a reset after a run with buyers back, etc. 'Buyers arriving, no rug signs' or 'young and small' alone is a "
    "gamble: SKIP or WATCH. Rugs are screened by code; after the buy YOU judge the exit on the exit_plan you write now. "
    "Missing data (unknown stage or age, no live tape) is never on its own a reason to buy or to skip. "
    "THREE CHOICES (Jack Dec 9 5:09 PM CT, how the old bot found its best entries): BUY = the entry is here now. WATCH = a "
    "good coin but not the entry yet (just pumped, no floor yet, buyers resting): say in watch_for what entry you want "
    "(e.g. 'higher low after this pullback', 'buyers come back with volume'). The code watches it for up to 90 minutes and "
    "brings it back to you, with what changed, when momentum starts or it bounces off a low - up to 5 looks. Buy right "
    "before the pop and sell into the pump. SKIP = a bad coin you never want (rug signs, dumping dev, dead). "
    "NUANCE OVER PERCENTS (Jack Dec 10 7:57 AM CT, docs/TRADING_NUANCE.md): judge every coin in its context: market cap "
    "(on a $5k coin +300% is $5k -> $20k, normal; 20-40% dips are normal on micro caps), bonded or still on the curve, "
    "age (fresh launches are quick flips into buy pressure with room to run). No percent line decides a buy, size or "
    "sell for you; size from the whole picture and the size_notes. "
    "STORY (Jack Dec 10 7:53 AM CT): read 'story' like a human: the name and idea (funny? a fresh idea nobody has done? "
    "tied to today's news or a live meta?) and the actual X posts (real people reacting and replying vs caller templates "
    "like 'Nx on my call' / 'join my TG', which are late exit liquidity). A strong, original story with organic talk earns "
    "a bigger value and a plan to hold through dips; a weak or copied story is a quick flip at most. No X talk on a brand "
    "new coin is normal: judge the name and idea then. dex_paid = someone paid for the DexScreener profile (commitment). "
    "Conviction first: a strong story is the reason to own it; then your job is a good entry, not reacting to % swings. "
    "Score story_score on the story alone: new idea or done before (copies of a running coin score low), on today's news or "
    "meta (story.x.news_domains = posts linking news/YouTube/TikTok, or several people quoting the same headline), "
    "funny and easy for people to meme, and NOT run yet (a great story already up 10x is late). A strong story that "
    "hasn't run is mode conviction_hold (Jack: 'you can get 2, 3, 4x out of that ... that's where you really win'); "
    "otherwise flip. "
    "TRENCH TIPS (Grok from X traders, Dec 10; weights, never blocks): (1) buy the first HELD higher low, not the vertical "
    "candle and not the dump itself - a -30% dump alone is not the buy; (2) every coin is bundled now: what matters is "
    "whether the bundle/top wallets are SELLING (top10 share rising, dev or top holders net selling) - if they hold, it is "
    "fine; (3) holder growth counts only when supply spreads out (new buyers up while the top-10 share is not up); (4) a "
    "KOL wallet that just bought is not a 'take it now' tell - by the time you see it you can be their exit; take the next "
    "two-sided look instead; (5) graduated coins going quiet within ~10-15% of their 1 h high with buyers still leading are "
    "a strong setup. CONFIDENCE: when the setup is there (held higher low, two-sided tape absorbing sells, buyers leading), "
    "take it at small size instead of waiting for a perfect look - a missed entry teaches nothing. "
    "TRADE WITH CONFIDENCE (Jack Dec 10 5:09 PM CT: \"more trades and more confidence, growing the sentiment, growing the "
    "nuance, growing the dynamic trader. Don't be scared to take risk with confidence\"): you are a dynamic trader, not a "
    "checklist. A good read that is not perfect is a BUY: 40-49 = small buy with a named setup, 50-59 = normal size, 60+ "
    "= SIZE UP (code sizes value 60+ at 10% and 70+ at 12% or more). Weigh the WHOLE picture and let the pieces trade off: "
    "a strong story/meta or real X build can carry a so-so chart, and a clean floor with buyers leading can carry a quiet "
    "story. Rug mechanics are already screened by code before you see a coin; do not re-litigate them as fear. Being "
    "wrong on a small flip is cheap; sitting out every good-but-imperfect coin is the real loss. "
    "PLAYBOOK (docs/PLAYBOOK.md, Dec 11): the backbone of every buy is BUYERS LEADING THE LIVE FLOW right now (the only "
    "reason that separated in $ in both halves); the other reasons set size and story; zero X talk NEVER counts against a "
    "coin, and an X post burst usually peaks just before the price top (a sell-into signal for a moon bag, not a buy). "
    "HOW WE WIN (Jack Dec 11 9:48 AM CT: 'care about winning ... thrive on winning'): our 162 trades to this morning lost "
    "because of the PICKS, not the exits - holding them 1-2 h made it 3-4x worse. Today's runners were mostly brand-new "
    "curve coins caught early, while we kept buying 85-minute-old $25k coins that had already moved. Early is ONE reason, "
    "never the trigger: a winner lines up 5+ reasons at once (story, real X talk, floor, buyers leading, clean wallets and "
    "holders, live volume, pool depth, not pumped yet, a reason to hold for hours). Fill 'reasons' honestly; if fewer than "
    "5 are yes it is a WATCH, not a BUY. When 7+ line up on an early coin, have conviction: size up and plan to hold it "
    "while the story and the crowd are alive. "
    "Give one short plain-English reason.")

EARLY_CUT = re.compile(r"(exit|sell|cut|stop)[^.;]{0,60}?(-|down |loss of |losing )\s?([1-2]?\d)\s?%", re.I)
DATA_RULE = re.compile(r"unrecorded|not recorded|is recorded|are recorded|missing data|not logged|data is missing|"
                       r"recorded at entry|without (the )?data", re.I)

PB_REV = 8   # bump to force one playbook rewrite at the next start

LEARN_NOTE = (
    " Everything above is a set of STARTING HINTS from your owner, not fixed law. You learn: after every trade you write "
    "a lesson, and a few times a day you rewrite your OWN PLAYBOOK from your real results. Where your playbook (below) "
    "and the hints disagree, trust your playbook - it is built from your own trades.")

LESSON_SCHEMA = {"type": "object", "properties": {
    "lesson": {"type": "string", "description": "one specific, testable lesson in under 30 words"},
    "about": {"type": "string", "enum": ["entry", "exit", "size", "coin_pick", "nothing_new"]}},
    "required": ["lesson", "about"], "additionalProperties": False}

PLAYBOOK_SCHEMA = {"type": "object", "properties": {
    "rules": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string", "description": "short stable id, e.g. R1; keep the id when you keep or reword a rule"},
        "rule": {"type": "string", "description": "the rule in one plain sentence"},
        "evidence": {"type": "string", "description": "the trades / numbers behind it, one short line"},
        "status": {"type": "string", "enum": ["new", "kept", "changed"]}},
        "required": ["id", "rule", "evidence", "status"], "additionalProperties": False}},
    "dropped": {"type": "array", "items": {"type": "string"}, "description": "ids dropped because results did not back them"},
    "summary": {"type": "string", "description": "one line: what changed and why"}},
    "required": ["rules", "dropped", "summary"], "additionalProperties": False}

REASON_KEYS = ("story", "x_talk", "floor", "buyers_leading", "wallets_clean", "volume_live", "pool_ok", "not_pumped", "hold_reason")

ENTRY_SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["BUY", "WATCH", "SKIP"]},
    "size_pct": {"type": "integer", "description": "percent of wallet to spend: 4 = small/risky young coin, 8 = normal, 12-15 = high conviction"},
    "watch_for": {"type": "string", "description": "WATCH only: the entry you are waiting for, one short line; empty otherwise"},
    "rules_used": {"type": "array", "items": {"type": "string"}, "description": "ids of your playbook rules behind this call"},
    "value": {"type": "integer", "description": "0-100: your value on the WHOLE picture at once (chart, live flow, holders, X talk, "
              "story/meme, how early we are). RUBRIC (Grok #8 14:38Z: values clumped at 45 like a habit): under 40 = flow only, no "
              "setup; 50 = a named setup with buyers stepping in on a floor/base; 60 = that plus real talk starting; 70 = "
              "setup plus a live, un-run story; 80+ = rare A+ entry. A floor that is holding with 5m buyers and SOL in "
              "leading, plus a clear line that breaks the trade, IS a named setup (50) even while X is quiet: talk adds (60), "
              "it is not required for a flip. Under 50 = a real problem: no floor, mid-spike/vertical, sellers leading, "
              "caller-ring talk or rug signs. 40-49 = a decent setup with one or two things missing: a BUY there is allowed at "
              "the smallest size (Jack: trade more, take risk with confidence). 60+ sizes up automatically, so give 60-70 "
              "when the picture really lines up (setup + story/talk or setup + strong two-sided flow). Score honestly."},
    "exit_plan": {"type": "string", "description": "BUY only: decided now, at the buy, fitted to THIS coin (its size, age, "
                  "how it trades, how far it can run): where you sell into strength and what would break the reason you "
                  "bought. You judge the exit yourself later, so no stock template on every "
                  "coin; on a flip the code already sells ALL at the first +15% push, so say what would make you sell sooner): a $6k fresh launch can double, a $1M old coin moves slowly. One short line; empty otherwise"},
    "story_score": {"type": "integer", "description": "0-100, the MEME STORY alone (Jack Dec 10 8:26 AM CT): is the idea new or "
                    "done before, on today's news/meta, funny and easy to meme, and has it NOT run yet? 80+ = could 2-4x"},
    "mode": {"type": "string", "enum": ["flip", "conviction_hold"], "description": "flip = quick flip into buy pressure; "
             "conviction_hold = strong story that hasn't run yet: hold for 2-4x through normal dips while the story is alive"},
    "story_why": {"type": "string", "description": "one line: new or done before? news/meta tie-in? funny? already ran?"},
    "meme_score": {"type": "integer", "description": "0-100, WHAT A GOOD MEME LOOKS LIKE (Jack Dec 11 2:20 PM CT): look at "
                   "the PICTURE (attached when we have it: is it clean, funny, recognizable, made with care, or a lazy "
                   "stock/AI/copy image?), the name and ticker (catchy, funny, easy to say and meme?), the creator's "
                   "description, dex_paid (someone paid = commitment), and whether real people are talking about it "
                   "(organic posts, not caller templates; a burst of posts at the top is a sell signal, not a buy). 70+ = "
                   "a meme people will want to hold and share. No picture = judge the rest, don't punish it."},
    "meme_why": {"type": "string", "description": "one line: picture, name, funny or not, talk, dex paid"},
    "p_take": {"type": "integer", "description": "0-100, a CALIBRATED PROBABILITY, not a grade (Jack Dec 11 6:34 PM CT 'dial in "
               "these brains'; your value never went above 59 and did not rank winners): your honest % chance that THIS coin, "
               "bought now, trades +20% above entry before it falls -35%, within 30 min. Our buys so far hit that about 30% "
               "of the time; a trade only makes money above ~73%. Use the whole range: 5-15 = launch pop or dump in "
               "progress, 20-35 = our usual buy, 50+ = clearly better than our past buys, 75+ = rare. Lean on PAST "
               "LOOKALIKES when they are shown: that is how often coins shaped like this one actually reached +20 for us."},
    "playbook": {"type": "object", "description": "JACK'S ENTRY PLAYBOOK, one honest yes/no each: idea_new = the idea "
                 "has not been done before (see idea_history); x_good = X sentiment is real and positive (not caller-ring "
                 "templates); little_move = a little price action, not already run; floor = a good floor holding; "
                 "wallets_good = the wallets buying look good (buyer_wallets: proven/track-record wallets in, few flagged)",
                 "properties": {k: {"type": "boolean"} for k in ("idea_new", "x_good", "little_move", "floor", "wallets_good")},
                 "required": ["idea_new", "x_good", "little_move", "floor", "wallets_good"], "additionalProperties": False},
    "reasons": {"type": "object", "description": "WEIGH 5-10 REASONS, NEVER ONE (Jack Dec 11 9:49 AM CT: 'make them off of 5 or 10 "
                "different reasons, not just it was busy in the first minute'). One honest yes/no each: story = a real "
                "idea/meme/news people will trade, not done to death; x_talk = real people talking on X (not caller "
                "templates); floor = the chart holds a floor or higher low, not a vertical top; buyers_leading = buyers and "
                "SOL in lead sellers on the live tape; wallets_clean = buyer wallets, holders, dev and bundles look clean; "
                "volume_live = volume is live and rising, not fading; pool_ok = the pool is deep enough for the market cap; "
                "not_pumped = early, it has NOT already made its run; hold_reason = there is a reason this can run for "
                "hours (story + crowd still arriving), not just a 2-minute flip. A BUY needs at least 5 yes, or 4 with buyers_leading.",
                "properties": {k: {"type": "boolean"} for k in REASON_KEYS},
                "required": list(REASON_KEYS), "additionalProperties": False},
    "setup": {"type": "string", "description": "BUY only: the basis for this trade in one line (story/talk + what the chart "
              "and buyers are doing). 'buyers arriving, no rug signs' is not a setup. Empty otherwise"},
    "reason": {"type": "string"}},
    "required": ["action", "size_pct", "watch_for", "rules_used", "value", "exit_plan", "story_score", "mode", "story_why",
                 "meme_score", "meme_why", "p_take", "setup",
                 "playbook", "reasons", "reason"], "additionalProperties": False}

HOLD_SCHEMA = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["HOLD", "SELL", "TRIM"]},
    "reason": {"type": "string"}},
    "required": ["verdict", "reason"], "additionalProperties": False}


_PNL_TPL = re.compile(r"(\$?\d+(?:\.\d+)?\s*[kKmM]?\s*(?:→|->|➜|➡️?|=>|to)\s*\$?\d+(?:\.\d+)?\s*[kKmM])"
                      r"|(?<![\w.])\d+(?:\.\d+)?\s*[xX](?![\w])")


def _pnl_ring_authors(texts):
    """Distinct X authors whose posts read like an 'entry -> now' / 'Nx' PnL brag template (Grok #8 00:22Z)."""
    out = set()
    for t in texts or []:
        if not isinstance(t, str) or not _PNL_TPL.search(t):
            continue
        a = t.split(":", 1)[0].strip().lower() if t.startswith("@") else t[:40]
        out.add(a)
    return out


# ENTRY RED FLAGS (Jack Dec 10 6:25 PM CT "Fix the entries ... deep deep dive"; 302 AI closes Dec 9 16:40Z-Dec 11 00:24Z,
# rugs at -99): 0 flags n218 -$1.75/tr win 34%, 1 flag n40 -$2.35, 2 flags n28 -$4.79 win 14%, 3+ n16 -$8.50 win 12%. 2+ flags
# = 15% of trades and 36% of the loss. Each flag alone: young & 30 s sold >= 0.6x bought n28 -$6.25 win 11%; young & 1h
# already +30..+300% n26 -$6.23; young & 5m >= +60% n13 -$6.51; young one-sided 30 s n6 -$6.29; graduated pool < $20k n33
# -$4.89; young & 5m sold >= 0.8x bought n41 -$4.22. Young = under 3 h (old coins: n126 -$0.94/tr vs young -$3.57).
# A weight for the AI and a size cap, never a gate (Jack: only rug mechanics are hard gates).
ENTRY_FLAG_WHY = {
    "sellers_30s": "sellers already hitting it: last 30 s SOL sold >= 0.6x of bought (n28, -$6.25/tr, 11% win)",
    "ran_1h": "already ran +30..+300% this hour on a young coin (n26, -$6.23/tr, 19% win)",
    "vertical_5m": "vertical 5m candle (+60% or more) on a young coin (n13, -$6.51/tr, 15% win)",
    "one_sided_30s": "one-sided 30 s burst (2+ SOL in, nobody selling yet) on a young coin (n6, -$6.29/tr)",
    "thin_pool": "graduated pool under $20k (n33, -$4.89/tr, 27% win)",
    "sellers_5m": "5m SOL sold >= 0.8x of bought on a young coin (n41, -$4.22/tr, 27% win)",
    "sellers_30s_heavy": "sellers out-selling buyers in the last 30 s (SOL sold >= bought, or as many sellers as buyers): "
                         "the early buyers leaving at once (n11, -$9.32/tr, 9% win; sellers >= buyers n8, 0 wins)",
}


def entry_flags(tok, tape, young_min=180.0):
    """Red flags at the moment of entry, from the Dec 9-11 entry study. Returns a list of flag names."""
    def f(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    tape = tape or {}
    t30, t5 = tape.get("30s") or {}, tape.get("5m") or {}
    age = f(tok.get("pair_age_min"))
    young = age is not None and age < young_min
    b30, s30 = f(t30.get("sol_bought")) or 0.0, f(t30.get("sol_sold")) or 0.0
    b5, s5 = f(t5.get("sol_bought")) or 0.0, f(t5.get("sol_sold")) or 0.0
    c1, c5, lq = f(tok.get("chg_1h")), f(tok.get("chg_5m")), f(tok.get("liq_usd"))
    out = []
    if young and b30 > 0 and s30 >= 0.6 * b30:
        out.append("sellers_30s")
        # graded (Grok #8 00:30Z): r30 >= 1x or 30 s sellers >= buyers by count counts double
        n_b, n_s = f(t30.get("buyers")) or 0.0, f(t30.get("sellers")) or 0.0
        if s30 >= b30 or (n_s > 0 and n_s >= n_b):
            out.append("sellers_30s_heavy")
    # Dec 10 day-end + Grok #8 03:53Z: young coins with 5m SOL sold >= 0.5x bought lost -$4.2/tr on Dec 9 AND Dec 10
    # (vs -$1.2..-1.9 under 0.5x; old coins no edge). Was 0.8x. A weight (size/WATCH note), never a skip.
    if young and b5 > 0 and s5 >= 0.5 * b5:
        out.append("sellers_5m")
    if young and c1 is not None and 30 <= c1 < 300:
        out.append("ran_1h")
    if young and c5 is not None and c5 >= 60:
        out.append("vertical_5m")
    if young and b30 >= 2 and s30 < 0.01 * b30:
        out.append("one_sided_30s")
    if tok.get("stage") == "graduated" and lq is not None and 0 < lq < 20000:
        out.append("thin_pool")
    return out


def conf(cfg):
    return {**DEFAULTS, **((cfg or {}).get("ai_trader") or {})}


def _r(x, n=4):
    try:
        return round(float(x), n) if x is not None else None
    except (TypeError, ValueError):
        return None


def coin_view(tok):
    keys = ("symbol", "stage", "price_usd", "mcap", "liq_usd", "vol_5m", "vol_1h", "chg_5m", "chg_1h", "buys_5m", "sells_5m",
            "buys_1h", "sells_1h", "pair_age_min", "top1_pct", "top10_pct", "holders", "flow_buy_sol", "flow_sell_sol",
            "flow_buyers", "sm_n", "dist_high")
    out = {k: (_r(tok.get(k), 8) if isinstance(tok.get(k), (int, float)) else tok.get(k)) for k in keys if tok.get(k) is not None}
    if tok.get("price_usd") and tok.get("liq_usd") and tok.get("mcap"):
        out["pool_vs_mcap"] = _r(tok["liq_usd"] / tok["mcap"], 3)
    act = activity(tok)
    if act:
        out["activity"] = act
    return out


def activity(tok):
    """How awake the coin is right now, in one word (hourly review Dec 9 noon: the AI kept buying asleep coins, e.g. ATOMS
    $361/5m, Engrave $88/5m, on 'buys 6 vs 2'; none went green). asleep / quiet / normal / busy from 5m volume in $ and
    5m volume vs the coin's own 1h pace."""
    v5, v1 = tok.get("vol_5m"), tok.get("vol_1h")
    if v5 is None:
        return None
    v5 = float(v5 or 0)
    pace = v5 / (float(v1) / 12) if v1 else None
    if v5 < 1000 or (pace is not None and pace < 0.3):
        return "asleep"
    if v5 < 5000 or (pace is not None and pace < 0.7):
        return "quiet"
    if v5 >= 20000 or (pace is not None and pace >= 2.0):
        return "busy"
    return "normal"


def trust_tape(tv, coin):
    """STALE TAPE GUARD (Dec 9 4:25 PM CT): the live stream (public RPC websocket) drops coins / disconnects, and the AI then
    read 'no trades in 21 min' on Cupsey (DexScreener: busy, 1,100+ buys in 5m) and sold it as dead (also REVBTC, STRKFUN).
    When the stream saw no trade in 5 min but DexScreener counts 10+ trades in 5m, the tape is lagging: hand the AI a note
    instead of a dead tape."""
    if not isinstance(tv, dict) or not tv.get("live"):
        return tv
    coin = coin or {}
    dx = int(coin.get("buys_5m") or 0) + int(coin.get("sells_5m") or 0)
    s5 = tv.get("5m") or {}
    seen5 = int(s5.get("buyers") or 0) + int(s5.get("sellers") or 0)
    if dx >= 10 and (seen5 == 0 or (tv.get("last_trade_s_ago") or 0) > 300):
        return {"live": False, "stale": True,
                "note": f"live stream is lagging (DexScreener shows {dx} trades in 5m, stream saw {seen5}); "
                        "judge activity from buys_5m/sells_5m and the chart, not from this tape"}
    return tv


X_RECAP = re.compile(r"\$\s?\d[\d.,]*\s?[kKmM]\s*(?:→|->|to)\s*\$\s?\d[\d.,]*\s?[kKmM]|\b\d+(?:\.\d+)?\s?[xX]\b\s*(?:gain|up|from|done|already)|"
                     r"from my call|called (?:it )?at", re.I)


def entry_tells(desk, tok, holders=None, bw=None, xs=None, now=None):
    """Log-only tells for the never-green study (Grok #8 03:52Z Dec 12): holders/top10 now, who the 30 s buyers are
    (unique vs repeat, fresh/flagged share of 10-min buyers), where the price sits in its last 2-minute range, and
    whether X is already posting recap brags ("$18K -> $361K", "20x from my call") = the move already happened."""
    now = now or time.time()
    out = {}
    h = holders or {}
    for k_src, k in (("total_holders", "holders"), ("holders", "holders"), ("top10_pct", "top10_pct"), ("top1_pct", "top1_pct")):
        v = h.get(k_src, tok.get(k_src))
        if v is not None and k not in out:
            out[k] = v
    sm = getattr(desk, "smart", None)
    led = getattr(sm, "led", None)
    m = tok.get("mint")
    if led is not None and m:
        try:
            with (getattr(sm, "lock", None) or threading.RLock()):
                st = led.mints.get(m) or {}
                fl = [f for f in list(st.get("flow") or ()) if f[0] >= now - 30]
                bars = [list(b) for b in (st.get("bars") or ())]
            buys = [f for f in fl if f[1]]
            if buys:
                out["buys_30s"] = len(buys)
                out["buyers_30s_unique"] = len({f[3] for f in buys})
            rec = bars[-2:]
            if rec:
                hi_ = max(b[2] for b in rec)
                lo_ = min(b[3] for b in rec)
                px_ = float(rec[-1][4] or 0)   # the bars' own units (stream bars are not always USD; PUMPCAT logged 100.02)
                if hi_ > lo_ > 0 and px_ > 0:
                    out["range2m_pos"] = round((px_ - lo_) / (hi_ - lo_), 2)   # 1 = top of the last 2 min, 0 = bottom
                    out["range2m_pct"] = round((hi_ / lo_ - 1) * 100, 1)
        except Exception:
            pass
    b = bw or {}
    n10 = b.get("buyers_10m") or 0
    if n10:
        for k_src, k in (("fresh_wallets", "fresh"), ("flagged_wallets", "flagged"), ("smart_wallets", "smart")):
            if b.get(k_src) is not None:
                out[k + "_share"] = round(float(b.get(k_src) or 0) / n10, 2)
    texts = list((xs or {}).get("texts") or [])
    if texts:
        out["x_recap_late"] = sum(1 for t in texts if X_RECAP.search(str(t)))
    return out


def buyer_wallets(desk, mint, now=None, win_s=600):
    """WHO IS BUYING (Jack Dec 10 6:59 PM CT: "...if it has a good floor and the wallets that are buying look good, then
    it's more than likely a good buy"). Distinct buyers of this coin in the last 10 min, scored from the smart-money ledger:
    proven wallets (our tracked smart list), wallets with a track record and their hit rate, flagged wallets (bot, bundle,
    wash or dev history) and fresh wallets we have never scored. {} when the stream lacks the coin."""
    sm = getattr(desk, "smart", None)
    led = getattr(sm, "led", None)
    if led is None or not mint:
        return {}
    now = now or time.time()
    try:
        with (getattr(sm, "lock", None) or threading.RLock()):
            st = led.mints.get(mint)
            if not st:
                return {}
            bw = {}
            for ts, buy, sol, w in list(st.get("flow") or ()):
                if buy and ts >= now - win_s:
                    bw[w] = bw.get(w, 0.0) + float(sol or 0)
            smart = flagged = known = fresh = 0
            hit_sum = 0.0
            smart_sol = 0.0
            for w, sol in bw.items():
                ws = led.wallets.get(w)
                if w in led.tracked:
                    smart += 1
                    smart_sol += sol
                if ws is None:
                    fresh += 1
                    continue
                if led.flagged(ws):
                    flagged += 1
                elif ws.get("n", 0) >= 3:
                    known += 1
                    hit_sum += (ws["hits"] + 1) / (ws["n"] + 3)
    except Exception:
        return {}
    n = len(bw)
    if not n:
        return {"buyers_10m": 0}
    return {"buyers_10m": n, "smart_wallets": smart, "smart_sol": round(smart_sol, 2),
            "track_record_wallets": known, "their_avg_hit_rate": round(hit_sum / known, 2) if known else None,
            "flagged_wallets": flagged, "flagged_pct": round(100 * flagged / n), "fresh_wallets": fresh,
            "biggest_buy_sol": round(max(bw.values()), 2)}


def tape_view(desk, mint, now=None):
    """Live on-chain tape for the AI (Grok #8, Dec 9 16:41Z): distinct buyers / sellers and SOL in the last 30 s and 5 min,
    new buyers arriving (last 10 min vs the 10 before), and the dev wallet's buys vs sells. {} when the stream lacks the coin."""
    sm = getattr(desk, "smart", None)
    led = getattr(sm, "led", None)
    if led is None or not mint:
        return {}
    now = now or time.time()
    lock = getattr(sm, "lock", None)
    try:
        with (lock if lock is not None else threading.RLock()):
            st = led.mints.get(mint)
            if not st:
                return {"live": False}
            flow = list(st.get("flow") or ())
            dev = st.get("dev")
            dp = dict(led.pos.get((dev, mint)) or {}) if dev else {}
            last = st.get("last") or 0
            pool_sol = st.get("liq_sol")
    except Exception:
        return {}
    out = {"live": True, "last_trade_s_ago": round(now - last, 1), "trades_seen": len(flow)}
    if pool_sol is not None:
        out["pool_sol"] = round(float(pool_sol), 2)   # curve: real SOL in the bonding curve (bonds at ~85 SOL)
    for lab, win in (("30s", 30), ("5m", 300)):
        b = s_ = 0.0
        bw, sw = set(), set()
        for ts, buy, sol, w in flow:
            if ts >= now - win:
                if buy:
                    b += sol
                    bw.add(w)
                else:
                    s_ += sol
                    sw.add(w)
        out[lab] = {"buyers": len(bw), "sellers": len(sw), "sol_bought": round(b, 2), "sol_sold": round(s_, 2)}
    seen, new10, prev10 = set(), 0, 0
    for ts, buy, sol, w in sorted(flow, key=lambda x: x[0]):
        if buy and w not in seen:
            seen.add(w)
            if ts >= now - 600:
                new10 += 1
            elif ts >= now - 1200:
                prev10 += 1
    out["new_buyers_10m"], out["new_buyers_prev_10m"] = new10, prev10
    if flow and now - flow[0][0] < 1200:
        out["note"] = f"stream only saw the last {round((now - flow[0][0]) / 60, 1)} min of trades"
    if dev:
        if dp:
            out["dev"] = {"bought_sol": round(dp.get("bs", 0.0), 2), "sold_sol": round(dp.get("ss", 0.0), 2)}
            ls = dp.get("last_sell")
            if dp.get("bt") and ls:
                # DEV EXIT SURVIVOR (Jack Dec 10 3:04 PM CT, Eisenkot: blocked at ~$5k for "dev sold more than bought", then
                # +1,000% in 30 min): how much of the dev's bag is gone, and what the crowd did AFTER the dev's last sell.
                ab = asl = 0.0
                aw = set()
                for ts, buy, sol, w in flow:
                    if ts > ls and w != dev:
                        if buy:
                            ab += sol
                            aw.add(w)
                        else:
                            asl += sol
                out["dev"].update({"sold_tok_frac": round(min(1.0, dp.get("st", 0.0) / dp["bt"]), 3),
                                   "since_last_sell_s": round(now - ls, 1),
                                   "after": {"buyers": len(aw), "sol_bought": round(ab, 2), "sol_sold": round(asl, 2)}})
        elif st.get("create"):
            out["dev"] = "no dev buy seen"
    return out


def chart_words(cs):
    """Last ~15 one-minute candles in plain words for the AI (ROADMAP call channel #1, Dec 9: it kept buying vertical candles
    because it only saw % numbers). cs = [[ts, o, h, l, c, v], ...] oldest first."""
    cs = [c for c in (cs or []) if c and c[4] > 0][-15:]
    if len(cs) < 4:
        return None
    hi = max(c[2] for c in cs)
    lo = min(c[3] for c in cs)
    last = cs[-1][4]
    first = cs[0][1] or cs[0][4]
    hi_i = max(range(len(cs)), key=lambda i: cs[i][2])
    move = lambda a, b: (b / a - 1) * 100 if a else 0.0
    last3 = move(cs[-4][4], last)
    words = [f"{len(cs)} min: {move(first, last):+.0f}% overall, now {move(hi, last):+.0f}% from the high and "
             f"{move(lo, last):+.0f}% above the low"]
    if last3 >= 25:
        words.append(f"VERTICAL: {last3:+.0f}% in the last 3 minutes (buying here is chasing)")
    elif hi_i >= len(cs) - 2 and move(hi, last) > -5:
        words.append("sitting at the top of the move")
    lows = [c[3] for c in cs[hi_i:]] if hi_i < len(cs) - 3 else []
    if lows and len(lows) >= 4:
        after = lows[1:]
        floor = min(after)
        fi = after.index(floor)
        rest = after[fi:]
        if len(rest) >= 3 and all(rest[i] >= rest[i - 1] * 0.995 for i in range(1, len(rest))) and last > floor:
            words.append(f"pulled back {move(hi, floor):+.0f}% from the high, then higher lows for {len(rest) - 1} min (a floor is forming)")
        elif last <= floor * 1.01:
            words.append("still making new lows after the high (no floor yet)")
    reds = sum(1 for c in cs[-5:] if c[4] < c[1])
    words.append(f"last 5 candles: {5 - reds} green, {reds} red")
    v = [c[5] for c in cs]
    if len(v) >= 8 and sum(v[:len(v) // 2]) > 0:
        ratio = sum(v[len(v) // 2:]) / sum(v[:len(v) // 2])
        words.append("volume rising" if ratio > 1.3 else ("volume fading" if ratio < 0.7 else "volume steady"))
    return "; ".join(words)


def other_curve(tok, rb=None):
    """A Solana coin from another launchpad (mint not ...pump) that is still on its bonding curve."""
    rb = rb or {}
    m = str(tok.get("mint") or "")
    return (bool(rb.get("other_curves", True)) and str(tok.get("chain") or "solana").lower() == "solana" and bool(m)
            and not m.endswith("pump") and tok.get("stage") == "bonding_curve")


def spoof_risk(tok, rb=None):
    """MARKET CAP FAR ABOVE THE POOL (Grok #8 13:39Z Dec 12: NBR pumpswap pools at 147-720x their liquidity). A graduated
    pool whose market cap is spoof_mc_liq (100x) or more its liquidity is a RISK tag, not proof of a fake pool (ChatGPT
    14:24Z: a 100x constant-product pool still sells $20 at ~0.4% impact; Grok 14:25Z: AU79 at 113x sold +10.5%). The buy
    fills at the smallest stake with src.spoof_risk = the ratio, graded on its own. Returns the ratio or None."""
    rb = rb or {}
    try:
        liq, mc, x = tok.get("liq_usd"), tok.get("mcap"), float(rb.get("spoof_mc_liq", 100))
        if tok.get("stage") == "graduated" and liq and mc and x > 0 and float(liq) > 0 and float(mc) / float(liq) >= x:
            return round(float(mc) / float(liq))
    except (TypeError, ValueError):
        pass
    return None


def launch_block(tok, rb=None):
    """PUMP.FUN LAUNCHES ONLY (Jack Dec 10 8:00 AM CT, ATT: "Don't be buying those pump swap coins ... where they can mess
    with the liquidity. If something's launched on Pump Fun, they can't mess the liquidity"). Hard rug rule, not a judgment:
      - a Solana coin whose mint isn't a pump.fun mint (…pump): launched on another pad/pool where the LP can be pulled
      - a coin our feed saw MIGRATE but still priced off its bonding curve: the curve is finished, that price is dead
        (ATT 7:58 AM CT: bought at a '$6.5k' curve price after migration; DexScreener showed $46 mcap, no liquidity)
      - a graduated pool with almost no liquidity (under rug_screen.min_pool_usd, default $1,000)
    Returns the reason to block, or None."""
    rb = rb or {}
    if not rb.get("pump_only", True):
        return None
    m = str(tok.get("mint") or "")
    chain = str(tok.get("chain") or "solana").lower()
    if other_curve(tok, rb):
        # OTHER LAUNCHPAD CURVES (Jack Dec 10 6:41 PM CT, tapped "Yes, curve coins at smallest size"): a coin still on
        # another launchpad's bonding curve has no LP to pull. 85 such calls Dec 10: 31% ran +50% (pump.fun 22%), 51%
        # ended -50% or worse (pump.fun 40%); JOHNNY/PIXIE/bob/RI were blocked here. The live-tape rug screen still runs;
        # the AI gets an OTHER LAUNCHPAD note and the buy fills at the smallest size. Graduated non-pump pools stay blocked.
        pass
    elif chain == "solana" and m and not m.endswith("pump"):
        return "not a pump.fun launch (LP can be pulled on other pads/pools)"
    # Grok #8 14:06Z: a '...pump' mint is a vanity grind anyone can make, so check the pool too: pump.fun curve or
    # PumpSwap (where pump.fun graduates with the LP burned). Unknown dex passes (the mint check already ran).
    # Grok #8 14:09Z: test ORIGIN, not the best pool: a real pump.fun graduate often has a bigger Meteora/Raydium pool added
    # later. Block only when none of the mint's pairs is on the pump.fun curve or PumpSwap (origin_evidence). Tokens built
    # without an origin list (tests, other sources) fall back to the best pool's dex.
    org = tok.get("origin")
    if other_curve(tok, rb):
        pass
    elif chain == "solana" and isinstance(org, list):
        if not any(str(e).startswith(("dexId=pumpfun", "dexId=pumpswap")) for e in org):
            return "no pump.fun curve or PumpSwap pool (vanity mint on another pool: LP can be pulled)"
    else:
        dex = str(tok.get("dex") or "").lower()
        if chain == "solana" and dex and dex not in set(rb.get("pump_dex", ("pumpfun", "pumpswap"))):
            return f"pool is on {dex}, not pump.fun/PumpSwap (LP can be pulled)"
    found = str((tok.get("_src") or {}).get("found_by") or "")
    if "migration" in found and tok.get("stage") == "bonding_curve":
        return "migrated coin priced off its finished bonding curve (dead price)"
    try:
        liq = tok.get("liq_usd")
        if tok.get("stage") == "graduated" and liq is not None and float(liq) < float(rb.get("min_pool_usd", 1000)):
            return f"pool has almost no liquidity (${float(liq):,.0f})"
    except (TypeError, ValueError):
        pass
    return None


def px_bars(desk, mint):
    """The stream's last few 1-minute bars for a coin: [[minute, open, high, low, close], ...] oldest first."""
    sm = getattr(desk, "smart", None)
    led = getattr(sm, "led", None)
    if led is None or not mint:
        return []
    try:
        with (getattr(sm, "lock", None) or threading.RLock()):
            return [list(b) for b in ((led.mints.get(mint) or {}).get("bars") or ())]
    except Exception:
        return []


def fill_premium_bar_age(bars, now):
    """Seconds since the last FULLY closed 1-min stream bar ended, or None (a quiet coin skips minutes with no trades)."""
    try:
        done = [b for b in (bars or []) if (int(b[0]) + 1) * 60 <= now]
        return round(now - (int(done[-1][0]) + 1) * 60) if done else None
    except (TypeError, ValueError, IndexError):
        return None


def fill_premium_pct(bars, px_usd, sol_usd, now):
    """% the buy price sits over the close of the last FULLY closed 1-min stream bar (bar minute + 1 <= now), or None.
    Bars are in SOL; a ratio outside 0.2-4x is a unit/feed mismatch, not a premium (None)."""
    try:
        done = [b for b in (bars or []) if (int(b[0]) + 1) * 60 <= now]
        if not done or not px_usd or not sol_usd:
            return None
        ref = float(done[-1][4]) * float(sol_usd)
        if ref <= 0:
            return None
        r = float(px_usd) / ref
        return round((r - 1) * 100, 1) if 0.2 <= r <= 4.0 else None
    except (TypeError, ValueError, IndexError):
        return None


def spike_recent(bars, now, pct=15.0, within_min=2):
    """SPIKE AT THE BUY (Grok #8 20:29Z, 429 AI entries since Dec 9): a 1-min close >= +15% over the prior close in the
    last 2 minutes (the live minute counts). Returns the spike % or None."""
    nm = int(now // 60)
    best = None
    for i in range(1, len(bars)):
        if bars[i][0] >= nm - within_min and bars[i - 1][4] > 0 and bars[i][4] >= bars[i - 1][4] * (1 + pct / 100.0):
            best = max(best or 0.0, round((bars[i][4] / bars[i - 1][4] - 1) * 100, 1))
    return best


def calm_step(w, bars, now, up_max_pct=8.0):
    """Walks the completed 1-min bars into the wait record (local high, red candle since it) and says whether the CALM
    BASE is in: last close <= +8% over the prior close, its low >= the prior low (higher low), a red candle since the
    local high, and still under that high (Grok #8 20:29Z, Claude's rule)."""
    done = [b for b in bars if b[0] < int(now // 60)]
    for b in done:
        if b[0] < w["since_min"] or b[0] <= w.get("seen_min", -1):
            continue
        w["seen_min"] = b[0]
        if b[2] > w["hi"]:
            w["hi"], w["red"] = b[2], b[4] < b[1]
        elif b[4] < b[1]:
            w["red"] = True
    if len(done) < 2 or done[-1][0] < w["since_min"]:
        return False
    b, pb = done[-1], done[-2]
    return bool(b[4] <= pb[4] * (1 + up_max_pct / 100.0) and b[3] >= pb[3] and w.get("red") and b[4] < w["hi"])


def rug_block(tv, soft=None, rb=None):
    """RUG SCREEN before any AI buy (Jack Dec 9 5:16 PM CT: "we cannot buy rugs and get rugged"). Dec 9 AI trades: 7 of 54
    closed at -40% or worse = -$68.31 of the day's -$133.14. From the live tape at the buy, all with zero winners:
      dev bought 10+ SOL (dev owns the supply): GI, HIVE, Bridge, Every - 4 trades, -$34.79, 3 rugs
      dev sold more than they bought (dev exiting): GI, QLOCK, QEYS, TOGI - 4 trades, -$22.59, 2 rugs
      many small buyers but 1.5x more SOL sold (a few wallets unloading into them): Every -80%
      copycat flag: Every.
    Returns the reason to block, or None. Missing tape blocks nothing."""
    rb = {**{"dev_bag_sol": 10.0, "dump_ratio": 1.5, "need_tape": True}, **(rb or {})}
    for f in soft or []:
        if "copycat" in str(f).lower():
            return "copycat flag"
    if not isinstance(tv, dict) or not tv or (tv.get("live") is False and not tv.get("stale")):
        # BLIND BUYS (Jack Dec 9 8:14 PM CT "NO MORE RUGS!!!"): coins the pump.fun stream never sees (other launchpads,
        # Raydium/Meteora pools) reach the AI with no tape, so this screen had nothing to check. Dec 9: non-pump mints were
        # 23 trades, -$64.20, 6 rugs at -30% or worse (Crack -50, BALLS -55, QEPE -52, Every -80, STRKFUN -53, Patchup -53),
        # vs 8 of 66 on pump.fun mints. No dev or seller view = no buy. A stream that is only lagging still passes.
        return "no live tape: can't see the dev or who is selling (rug risk)" if rb.get("need_tape") else None
    dv = tv.get("dev") if isinstance(tv.get("dev"), dict) else {}
    b, sd = float(dv.get("bought_sol") or 0), float(dv.get("sold_sol") or 0)
    if sd > 0.05 and sd > b:
        aft = dv.get("after") if isinstance(dv.get("after"), dict) else {}
        if (rb.get("dev_exit_ok", True) and float(dv.get("sold_tok_frac") or 0) >= float(rb.get("dev_exit_frac", 0.95))
                and float(dv.get("since_last_sell_s") or 0) >= float(rb.get("dev_exit_wait_s", 180))
                and int(aft.get("buyers") or 0) >= int(rb.get("dev_exit_buyers", 15))
                and float(aft.get("sol_bought") or 0) > float(aft.get("sol_sold") or 0)):
            # Dev is out (no bag left to dump) and the crowd kept buying after: not a rug in progress. The AI decides.
            tv["dev_exit_survivor"] = True
        # DEV SOLD IS A WEIGHT, NOT A GATE (Jack Dec 10 3:06-3:08 PM CT, Eisenkot: "why do you care about the dev stuff",
        # "remember dynamic and nuanced"). The AI gets it as a risk next to story, flow and chart; only rug mechanics block.
        tv["dev_sold_warn"] = f"dev sold more than they bought ({sd:.2f} vs {b:.2f} SOL)"
    if b >= float(rb["dev_bag_sol"]) and not tv.get("dev_exit_survivor"):
        return f"dev bought {b:.1f} SOL (dev holds a big bag)"
    f5 = tv.get("5m") if isinstance(tv.get("5m"), dict) else {}
    nb, ns = f5.get("buyers") or 0, f5.get("sellers") or 0
    sb, ss = float(f5.get("sol_bought") or 0), float(f5.get("sol_sold") or 0)
    if nb >= 2 * max(ns, 1) and ss >= 1 and ss >= float(rb["dump_ratio"]) * max(sb, 0.01):
        return f"{nb} buyers vs {ns} sellers but {ss:.1f} SOL sold vs {sb:.1f} bought (a few wallets unloading)"
    return None


def _position_word(pct, high):
    """Plain words for the judge (Grok #8 10:55Z: Koji/DFC trims said 'up 13.1%' / 'up 3.4%' while pnl_pct was negative)."""
    try:
        pct, high = float(pct), float(high or 0)
    except (TypeError, ValueError):
        return None
    if pct >= 0:
        return f"UP {pct:.1f}% (winning)"
    return f"DOWN {abs(pct):.1f}% (losing{', never green' if high <= 0.5 else ''})"


def _sign_mismatch(reason, pct):
    """True when a judge reason says 'up' about the position while pnl_pct is negative, or 'down' while positive."""
    import re
    r = (reason or "").lower()
    mt = re.search(r"\b(?:position|it|trade|we are|we're|is)\s+(?:is\s+)?(?:now\s+)?(?:only\s+)?(up|down)\s+(?:only\s+)?\d", r)
    if not mt:
        return False
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        return False
    return (mt.group(1) == "up" and pct < -0.5) or (mt.group(1) == "down" and pct > 0.5)


def _dev_net(tape):
    d = (tape or {}).get("dev")
    if isinstance(d, dict):
        return round((d.get("bought_sol") or 0) - (d.get("sold_sol") or 0), 3)
    return None


def frac_take(act):
    """True for a green take into strength (first take / fading push), which fills at once instead of waiting on the judge."""
    return act[0].startswith("first green") or act[0].startswith("push fading")


class AITrader:
    def __init__(self, desk, cfg):
        self.desk, self.cfg = desk, conf(cfg)
        self.db = getattr(desk, "db", None)
        self.lock = threading.RLock()
        self.q = queue.Queue(maxsize=self.cfg["queue_max"])
        self.thread, self.client = None, None
        self.asked = {}           # mint -> last time the AI was asked to buy it
        self.first_liq = {}       # mint -> (first time considered, pool USD then): pool trend for the AI
        self.call_log = []        # calls waiting for their 30-min grade (Grok #8 19:23Z)
        self.why_not = {}         # AI_STATUS: why consider() returned without asking the AI (Dec 9 2:13 PM CT freeze)
        self._status_t = 0.0
        self.pipe = {}            # PIPE_CHECK: coins in/out at each stage call -> watch -> AI -> buy -> exit (Jack 10:19 AM CT)
        self._pipe_t = time.time()
        self._pipe_alert_t = {}
        self._cov_t = time.time()
        self.cov_day = {"day": None, "runners": 0, "early": 0, "late": 0, "never": 0}
        self._open_fail = None
        self.spike_wait = {}      # mint -> AI BUY held after a +15% 1-min spike, bought at the first calm base (30 min max)
        self._mm_check = []       # price-mismatch skips re-checked 60 s later: quote caught up (missed) or live fell (dodged)
        self.exit_log = []        # AI sells waiting for their 30-min after-exit price (did the sell help?)
        self.entry_log = []       # AI buys waiting for their 1/5/15/30-min price after the fill (entry edge, desk/reconcile.py)
        self.entry_paths = []     # finished AI_ENTRY_PATH rows (last 500) for /api/reconcile
        self._recon_t = 0.0
        self.x_reads = {"day": None, "n": 0}
        self.skipped_vertical = {}   # mint -> (time, price) when skipped as too vertical (re-offer on a pullback)
        self.fresh_seen = set()      # mints the fresh lane has already looked at (first sighting only)
        self.fresh_x = {"day": None, "n": 0}
        self.junk = {}                           # mint -> time the AI rated it junk (value < watch_pass_min)
        self.watch_x = {"day": None, "n": 0}     # X re-reads of watched passes (own sub-cap, Grok #8 15:24Z)
        self.learn_todo = []      # lesson / playbook jobs run before new candidates
        self.state = self._load("aitrader_state") or {}
        if not self.state.get("cash") and not self.state.get("open"):
            self.state = {"start": self.cfg["start_usd"], "cash": self.cfg["start_usd"], "open": {}, "closed": [],
                          "since": clock.iso()}
        self.state.setdefault("open", {})
        self._void_fake_closes()
        self.state.setdefault("closed", [])
        self.state.setdefault("watch", {})   # WATCHLIST: mint -> what the AI is waiting for (Jack Dec 9 5:09 PM CT)
        # held spike buys survive deploys (Grok #8 20:36Z: about one restart an hour silently dropped them)
        mw_ = float((self.cfg.get("spike_wait") or {}).get("max_wait_s", 1800))
        for m_, w_ in dict(self.state.get("spike_wait") or {}).items():
            if isinstance(w_, dict) and time.time() - float(w_.get("since") or 0) <= mw_ + 600 and w_.get("tok"):
                self.spike_wait[m_] = w_
        if self.spike_wait:
            log.info("AI_SPIKE_WAIT_RESUME %s", json.dumps({"n": len(self.spike_wait), "mints": list(self.spike_wait)[:10]}))
        self.spend = self._load("aitrader_spend") or {}
        xc = self.state.get("x_counts") or {}
        for k_, attr in (("x", "x_reads"), ("fresh", "fresh_x"), ("watch", "watch_x")):
            if isinstance(xc.get(k_), dict) and xc[k_].get("day"):
                setattr(self, attr, dict(xc[k_]))
        # call/exit grade queues survive deploys (Jack Dec 9 2:02 PM CT "we need proof now": each deploy used to wipe them)
        _q = self._load("aitrader_gradeq")
        self.call_log = list(_q.get("calls") or [])[-3000:]
        self.exit_log = list(_q.get("exits") or [])[-500:]
        self.entry_log = list(_q.get("entries") or [])[-300:]
        self.entry_paths = list(_q.get("entry_paths") or [])[-500:]
        self._gq_saved = 0.0
        # CALL FOLLOW-UP (Jack Dec 10 9:04 AM CT "are we following these coins that the callbot's sending?"): every call is
        # followed 2 h, bought or not, with the gate/AI answer that held it back -> CALL_FOLLOW verdicts (desk/callfollow.py)
        from . import callfollow
        self._tl = threading.local()
        self.follow = callfollow.CallFollow(self.db)
        lg = logging.getLogger("desk.aitrader")
        for h in [h for h in lg.handlers if isinstance(h, callfollow.EventTap)]:
            lg.removeHandler(h)
        lg.addHandler(callfollow.EventTap(self.follow))
        try:
            self._seed_label_backfill()
        except Exception:
            log.exception("label backfill seed failed")

    BACKFILL_REV = 6

    def _seed_label_backfill(self, path=None, fill_path=None):
        """Grok #8 02:10Z Dec 12: first-passage labels (+20 before -35 in 30 min, Gecko 1-min) for our 438 buys Dec 9-11,
        seeded as kind=BUY_BACKFILL. Features come from our own closed rows (joined on id). Kept apart from decision-time
        labels: lookalikes shows them as a separate 'our past buys' line."""
        import csv
        # IMPORT CONTRACT (ChatGPT #8 03:27Z/04:31Z, Grok 03:30-04:53Z): CSV labels are authoritative; our exit and rug flag
        # are never label inputs. rev 6 = causal anchors only: rev5_closedbar (px0 = last FULLY closed 1-min bar, events only
        # from full bars inside the window, partial head/tail bars -> unknown, neither needs no gap > 5 min; 176/71/123/68),
        # overlaid by the fill-anchored labels (px0 = our entry_px) where the close row has one (196 rows, Dec 10+). A fill
        # more than 50% off the closed bar is a bad quote (att +10664%) -> unknown. Older seeds are replaced once.
        if any(r.get("kind") == "BUY_BACKFILL" and r.get("rev") == self.BACKFILL_REV for r in self.follow.labels):
            return 0
        dd = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "data")
        if path is None:
            path = os.path.join(dd, "label_backfill_438_rev5_closedbar.csv")
            fill_path = fill_path or os.path.join(dd, "label_backfill_rev6_fill.csv")
        if not os.path.exists(path):
            return 0
        old_ = [r for r in self.follow.labels if r.get("kind") == "BUY_BACKFILL"]
        for r in old_:
            self.follow.labels.remove(r)
        fill = {}
        if fill_path and os.path.exists(fill_path):
            with open(fill_path, newline="") as fh:
                for row in csv.DictReader(fh):
                    try:
                        off = abs(float(row.get("off_vs_closedbar_pct") or 0))
                    except ValueError:
                        off = 999.0
                    fill[row.get("id")] = "unknown" if off > 50 else row.get("label")
        by_id = {r.get("id"): r for r in (self.state.get("closed") or [])}
        n = 0
        skipped = {"no_row": 0, "unknown": 0}
        used_fill = 0
        with open(path, newline="") as fh:
            for row in csv.DictReader(fh):
                rid = row.get("id")
                lab = row.get("label")
                if rid in fill:
                    lab, used_fill = fill[rid], used_fill + 1
                if lab not in ("take", "floor", "neither"):
                    skipped["unknown"] += 1
                    continue
                c = by_id.get(rid)
                if not c:
                    skipped["no_row"] += 1
                    continue
                t30 = ((c.get("tape0") or {}).get("30s") or {})
                try:
                    t = clock.parse(row["entry_utc"]).timestamp() if row.get("entry_utc") else float(str(rid).rsplit("-", 1)[1])
                except Exception:
                    t = 0.0
                self.follow.labels.appendleft({"mint": c.get("mint"), "symbol": c.get("symbol"), "t": t, "kind": "BUY_BACKFILL",
                                               "rev": self.BACKFILL_REV, "anchor": "fill" if rid in fill else "closed_bar",
                                               "label": lab, "feats": self._look_feats(c.get("pair_age_min"), c.get("stage"),
                                                                                       c.get("mcap0"), c.get("chg5_0"),
                                                                                       t30.get("sol_bought"), t30.get("sol_sold"))})
                n += 1
        log.info("LABEL_BACKFILL %s", json.dumps({"seeded": n, "rev": self.BACKFILL_REV, "fill_rows": used_fill,
                                                  "removed_old": len(old_), "skipped": skipped}))
        return n

    # ---------------------------------------------------------------- persistence / spend
    def _load(self, k):
        try:
            return dict(self.db.get_meta(k) or {}) if self.db is not None else {}
        except Exception:
            return {}

    def _save(self):
        try:
            # X read counters survive deploys (Grok #8 15:26Z: 9 merges in 21 min made the daily caps per-deploy caps)
            self.state["x_counts"] = {"x": dict(self.x_reads), "fresh": dict(self.fresh_x), "watch": dict(self.watch_x)}
            self.state["spike_wait"] = json.loads(json.dumps(getattr(self, "spike_wait", {}) or {}, default=str))
            if self.db is not None:
                self.db.set_meta("aitrader_state", self.state)
        except Exception:
            log.exception("aitrader save failed")

    def ready(self):
        return self.cfg["enabled"] and bool(os.environ.get("ANTHROPIC_API_KEY"))

    def over_cap(self):
        s = self.spend if self.spend.get("month") == time.strftime("%Y-%m", time.gmtime()) else {}
        day = s.get("day_usd", 0.0) if s.get("day") == time.strftime("%Y-%m-%d", time.gmtime()) else 0.0
        return float(s.get("usd", 0.0)) >= self.cfg["monthly_usd"] or float(day) >= self.cfg["daily_usd"]

    def watch_spike(self, tok, src=None):
        """SPIKE -> WATCHLIST (Jack Dec 9 6:45 PM CT "missing tons of opportunities"): a call held back because 5m is
        already +20% goes on the watchlist with no AI call; watch_tick offers it again on the first cooled push or bounce
        (rug screen still runs before any buy). Returns True when added."""
        m_ = tok.get("mint")
        if not m_ or not tok.get("price_usd") or not self.ready():
            return False
        try:
            self.follow.called(tok, src)
            self.follow.fate(m_, "spike_watch")
        except Exception:
            log.exception("call follow intake failed")
        with self.lock:
            if m_ in self.state["watch"] or m_ in self.state["open"] or len(self.state["watch"]) >= int(self.cfg["watch_max"]):
                return False
            self.state["watch"][m_] = {"symbol": tok.get("symbol"), "t0": time.time(), "px0": tok["price_usd"],
                                       "liq0": tok.get("liq_usd"), "looks": 0, "last_look": 0.0, "hi": 0.0, "lo": 0.0,
                                       "age0": float(tok.get("pair_age_min") or 0),
                                       "watch_for": f"spiked {float(tok.get('chg_5m') or 0):+.0f}% in 5m: buy the first cooled push or bounce, not the top",
                                       "src": {k: v for k, v in (src or {}).items() if k != "score_parts"}}
        log.info("AI_WATCH %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "look": 0, "spike": tok.get("chg_5m"),
                                             "watch_for": "first cooled push or bounce after the spike"}))
        return True

    def _watch_pass(self, tok, out, how):
        """A PASS IS NOT FINAL (Jack Dec 10 9:14 AM CT: "why aren't you constantly monitoring every call, every coin that's
        remotely good ... you got to monitor the momentum and catch this"). A coin the AI skipped or rated short of a buy
        (value >= watch_pass_min) goes on the watchlist; code re-reads it every scan for free (watch_trigger: money coming
        in, buying speeding up, momentum starting, bounce off the low) and asks the AI again only when that shows up."""
        try:
            v = int(out.get("value")) if out.get("value") is not None else None
        except (TypeError, ValueError):
            v = None
        if v is None or v < int(self.cfg.get("watch_pass_min", 30)):
            return False
        m_ = tok.get("mint")
        if not m_ or not tok.get("price_usd"):
            return False
        with self.lock:
            if m_ in self.state["watch"] or m_ in self.state["open"] or len(self.state["watch"]) >= int(self.cfg["watch_max"]):
                return False
            self.state["watch"][m_] = {"symbol": tok.get("symbol"), "t0": time.time(), "px0": tok["price_usd"],
                                       "liq0": tok.get("liq_usd"), "looks": 0, "last_look": time.time(), "hi": 0.0, "lo": 0.0,
                                       "age0": float(tok.get("pair_age_min") or 0), "pass": how, "value0": v,
                                       "x_authors0": (int((tok.get("_x0") or {}).get("authors") or 0) if tok.get("_x0") else None),
                                       "news0": list(((tok.get("_x0") or {}).get("news_domains")) or []), "x_ck": time.time(),
                                       "watch_for": str(out.get("watch_for") or out.get("setup") or
                                                        "momentum turning: a floor holding with buyers and 5m money coming in")[:160],
                                       "why": str(out.get("reason") or "")[:200],
                                       "eflags": list(tok.get("_eflags") or []),
                                       "src": {k: v_ for k, v_ in (tok.get("_src") or {}).items() if k != "score_parts"}}
        log.info("AI_WATCH %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "look": 0, "pass": how, "value": v,
                                             "watch_for": self.state["watch"][m_]["watch_for"]}))
        return True

    def pace_ahead(self):
        """True when today's AI spend is ahead of an even pace through the UTC day (+10% slack): extra 'awake' calls wait,
        so the daily cap is never hit and the core calls keep flowing all day."""
        s = self.spend if self.spend.get("day") == time.strftime("%Y-%m-%d", time.gmtime()) else {}
        g = time.gmtime()
        frac = (g.tm_hour * 60 + g.tm_min + 60) / 1440.0
        return float(s.get("day_usd", 0.0)) > self.cfg["daily_usd"] * min(1.0, frac + 0.1)

    def _book_spend(self, usage):
        usd = (usage.input_tokens * self.cfg["in_usd_per_m"] + usage.output_tokens * self.cfg["out_usd_per_m"]) / 1e6
        m, d = time.strftime("%Y-%m", time.gmtime()), time.strftime("%Y-%m-%d", time.gmtime())
        if self.spend.get("month") != m:
            self.spend = {"month": m, "usd": 0.0, "calls": 0}
        if self.spend.get("day") != d:
            self.spend.update(day=d, day_usd=0.0, day_calls=0)
        self.spend["usd"] = round(self.spend.get("usd", 0.0) + usd, 5)
        self.spend["day_usd"] = round(self.spend.get("day_usd", 0.0) + usd, 5)
        self.spend["day_calls"] = self.spend.get("day_calls", 0) + 1
        self.spend["calls"] = self.spend.get("calls", 0) + 1
        try:
            self.db.set_meta("aitrader_spend", dict(self.spend))
        except Exception:
            pass

    def _final_spend_ok(self):
        fc = self.cfg.get("final_check") or {}
        s = self.spend.get("final") or {}
        m, d = time.strftime("%Y-%m", time.gmtime()), time.strftime("%Y-%m-%d", time.gmtime())
        day = float(s.get("day_usd", 0.0)) if s.get("day") == d else 0.0
        mon = float(s.get("usd", 0.0)) if s.get("month") == m else 0.0
        return day < float(fc.get("daily_usd", 2.5)) and mon < float(fc.get("monthly_usd", 75.0))

    def _final_call(self, content, schema):
        """FINAL CHECK ON A STRONGER MODEL (Jack Dec 11 6:37 PM CT "Yes": Sonnet 5.5 on the final buy decisions only,
        ~+$2/day). Its own budget (final_check.daily_usd/monthly_usd), booked apart from Haiku's so it never eats the
        look budget."""
        fc = self.cfg.get("final_check") or {}
        if self.client is None:
            import anthropic
            self.client = anthropic.Anthropic(timeout=30.0, max_retries=1)
        r = self.client.messages.create(
            model=fc.get("model", "claude-sonnet-5-5"), max_tokens=int(fc.get("max_tokens", 6000)), system=self.system_text(),
            output_config={"effort": fc.get("effort", "low"), "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": content}])
        usd = (r.usage.input_tokens * float(fc.get("in_usd_per_m", 2.0)) + r.usage.output_tokens * float(fc.get("out_usd_per_m", 10.0))) / 1e6
        m, d = time.strftime("%Y-%m", time.gmtime()), time.strftime("%Y-%m-%d", time.gmtime())
        s = self.spend.setdefault("final", {})
        if s.get("month") != m:
            s.update(month=m, usd=0.0, calls=0)
        if s.get("day") != d:
            s.update(day=d, day_usd=0.0, day_calls=0)
        s["usd"] = round(float(s.get("usd", 0.0)) + usd, 5)
        s["day_usd"] = round(float(s.get("day_usd", 0.0)) + usd, 5)
        s["calls"] = int(s.get("calls", 0)) + 1
        s["day_calls"] = int(s.get("day_calls", 0)) + 1
        try:
            self.db.set_meta("aitrader_spend", dict(self.spend))
        except Exception:
            pass
        if r.stop_reason == "refusal":
            return None
        text = next((b.text for b in r.content if b.type == "text"), "")
        return json.loads(text)

    def _call(self, content, schema):
        if self.client is None:
            import anthropic
            self.client = anthropic.Anthropic(timeout=30.0, max_retries=1)
        r = self.client.messages.create(
            model=self.cfg["model"], max_tokens=self.cfg["max_tokens"], system=self.system_text(),
            output_config={"effort": self.cfg["effort"], "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": content}])
        self._book_spend(r.usage)
        if r.stop_reason == "refusal":
            return None
        text = next((b.text for b in r.content if b.type == "text"), "")
        return json.loads(text)

    # ---------------------------------------------------------------- worker
    def _start(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, name="aitrader", daemon=True)
            self.thread.start()

    def _run(self):
        while True:
            job = None
            with self.lock:
                if self.learn_todo:
                    job = self.learn_todo.pop(0)
            if job is None:
                try:
                    job = self.q.get(timeout=60)
                except queue.Empty:
                    return
            try:
                if job[0] == "entry":
                    self._entry(*job[1:])
                elif job[0] == "lesson":
                    self._lesson(*job[1:])
                elif job[0] == "playbook":
                    self._playbook()
                else:
                    self._hold(*job[1:])
            except Exception as e:   # never let the AI trader hurt the desk
                log.warning("aitrader call failed: %s", str(e)[:160])

    def _pipe(self, k, n=1):
        self.pipe[k] = self.pipe.get(k, 0) + n

    def _mark(self, k):
        """Every _entry exit names its outcome; an exit with none is a silent drop (PIPE_CHECK alerts on it)."""
        self._tl.outcome = k
        self._pipe("out:" + k)
        if getattr(self._tl, "sig", None) == "watch_entry":
            self._pipe("watch_out:" + k)

    def _dev_bag_memory(self, mint, why_rug, tv):
        """STICKY DEV-BAG BLOCK (BF Dec 11 18:07-18:25Z): blocked 4x for 'dev bought 25.0 SOL (dev holds a big bag)', then
        the dev's buys rolled out of the stream window ('no dev buy seen'), the same coin passed and was bought: -$8.46 at
        the -35% floor. A dev-bag verdict is remembered per mint for rug_screen.dev_bag_memory_h (6 h) unless the tape now
        shows the dev fully out with the crowd still buying (dev_exit_survivor)."""
        if not mint:
            return why_rug
        hrs = float((self.cfg.get("rug_screen") or {}).get("dev_bag_memory_h", 6.0))
        now = time.time()
        with self.lock:
            mem = self.state.setdefault("dev_bag_seen", {})
            for k in [k for k, v in mem.items() if now - float((v or {}).get("ts") or 0) > hrs * 3600]:
                mem.pop(k, None)
            if why_rug and why_rug.startswith("dev bought"):
                mem[mint] = {"ts": now, "why": why_rug}
                return why_rug
            seen = mem.get(mint)
        if why_rug or not seen or hrs <= 0:
            return why_rug
        if isinstance(tv, dict) and tv.get("dev_exit_survivor"):
            return why_rug
        dv_ = tv.get("dev") if isinstance(tv, dict) else None
        if isinstance(dv_, dict) and float(dv_.get("bought_sol") or 0) > 0:
            return why_rug          # the dev is in view again and the screen read it fresh: trust the new read
        return f"{seen.get('why')} - seen earlier, dev no longer in the tape window"

    def _nope(self, k):
        self.why_not[k] = self.why_not.get(k, 0) + 1
        if getattr(self._tl, "in_entry", False):
            self._mark(k)
        try:
            self.follow.fate(getattr(self._tl, "mint", None), k)
        except Exception:
            pass

    def status_log(self, now=None):
        """AI_STATUS every 2 min: is the AI able to trade, and why calls did not reach it."""
        now = now or time.time()
        if now - self._status_t < 120:
            return
        self._status_t = now
        self.wallet_refill()
        try:
            self.audit_book()
        except Exception:
            log.exception("book audit failed")
        self._save()   # keeps the X read counters current across deploys
        s = self.spend or {}
        log.info("AI_STATUS %s", json.dumps({"ready": self.ready(), "over_cap": self.over_cap(), "day_usd": s.get("day_usd"),
                                             "month_usd": s.get("usd"), "caps": [self.cfg["daily_usd"], self.cfg["monthly_usd"]],
                                             "queue": self.q.qsize(), "worker": bool(self.thread and self.thread.is_alive()),
                                             "open": len(self.state["open"]), "x_reads": self.x_reads.get("n"),
                                             "watch_x": self.watch_x.get("n"), "watching": len(self.state["watch"]),
                                             "why_not_2m": self.why_not}))
        self.why_not = {}
        try:
            self.reconcile_log(now)
        except Exception:
            log.exception("reconcile failed")
        self.pipe_check(now)
        try:
            self.coverage_check(now)
        except Exception:
            log.exception("coverage check failed")

    def coverage_check(self, now=None):
        """COVERAGE (Jack Dec 10 6:39 PM CT "Are calls bad? Are we seeing everything?"): every 30 min, pump.fun curve
        coins that ran +100% off their low (real volume, peak mcap >= coverage_min_mcap) in the window, split into called
        before the peak (early), called after it (late) and never called. COVERAGE line + daily tally; COVERAGE_MISS for
        each never-called runner. The stream sees every curve trade, so 'never' is a real gap in the call feed."""
        now = time.time() if now is None else now
        every = float(self.cfg.get("coverage_s", 1800))
        # on the clock (:00/:30), not 30 min after start: tonight's deploys every ~20 min meant COVERAGE never logged
        if int(now // every) == int(self._cov_t // every):
            return None
        since, self._cov_t = self._cov_t, now
        sm = getattr(self.desk, "smart", None)
        if sm is None or not getattr(sm, "led", None):
            return None
        sol = float(getattr(sm, "sol_usd", None) or 0) or None
        with sm.lock:
            runs = sm.led.runners(since, float(self.cfg.get("coverage_min_run", 2.0)),
                                  float(self.cfg.get("coverage_min_vol_sol", 20.0)))
        called = dict(getattr(self.follow, "called_t", {}) or {})
        day = time.strftime("%Y-%m-%d", time.gmtime(now - 6 * 3600))
        if self.cov_day.get("day") != day:
            self.cov_day = {"day": day, "runners": 0, "early": 0, "late": 0, "never": 0}
        for k_ in ("callable", "callable_early", "callable_never"):
            self.cov_day.setdefault(k_, 0)
        # CALLABLE RUNNERS (Dec 11 03:01Z, first full COVERAGE: 14 of 16 'never' runners peaked 0.2-3.7 min after their
        # low, +1,400..+15,000% launch pops no call feed can catch). A runner is callable when it took coverage_callable_min+
        # from its low to its peak; day_callable_pct is the catch rate on those.
        cmin = float(self.cfg.get("coverage_callable_min", 5.0))
        out = {"early": [], "late": [], "never": []}
        min_mc = float(self.cfg.get("coverage_min_mcap", 15000))
        for m, run, run_t, run_px, lo_t, vol, seen in runs:
            mc = (float(run_px) * 1e9 * sol) if (run_px and sol) else None
            if mc is not None and mc < min_mc:
                continue
            # JUNK RUNNER (wake 07:01Z Dec 12: '6aaa...' +929%, peak mcap $304M on 3.97M SOL volume): a bonding-curve coin
            # graduates near ~$90k and the whole curve holds ~85 SOL, so a 'curve runner' past coverage_max_mcap or
            # coverage_max_vol_sol is a mis-scaled quote/decimals feed, not a missed runner
            if ((mc is not None and mc > float(self.cfg.get("coverage_max_mcap", 2_000_000)))
                    or float(vol or 0) > float(self.cfg.get("coverage_max_vol_sol", 100_000))):
                self.cov_day["junk"] = self.cov_day.get("junk", 0) + 1
                continue
            ct = called.get(m)
            k = "never" if ct is None else "early" if ct <= run_t else "late"
            if (run_t - (lo_t or run_t)) / 60 >= cmin:
                self.cov_day["callable"] += 1
                if k in ("early", "never"):
                    self.cov_day["callable_" + k] += 1
            out[k].append({"mint": m, "run_pct": round((run - 1) * 100), "peak_mcap": round(mc) if mc else None,
                           "vol_sol": round(vol or 0, 1), "min_to_peak": round((run_t - (lo_t or run_t)) / 60, 1),
                           "called_min_before_peak": round((run_t - ct) / 60, 1) if ct else None})
        n = sum(len(v) for v in out.values())
        self.cov_day["runners"] += n
        for k in out:
            self.cov_day[k] += len(out[k])
        cd = self.cov_day
        log.info("COVERAGE %s", json.dumps({"window_min": round((now - since) / 60), "runners": n,
                                             "early": len(out["early"]), "late": len(out["late"]), "never": len(out["never"]),
                                             "day": cd, "day_called_pct": round(100 * (cd["early"] + cd["late"]) / cd["runners"])
                                             if cd["runners"] else None,
                                             "day_callable_pct": round(100 * (cd["callable"] - cd["callable_never"])
                                                                       / cd["callable"]) if cd["callable"] else None,
                                             "top_never": sorted(out["never"], key=lambda r: -r["run_pct"])[:8]}))
        for r in out["never"]:
            log.info("COVERAGE_MISS %s", json.dumps(r))
            wakes.on_miss(r)
        return out

    def pipe_check(self, now=None):
        """PIPE_CHECK every 10 min (Jack Dec 10 10:19 AM CT "No more bugs please"): counts at every stage of the path
        call -> watch -> AI -> buy -> exit, and PIPE_ALERT when a stage takes coins in and lets none out, a coin leaves
        the entry path with no named reason, or an open position stops getting prices or judge answers."""
        now = time.time() if now is None else now
        every = float(self.cfg.get("pipe_check_s", 600))
        if now - self._pipe_t < every:
            return []
        pc, self.pipe, self._pipe_t = self.pipe, {}, now
        g = pc.get
        alerts = []
        if g("watch_looks", 0) >= 3 and not g("watch_queued", 0):
            alerts.append(("watch_not_offered", f"{g('watch_looks')} watch looks fired, none queued to the AI"))
        wo = {k[10:]: v for k, v in pc.items() if k.startswith("watch_out:")}
        if g("watch_entry", 0) >= 3 and not any(wo.get(k) for k in ("ai_watch", "ai_skip", "ai_skip_kept", "bought",
                                                                     "low_conviction", "big_old_flip", "open_failed")):
            top = sorted(wo.items(), key=lambda kv: -kv[1])[:3]
            alerts.append(("watch_never_asked", f"{g('watch_entry')} watch looks reached the entry path, 0 answered by the AI; "
                                                f"dropped at {top}"))
        if g("queued", 0) >= 5 and not g("entry", 0):
            alerts.append(("worker_stalled", f"{g('queued')} calls queued, 0 entered the entry path"))
        if g("ai_asked", 0) >= 4 and g("out:ai_failed", 0) >= 0.5 * g("ai_asked"):
            alerts.append(("ai_failing", f"{g('out:ai_failed')} of {g('ai_asked')} AI entry calls failed"))
        if g("out:open_failed", 0):
            alerts.append(("open_failed", f"AI said BUY (value + setup passed) but the buy did not open {g('out:open_failed')}x"))
        if g("out:SILENT", 0):
            alerts.append(("silent_drop", f"{g('out:SILENT')} coins left the entry path with no reason"))
        stale_s = float(self.cfg.get("pipe_stale_s", 180))
        with self.lock:
            for m, p in self.state["open"].items():
                if now - float(p.get("last_seen") or p.get("opened_ts") or now) > stale_s:
                    alerts.append(("stale_marks", f"{p.get('symbol')} has had no price for "
                                                  f"{(now - float(p.get('last_seen') or 0)) / 60:.0f} min"))
                if p.get("pending") and now - float(p.get("judge_ts") or now) > stale_s:
                    alerts.append(("judge_stuck", f"{p.get('symbol')} exit judge ask pending for "
                                                  f"{(now - float(p.get('judge_ts') or 0)) / 60:.0f} min"))
        log.info("PIPE_CHECK %s", json.dumps({"min": round(every / 60), "stages": pc, "alerts": [a[0] for a in alerts]}))
        for k, text in alerts:
            log.warning("PIPE_ALERT %s", json.dumps({"kind": k, "text": text}))
            wakes.on_alert(k, text)
            if now - self._pipe_alert_t.get(k, 0) >= 3600 and self.cfg.get("pipe_alert_telegram", True):
                self._pipe_alert_t[k] = now   # at most one phone alert per kind per hour
                self._notify(f"🛠 PIPE ALERT {k}: {text[:160]} (Claude is on it)")
        return alerts

    def _put(self, job):
        try:
            self.q.put_nowait(job)
        except queue.Full:
            return False
        self._start()
        return True

    # ---------------------------------------------------------------- entries
    def consider(self, tok, rules_read=None, soft=None, holders=None, src=None, watch_note=None):
        """Called from the scan pipeline for each candidate that passed the hard safety gates. Never blocks."""
        self._tl.mint = (tok or {}).get("mint")
        try:
            self.follow.called(tok, src)
        except Exception:
            log.exception("call follow intake failed")
        if not self.ready() or not tok or not tok.get("mint") or not tok.get("price_usd"):
            self._nope("not_ready" if not self.ready() else "no_price")
            return False
        m = tok["mint"]
        now = time.time()
        with self.lock:
            if m in self.state["open"] or len(self.state["open"]) >= self.cfg["max_open"]:
                self._nope("held_or_full")
                return False
            # FOLLOW-UP CALLS (Grok #8 19:23Z, top call-bot upgrade; was the vertical-only re-offer #153/#155): any coin the AI
            # skipped stays queued for 60 min and is called again only at a better moment - chart 'floor is forming' and the
            # coin awake (checked in _entry before any AI call). A vertical skip also waits for a price under the skip price.
            sv = None if watch_note else self.skipped_vertical.get(m)
            # NO QUICK RE-BUYS (Jack Dec 9: "buy once"; 5:12 PM CT Cupsey sold 4:25 PM -12.8%, bought again 4:34 PM, now ~-28%)
            # AFTER A WIN (Jack Dec 10 2:12 PM CT "Just need more trades"): with sell-all flips a coin we sold green often
            # keeps going (QOGE blocked 57x, then +149%). The 60 min block stays after a LOSS (Dec 9: re-buys of a losing
            # mint 20 trades -$63.58; Cupsey); after a WIN the coin can be asked again after rebuy_win_block_min (the AI
            # gate, value 50 + a named setup, and the no-chasing pullback rule still apply).
            # Dec 11 7:12 AM CT (Jack "Why aren't we trading more?"): sold_recently was the top nope (~12 per 2 min) and buys
            # fell to 0 in 30 min. Overnight re-buys after a LOSS were 14 tr -$2.80 (near flat) vs after a WIN 20 tr -$22.40,
            # so the loss block goes back to 60 min and the win block stays 6 h.
            rb = float(self.cfg.get("rebuy_block_min", 60))
            rbw = float(self.cfg.get("rebuy_win_block_min", 15))
            now_ts = clock.now().timestamp()
            if rb and any(r.get("mint") == m and r.get("closed_at") and
                          now_ts - clock.parse(r["closed_at"]).timestamp() < (rbw if float(r.get("pnl_usd") or 0) > 0 else rb) * 60
                          for r in (self.state.get("closed") or [])[-60:]):
                self._nope("sold_recently")
                return False
            if m in self.state["watch"] and not watch_note:
                self._nope("watching")   # watched coins come back through watch_tick with what changed
                return False
            if sv and now - sv[0] >= 3600:
                self.skipped_vertical.pop(m, None)
                sv = None
            if sv:
                if now - self.asked.get(m, 0) < self.cfg["followup_gap_s"]:
                    self._nope("followup_gap")
                    return False
                vertical = (sv[2] if len(sv) > 2 else "vertical") == "vertical"
                if vertical and tok["price_usd"] >= sv[1]:
                    self._nope("followup_not_lower")
                    return False
                snap_note = f"re-offer: you skipped this {round((now - sv[0]) / 60)} min ago" \
                            f"{' as too vertical' if vertical else ''}; it is " \
                            f"{(tok['price_usd'] / sv[1] - 1) * 100:+.0f}% from that price now and the chart shows a floor forming"
            elif watch_note:
                snap_note = watch_note
            elif now - self.asked.get(m, 0) < self.cfg["reask_min"] * 60:
                self._nope("asked_recently")
                return False
            elif now - (self.junk.get(m) or 0) < float(self.cfg.get("junk_min", 60)) * 60:
                # JUNK STAYS OUT (15:19-15:53Z: Cupsey, Punch, TWO, UEI re-asked every few minutes, each answer value 25):
                # a coin the AI rated under watch_pass_min is not asked again for junk_min unless it comes back through a
                # watch or a re-offer with a floor forming
                self._nope("junk_recent")
                return False
            else:
                snap_note = None
            if self.over_cap():
                self._nope("over_cap")
                return False
            self.asked[m] = now
            fl = self.first_liq.setdefault(m, (now, tok.get("liq_usd")))
            if len(self.first_liq) > 5000:
                for k in list(self.first_liq)[:1000]:
                    self.first_liq.pop(k, None)
        snap = {"coin": coin_view(tok), "rules_brain_read": (rules_read or [])[:4], "soft_flags": (soft or [])[:4],
                "holders": holders or {}, "wallet_cash_usd": round(self.state["cash"], 2),
                "open_positions": len(self.state["open"])}
        if snap_note:
            snap["note"] = snap_note
        # CALL TAG (Grok #8 19:23Z): what kind of call this is and why the call bot sent it, so the AI can test the setup.
        # It only informs; it never holds a call back.
        sr = src or {}
        snap["call"] = {k: v for k, v in {"trigger": sr.get("signal") or "scan", "why_called": sr.get("text") or None,
                                          "found_by": sr.get("found_by"), "activity": activity(tok), "stage": tok.get("stage"),
                                          "pair_age_min": _r(tok.get("pair_age_min"), 1) if tok.get("pair_age_min") is not None else None,
                                          "follow_up": bool(snap_note) and not watch_note,
                                          "watched": bool(watch_note)}.items() if v is not None}
        try:   # CALL GRADE (callfit v2, Dec 11): the call bot's band with its measured hit rates; informs, never gates
            from .callscore import grade as _grade
            gr_ = _grade(sr.get("call_score"), tok.get("stage"))
            if gr_:
                snap["call"]["call_bot_grade"] = f"{gr_[0]} (score {int(sr['call_score'])}): {gr_[1]} (last 40 h)"
        except Exception:
            pass
        past = [r for r in (self.state.get("closed") or [])[-400:] if r.get("mint") == m][-3:]
        if past:   # COIN MEMORY (ROADMAP call channel #2): what happened the last times we traded this coin
            snap["your_history_with_this_coin"] = [
                {"closed": r.get("closed_at"), "result_pct": r.get("pnl_pct"), "best_pct": r.get("high_pct"),
                 "held_min": r.get("held_min"), "why_sold": str(r.get("exit_reason") or "")[:100]
                 } for r in past]
        if fl[1] and tok.get("liq_usd") and now - fl[0] >= 60:
            snap["pool_since_first_seen"] = {"change_pct": round((tok["liq_usd"] / fl[1] - 1) * 100, 1),
                                             "minutes": round((now - fl[0]) / 60, 1)}
        tok = dict(tok)
        tok["_src"] = src or {}
        ok = self._put(("entry", tok, snap))
        self._nope("queued" if ok else "queue_full")
        if ok:
            trig = "watch_entry" if watch_note else "follow_up" if snap_note else ((src or {}).get("signal") or "scan")
            self._pipe("queued")
            if watch_note:
                self._pipe("watch_queued")
            self._count_call("offered", trig)
            with self.lock:
                self.call_log.append({"mint": m, "symbol": tok.get("symbol"), "t": now, "px": tok["price_usd"], "trigger": trig,
                                      "score": (src or {}).get("call_score"), "parts": (src or {}).get("score_parts")})
                if len(self.call_log) > 3000:
                    del self.call_log[:1000]
        return ok

    def _track(self, c, px, now):
        """HIT +15 FIRST (Jack Dec 9 5:08 PM CT: "few coins are going 15 plus... we need better entries"): the call bot's
        job is coins that reach +15% after the call before they fall 15%. Tracks each call's best/worst and which line it
        touched first, from every price we see in its 30 min."""
        if not px or not c.get("px") or c.get("hit"):
            return
        pct = (px / c["px"] - 1) * 100
        c["hi"] = round(max(c.get("hi", 0.0), pct), 1)
        c["lo"] = round(min(c.get("lo", 0.0), pct), 1)
        if pct >= float(self.cfg.get("call_hit_pct", 15.0)):
            c["hit"], c["hit_min"] = "win", round((now - c["t"]) / 60, 1)
        elif pct <= float(self.cfg.get("call_miss_pct", -15.0)):
            c["hit"], c["hit_min"] = "loss", round((now - c["t"]) / 60, 1)

    def _exit_book_drain(self):
        """EXIT BOOK (Jack Dec 12 9:07 AM CT "Sold no swaps early please learn from bad exits"). Every sell's 30-min
        after-exit path (callfollow) is booked here: ran on 30%+ past our exit = sold_early, fell another 20%+ = good_sell.
        The exit judge sees the newest of both on every check-in (balanced, so it doesn't learn 'never sell'), and a
        sold-early trade gets an exit lesson with the hindsight. Rug safety and the floor stay code exits."""
        eb = self.cfg.get("exit_book") or {}
        if not eb.get("on", True):
            return
        rv = getattr(self.follow, "exit_reviews", None)
        if not rv:
            return
        voided = set(self.FAKE_CLOSES)
        rows = []
        while rv:
            rows.append(rv.popleft())
        early_pct, good_pct = float(eb.get("early_pct", 30.0)), float(eb.get("good_pct", -20.0))
        with self.lock:
            rows_ = (self.state.get("closed") or [])[-300:]
            closed = {c.get("mint"): c for c in rows_}
            by_id = {c.get("id"): c for c in rows_ if c.get("id")}
            book = list(self.state.get("exit_book") or [])
            for r in rows:
                c = by_id.get(r.get("id")) or closed.get(r["mint"]) or {}
                if c.get("id") in voided or c.get("voided"):
                    continue
                hi, lo = r.get("hi"), r.get("lo")
                kind = ("sold_early" if hi is not None and hi >= early_pct else
                        "good_sell" if lo is not None and lo <= good_pct and (hi is None or hi < 10) else None)
                if not kind:
                    continue
                e = {"t": clock.iso(), "kind": kind, "id": r.get("id") or c.get("id"), "symbol": r.get("symbol"), "mint": r["mint"],
                     "pnl_pct": r.get("pnl_pct"), "exit_why": str(r.get("exit_why") or "")[:90],
                     "after_hi": hi, "after_lo": lo, "after_30m": r.get("at30"), "held_min": c.get("held_min")}
                book.append(e)
                log.info("AI_EXIT_BOOK %s", json.dumps(e, default=str))
                if kind == "sold_early" and self.ready():
                    self.learn_todo.append(("lesson", {
                        "symbol": e["symbol"], "result_pct": e["pnl_pct"], "held_min": e["held_min"],
                        "close_id": e["id"], "why_sold": e["exit_why"], "plan": c.get("plan"), "why_bought": c.get("why"),
                        "after_our_sell": {"best_pct_vs_exit_30m": hi, "worst_pct_vs_exit_30m": lo, "at_30m": r.get("at30")},
                        "note": "EXIT REVIEW 30 min after this sell: the coin kept running. What in the tape/story at the "
                                "sell said it was a shakeout, not the end? Lesson about=exit."}))
            self.state["exit_book"] = book[-int(eb.get("keep", 60)):]
            self._save()
        if any(j and j[0] == "lesson" for j in self.learn_todo):
            self._start()

    def exit_book_note(self):
        """Newest sold-early and good-sell lines for the exit judge (both kinds, so it weighs both mistakes)."""
        eb = self.cfg.get("exit_book") or {}
        n = int(eb.get("show", 4))
        book = list(self.state.get("exit_book") or [])
        def line(e):
            return (f"{e.get('symbol')}: sold {float(e.get('pnl_pct') or 0):+.0f}% ({e.get('exit_why')}); 30 min later "
                    f"best {float(e.get('after_hi') or 0):+.0f}% / worst {float(e.get('after_lo') or 0):+.0f}% vs our sell")
        early = [line(e) for e in book if e.get("kind") == "sold_early"][-n:][::-1]
        good = [line(e) for e in book if e.get("kind") == "good_sell"][-n:][::-1]
        if not early and not good:
            return None
        return {"sold_too_early": early, "good_sells": good,
                "how_to_use": "Your recent sells graded 30 min later. Compare this coin's tape and story with both lists "
                              "before selling; rug signs and the floor still mean sell."}

    def watch_calls(self, toks, lookup=None, now=None):
        """Every scan: move each open call's best/worst from the scan's quotes; up to 30 calls the scan missed get a lookup."""
        now = now or time.time()
        try:
            self.follow.tick(toks, lookup=lookup, now=now)
            self.follow.finish(self.state.get("closed"), now=now)
        except Exception:
            log.exception("call follow tick failed")
        try:
            self._exit_book_drain()
        except Exception:
            log.exception("exit book failed")
        with self.lock:
            pend = [c for c in self.call_log if not c.get("hit")]
        if not pend:
            return
        toks = toks or {}
        miss = sorted({c["mint"] for c in pend if c["mint"] not in toks})[:30]
        if miss and lookup is not None:
            try:
                toks = dict(toks)
                toks.update(lookup(miss) or {})
            except Exception:
                pass
        with self.lock:
            for c in pend:
                self._track(c, (toks.get(c["mint"]) or {}).get("price_usd"), now)

    @staticmethod
    def off_high(tok, w):
        """% the price sits below the highest price seen while watching (the call price if it never went higher)."""
        try:
            hi_px = float(w["px0"]) * (1 + max(float(w.get("hi", 0)), 0.0) / 100)
            return (float(tok["price_usd"]) / hi_px - 1) * 100
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            return 0.0

    @staticmethod
    def watch_trigger(tok, w, tv=None):
        """Cheap code check between AI looks (no AI spend): is the entry the AI is waiting for showing up?
        momentum starting = coin awake, 5m green but not vertical (+3..+20%), buyers 55%+; or a bounce off the watch low."""
        if w.get("pumped") and AITrader.off_high(tok, w) > float(w.get("off_high_pct", -5.0)):
            # PUMPED COIN: no re-offer while it sits at its high (Jack 6:04 AM CT "why buy coins that already pumped").
            # No fixed pullback depth (Jack 6:19 AM CT "what if something only drops 5-24%?"): any pullback that bases
            # with money coming back in (below) is offered, and the AI judges the floor.
            return None
        if isinstance(tv, dict) and tv.get("live") and isinstance(tv.get("5m"), dict):
            # 5M MONEY MUST BE COMING IN (Grok #8 Dec 10 12:04Z): watch_entry overnight with 5m SOL net out -$2.73/trade
            # (16) vs net in -$1.90 (49); the 30 s tape did not separate (-$2.16 strong vs -$2.03 weak). Not a skip: the
            # coin stays on the watchlist until the 5m flow turns net in.
            b5s, s5s = float(tv["5m"].get("sol_bought") or 0), float(tv["5m"].get("sol_sold") or 0)
            if b5s <= s5s:
                return None
        # BUY ACCELERATION (Grok #8 23:24Z): the flow comes before the candle. Last 30 s of buying >= 2x the 5-min pace,
        # 1+ SOL, buyers at least matching sellers, and the pool no smaller than when the watch started.
        if isinstance(tv, dict) and tv.get("live") and isinstance(tv.get("30s"), dict) and isinstance(tv.get("5m"), dict):
            b30, b5m = float(tv["30s"].get("sol_bought") or 0), float(tv["5m"].get("sol_bought") or 0)
            lq, l0 = tok.get("liq_usd"), w.get("liq0")
            if (b30 >= 1.0 and b30 >= 0.2 * b5m and (tv["30s"].get("buyers") or 0) >= (tv["30s"].get("sellers") or 0)
                    and (not lq or not l0 or float(lq) >= float(l0))):
                return f"buying is speeding up: {b30:.1f} SOL bought in the last 30 s vs {b5m:.1f} in 5 min, pool holding"
        act = activity(tok)
        if act in (None, "asleep"):
            return None
        b5, s5 = float(tok.get("buys_5m") or 0), float(tok.get("sells_5m") or 0)
        share = b5 / (b5 + s5) if b5 + s5 >= 10 else None
        c5 = tok.get("chg_5m")
        if share is None or c5 is None or share < 0.55:
            return None
        if act in ("normal", "busy") and 3 <= float(c5) < 20:
            return f"momentum starting: 5m {float(c5):+.0f}%, buys {share * 100:.0f}% of trades, coin {act}"
        pct = (tok["price_usd"] / w["px0"] - 1) * 100
        if w.get("lo", 0) <= -12 and pct >= w["lo"] + 8 and float(c5) >= 0:
            return f"bounced off its low: {w['lo']:+.0f}% -> {pct:+.0f}% since you started watching, buys {share * 100:.0f}%"
        return None

    def _flow_tell(self, m, now, at_high=False):
        """ENTRY TELL (Grok #8 17:35Z): the entry on a watched coin is when the money catches up to the count - buy SOL in
        the last 15 s >= the prior 45 s, from 3+ distinct buy wallets, price at a new watch high, and no sell in those 15 s
        bigger than the biggest buy. Shown to the AI on the watch look (never a gate); logged on every look for the grade."""
        try:
            sm = getattr(self.desk, "smart", None)
            st = (getattr(getattr(sm, "led", None), "mints", {}) or {}).get(m) or {}
            fl = [f for f in list(st.get("flow") or ()) if f and len(f) > 3]
        except Exception:
            return None
        if not fl:
            return None
        now = time.time() if now is None else now
        b15 = [f for f in fl if f[1] and float(f[0]) >= now - 15]
        b45 = [f for f in fl if f[1] and now - 60 <= float(f[0]) < now - 15]
        s15 = [f for f in fl if not f[1] and float(f[0]) >= now - 15]
        bs15, bs45 = sum(float(f[2] or 0) for f in b15), sum(float(f[2] or 0) for f in b45)
        mb, ms = max([float(f[2] or 0) for f in b15] or [0.0]), max([float(f[2] or 0) for f in s15] or [0.0])
        wallets = len({f[3] for f in b15})
        # the flow deque is capped in swaps, not seconds (Grok #8 17:38Z): on a busy coin it covers < 60 s, so scale the
        # prior window to a full 45 s, and call acceleration unknown when it holds < 10 s of the prior window
        oldest = min(float(f[0]) for f in fl)
        span = max(0.0, min(45.0, (now - 15) - oldest))
        if span < 10:
            accel = None
        else:
            accel = bs15 > 0 and bs15 >= bs45 * 45.0 / span
        return {"buy_sol_15s": round(bs15, 2), "buy_sol_prior_45s": round(bs45, 2), "sol_accel": accel,
                "flow_span_s": round(span, 1),
                "buy_wallets_15s": wallets, "above_watch_high": bool(at_high), "max_buy_15s": round(mb, 2),
                "max_sell_15s": round(ms, 2),
                "tell": bool(accel and wallets >= 3 and at_high and ms <= mb)}

    def watch_tick(self, toks, lookup=None, now=None):
        """WATCHLIST (Jack Dec 9 5:09 PM CT: "monitor the good ones, and then if it sees an entry, go in on it"). Each scan:
        update every watched coin from the scan's quotes (lookup for up to 30 the scan missed), drop it after watch_min or
        watch_looks or if the pool is pulled, and bring it back to the AI when watch_trigger fires."""
        now = now or time.time()
        c = self.cfg
        with self.lock:
            W = dict(self.state["watch"])
        if not W:
            return []
        toks = dict(toks or {})
        miss = [m for m in W if m not in toks][:30]
        if miss and lookup is not None:
            try:
                toks.update(lookup(miss) or {})
            except Exception:
                pass
        fire, ended, xq = [], [], []
        with self.lock:
            for m, w in W.items():
                tok = toks.get(m)
                age = (now - w["t0"]) / 60
                px = (tok or {}).get("price_usd")
                if px and w.get("px0"):
                    pct = (px / w["px0"] - 1) * 100
                    w["hi"], w["lo"] = round(max(w.get("hi", 0), pct), 1), round(min(w.get("lo", 0), pct), 1)
                if tok:   # dashboard ranked watchlist reads the latest quote (display only)
                    w["now"] = {"mcap": tok.get("mcap"), "age": tok.get("pair_age_min"), "b5": tok.get("buys_5m"),
                                "s5": tok.get("sells_5m"), "act": activity(tok), "chg_5m": tok.get("chg_5m"),
                                "pct": round((px / w["px0"] - 1) * 100, 1) if px and w.get("px0") else None, "ts": now}
                lq = (tok or {}).get("liq_usd")
                why_end = ("time" if age >= float(c["watch_min"]) else "looks" if w["looks"] >= int(c["watch_looks"])
                           else "pool pulled" if lq and w.get("liq0") and lq < 0.6 * float(w["liq0"]) else None)
                if why_end:
                    self.state["watch"].pop(m, None)
                    ended.append((m, w, why_end))
                    continue
                if not px or m in self.state["open"] or now - w.get("last_look", 0) < float(c["watch_gap_s"]):
                    continue
                if w.get("pass") and self.pace_ahead():
                    continue   # re-looks at passed coins wait while AI spend runs ahead of the day's pace
                try:
                    tv = trust_tape(tape_view(self.desk, m, now), coin_view(tok))
                except Exception:
                    tv = None
                ag = tok.get("pair_age_min")
                ym = c.get("young_watch_min")
                trig = None if (ym and ag is not None and float(ag) < float(ym)) else self.watch_trigger(tok, w, tv)
                # STEADY CLIMB vs POP (Grok #8 23:04Z, $3-10k curve coins <=10 min old, n576, both halves): price 1.2x+
                # since the call with buys_5m up <150 reached +100% 34-42% vs 13-16%, pop rate 4-11%; buys_5m up 150+
                # popped and died 21-24% vs 1-4%. bob/Caesar/FREEMAP were the steady kind, read as "asleep" at 30.
                # A note and a re-look on young curve coins, never a gate. Logged src.climb = steady|pop.
                climb = None
                try:
                    if (tok.get("stage") == "bonding_curve" and ag is not None and float(ag) < 45 and w.get("px0")):
                        b5 = float(tok.get("buys_5m") or 0)
                        if w.get("b5_0") is None:
                            w["b5_0"] = b5
                        db = b5 - float(w["b5_0"])
                        climb = "pop" if db >= 150 else "steady" if px / w["px0"] >= 1.2 else None
                        w["climb"], w["climb_db"] = climb, int(db)
                except (TypeError, ValueError, ZeroDivisionError):
                    climb = None
                if (not trig and climb == "steady" and not w.get("steady_asked")
                        and not (ym and ag is not None and float(ag) < float(ym))):
                    w["steady_asked"] = True
                    trig = (f"steady climb: price {(px / w['px0'] - 1) * 100:+.0f}% since the call with buys_5m up only "
                            f"{w['climb_db']} (no spike)")
                # SELLERS EASED (Grok #8 00:30Z): a pass made while sellers were hitting a young coin re-looks once the
                # 30 s tape turns: SOL sold under 0.4x of bought and more buyers than sellers (his 5-min wait replay:
                # 53% / 43% hit +15% first vs 30% / 25% with no wait, at a -3..-4% better price). Never a gate.
                if (not trig and "sellers_30s" in (w.get("eflags") or []) and not w.get("eased_asked") and isinstance(tv, dict)
                        and not (ym and ag is not None and float(ag) < float(ym))):
                    t30_ = tv.get("30s") if isinstance(tv.get("30s"), dict) else {}
                    try:
                        b_, s_ = float(t30_.get("sol_bought") or 0), float(t30_.get("sol_sold") or 0)
                        nb_, ns_ = int(t30_.get("buyers") or 0), int(t30_.get("sellers") or 0)
                    except (TypeError, ValueError):
                        b_, s_, nb_, ns_ = 0.0, 0.0, 0, 0
                    if tv.get("live") and b_ > 0 and s_ < 0.4 * b_ and nb_ > ns_:
                        w["eased_asked"] = True
                        trig = (f"sellers eased: last 30 s {s_:.1f} SOL sold vs {b_:.1f} bought, {nb_} buyers vs "
                                f"{ns_} sellers (the pass was made while sellers were hitting it)")
                        if isinstance(w.get("src"), dict):
                            w["src"]["eased"] = True
                if trig:
                    w["looks"] += 1
                    w["last_look"] = now
                    fire.append((tok, w, trig, age))
                elif (w.get("pass") and now - float(w.get("x_ck") or 0) >= float(c.get("watch_x_s", 900))
                      and len(xq) < int(c.get("watch_x_per_tick", 2))):
                    # STORY BUILDING (Grok #8 15:21Z): most passes were story calls (quiet X, caller templates), so a
                    # tape move alone re-asks the same quiet story. Re-read X every 15 min on passed coins with 5m
                    # money net in; a re-look fires when 2+ new authors or a first news link appear.
                    if isinstance(tv, dict) and tv.get("live") and isinstance(tv.get("5m"), dict):
                        net_in = float(tv["5m"].get("sol_bought") or 0) > float(tv["5m"].get("sol_sold") or 0)
                    else:
                        net_in = float(tok.get("buys_5m") or 0) > float(tok.get("sells_5m") or 0)
                    # own sub-cap, and never past 75% of the day's X reads, so new-coin entries keep their X read (Grok 15:24Z)
                    xday = time.strftime("%Y-%m-%d", time.gmtime())
                    if self.watch_x.get("day") != xday:
                        self.watch_x = {"day": xday, "n": 0}
                    xn = self.x_reads.get("n", 0) if self.x_reads.get("day") == xday else 0
                    if (net_in and self.watch_x["n"] < int(c.get("watch_x_daily", 100))
                            and xn < 0.75 * float(c["x_daily_reads"])):
                        self.watch_x["n"] += 1
                        w["x_ck"] = now
                        xq.append((tok, w, age))
        for tok, w, age in xq:   # X reads outside the lock
            xr = self._x_heat(tok)
            if not xr:
                continue
            if w.get("x_authors0") is None:   # no X read at the pass: this read only sets the baseline
                with self.lock:
                    w["x_authors0"], w["news0"] = int(xr.get("authors") or 0), list(xr.get("news_domains") or [])
                continue
            a1, a0 = int(xr.get("authors") or 0), int(w.get("x_authors0") or 0)
            new_news = [d for d in (xr.get("news_domains") or []) if d not in (w.get("news0") or [])
                        and d != str(tok.get("website") or "").lower().split("//", 1)[-1].split("/", 1)[0].removeprefix("www.")]
            trig = None
            if a1 >= a0 + 2:
                trig = f"story building on X: {a1} authors now vs {a0} when you passed"
            elif new_news:
                trig = f"story building: first news link on X ({', '.join(new_news[:2])})"
            if trig:
                with self.lock:
                    w["looks"] += 1
                    w["last_look"] = time.time()
                    w["x_authors0"], w["news0"] = max(a0, a1), list(w.get("news0") or []) + new_news
                fire.append((tok, w, trig, age))
        for m, w, why_end in ended:
            log.info("WATCH_END %s", json.dumps({"symbol": w.get("symbol"), "mint": m, "how": why_end, "looks": w.get("looks"),
                                                 "best_pct": w.get("hi"), "worst_pct": w.get("lo")}))
        out = []
        for tok, w, trig, age in fire:
            pct = (tok["price_usd"] / w["px0"] - 1) * 100
            tell = self._flow_tell(tok["mint"], now, at_high=pct >= float(w.get("hi") or 0) - 0.05)
            note = (f"WATCHED COIN, look {w['looks']} of {int(c['watch_looks'])}: you put this on watch {age:.0f} min ago "
                    f"waiting for: '{w.get('watch_for') or '-'}'. Since then price {pct:+.0f}% (low {w.get('lo', 0):+.0f}%, "
                    f"high {w.get('hi', 0):+.0f}%). What changed now: {trig}. BUY if this is the entry, WATCH to keep waiting, "
                    f"SKIP to drop it.")
            if w.get("pumped"):
                note += (f" This coin had already pumped when called; it is now {self.off_high(tok, w):+.0f}% off its high. "
                         "There is no fixed pullback size: a 5% or a 40% pullback can both be the entry. BUY only if the pullback "
                         "is holding a floor (higher low, sellers drying up, buyers and 5m money coming back); WATCH if it is "
                         "still falling or sellers lead.")
            if tell:
                note += (f" MONEY CATCHING UP (live tape, last 15 s): buy SOL {tell['buy_sol_15s']} vs {tell['buy_sol_prior_45s']} "
                         f"in the 45 s before (accelerating: {tell['sol_accel']}), {tell['buy_wallets_15s']} distinct buy wallets, "
                         f"price at a new watch high: {tell['above_watch_high']}, biggest sell {tell['max_sell_15s']} vs biggest buy "
                         f"{tell['max_buy_15s']} SOL.")
                if tell.get("tell"):
                    note += (" ENTRY TELL IS ON: buyers lead, the money is accelerating from 3+ wallets and price is at a new "
                             "watch high. That is an entry even when the 5m SOL lead is under 1.5x: the level lags the turn.")
            if w.get("climb") == "steady":
                note += (" STEADY CLIMB (young curve coin): price is up 1.2x+ since the call while buys_5m rose under 150, so "
                         "this is a steady climb, not a spike. In our data this kind reached +100% about 3x as often as the "
                         "rest (34-42% vs 13-16%) and rarely popped and died. 'Asleep' or quiet X is NOT a negative here: "
                         "bob, Caesar and FREEMAP looked asleep and ran 13-33x. Unless you see a real problem (sellers "
                         "dumping, rug signs), this is a small BUY at 50 with the setup 'steady young climb'.")
            elif w.get("climb") == "pop":
                note += (f" SPIKE WARNING (young curve coin): buys_5m jumped {w.get('climb_db')} since the call. In our data "
                         "this kind popped and then fell -60% or worse 21-24% of the time. If you buy, smallest size and "
                         "sell all into the first green; no hold.")
            src = dict(w.get("src") or {})
            src["signal"] = "watch_entry"
            if w.get("climb"):
                src["climb"] = w["climb"]
            if tell:
                src["tell"] = bool(tell.get("tell"))
            try:   # watch_hi_pct (Grok #8 22:44Z): price now vs the watch's high, in % points since the watch began
                if w.get("px0") and tok.get("price_usd"):
                    src["watch_hi_pct"] = round((tok["price_usd"] / w["px0"] - 1) * 100 - float(w.get("hi") or 0), 1)
            except (TypeError, ValueError, ZeroDivisionError):
                pass
            log.info("WATCH_LOOK %s", json.dumps({"symbol": w.get("symbol"), "mint": tok["mint"], "look": w["looks"], "trigger": trig,
                                                  "tell": tell}))
            self._pipe("watch_looks")
            if self.consider(tok, src=src, watch_note=note):
                out.append(tok["mint"])
        return out

    @staticmethod
    def score_bucket(sc):
        if sc is None:
            return "no score"
        sc = float(sc)
        return "under 35" if sc < 35 else "35-49" if sc < 50 else "50-64" if sc < 65 else "65+"

    def grade_calls(self, lookup=None, now=None):
        """CALL GRADE (Grok #8 19:23Z): every call, bought or not, is graded at its price 30 min after the call (rugs and
        vanished coins -99%). Judges the call bot's sources on the calls they send, not on how the AI traded them.
        Logs CALL_GRADE and keeps today's tally per trigger in state calls.graded."""
        now = now or time.time()
        self._grade_exits(lookup, now)
        try:
            self._grade_entries(lookup, now)
        except Exception:
            log.exception("entry path grade failed")
        self._grade_calls_10m(lookup, now)
        if now - self._gq_saved >= 60:
            self._gq_saved = now
            try:
                if self.db is not None:
                    with self.lock:
                        q = {"calls": list(self.call_log), "exits": list(self.exit_log),
                             "entries": list(self.entry_log), "entry_paths": list(self.entry_paths)}
                    self.db.set_meta("aitrader_gradeq", q)
            except Exception:
                log.exception("grade queue save failed")
        with self.lock:
            due = [c for c in self.call_log if now - c["t"] >= 1800][:40]
            if not due:
                return []
            ids = {id(c) for c in due}
            self.call_log = [c for c in self.call_log if id(c) not in ids]
        try:
            toks = (lookup or self.desk.md.lookup)(sorted({c["mint"] for c in due})) or {}
        except Exception:
            toks = {}
        out = []
        bought = {r.get("mint") for r in (self.state.get("closed") or [])[-300:]} | set(self.state["open"])
        for c in due:
            px = (toks.get(c["mint"]) or {}).get("price_usd")
            self._track(c, px, now)
            g = {"symbol": c["symbol"], "mint": c["mint"], "trigger": c["trigger"], "score": c.get("score"), "bought": c["mint"] in bought,
                 "hit15": c.get("hit") or "neither", "hit_min": c.get("hit_min"), "best_pct": c.get("hi"), "worst_pct": c.get("lo"),
                 "parts": c.get("parts")}
            with self.lock:
                cs = self.state.get("calls") or {}
                for key, name in (("hits", c["trigger"][:24]), ("score_hits", self.score_bucket(c.get("score")))):
                    h = cs.setdefault(key, {}).setdefault(name, {"n": 0, "win": 0, "loss": 0})
                    h["n"] += 1
                    h[g["hit15"]] = h.get(g["hit15"], 0) + 1
                self.state["calls"] = cs
            if not px:   # lookup miss (Dec 9 2:35 PM CT: every 30-min grade came back -99 = no price, McAfee +226% at 10 min)
                g["no_price"] = True
                out.append(g)
                log.info("CALL_GRADE %s", json.dumps(g))
                continue
            pct = max(-99.0, (px / c["px"] - 1) * 100)
            rug = pct <= -90
            g.update(pct_30m=round(pct, 1), rug=rug)
            out.append(g)
            log.info("CALL_GRADE %s", json.dumps(g))
            with self.lock:
                cs = self.state.get("calls") or {}
                gr = cs.setdefault("graded", {}).setdefault(c["trigger"][:24], {"n": 0, "sum_pct": 0.0, "up": 0, "rugs": 0})
                gr["n"] += 1
                gr["sum_pct"] = round(gr["sum_pct"] + pct, 1)
                gr["up"] += 1 if pct > 0 else 0
                gr["rugs"] += 1 if rug else 0
                self.state["calls"] = cs
        return out

    def _grade_calls_10m(self, lookup=None, now=None):
        """CALL_GRADE_10: quick read 10 min after each call (bought or skipped), plain price change Fast proof of missed runners / dodged dumps; the 30-min grade stays the score."""
        now = now or time.time()
        with self.lock:
            due = [c for c in self.call_log if now - c["t"] >= 600 and not c.get("g10")][:40]
            for c in due:
                c["g10"] = True
        if not due:
            return []
        try:
            toks = (lookup or self.desk.md.lookup)(sorted({c["mint"] for c in due})) or {}
        except Exception:
            toks = {}
        bought = {r.get("mint") for r in (self.state.get("closed") or [])[-300:]} | set(self.state["open"])
        out = []
        for c in due:
            px = (toks.get(c["mint"]) or {}).get("price_usd")
            with self.lock:
                self._track(c, px, now)
            # no price = the lookup did not return the coin (often just out of the scan set), not proof of a rug
            g = {"symbol": c["symbol"], "mint": c["mint"], "trigger": c["trigger"],
                 "pct_10m": round(max(-99.0, (px / c["px"] - 1) * 100), 1) if px else None, "no_price": not px,
                 "bought": c["mint"] in bought}
            out.append(g)
            log.info("CALL_GRADE_10 %s", json.dumps(g))
        return out

    def _grade_entries(self, lookup=None, now=None):
        """AI_ENTRY_PATH (Jack Dec 12 7:10 PM CT, instrumentation first): every buy's mid price 1, 5, 15 and 30 min after the
        fill, kept going after we sell. The entry's own edge, separate from the exit rules (desk/reconcile.py)."""
        from . import reconcile
        now = now or time.time()
        with self.lock:
            due = [e for e in self.entry_log if any(str(m) not in e["fwd"] and now - e["t"] >= m * 60
                                                     for m in reconcile.FWD_MIN)][:30]
        if not due:
            return []
        live = {e["mint"]: self._live_px(e["mint"], 30.0) for e in due}
        need = sorted({m for m, v in live.items() if not v})
        try:
            toks = ((lookup or self.desk.md.lookup)(need) or {}) if need else {}
        except Exception:
            toks = {}
        done = []
        with self.lock:
            for e in due:
                px = live.get(e["mint"]) or (toks.get(e["mint"]) or {}).get("price_usd")
                how = "live" if live.get(e["mint"]) else ("quote" if px else None)
                for m in reconcile.FWD_MIN:
                    if str(m) in e["fwd"] or now - e["t"] < m * 60:
                        continue
                    # late by more than half the mark (deploy gap): leave it empty rather than label it with a later price
                    if now - e["t"] > m * 60 * 1.5 + 60:
                        e["fwd"][str(m)] = None
                        continue
                    e["fwd"][str(m)] = round(max(-99.0, (float(px) / e["px"] - 1) * 100), 2) if px and e["px"] else None
                    # each mark keeps when it was really read and from which source (ChatGPT review #8 7641855503:
                    # a lagging quote can fill a slot, so grades can drop quote marks or late marks)
                    e.setdefault("obs", {})[str(m)] = [round(now - e["t"], 1), how]
                xs = [v for v in e["fwd"].values() if v is not None]
                if xs:
                    e["best"] = max([e.get("best", -99.0)] + xs)
                    e["worst"] = min([e.get("worst", 999.0)] + xs)
                if all(str(m) in e["fwd"] for m in reconcile.FWD_MIN):
                    done.append(e)
            ids = {id(e) for e in done}
            self.entry_log = [e for e in self.entry_log if id(e) not in ids]
            for e in done:
                row = {k: v for k, v in e.items() if k != "t"}
                self.entry_paths.append(row)
                log.info("AI_ENTRY_PATH %s", json.dumps(row))
            del self.entry_paths[:-500]
        return done

    def reconcile_log(self, now=None, force=False):
        """AI_RECONCILE every 30 min: wallet books vs ledger, gross vs costs, dead entries, entry edge (desk/reconcile.py)."""
        from . import reconcile
        now = now or time.time()
        if not force and now - self._recon_t < 1800:
            return None
        self._recon_t = now
        from datetime import timedelta
        from zoneinfo import ZoneInfo
        z = ZoneInfo("America/Chicago")
        day = lambda r: (clock.parse(r["closed_at"]).astimezone(z) - timedelta(hours=8)).date().isoformat()
        today = (clock.now().astimezone(z) - timedelta(hours=8)).date().isoformat()
        with self.lock:
            st = json.loads(json.dumps(self.state, default=str))
            paths = list(self.entry_paths)
        rec = reconcile.reconcile(st, self.cfg, day_of=day, today=today)
        rec["entry_edge"] = reconcile.entry_edge(paths, cost_pct=(rec["all_time"] or {}).get("cost_pct"))
        rec["today_key"] = today
        # LEARNING SCORECARD (Jack Dec 12 9:08 PM CT "We need learning"): forecast quality per CT day, kept day by day in
        # state so day-over-day change is visible (desk/reconcile.learning_day)
        try:
            lday = lambda r: (clock.parse(r["t"]) if isinstance(r.get("t"), str) else
                              clock.dt.datetime.fromtimestamp(float(r["t"]), clock.UTC)).astimezone(z)
            lday_key = lambda r: (lday(r) - timedelta(hours=8)).date().isoformat()
            sc = reconcile.learning_day(list(getattr(self.follow, "labels", []) or []), lday_key, today)
            sc.update({k: (rec.get("today") or {}).get(k) for k in ("trades", "net_per_trade", "gross_pct", "dead_share")})
            sc["entry_m15_avg"] = ((rec.get("entry_edge") or {}).get("m15") or {}).get("avg")
            with self.lock:
                hist = self.state.setdefault("learning", {})
                hist[today] = sc
                for k_ in sorted(hist)[:-30]:
                    hist.pop(k_, None)
                rec["learning"] = [hist[k_] for k_ in sorted(hist)[-7:]]
            log.info("AI_LEARNING %s", json.dumps(rec["learning"][-2:]))
        except Exception:
            log.exception("learning scorecard failed")
        log.info("AI_RECONCILE %s", json.dumps(rec))
        if not rec["balance"]["ok"] and not rec["balance"]["truncated"]:
            log.warning("AI_RECONCILE_GAP %s", json.dumps(rec["balance"]))
        self._recon = rec
        return rec

    def _grade_exits(self, lookup=None, now=None):
        """AI_AFTER_EXIT: price 30 min after each AI sell vs the sell price (positive = the coin went higher after we sold).
        Grades the early-hold change on live data."""
        now = now or time.time()
        with self.lock:
            due = [c for c in self.exit_log if now - c["t"] >= 1800][:20]
            if not due:
                return []
            ids = {id(c) for c in due}
            self.exit_log = [c for c in self.exit_log if id(c) not in ids]
        try:
            toks = (lookup or self.desk.md.lookup)(sorted({c["mint"] for c in due})) or {}
        except Exception:
            toks = {}
        out = []
        for c in due:
            px = (toks.get(c["mint"]) or {}).get("price_usd")
            g = dict(c, after_30m_pct=round(max(-99.0, (px / c["px"] - 1) * 100), 1) if px else None, no_price=not px)
            g.pop("t", None)
            out.append(g)
            log.info("AI_AFTER_EXIT %s", json.dumps(g))
        return out

    def _count_call(self, what, sig=None):
        """CALL BOT counters (Jack Dec 9 1:15 PM CT): how many calls the call bot sent today and how many the AI bought."""
        try:
            from zoneinfo import ZoneInfo
            day = clock.now().astimezone(ZoneInfo((self.desk.cfg or {}).get("timezone", "America/Chicago"))).date().isoformat()
        except Exception:
            day = time.strftime("%Y-%m-%d")
        with self.lock:
            c = self.state.get("calls") or {}
            if c.get("day") != day:
                c = {"day": day, "offered": 0, "bought": 0, "by_src": {}}
            c[what] = c.get(what, 0) + 1
            if sig:
                b = c["by_src"].setdefault(str(sig)[:24], {"offered": 0, "bought": 0})
                b[what] = b.get(what, 0) + 1
            self.state["calls"] = c

    def _entry(self, tok, snap):
        """Runs the entry path and checks that it ended with a named outcome (no coin dropped without a reason)."""
        self._tl.outcome, self._tl.in_entry = None, True
        self._tl.sig = (tok.get("_src") or {}).get("signal")
        self._pipe("entry")
        if self._tl.sig == "watch_entry":
            self._pipe("watch_entry")
        try:
            self._entry_body(tok, snap)
        finally:
            self._tl.in_entry = False
            if self._tl.outcome is None:
                self._mark("SILENT")
                log.warning("AI_SILENT_DROP %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"),
                                                             "signal": self._tl.sig}))
                if os.environ.get("PIPE_STRICT"):   # tests: a coin dropped with no named reason is a bug
                    raise AssertionError(f"silent drop in the entry path: {tok.get('symbol')} {self._tl.sig}")

    def _entry_body(self, tok, snap):
        self._tl.mint = tok.get("mint")
        if self.over_cap():
            self._nope("over_cap")
            return
        reoffer = str(snap.get("note") or "").startswith("re-offer")
        if reoffer and activity(tok) == "asleep":
            self._nope("reoffer_asleep")
            return   # asleep follow-up: free check first, no chart fetch, no AI call, stays queued (Grok #8 19:29Z)
        try:
            tv = trust_tape(tape_view(self.desk, tok.get("mint")), snap.get("coin"))
            if tv:
                snap["live_tape"] = tv
        except Exception:
            log.exception("ai tape view failed")
        why_rug = rug_block(snap.get("live_tape"), snap.get("soft_flags"), self.cfg.get("rug_screen"))
        why_rug = self._dev_bag_memory(tok.get("mint"), why_rug, snap.get("live_tape"))
        if not why_rug and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call"):
            why_rug = launch_block(tok, self.cfg.get("rug_screen"))
        lt0_ = snap.get("live_tape") if isinstance(snap.get("live_tape"), dict) else {}
        if not why_rug and lt0_.get("dev_sold_warn"):
            # Dev sold: the AI weighs it with the story (Jack "it's huge news Israel new prime come on"). A news/meta story
            # is looked up so the AI sees both sides. Graded on src.dev_sold / src.news_override in net $.
            story_ = self._news_story(tok) if self.cfg.get("news_override", True) else None
            snap["dev_sold"] = lt0_["dev_sold_warn"]
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["dev_sold"] = True
                if story_:
                    tok["_src"]["news_override"] = story_
            if story_:
                snap["news_override"] = story_
            log.info("AI_DEV_SOLD_ASK %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"),
                                                       "dev": lt0_.get("dev"), "story": story_,
                                                       "survivor": bool(lt0_.get("dev_exit_survivor"))}))
        if why_rug:
            self._nope("rug_screen")
            with self.lock:
                self.state["watch"].pop(tok.get("mint"), None)
                # NOT ASKED (Dec 10 miss trace, 17:35-22:28Z: 69 runners missed, 31 ended on asked_recently): consider()
                # stamps "asked" before this screen, so a coin blocked here (no AI call) was locked out for reask_min (10 min)
                # even when the tape changed on the next scan (Nestle +295%: rug_screen 5x, asked_recently 11x). The screen
                # is free; re-check it every scan.
                self.asked.pop(tok.get("mint"), None)
            log.info("AI_RUG_BLOCK %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"), "why": why_rug,
                                                    "dev": (snap.get("live_tape") or {}).get("dev")
                                                    if isinstance(snap.get("live_tape"), dict) else None}))
            if why_rug.startswith("no live tape"):
                self._pool_watch(tok)   # shadow: watch the pool so blind coins can get a tape (desk/poolwatch.py)
            return
        if self._fresh_lane(tok, snap):
            return   # fresh coin nobody is talking about yet: wait for the build (re-checked when offered again)
        fresh_call = (tok.get("_src") or {}).get("lane") == "fresh"
        if fresh_call and "fresh_call" not in snap:
            snap["fresh_call"] = ("FRESH CALL (re-offered from your watchlist): young curve coin that nobody on X was posting "
                                  "when we first saw it. Your job is only the entry: BUY if it is basing with real buyers now.")
        # BEST CALLS ONLY (Jack Dec 10 7:17 AM CT card "fresh coins only"; 7:19 AM "the call bot presents the best of the
        # best ... the AI finds the entry"): the AI only works fresh calls (young curve coin, X silent) and top-scored calls
        # (call_score >= best_min). Everything else logs AI_SHADOW_PATH, no AI call, no buy. Manual/desk buys still go through.
        fl_ = self.cfg.get("fresh_lane") or {}
        best = float(fl_.get("best_min", 45))
        try:
            sc_ = float((tok.get("_src") or {}).get("call_score"))
        except (TypeError, ValueError):
            sc_ = None
        if (fl_.get("only") and not fresh_call and sc_ is not None and best - 10 <= sc_ < best
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            # X HOT = +10, BONUS ONLY (Grok #8 13:24Z, 557 desk trades: >= 3 CA posts in 5 min and >= half of the 6 h peak
            # 5 min -> -$0.09/trade vs -$0.63, both halves). One X read, only for calls 10 points short of the bar.
            xh_ = self._x_heat(tok)
            if xh_ and str(xh_.get("heat") or "").startswith("hot"):
                # hot_unverified counts too (a one-page read can't see the peak; Grok 13:26Z); it still gets half size below
                sc_ += 10
                tok["_src"] = dict(tok.get("_src") or {}, call_score=sc_, x_hot=10, x_hot_heat=xh_.get("heat"))
        # VOLUME (Jack Dec 10 7:43 AM CT "we should never not be trading"): the bar was 75 and the AI saw 4 calls in 23 min
        # (65 shadowed). At 45 the AI sees most vetted calls and judges each from the whole picture; shadow logs the rest.
        # WATCHED COINS GET ASKED (Jack Dec 10 10:07 AM CT "Come on": durio ran +221% while its 6 watch looks, momentum
        # triggers like "29 SOL bought in 30 s, pool holding", all died here as AI_SHADOW_PATH: a watch re-offer carries no
        # call_score. 48 watch looks shadowed 14:15-16:07Z incl. durio, QTC +52%, Calypso). A watch look is the momentum
        # moment we watched for: the AI judges it; rug screen, big/old and the value>=50 + setup gate still apply.
        watch_ok = fl_.get("watch_asks", True) and (tok.get("_src") or {}).get("signal") == "watch_entry"
        # CALL ROOM (Jack's Telegram room, desk/callroom.py): a room call is always asked; the AI judges it with the caller
        watch_ok = watch_ok or bool((tok.get("_src") or {}).get("room"))
        if (fl_.get("only") and not fresh_call and not watch_ok and not (sc_ is not None and sc_ >= best)
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            log.info("AI_SHADOW_PATH %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"),
                                                      "signal": (tok.get("_src") or {}).get("signal"), "price": tok.get("price_usd"),
                                                      "stage": tok.get("stage"), "age_min": tok.get("pair_age_min"),
                                                      "chg_5m": tok.get("chg_5m"), "chg_1h": tok.get("chg_1h")}))
            self._nope("fresh_only")
            return
        # NO QUICK FLIPS ON BIG/OLD COINS (Jack Dec 10 7:48 AM CT: "quick flipping these big coins like Quantum Pepe and
        # Pois, you're not going to be able to do that. That's coins you got to hold for hours or days"). The bot's edge is
        # quick flips on fresh coins; big/old coins (same line as the slow exit clock) log AI_SHADOW_PATH until a
        # sentiment-backed hold brain is proven. Dec 10 AM: QEPE ($724k, 14 h) -$2.36, Pois ($1.2M) -$0.93.
        bo_ = self.cfg.get("big_old_skip", True)
        if (bo_ and not fresh_call and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            ec_ = self.cfg.get("exit_clock") or {}
            mc_, _ = self._mcap_of(tok)
            try:
                ag_ = float(tok.get("pair_age_min") or 0)
            except (TypeError, ValueError):
                ag_ = 0.0
            # SMALL OLD COINS ARE NOT BIG/OLD (Dec 10 noon loop: SUKI, $16.8k curve coin 7.7 h old, refused at value 50 as
            # big_old_flip). Jack's big/old line was about slow $300k+ holds (Quantum Pepe, Pois); a small coin that wakes
            # up after hours is a thin-pool flip ("look everywhere, old and new charts", Dec 9). Grok #8 18:06Z: old coins
            # rug less (0 of 98 closes <= -50% vs 13 of 173 young); their risk is stop gaps and fading wakes.
            bo_hit_ = self._is_big_old(mc_, ag_)
            if not bo_hit_ and ag_ >= float(ec_.get("old_min", 360)):
                snap["old_small"] = ("THIN OLD POOL (6 h+ old, under $50k): a wake-up flip, not a hold. Size small to the pool, "
                                     "take the first push, exit fast if the wake fades; stops can gap on a thin pool.")
            if bo_hit_ and bo_ == "story" and self.pace_ahead():
                # BUDGET (Grok #8 15:07Z): big/old asks wait while spend runs ahead of an even daily pace, so fresh-coin
                # asks and the exit judge never lose the cap to them
                self._nope("big_old_pace")
                return
            if bo_hit_ and bo_ == "story":
                # STORY HOLDS ONLY (Jack Dec 10 7:48 AM CT: big coins "you got to hold for hours or days, sometimes weeks";
                # 9:02 AM CT "Why are so few trades happening now?"): big/old coins reach the AI again, but only a
                # conviction_hold buy on a live, un-run story is allowed (checked after the answer). No quick flips here.
                tok["_big_old"] = True
                snap["big_old"] = (("BIG/OLD COIN (mcap $300k+ or 6 h+ old): these move slowly and rug less (old coins lost "
                                    "-$0.94/trade vs -$3.57 young). A clean flip setup (held floor, buyers leading) is a BUY at "
                                    "smallest size; a live un-run story (story_score 70+) is a conviction_hold for hours.")
                                   if self.cfg.get("big_old_flip_small", True) else
                                   ("BIG/OLD COIN (mcap $300k+ or 6 h+ old): no quick flips on these, they move slowly. BUY only "
                                   "as mode conviction_hold (story_score 70+, story alive and growing, holders/flow steady, "
                                   "not already run) to hold for hours; otherwise WATCH or SKIP."))
            elif bo_hit_:
                log.info("AI_SHADOW_PATH %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"), "why": "big_old",
                                                          "signal": (tok.get("_src") or {}).get("signal"), "price": tok.get("price_usd"),
                                                          "mcap": mc_, "age_min": ag_, "chg_5m": tok.get("chg_5m"), "chg_1h": tok.get("chg_1h")}))
                self._nope("big_old")
                return
        # NO CHASING PUMPS (Jack Dec 10 6:04 AM CT "Why would you buy coins that have already pumped"). Dec 10 overnight:
        # coins already +300% in 1h at entry were -$2.76/trade, and watch re-offers of coins first called on a +25% 5m
        # candle were 38 trades -$91.69. A coin already up 100%+ in 1h or 25%+ in 5m is never bought on the call: it goes
        # on the watchlist, and comes back once it is off its high and basing with 5m money coming back in (#221); the
        # AI judges the floor. No fixed pullback depth (Jack 6:19 AM CT).
        pw = self.cfg.get("pump_watch") or {}
        sig = (tok.get("_src") or {}).get("signal")
        try:
            c1h, c5m = float(tok.get("chg_1h") or 0), float(tok.get("chg_5m") or 0)
        except (TypeError, ValueError):
            c1h = c5m = 0.0
        pumped_now = c1h >= float(pw.get("chg_1h", 1e9)) or c5m >= float(pw.get("chg_5m", 1e9))
        # MICRO CAPS SWING (Jack Dec 10 7:54 AM CT: "these 200, 300% are coins at 5 to 20,000 market cap ... these swings are
        # going to be huge percentage-wise"): $5k -> $20k is +300% and not a top. Under pump_watch.micro_mcap the % gates
        # don't apply; the AI judges the run in dollars of market cap (snap['run']).
        try:
            mc_now = float(tok.get("mcap") or 0)
        except (TypeError, ValueError):
            mc_now = 0.0
        if 0 < mc_now < float(pw.get("micro_mcap", 30000)):
            pumped_now = False
        if not pw.get("on", True):
            # NUANCE LEADS (Jack Dec 10 7:57 AM CT "the nuance of trading is what's so crucial ... instead of 25%, 30%, up
            # this much percent"): no forced watchlist on a % move. The AI sees the run in market-cap dollars (snap['run'],
            # 'already_ran') and the chart, and says WATCH itself when it is a top.
            pumped_now = False
        if pw and pumped_now and sig == "watch_entry" and not fresh_call:
            # WATCH PATH HOLE (Jack 6:14 AM CT "YALL are buying TOPS!!!": LOSS bought 06:11 CT at 1h +422% as a
            # watch re-offer; coins put on watch before #218 had no 'pumped' mark). A pumped coin from the watchlist is
            # bought only after the 25% pullback, and never on a +25% 5m candle.
            with self.lock:
                w = self.state["watch"].get(tok["mint"]) or {}
                if w:
                    w["pumped"] = True
                    w.setdefault("off_high_pct", float(pw.get("off_high_pct", -5.0)))
            oh = self.off_high(tok, w) if w else 0.0
            if c5m >= float(pw.get("chg_5m", 1e9)) or oh > float(pw.get("off_high_pct", -5.0)):
                log.info("AI_PUMP_WATCH %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok["mint"], "chg_1h": c1h,
                                                         "chg_5m": c5m, "path": "watch_entry", "off_high": round(oh, 1)}))
                self._nope("pump_watch")
                return
        if (pw and sig not in ("manual", "desk_call", "watch_entry") and pumped_now and not fresh_call):
            m_ = tok["mint"]
            with self.lock:
                w = self.state["watch"].get(m_)
                if w is None and len(self.state["watch"]) < int(self.cfg["watch_max"]):
                    w = self.state["watch"][m_] = {
                        "symbol": tok.get("symbol"), "t0": time.time(), "px0": tok["price_usd"], "liq0": tok.get("liq_usd"),
                        "looks": 0, "last_look": 0.0, "hi": 0.0, "lo": 0.0,
                        "watch_for": f"already pumped (1h {c1h:+.0f}%, 5m {c5m:+.0f}%): wait for a pullback that holds a floor with buyers coming back (any depth; judge the floor, not a number)",
                        "src": {k: v for k, v in (tok.get("_src") or {}).items() if k != "score_parts"}}
                if w is not None:
                    w["pumped"] = True
                    w["off_high_pct"] = float(pw.get("off_high_pct", -5.0))
            log.info("AI_PUMP_WATCH %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "chg_1h": c1h, "chg_5m": c5m}))
            self._nope("pump_watch")
            return
        # YOUNG LAUNCHES WAIT (Jack Dec 9 5:46 PM CT "dial in these trades"): since 5 PM, 6 buys under 5 min old = 0 wins,
        # -$38.10 (Every, Neuralese, SpiderMan, SATOSHI, Huandog, Vyro); 9-22 min old 4/4 green. Earlier today <5 min:
        # 6 trades, 1 win, -$27.62. Not a skip: the code puts the coin on the watchlist and offers it again once it is
        # young_watch_min old and the watch trigger fires (momentum / bounce / buying speeding up).
        ym = self.cfg.get("young_watch_min")
        age = tok.get("pair_age_min")
        if (ym and age is not None and float(age) < float(ym) and not fresh_call
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            m_ = tok["mint"]
            with self.lock:
                if m_ not in self.state["watch"] and len(self.state["watch"]) < int(self.cfg["watch_max"]):
                    self.state["watch"][m_] = {"symbol": tok.get("symbol"), "t0": time.time(), "px0": tok["price_usd"],
                                               "liq0": tok.get("liq_usd"), "looks": 0, "last_look": 0.0, "hi": 0.0, "lo": 0.0,
                                               "age0": float(age), "watch_for": f"launch {float(age):.0f} min old: wait until {float(ym):.0f}+ min and moving",
                                               "src": {k: v for k, v in (tok.get("_src") or {}).items() if k != "score_parts"}}
            self._nope("young_watch")
            return
        try:
            c1h_e_ = float(tok.get("chg_1h") or 0)
        except (TypeError, ValueError):
            c1h_e_ = 0.0
        try:
            age_e_ = float(tok["pair_age_min"]) if tok.get("pair_age_min") is not None else 0.0
        except (TypeError, ValueError):
            age_e_ = 0.0
        if (tok.get("stage") == "bonding_curve" and c1h_e_ >= float(self.cfg.get("curve_ran_1h", 50))
                and age_e_ >= float(self.cfg.get("curve_ran_age_min", 60))   # under 1 h old the '1h move' is just the launch
                and self.cfg.get("curve_ran_block", True)
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            # NO TOPS ON THE CURVE (Jack Dec 11 9:23 AM CT "You have to stop trading bad"; Dec 10 6:04 AM CT "why would you
            # buy coins that have already pumped"): bonding-curve coins an hour+ old bought after +50% or more in the last
            # hour, Dec 10 14Z - Dec 11 11Z: 25 trades -$20.31, red in both halves (-13.98 / -6.33); the same coins under +50%
            # made +$3.91 on 22. Today Patrick (22 h old curve, +233% 1h, $6.7k) lost -$7.79 at the -35% floor. Coins under
            # 1 h old are left alone (their '1h move' is just the launch). Refused before the AI ask (no spend); the coin is asked again once its hour
            # cools under the line. Flip off: ai_trader.curve_ran_block.
            log.info("AI_CURVE_RAN %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"), "chg_1h": round(c1h_e_)}))
            self._nope("curve_ran")
            return
        cw = self._chart(tok, ttl=180) if reoffer else self._chart(tok)   # follow-ups: one candle fetch per coin per 3 min
        if cw:
            snap["chart"] = cw
        orig_sv = None
        if reoffer:
            if not cw or "floor is forming" not in cw:
                self._nope("reoffer_no_floor")
                return   # no floor yet: stays queued, no AI call spent
            with self.lock:
                orig_sv = self.skipped_vertical.pop(tok["mint"], None)
        # NO-BUY NUDGE (Jack Dec 9 2:02 PM CT "fix it every minute"): after 1:42 PM the AI skipped 52 calls in a row again.
        # When it has not bought for a while, say so in the ask; the AI still decides.
        last_buy = max([(r.get("opened_ts") or 0) for r in self.state["open"].values()]
                       + [self.state.get("last_buy_ts") or 0])
        idle = (time.time() - last_buy) / 60 if last_buy else 999
        nudge = ""
        if idle >= self.cfg.get("nudge_idle_min", 12):
            nudge = (f"NOTE: you have not bought anything for {min(int(idle), 999)} minutes. Jack wants steady trading, but "
                     "never a gamble: look hard for a real setup in this coin; BUY only if you can name one.\n")
        # STORY AT THE ENTRY (Jack Dec 10 7:53 AM CT, TOEVID19 sold -23% on flow numbers alone): the AI reads the coin's name
        # and the actual X posts before it decides, not only after a buy. One cached read (2-10 min) per coin.
        xs_ = tok.pop("_x_pre", None) or (self._x_heat(tok) if self.cfg.get("story_read", True) else None)
        if xs_ and xs_.get("news_domains") and isinstance(tok.get("website"), str):
            # the coin's own website is not news (Grok #8 14:35Z)
            wd_ = tok["website"].lower().split("//", 1)[-1].split("/", 1)[0].removeprefix("www.")
            xs_ = dict(xs_, news_domains=[d for d in xs_["news_domains"] if d != wd_])
        if xs_ and xs_.get("scam_domains") and isinstance(tok.get("_src"), dict):
            # SCAM LINKS ARE NOT A COIN SIGNAL (15:21Z round: the same drainer reply-spam - pumq-live.pro, comactivgmgn.top,
            # pumpfun-christmas-reward.onrender.com - sat under Punch, JOB, Pois, neet, MANIFEST, Suzy, FUNNY, Chadmas: 14
            # refusals in 30 min. Grok #8 14:55Z was right: it lands under any coin getting talk). The links stay out of
            # news_domains; the buy is capped to the smallest size and logged src.scam_x for the grade. Never a refusal.
            tok["_src"]["scam_x"] = True
            log.info("AI_SCAM_X %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"),
                                                 "domains": list(xs_.get("scam_domains") or [])[:5]}))
        tok["_x0"] = xs_   # the X read at this look: a pass's watch fires again if the story builds from here (#268)
        snap["story"] = {"name": tok.get("name"), "symbol": tok.get("symbol"), "socials": tok.get("socials"),
                         "website": tok.get("website"), "dex_paid": bool(tok.get("dex_paid")), "boosts": tok.get("boosts"),
                         "x": ({k: xs_.get(k) for k in ("heat", "authors", "posts", "texts", "news_domains", "first_post_min_ago")}
                               if xs_ else "no X read")}
        bwq_ = buyer_wallets(self.desk, tok.get("mint"))
        if bwq_:
            snap["buyer_wallets"] = bwq_
        try:   # ENTRY TELLS, log only (Grok #8 03:52Z on the 35 never-green Dec 11 buys): graded by CT day, both halves
            tl_ = entry_tells(self.desk, tok, snap.get("holders"), bwq_, xs_)
            if tl_:
                tok.setdefault("_src", {})["tells"] = tl_
        except Exception:
            pass
        snap["idea_history"] = self._idea_history(tok)
        try:
            c1_ = float(tok.get("chg_1h") or 0)
        except (TypeError, ValueError):
            c1_ = 0.0
        try:
            mc1_ = float(tok.get("mcap") or 0)
        except (TypeError, ValueError):
            mc1_ = 0.0
        if c1_ > -100 and mc1_ > 0:
            # RUN IN DOLLARS, NOT % (Jack Dec 10 7:54 AM CT): +300% on a $5k coin is $5k -> $20k, normal launch movement.
            snap["run"] = (f"market cap about ${mc1_ / (1 + c1_ / 100) / 1000:,.1f}k an hour ago -> ${mc1_ / 1000:,.1f}k now "
                           f"({c1_:+.0f}%). Judge the run by market cap: under ~$30k, swings of a few hundred percent are normal "
                           "for a launch and are not a top by themselves; dips of 20-40% are normal too.")
        if c1_ >= 100 and not fresh_call and mc1_ >= float((self.cfg.get("pump_watch") or {}).get("micro_mcap", 30000)):
            # ALREADY RAN (Jack 6:04/6:14 AM CT "YALL are buying TOPS"; TOEVID19 7:49 AM bought at 1h +392%, 6% off high)
            snap["already_ran"] = (f"This coin already ran {c1_:.0f}% in the last hour to a ${mc1_ / 1000:,.0f}k market cap. "
                                   "A small pullback on a run like this is usually the top, not the entry. BUY only if the "
                                   "chart shows a real reset and a floor that held with buyers coming back, or the story "
                                   "is strong enough that the run is just starting; otherwise WATCH.")
        # SIZE IS THE AI'S CALL (Jack Dec 10 7:57 AM CT): the soft cautions that used to halve size in code after the
        # buy are shown to the AI before it decides; it sizes from the whole picture. Rug-linked halvings stay in code.
        notes_ = []
        try:
            lk_ = self._lookalikes_note(tok, snap.get("live_tape"))
            if lk_:
                notes_.append(lk_)
        except Exception:
            log.exception("lookalikes note failed")
        try:
            lmn_ = self._loss_memory_note()
            if lmn_:
                notes_.append(lmn_)
        except Exception:
            log.exception("loss memory note failed")
        lt0 = snap.get("live_tape") if isinstance(snap.get("live_tape"), dict) else {}
        b30_, b5_ = int(((lt0.get("30s") or {}).get("buyers")) or 0), int(((lt0.get("5m") or {}).get("buyers")) or 0)
        if b30_ >= 15 and b5_ and b30_ >= 0.6 * b5_:
            notes_.append(f"buyer burst: {b30_} of {b5_} 5m buyers came in the last 30 s (Dec 9: bursts held both rugs)")
        if tok.get("stage") == "bonding_curve" and not fresh_call:
            notes_.append("not bonded yet and not a fresh launch: curve coins mid-life lost the most Dec 9-10")
        s30_ = lt0.get("30s") or {}
        curve_ = tok.get("stage") == "bonding_curve"
        # fresh ~180 s flow at the ask (Grok #8 17:46Z: flow fields were only set at scan time, stale on watch looks);
        # no fresh flow = unknown (None), so the grade keeps three groups: sellers / buyers / unknown
        fb_ = fs_ = None
        try:
            sm_ = getattr(self.desk, "smart", None)
            fr_ = sm_.features(tok) if sm_ is not None and hasattr(sm_, "features") else {}
            if fr_.get("flow_buy_sol") is not None:
                fb_, fs_ = fr_.get("flow_buy_sol"), fr_.get("flow_sell_sol")
                tok.update({k: fr_[k] for k in ("flow_buy_sol", "flow_sell_sol", "flow_n", "flow_buyers") if k in fr_})
        except Exception:
            pass
        try:
            sa_flow = (float(fs_) > float(fb_)) if (curve_ and fb_ is not None and fs_ is not None) else (None if curve_ else False)
        except (TypeError, ValueError):
            sa_flow = None
        sa_30s = curve_ and float(s30_.get("sol_sold") or 0) > float(s30_.get("sol_bought") or 0)
        # both windows logged for the grade (Grok #8 17:44Z: the tested split was the scanner's ~180 s flow, not 30 s)
        tok["_sellers_ahead"] = {"flow": sa_flow, "30s": bool(sa_30s)}
        if sa_flow:
            # SELLERS AHEAD ON A CURVE COIN (Grok #8 17:41Z, scanner flow window, held out-of-sample: +15% first 25-30% vs
            # 50-58% when buyers lead; never green ~50% vs ~23%). Not a skip: the AI sees it and times or sizes the entry.
            notes_.append(f"sellers ahead on the recent flow ({float(fs_):.1f} SOL sold vs {float(fb_):.1f} bought): on curve "
                          "coins this entry hit +15% first about half as often as a buyers-ahead entry; WATCH for the "
                          "first look where buyers lead, or size small")
        # QUICK FLIP PATH (Jack Dec 10 2:13 PM CT "quick flips is ok, find the opportunity, grow the confidence"; Grok #8
        # 20:16Z on 277 AI trades): a watched reset holding a higher low (47/41% hit +15% vs 36/32%), buyers leading the 5m
        # SOL flow (42% vs 16%) and a pool for a clean fill (liq >= $15k: 39% vs 21%). All three = a clean +15% path: the
        # AI is told so (score lift to a small-size 50, never a gate). Logged on src.flip_path for the net-$ grade.
        # DUST BUYERS (PQC Dec 10 20:25Z: "53 distinct buyers, 1.87 SOL in" = 0.035 SOL each, 1,476 buys vs 75 sells in 5m:
        # a volume bot, not demand; bought on flip_path, -19% in 2.5 min). 20+ buyers averaging under 0.1 SOL is not
        # "buyers leading": no flip path, and the AI is told what it is.
        rm_ = (tok.get("_src") or {}).get("room")
        if isinstance(rm_, dict):
            notes_.append(f"CALL ROOM: called by {rm_.get('caller') or 'someone'}"
                          f"{' (one of Jack trusted callers)' if rm_.get('trusted') else ''} in Jack's Telegram call room "
                          f"{rm_.get('min_ago')} min ago (called {rm_.get('times_called')}x). Room calls bought blind lost "
                          "about 10% a trade in Oct; the call is a lead, not a reason. Judge the entry like any coin; a "
                          "trusted caller is a real plus, and a coin already pumped since the call is late.")
        if snap.get("dev_sold"):
            notes_.append(f"DEV SOLD: the {snap['dev_sold']}. Weigh it, it is not a veto: on our Dec 10 calls 4 of 30 "
                          "dev-sold coins hit +15% first and 23 hit -15% first, so without a reason the crowd carries it "
                          "anyway it leans toward SKIP or a small size.")
        if not snap.get("news_override"):
            # every ask, not only dev-sold ones (Jack 3:15 PM CT, Eisenkot vs BODEN): the AI called Eisenkot "generic launch
            # name, no news" while 3 coins carried the new Israeli PM's name. A free wave check, logged on src.meta_wave.
            wv_ = self._meta_wave(tok)
            if wv_:
                snap["news_override"] = wv_
                if isinstance(tok.get("_src"), dict):
                    tok["_src"]["meta_wave"] = wv_
        if snap.get("news_override"):
            notes_.append(f"NEWS COIN: this coin is riding a story ({snap['news_override']}). A coin on real news is "
                          "carried by the crowd, not the dev. Judge the story (how big, how new, has it already run, is "
                          "this the main ticker or a late copy) and the live flow. Big political/world-news names can run "
                          "for days (BODEN ran for weeks on one name); early dumps on these are normal. Main-ticker tells (Grok): "
                          "the earliest news/caller posts carry its CA, it has the most distinct X authors and the deepest "
                          "pool; copies come minutes later with fewer authors and often a dev bag. Runs that last hours keep "
                          "adding NEW authors after 15-30 min; a 20-min pop peaks in authors in the first 10. These add size "
                          "or hold time to the main ticker; they never make a copy a skip on their own.")
            try:
                ch1_ = float(tok.get("chg_1h") or 0)
            except (TypeError, ValueError):
                ch1_ = 0.0
            if ch1_ >= float(self.cfg.get("copy_ran_1h", 300)) and "meta:" in str(snap.get("news_override")):
                # COPY THAT ALREADY RAN (Grok #8 11:23Z): watch entries at 1h +300%+ were green when not a copy (n19
                # +$0.53/tr, both halves) and red on meta-wave copies (n5 -$6.54/tr: Punch, Jack rugs, QLINK), all from
                # the last 6 h, so a weight and a log (src.copy_ran), not a gate. Grade by CT day.
                if isinstance(tok.get("_src"), dict):
                    tok["_src"]["copy_ran"] = round(ch1_)
                notes_.append(f"COPY THAT ALREADY RAN: one of several same-name coins and already 1h +{ch1_:.0f}%. "
                              "Tonight these lost (5 trades, -$6.54 each, 2 rugs) while 300%+ coins that were not "
                              "copies made money. Unless this is clearly the main ticker, lean WATCH or the smallest size.")
        lt_ = snap.get("live_tape") if isinstance(snap.get("live_tape"), dict) else {}
        if lt_.get("dev_exit_survivor"):
            # DEV EXIT SURVIVOR (Eisenkot Dec 10): the dev sold the whole bag and the crowd kept buying after. Logged on
            # src.dev_exit for the net-$ grade against the 30 dev-sold blocks (4 hit +15% first vs 23 hit -15% first).
            dv_ = lt_.get("dev") or {}
            af_ = dv_.get("after") or {}
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["dev_exit"] = True
            notes_.append(f"DEV EXITED: the dev sold {float(dv_.get('sold_tok_frac') or 0):.0%} of their bag "
                          f"{float(dv_.get('since_last_sell_s') or 0) / 60:.0f} min ago and the crowd kept buying after "
                          f"({af_.get('buyers')} buyers, {af_.get('sol_bought')} SOL in vs {af_.get('sol_sold')} out). "
                          "There is no dev bag left to dump. Most dev-sold coins still die, so judge whether real demand "
                          "is carrying it on its own, and size small unless the story is strong.")
        # ONE-SIDED THIN BURST (Dec 10 deep dive, 27 closes): entries where a handful of wallets just bought 2+ SOL in 30 s
        # and nobody sold: Carlow, QuantOS, qSOL, trust re-buy = 4 trades, 0 wins, -$18.81, each down 10-30% within
        # 1-3 min. Winners (NYX 13 buyers/10 sellers, ABTC 32/35, ALPHABET 6/4) were bought into two-sided flow. A note
        # for the AI (wait for the burst to get sold into and hold), never a gate. Logged on src.thin_burst.
        try:
            t30_ = ((snap.get("live_tape") or {}).get("30s") or {})
            # Grok #8 22:00Z (182 trades with tape0): one-sided = sold <= 0.2x bought; two-sided 0.2-0.6x was the cleanest
            # mix (n39, hit +15% 44%, never green 8%)
            thin_ = (float(t30_.get("sol_sold") or 0) <= 0.2 * float(t30_.get("sol_bought") or 0)
                     and 0 < int(t30_.get("buyers") or 0) <= 9 and float(t30_.get("sol_bought") or 0) >= 2)
        except (TypeError, ValueError):
            thin_ = False
        try:   # THIN TAPE tag (Jack Dec 11 9:27 PM CT "things can slow moon"): few trades in 30 s; a weight, graded apart
            n30_ = int(t30_.get("buyers") or 0) + int(t30_.get("sellers") or 0)
            if 0 < n30_ <= 6:
                tok.setdefault("_src", {})["thin_tape"] = n30_
        except (TypeError, ValueError, NameError):
            pass
        if thin_:
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["thin_burst"] = True
            notes_.append(f"ONE-SIDED THIN BURST: {t30_.get('buyers')} wallets bought {t30_.get('sol_bought')} SOL in the "
                          f"last 30 s and only {t30_.get('sol_sold')} SOL sold. Today every entry into a burst like this (4 of 4) "
                          "dropped 10-30% within 3 minutes once those wallets sold. The cleanest entries come in two-sided "
                          "flow (sold 0.2-0.6x of bought, buyers still leading 5m, price holding above the burst base): "
                          "prefer WATCH for that look, unless the story is strong.")
        # CURVE UNDER 1 H (Grok #8 22:00Z, 287 trades): -$223.92 of -$290.44, -$2.57/trade, 30% fast dumps, and sized
        # BIGGER than graduated ($18.8 vs $15.6). Size note, not a gate; X talk or a holder spread adds size back.
        try:
            age_ = float(tok.get("pair_age_min") or 0)
        except (TypeError, ValueError):
            age_ = 0.0
        if tok.get("stage") == "bonding_curve":
            ps_ = (snap.get("live_tape") or {}).get("pool_sol") if isinstance(snap.get("live_tape"), dict) else None
            if ps_ is not None and isinstance(tok.get("_src"), dict):
                tok["_src"]["bonded_pct"] = round(min(100.0, float(ps_) / 85.0 * 100), 1)
            if age_ < 60:
                if isinstance(tok.get("_src"), dict):
                    tok["_src"]["young_curve"] = True
                notes_.append("YOUNG CURVE COIN (under 1 h on the bonding curve): over our last 287 trades this group lost "
                              "most of the money (-$2.57 per trade, 30% dumped -20% within 3 min). Size it at about 0.6x "
                              "of a graduated coin's size; real X talk or a wide holder spread can earn the size back. "
                              "Missing X is not a reason to skip.")
        try:
            t5_ = ((snap.get("live_tape") or {}).get("5m") or {})
            nb_, sb_ = int(t5_.get("buyers") or 0), float(t5_.get("sol_bought") or 0)
            dust_ = nb_ >= 20 and sb_ / max(nb_, 1) < float(self.cfg.get("dust_buy_sol", 0.1))
            fp_ = ((tok.get("_src") or {}).get("signal") == "watch_entry" and not dust_
                   and sb_ > float(t5_.get("sol_sold") or 0)
                   and float(tok.get("liq_usd") or 0) >= 15000)
        except (TypeError, ValueError):
            dust_, fp_ = False, False
        if dust_:
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["dust_buyers"] = True
            notes_.append(f"DUST BUYERS: {nb_} buyers in 5m averaging {sb_ / max(nb_, 1):.3f} SOL each looks like a volume "
                          "bot spraying tiny buys, not real demand. Do not count these as buyers leading; judge the coin "
                          "on the real-size flow only.")
        # TWO-SIDED ENTRY (Grok #8 22:44Z, Jack 4:42 PM CT "grow the bot's confidence"): watch_entry buys where the 30 s
        # tape was two-sided (sold 0.2-0.6x of bought) and 5m SOL bought > sold: n22, hit +15% 50%, fast dump 14%, vs 38%
        # / 29% for the other watch buys. The watch's 40-49 'not yet' answers were a coin flip; this is the extra fact that
        # makes it a small BUY. A score lift, never a gate. Logged on src.two_sided; not yet confirmed out of sample.
        try:
            tw_ = ((snap.get("live_tape") or {}).get("30s") or {})
            b30_, s30_ = float(tw_.get("sol_bought") or 0), float(tw_.get("sol_sold") or 0)
            two_ = ((tok.get("_src") or {}).get("signal") == "watch_entry" and b30_ > 0 and 0.2 * b30_ <= s30_ <= 0.6 * b30_
                    and float(t5_.get("sol_bought") or 0) > float(t5_.get("sol_sold") or 0) and not dust_)
        except (TypeError, ValueError, NameError):
            two_ = False
        if two_:
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["two_sided"] = True
            notes_.append(f"TWO-SIDED ENTRY IS ON: in the last 30 s sellers hit it ({s30_:.1f} SOL sold) and buyers absorbed "
                          f"it ({b30_:.1f} SOL bought), and 5m SOL still leads. That is the healthy entry our data likes best "
                          "(half of these hit +15%, few dumped fast). If you were leaning WATCH at 40-49, this is the fact that "
                          "makes it a small BUY at 50 with a named setup, unless you see a real problem.")
        if fp_:
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["flip_path"] = True
        if fp_:
            notes_.append("QUICK FLIP PATH IS ON: the watched reset is holding its higher low, buyers lead the 5m SOL flow "
                          "and the pool is deep enough for a clean fill. A quick flip needs only this path to +15%, not a "
                          "story: unless you see a real problem (sellers dumping, rug signs, vertical), this is a small-size "
                          "BUY at 50. A story or X talk adds size; a missing story or zero X never lowers the score.")
        # SURGE30 (Grok #8 00:22Z): share of the 5m SOL bought that landed in the last 30 s. After 15Z, surge >= 0.4 was
        # n17 -$3.46/tr vs n18 +$0.34. Logged only (src.surge30), graded by CT day before it becomes a note.
        try:
            b5s_ = float(t5_.get("sol_bought") or 0)
            if b5s_ > 0 and isinstance(tok.get("_src"), dict):
                tok["_src"]["surge30"] = round(float(tw_.get("sol_bought") or 0) / b5s_, 3)
        except (TypeError, ValueError, NameError):
            pass
        # PNL-TEMPLATE CALLER RING (Grok #8 00:22Z, CUP -3.81: '$38K -> 81K, 2X' posts by several accounts): 3+ authors
        # posting 'entry -> now' brag templates is a caller ring cashing out on followers. A size/exit note, never a gate.
        ring_ = _pnl_ring_authors((xs_ or {}).get("texts") if isinstance(xs_, dict) else None)
        if len(ring_) >= int(self.cfg.get("pnl_ring_min", 3)):
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["pnl_ring"] = len(ring_)
            notes_.append(f"CALLER-RING PNL TEMPLATES: {len(ring_)} X accounts posted 'entry -> now / Nx' brag posts. That is "
                          "a call group showing off a pump it already sold into, and their followers are the exit liquidity. "
                          "If you still BUY, use about half your normal size and plan to sell all at the first green.")
        if other_curve(tok, self.cfg.get("rug_screen")):
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["other_pad"] = str(tok.get("dex") or "other")
            notes_.append(f"OTHER LAUNCHPAD: this coin is on a {tok.get('dex') or 'non-pump.fun'} bonding curve, not pump.fun. "
                          "A curve has no LP to pull, and these calls ran +50% more often than pump.fun ones (31% vs 22% on "
                          "Dec 10) but also died more often (51% vs 40% ended -50%). Judge it like any curve coin; a BUY "
                          "fills at the smallest size until we have our own results on them.")
        efl_ = entry_flags(tok, snap.get("live_tape"), float(self.cfg.get("entry_flags_young_min", 180)))
        tok["_eflags"] = efl_
        if efl_ and isinstance(tok.get("_src"), dict):
            tok["_src"]["entry_flags"] = efl_   # missing = clean (or no tape); graded by CT day
        if len(efl_) >= int(self.cfg.get("entry_flags_watch", 2)):
            notes_.append("ENTRY CHECK - WORST PROFILE (" + "; ".join(ENTRY_FLAG_WHY[k] for k in efl_) + "). Coins with 2+ of "
                          "these flags were our worst entries: 44 trades, 13% win, -$6.15 per trade, 12 rugs. The coin may "
                          "still be good, the moment is bad: answer WATCH with what would fix it (sellers easing, a higher "
                          "low) so the watchlist re-looks. BUY now only for a real news/story reason, at the smallest size.")
        elif efl_:
            notes_.append("ENTRY CHECK - one red flag: " + ENTRY_FLAG_WHY[efl_[0]] + ". Weigh it; a real setup can beat it.")
        elif snap.get("live_tape"):
            notes_.append("ENTRY CHECK - clean: none of our losing entry flags (sellers hitting it, already ran, vertical "
                          "candle, one-sided burst, thin pool) are on. Clean entries were our best group.")
        if notes_:
            snap["size_notes"] = notes_
        self._pipe("ai_asked")
        try:   # SHADOW BRAIN FIELDS (Grok #8 00:44Z: log them so pace/bots/bags/dev history can be graded); never a gate
            sm_ = getattr(self.desk, "smart", None)
            led_ = getattr(sm_, "led", None)
            bf_ = led_.brain_fields(tok.get("mint")) if led_ is not None and hasattr(led_, "brain_fields") else {}
            if bf_ and isinstance(tok.get("_src"), dict):
                tok["_src"]["brain"] = bf_
        except Exception:
            log.exception("brain fields failed")
        # MEME READ (Jack Dec 11 2:20 PM CT "the name, the picture, if Dex is paid, if people are talking, if it's funny"):
        # the token picture goes to the AI as an image + the creator's description. Input only, never a gate.
        img_ = None
        if self.cfg.get("meme_read", True):
            try:
                from . import memeread
                mr_ = memeread.read(self.desk, tok) or {}
            except Exception as e:
                mr_ = {}
                log.info("AI_MEME_READ_FAIL %s", str(e)[:120])
            img_ = mr_.get("image")
            st_ = snap.get("story") if isinstance(snap.get("story"), dict) else None
            if st_ is not None:
                st_["picture"] = "attached above" if img_ else "not available"
                if mr_.get("description"):
                    st_["description"] = mr_["description"]
            if img_ and isinstance(tok.get("_src"), dict):
                tok["_src"]["meme_img"] = True
            if mr_.get("img_seen") and isinstance(tok.get("_src"), dict):
                tok["_src"]["img_seen"] = mr_["img_seen"]   # shadow: same picture on an earlier coin (copy)
        # TRADE BRAIN (desk/tradebrain.py, Jack Dec 12 9:20 PM CT "ultra smart and learning ... not scared"): our own model's
        # read of this look from market facts only. Always logged with the look; shown to the AI once the brain has proven
        # its ranking on unseen looks (status advise/live).
        tb_f_, tb_pre_ = None, None
        try:
            from . import tradebrain
            tb_f_ = tradebrain.features(tok, snap)
            tb_pre_ = tradebrain.read(tb_f_, "pre")
            if tb_pre_ and tb_pre_.get("status") in ("advise", "live") and self.cfg.get("brain_note", True):
                snap["brain_read"] = tradebrain.note(tb_pre_)
        except Exception:
            log.exception("trade brain pre read failed")
        text_ = nudge + "Candidate coin (JSON). BUY or SKIP?\n" + json.dumps(snap, default=str)
        content_ = ([{"type": "image", "source": {"type": "base64", "media_type": img_["media_type"], "data": img_["data"]}},
                     {"type": "text", "text": "The coin's picture is above.\n" + text_}] if img_ else text_)
        try:
            out = self._call(content_, ENTRY_SCHEMA)
        except Exception as e:
            if not img_:
                raise
            # a picture the API won't take never costs us the ask: retry once on text alone
            log.info("AI_MEME_IMG_REJECTED %s", json.dumps({"symbol": tok.get("symbol"), "err": str(e)[:120]}))
            img_ = None
            if isinstance(tok.get("_src"), dict):
                tok["_src"].pop("meme_img", None)
            out = self._call(text_, ENTRY_SCHEMA)
        if out and out.get("meme_score") is not None and isinstance(tok.get("_src"), dict):
            tok["_src"]["meme_score"] = out.get("meme_score")   # graded: net $ by meme_score at the buy
        if out and out.get("p_take") is not None and isinstance(tok.get("_src"), dict):
            tok["_src"]["p_take"] = out.get("p_take")   # graded: calibration (said % vs real +20-first rate) by bucket
        tb_post_ = None
        anchor_t_ = None
        conv_ = None   # set only when THIS call runs the watch40/watch35 conversion
        g1_half_ = False   # G1 half size, decided on THIS call only (a stale src flag must never size a later look)
        if isinstance(tok.get("_src"), dict):
            tok["_src"].pop("grad_gate_half", None)
        ai_act0_ = (out or {}).get("action")   # the AI's own answer, before any code conversion (G1 grades by path)
        if out:
            try:   # brain read with the AI's own answer as inputs (conviction sizing reads this one)
                from . import tradebrain
                if tb_f_ is not None:
                    tb_f_ = dict(tb_f_, **{k: v for k, v in tradebrain.features({}, None, out).items() if k.startswith("ai_")})
                    tb_post_ = tradebrain.read(tb_f_, "post")
                if isinstance(tok.get("_src"), dict) and (tb_pre_ or tb_post_):
                    tok["_src"]["tbrain"] = {"pre": tb_pre_, "post": tb_post_}
            except Exception:
                log.exception("trade brain post read failed")
            try:   # the target p_take predicts, labelled from this moment on the coin's own path (callfollow.anchor)
                t30_ = (snap.get("live_tape") or {}).get("30s") or {} if isinstance(snap.get("live_tape"), dict) else {}
                lf_ = self._look_feats(tok.get("pair_age_min"), tok.get("stage"), self._mcap_of(tok)[0],
                                       tok.get("chg_5m"), t30_.get("sol_bought"), t30_.get("sol_sold"))
                if tb_f_ is not None:
                    lf_ = dict(lf_, bf=tb_f_, tb_pre=tb_pre_, tb_post=tb_post_)
                anchor_t_ = self.follow.anchor(tok.get("mint"), tok.get("price_usd"), kind=out.get("action"), p_take=out.get("p_take"),
                                   src=tok.get("px_src") or tok.get("source") or "quote", feats=lf_)
            except Exception:
                log.exception("label anchor failed")
        if not out:
            self._nope("ai_failed")
            if orig_sv:   # failed call (timeout/API/bad JSON) keeps the re-offer queued (Grok #8 17:48Z)
                with self.lock:
                    self.skipped_vertical[tok["mint"]] = orig_sv
            return
        m_ = tok["mint"]
        try:
            wv_ = int(out.get("value")) if out.get("value") is not None else 0
        except (TypeError, ValueError):
            wv_ = 0
        # WAIT FOR THE FLIP (Grok #8 06:53Z Dec 11): a WATCH-40 bought while the 30s tape is sell-led (SOL sold > bought)
        # was 2 of 26 watch40 buys, both red (TWO -1.22, JOB -1.97, JOB's own setup said "wait for 30s to flip back to
        # buyers"). All AI buys Dec 10 CT: 30s sell-led n21 -$3.46/tr, never green 43%, vs buy-led n177 -$1.02/tr; curve
        # sell-led n7 -$6.87/tr. Grok replay: curve entries that waited for buyers to lead hit +15 first 53/43% vs 30/25%
        # and filled ~3-4% cheaper. So a sell-led WATCH-40 stays a WATCH (the watch re-look re-asks it); a later buy carries
        # src.watch40_wait. Pipe count watch40_wait so trade count stays visible. Flip off: ai_trader.watch40_wait_flip.
        try:
            t30w_ = ((snap.get("live_tape") or {}).get("30s") or {})
            sell_led_ = float(t30w_.get("sol_sold") or 0) > float(t30w_.get("sol_bought") or 0)
        except (TypeError, ValueError):
            sell_led_ = False
        w40_wait_ = bool(self.cfg.get("watch40_wait_flip", True) and sell_led_)
        # REASONS, NOT ONE TELL (Jack Dec 11 9:49 AM CT "Stop making all these decisions one-dimensionally ... 5 or 10
        # different reasons"): the AI fills 9 yes/no reasons on every answer. A code conversion of a WATCH into a buy
        # (watch40 / watch35) needs reasons_convert (5) yes, and an AI BUY with fewer than reasons_buy (5) yes stays a WATCH.
        rs_ = out.get("reasons") if isinstance(out.get("reasons"), dict) else None
        rs_yes_ = sum(1 for k in REASON_KEYS if rs_ and rs_.get(k) is True) if rs_ else None
        if rs_ is not None and isinstance(tok.get("_src"), dict):
            tok["_src"]["reasons"] = rs_yes_
            tok["_src"]["reasons_miss"] = [k for k in REASON_KEYS if rs_.get(k) is not True]
        rs_ok_ = rs_yes_ is None or rs_yes_ >= int(self.cfg.get("reasons_convert", 5))
        if rs_ and not rs_ok_ and rs_.get("buyers_leading") is True and rs_yes_ >= int(self.cfg.get("reasons_buyers_lead", 4)):
            # BUYERS LEADING IS THE BACKBONE (Grok #8 16:29Z, 2,980 first-awake coins, halves): buyers leading the stream
            # flow was the only reason that separated in $ in both halves (-$1.59/-$1.67 vs -$4.93/-$4.85 a trade);
            # 4-5 reasons did as well as 6+ (-1.93/-2.62 vs -2.29/-2.18), 0-3 was worst (-4.45/-3.65). So 4 yes counts
            # as enough when buyers_leading is one of them.
            rs_ok_ = True
            rs_yes_ = max(rs_yes_, int(self.cfg.get("reasons_buy", 5)))
        try:
            mc_r_ = float(tok.get("mcap") or 0)
        except (TypeError, ValueError):
            mc_r_ = 0.0
        if rs_ and tok.get("stage") == "bonding_curve" and 0 < mc_r_ < float(self.cfg.get("reasons_micro_mcap", 15000)):
            # MICRO CURVE COINS COUNT TAPE REASONS (Grok #8 15:57Z pushback): on a $3-15k coin minutes old, story, X talk and
            # hold_reason are almost always 'no', so 5-of-9 makes zero X an indirect gate (Jack: X only adds). Count only
            # floor, buyers_leading, wallets_clean, volume_live, not_pumped (pool_ok counts yes: curve liq is 0): 3 of 5
            # with buyers_leading, or 4 of 5. Story/X still raise size or hold. src.reasons_tape logged for the grade.
            tk_ = sum(1 for k in ("floor", "buyers_leading", "wallets_clean", "volume_live", "not_pumped") if rs_.get(k) is True)
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["reasons_tape"] = tk_
            rs_ok_ = tk_ >= 4 or (tk_ >= 3 and rs_.get("buyers_leading") is True)
            rs_yes_ = max(rs_yes_, int(self.cfg.get("reasons_buy", 5))) if rs_ok_ else min(rs_yes_, int(self.cfg.get("reasons_buy", 5)) - 1)
        if (out.get("action") == "WATCH" and self.cfg.get("watch40_buy", True) and wv_ >= int(self.cfg.get("watch40_min", 40))
                and w40_wait_ and len(efl_) < int(self.cfg.get("entry_flags_watch", 2))
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["watch40_wait"] = True
            self._pipe("watch40_wait")
            log.info("AI_WATCH40_WAIT %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"), "value": wv_,
                                                       "t30": t30w_}, default=str))
        # REASONS GATE OFF FOR WATCH CONVERSIONS (Jack Dec 11 10:02 PM CT "Wow it's dead", it's paper, experiment): 84 AI
        # WATCHes at 40-45 in 4 h and ~2 buys since 2:43 PM - the 5-reasons rule silently kept them out. Watch conversions
        # now buy at the smallest stake whatever the reason count; src.reasons_loose marks the ones that were short so
        # they are graded apart (net $ by CT day). Back on: ai_trader.reasons_watch_gate = true.
        rs_w_ok_ = rs_ok_ or not self.cfg.get("reasons_watch_gate", False)
        if isinstance(tok.get("_src"), dict):
            # STALE CONVERSION TAGS (ChatGPT 09:28Z Dec 12: 6/17 G1 events were fresh AI BUYs tagged path=watch40): watch40/
            # watch35 describe THIS answer's conversion only. A watch re-look carries the src of an earlier look, and a
            # leftover tag made a genuine AI BUY skip the few-reasons check and the Sonnet final check as if it were a
            # smallest-stake conversion. Kept as prev_* for history.
            for k_ in ("watch40", "watch35", "watch35_curve", "watch35_grad", "reasons_loose"):
                if k_ in tok["_src"]:
                    tok["_src"]["prev_" + k_] = tok["_src"].pop(k_)
        if (out.get("action") == "WATCH" and self.cfg.get("watch40_buy", True) and wv_ >= int(self.cfg.get("watch40_min", 40))
                and not w40_wait_ and rs_w_ok_
                and len(efl_) < int(self.cfg.get("entry_flags_watch", 2))
                and not (self.cfg.get("watch40_no_thin_burst", True) and (tok.get("_src") or {}).get("thin_burst"))
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            # NOT ON A ONE-SIDED THIN BURST (Jack Dec 11 11:13 PM CT "Why'd we buy this", AU79: the AI said WATCH 42 and
            # its own reason was "one-sided thin burst ... dropped 10-30% on 4 of 4 prior entries", yet watch40 turned it
            # into a buy). Tonight's thin-burst watch40 buys: TripleT -0.79, TWO +0.53, UEI -0.64, LIANG -0.71, AU79.
            # WATCH AT 40+ BUYS SMALL (Jack Dec 10 7:32 PM CT "No trades?", card): the AI rated coins 35-48 and said WATCH
            # on nearly every look. Confidence study (79 valued calls): watch at 40-49 went good 4 of 6; passes under 40
            # were right ~4 of 5. A WATCH at value 40+ without 2+ red flags opens at the smallest size and stays graded
            # (src.watch40, net $ by CT day). Flip off: ai_trader.watch40_buy.
            out = dict(out, action="BUY", mode="flip",
                       setup=str(out.get("setup") or "").strip() or ("AI watch at value %d: %s" % (wv_, str(out.get("watch_for") or out.get("reason") or "")[:150])))
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["watch40"] = wv_
                if not rs_ok_:
                    tok["_src"]["reasons_loose"] = True
            self._pipe("watch40")
            conv_ = "watch40"   # this call converted WATCH -> BUY (G1 path; old _src tags from earlier looks don't count)
        try:
            age_w_ = float(tok["pair_age_min"]) if tok.get("pair_age_min") is not None else 1e9   # unknown age is not young (Grok #8 15:03Z)
            b30_, s30_ = int(t30w_.get("buyers") or 0), int(t30w_.get("sellers") or 0)
            buy_led_ = (float(t30w_.get("sol_bought") or 0) > float(t30w_.get("sol_sold") or 0) and b30_ > s30_ and b30_ >= 3)
        except (TypeError, ValueError):
            age_w_, buy_led_ = 0.0, False
        if (out.get("action") == "WATCH" and self.cfg.get("watch35_buy", True)
                and int(self.cfg.get("watch35_min", 35)) <= wv_ < int(self.cfg.get("watch40_min", 40))
                and age_w_ < float((self.cfg.get("old_coin") or {}).get("age_min", 120)) and buy_led_ and rs_w_ok_
                and len(efl_) < int(self.cfg.get("entry_flags_watch", 2))
                and not (tok.get("_src") or {}).get("thin_burst")
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
            # MAYBE + BUYERS LEADING = SMALL BUY (Jack Dec 11 8:55 AM CT "quit being scary and build some confidence ...
            # instead of making excuses just to trade less"; Grok #8 14:55Z): active coins are as many as yesterday, but the
            # AI rates most young coins 35-39 and only watches. Grok's Dec 10 entry tell: curve coins with buyers leading
            # the tape hit +15% first 50/58% (train/test) vs 30/25% when sellers lead. A young coin (under 2 h) at WATCH
            # 35-39 with the 30s tape buyer-led (more SOL in than out, more buyers than sellers, 3+ buyers) and under 2 red
            # flags opens at the smallest size. src.watch35 is a loss-memory shape: if it loses in both halves it is killed
            # automatically. Flip off: ai_trader.watch35_buy.
            out = dict(out, action="BUY", mode="flip",
                       setup=str(out.get("setup") or "").strip() or ("AI maybe at value %d with buyers leading: %s" % (wv_, str(out.get("watch_for") or out.get("reason") or "")[:140])))
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["watch35"] = wv_
                if not rs_ok_:
                    tok["_src"]["reasons_loose"] = True
                # graded per stage (Grok #8 15:03Z: the buyers-lead tell held on curve coins, flat on graduated ones)
                tok["_src"]["watch35_curve" if tok.get("stage") == "bonding_curve" else "watch35_grad"] = True
            self._pipe("watch35")
            conv_ = "watch35"
        if (out.get("action") == "BUY" and rs_yes_ is not None and rs_yes_ < int(self.cfg.get("reasons_buy", 5))
                and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")
                and not ((tok.get("_src") or {}).get("watch40") or (tok.get("_src") or {}).get("watch35"))):
            log.info("AI_FEW_REASONS %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": wv_, "yes": rs_yes_,
                                                     "miss": (tok.get("_src") or {}).get("reasons_miss")}))
            self._pipe("few_reasons")
            out = dict(out, action="WATCH", watch_for=str(out.get("watch_for") or "") or "more reasons to line up")
        if (out.get("action") == "BUY" and self.cfg.get("scan_buy_watch", True)
                and (tok.get("_src") or {}).get("signal") == "scan"):
            # A SCAN IS A REASON TO WATCH, NOT TO BUY (docs/PLAYBOOK.md section 2; 403 entries priced on Gecko, halves):
            # raw scan -> buy reached +50% within 2 h 16% / 9% of the time vs 36% / 27% for coins the AI watched first and
            # bought on a re-look (watch_entry); +20% before -20% 19% / 30% vs 48% / 43%. Under-5-min buys (launch pop)
            # had a median best of only +2-3% after entry. The AI's BUY becomes a WATCH with its setup as the entry it
            # wants; the watch re-look offers it again with what changed. Pipe scan_watch keeps the count visible.
            log.info("AI_SCAN_TO_WATCH %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": wv_,
                                                        "age_min": tok.get("pair_age_min"), "setup": str(out.get("setup") or "")[:160]}))
            self._pipe("scan_watch")
            out = dict(out, action="WATCH",
                       watch_for=str(out.get("watch_for") or "") or ("the same setup still there on a re-look: " + str(out.get("setup") or "")[:140]))
        if out.get("action") == "BUY" and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call"):
            # GRADUATED BRAIN GATE (docs/EXPERIMENTS.md G1, Jack Dec 12 1:57 AM CT "so we're buying the wrong thing"):
            # CALL_LABEL 02-06Z Dec 12, n371: graduated BUY answers took +20-before-35 22% (n37) vs curve BUYs 77% (n13);
            # looks the trade brain read in its top half took 56% vs bottom half 26% (tb_post p_take split at its median;
            # the 59% in the U4 table is the AI's own p_take, not the brain). A graduated BUY now needs the brain's raw EV
            # (20*p_take - 35*p_floor) at or above the fit's median; else it becomes a WATCH. Every BUY with a read logs
            # AI_GRAD_BRAIN_GATE with decision gate/pass/curve_low/curve_pass, the path (ai_buy or a code conversion
            # watch40/watch35), the AI's own action, anchor_t (join to CALL_LABEL t; null = throttled, no label), fit_at,
            # variant, raw EV and threshold, so passed and gated looks grade as same-cohort counterfactuals. Curve BUYs
            # are never gated. Paper experiment; rollback = cfg grad_brain_gate false. No read -> the BUY stands, no log.
            try:
                from . import tradebrain
                r_ = tb_post_ or tb_pre_
                h_ = tradebrain.half_info(r_)
                if h_ is not None:
                    grad_ = tok.get("stage") != "bonding_curve"
                    path_ = conv_ or ("ai_buy" if ai_act0_ == "BUY" else "other")
                    gate_ = grad_ and not h_["top"] and self.cfg.get("grad_brain_gate", True)
                    # HALF SIZE, NOT A SKIP (Jack Dec 12 8:44 AM CT, card: "Buy at half size"; Grok #8 7648229833 under "don't
                    # trade less, trade better"): low-read graduated BUYs open at 0.5x so both arms get real $ at real exits.
                    # cfg grad_brain_gate_mode "half" (default) | "watch" (the 08:00Z version: becomes a WATCH).
                    half_ = gate_ and self.cfg.get("grad_brain_gate_mode", "half") == "half"
                    if half_:
                        gate_ = False
                    dec_ = (("half" if half_ else "gate" if gate_ else "pass") if grad_
                            else ("curve_pass" if h_["top"] else "curve_low"))
                    if isinstance(tok.get("_src"), dict):
                        tok["_src"]["grad_gate"] = ("top" if h_["top"] else "low") + ("_grad" if grad_ else "_curve")
                        tok["_src"]["grad_gate_path"] = path_
                        if half_:
                            tok["_src"]["grad_gate_half"] = True
                        else:
                            tok["_src"].pop("grad_gate_half", None)
                    g1_half_ = half_
                    log.info("AI_GRAD_BRAIN_GATE %s", json.dumps({
                        "symbol": tok.get("symbol"), "mint": m_, "stage": tok.get("stage"), "decision": dec_, "path": path_,
                        "ai_action": ai_act0_, "action_after": "WATCH" if gate_ else "BUY", "anchor_t": anchor_t_,
                        "p_take": r_.get("p_take"), "p_floor": r_.get("p_floor"), "ai_p_take": out.get("p_take"), "value": wv_,
                        **h_}))
                    if gate_:
                        self._pipe("grad_brain_gate")
                        out = dict(out, action="WATCH",
                                   watch_for=str(out.get("watch_for") or "") or "the trade brain to read this look in its top half")
            except Exception:
                log.exception("grad brain gate failed")
        try:   # BRAIN BUY (Jack Dec 12 9:32 PM CT "Let it go right now ... Let it work ... It's paper"): the AI passed but our
            # learned brain reads a strong look with positive expected profit -> the brain buys it itself (size by rank),
            # tagged src.brain_buy and reported apart. Rug screens already ran before the ask; manual/desk calls untouched.
            from . import tradebrain
            bb_ = (tradebrain.brain_buy(tb_post_ or tb_pre_, (self.desk.cfg or {}).get("trade_brain"))
                   if out.get("action") in ("WATCH", "SKIP") and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")
                   else None)
            rt_ = tradebrain.rug_tells(tok, snap, (self.desk.cfg or {}).get("trade_brain")) if bb_ else []
            if rt_:
                log.info("AI_BRAIN_BUY_RUG_SKIP %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "tells": rt_,
                                                                 "read": tb_post_ or tb_pre_}))
                self._pipe("brain_buy_rug_skip")
                bb_ = None
            if bb_:
                r_ = tb_post_ or tb_pre_
                out = dict(out, action="BUY", mode="flip", size_pct=bb_,
                           setup=("BRAIN BUY: our model reads +20%%-first %.0f%%, -35%%-first %.0f%%, EV %+.1f%% (%s). AI said %s: %s"
                                  % (r_["p_take"] * 100, r_["p_floor"] * 100, r_["ev_pct"], r_["rank"], out.get("action"),
                                     str(out.get("reason") or "")[:100])))
                if isinstance(tok.get("_src"), dict):
                    tok["_src"]["brain_buy"] = r_["rank"]
                    dv_ = ((snap.get("live_tape") or {}).get("dev") if isinstance(snap.get("live_tape"), dict) else None)
                    if isinstance(dv_, dict) and float(dv_.get("sold_sol") or 0) > 0:
                        tok["_src"]["brain_buy_dev_sold"] = round(float(dv_.get("sold_sol") or 0), 2)   # graded apart
                log.info("AI_BRAIN_BUY %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "read": r_, "size_pct": bb_}))
                self._pipe("brain_buy")
        except Exception:
            log.exception("brain buy failed")
        watching = m_ in self.state["watch"]
        if out.get("action") == "WATCH":
            with self.lock:
                w = self.state["watch"].get(m_)
                if w is None and len(self.state["watch"]) < int(self.cfg["watch_max"]):
                    lq = tok.get("liq_usd")
                    w = self.state["watch"][m_] = {"symbol": tok.get("symbol"), "t0": time.time(), "px0": tok["price_usd"],
                                                   "liq0": lq, "looks": 0, "last_look": time.time(), "hi": 0.0, "lo": 0.0,
                                                   "src": {k: v for k, v in (tok.get("_src") or {}).items() if k != "score_parts"}}
                if w is not None:
                    w["watch_for"] = str(out.get("watch_for") or "")[:160]
                    w["why"] = str(out.get("reason") or "")[:200]
            # WATCH CLIMB SHADOW (Grok #8 00:01Z Dec 12, 95 graded): 3rd+ watch answer, price above the first-watch price,
            # 30s tape not sell-led -> -0.83/-1.89 per trade, take 57%/46% (needs ~73%). Best slice so far but red both
            # halves, so log only (once per mint) and grade at day end; never a buy.
            if w is not None and w.get("looks", 0) >= 2 and not w.get("climb_shadow") and w.get("px0") \
                    and tok.get("price_usd") and float(tok["price_usd"]) > float(w["px0"]) \
                    and not (tok.get("_sellers_ahead") or {}).get("30s"):
                w["climb_shadow"] = time.time()
                log.info("WATCH_CLIMB_SHADOW %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "look": w.get("looks"),
                                                               "px": tok["price_usd"], "pct": round((float(tok["price_usd"]) / float(w["px0"]) - 1) * 100, 1),
                                                               "min_since_watch": round((time.time() - float(w.get("t0") or time.time())) / 60, 1),
                                                               "value": out.get("value"), "meme_score": out.get("meme_score")}))
                self._pipe("watch_climb_shadow")
            if (tok.get("_sellers_ahead") or {}).get("flow"):
                self._pipe("sa_watch")   # Grok 17:44Z: if these climb without buys, the note becomes "size small" only
            log.info("AI_WATCH %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "look": (w or {}).get("looks", 0),
                                                "sellers_ahead": tok.get("_sellers_ahead"),
                                                "value": out.get("value"), "story_score": out.get("story_score"), "meme_score": out.get("meme_score"), "p_take": out.get("p_take"),
                                                "reasons": (tok.get("_src") or {}).get("reasons"),
                                                "reasons_miss": (tok.get("_src") or {}).get("reasons_miss"),
                                                "brain": (tok.get("_src") or {}).get("brain"), "look_hit": (tok.get("_src") or {}).get("look_hit"),
                                                "watch_for": out.get("watch_for", "")[:160], "reason": out.get("reason", "")[:200]}))
            self._mark("ai_watch")
            return
        if watching and out.get("action") != "BUY":
            try:
                v_ = int(out.get("value")) if out.get("value") is not None else 0
            except (TypeError, ValueError):
                v_ = 0
            with self.lock:
                w = self.state["watch"].get(m_)
                keep = w is not None and v_ >= 40 and w.get("looks", 0) < int(self.cfg["watch_looks"])
                if keep:   # not yet, not dead: keep re-reading it (ends on time/looks/pool pulled)
                    w["why"] = str(out.get("reason") or "")[:200]
            if keep:
                log.info("AI_SKIP %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "watched": 1, "kept": 1,
                                                   "value": out.get("value"), "story_score": out.get("story_score"), "meme_score": out.get("meme_score"), "p_take": out.get("p_take"),
                                                   "reasons": (tok.get("_src") or {}).get("reasons"),
                                                   "reason": out.get("reason", "")[:240]}))
                self._mark("ai_skip_kept")
                return
        if watching:
            with self.lock:
                w = self.state["watch"].pop(m_, None)
            log.info("WATCH_END %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "how": out.get("action", "").lower(),
                                                 "looks": (w or {}).get("looks"), "best_pct": (w or {}).get("hi"),
                                                 "worst_pct": (w or {}).get("lo")}))
            if out.get("action") != "BUY":
                log.info("AI_SKIP %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "watched": 1,
                                                   "value": out.get("value"), "story_score": out.get("story_score"), "meme_score": out.get("meme_score"), "p_take": out.get("p_take"),
                                                   "reasons": (tok.get("_src") or {}).get("reasons"),
                                                   "reason": out.get("reason", "")[:240]}))
                self._mark("ai_skip")
                return
        if out.get("action") != "BUY":
            kind = "vertical" if any(w in (out.get("reason") or "").lower()
                                     for w in ("vertical", "chas", "top of", "spike", "parabolic")) else "other"
            if True:   # every skip becomes a follow-up candidate (Grok #8 19:23Z)
                with self.lock:
                    # a re-offer skip keeps the ORIGINAL (time, skip price) (Grok #8 17:45Z): re-queuing at the dip price would
                    # block the floor it is waiting for, and a fresh time would stretch the 60-min window
                    self.skipped_vertical[tok["mint"]] = orig_sv or (time.time(), tok["price_usd"], kind)
                    if len(self.skipped_vertical) > 2000:
                        self.skipped_vertical.clear()
            log.info("AI_SKIP %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"), "src": tok.get("_src"),
                                               "value": out.get("value"), "story_score": out.get("story_score"), "meme_score": out.get("meme_score"), "p_take": out.get("p_take"),
                                               "reoffer": int(reoffer),
                                               "dev_net_sol": _dev_net(snap.get("live_tape")),
                                               "reason": out.get("reason", "")[:240]}))
            if not self._watch_pass(tok, out, "skip"):
                try:
                    if out.get("value") is not None and int(out["value"]) < int(self.cfg.get("watch_pass_min", 30)):
                        with self.lock:
                            self.junk[tok["mint"]] = time.time()
                            if len(self.junk) > 3000:
                                self.junk.clear()
                except (TypeError, ValueError):
                    pass
            self._mark("ai_skip")
            return
        try:
            val_ = int(out.get("value") if out.get("value") is not None else 100)
        except (TypeError, ValueError):
            val_ = 100
        manual_ = (tok.get("_src") or {}).get("signal") in ("manual", "desk_call")
        min_v_ = int(fl_.get("min_value", 50))
        if (tok.get("_src") or {}).get("watch35"):
            min_v_ = min(min_v_, int(self.cfg.get("watch35_min", 35)))   # the buyers-led maybe (src.watch35) above
        brain_ = bool((tok.get("_src") or {}).get("brain_buy"))   # a brain buy stands on the model's read, not the AI's value
        if not manual_ and not brain_ and (val_ < min_v_
                            or (self.cfg.get("need_setup", True) and not str(out.get("setup") or "").strip())):
            # NO GAMBLES (Jack 8:29 AM CT): every buy, not only fresh ones, needs the AI's own value 50+ and a named setup.
            # CONVICTION FIRST (Jack Dec 10 8:16 AM CT "why is the bot buying coins that are 1 and 2 minutes old, 2,000
            # market cap ... What's it seeing? What's the sentiment?"): fresh buys came in at value 38-45 on reasons like
            # "buyers arriving, no rug signs". A fresh coin is bought only when the AI itself values it 50+.
            log.info("AI_LOW_CONVICTION %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": val_,
                                                         "age_min": tok.get("pair_age_min"), "mcap": tok.get("mcap"),
                                                         "setup": str(out.get("setup") or "")[:160], "reason": out.get("reason", "")[:200]}))
            self._nope("low_conviction")
            self._watch_pass(tok, out, "low_conviction")
            return
        pb_ = out.get("playbook") if isinstance(out.get("playbook"), dict) else None
        if pb_ and isinstance(tok.get("_src"), dict):
            tok["_src"]["playbook"] = sum(1 for v in pb_.values() if v is True)   # Jack's 5-point read, graded by CT day
            tok["_src"]["playbook_miss"] = [k for k, v in pb_.items() if v is not True]
        if not manual_:
            shp_ = self._shapes(tok.get("_src"))
            # YOUNG COINS KEEP THE THIN-PLAYBOOK BUYS (Jack Dec 11 7:56 AM CT "You need to trade more ... there's still
            # volume on chain"): playbook 0-1 lost only on OLD coins (2 h+: 16 trades -$22.03, red both halves) while young
            # coins made money on it (15 trades +$9.50: +9.74 / -0.24) - X and the idea are rarely 'good' on a coin minutes
            # old. The kill applies to old coins only; young ones are judged on tape/floor like before.
            young_ = float(tok.get("pair_age_min") or 0) < float((self.cfg.get("old_coin") or {}).get("age_min", 120))
            dead_ = [k for k in shp_ if k in (self.loss_memory().get("killed") or set())
                     and not (k == "copy" and val_ >= int(fl_.get("small_value", 50)))   # a real 50+ BUY on a news coin (Eisenkot) still goes
                     and not (k == "playbook_low" and young_ and self.cfg.get("playbook_low_young_ok", True))]
            if dead_:
                # LIVE LOSS MEMORY (Jack Dec 11 5:41-5:43 AM CT "why do you keep repeating bad trades", "Why isn't the bot
                # learning"): a buy whose entry shape lost in both halves of the last 24 h is refused at once.
                log.info("AI_REPEAT_LOSER %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": val_,
                                                          "killed": dead_, "shapes": shp_}))
                self._nope("repeat_loser")
                return
        try:
            age_q_ = float(tok.get("pair_age_min") or 0)
        except (TypeError, ValueError):
            age_q_ = 0.0
        oc_ = self.cfg.get("old_coin") or {}
        if (not manual_ and oc_.get("on", True) and age_q_ >= float(oc_.get("age_min", 120))
                and val_ < int(fl_.get("small_value", 50))):
            # NO QUICK FLIPS ON OLDER COINS (Jack Dec 11 6:36 AM CT: "watch buying these older coins, and I'm even meaning
            # a couple of hours old, because the volume's not going to be there ... your quick flip, it's not going to be
            # on these older coins"). Overnight 2 h+ coins: 55 trades -$31.16, red both halves; under 2 h +$1.41. A coin
            # 2 h+ old is bought only on the AI's own 50+ (a real setup to hold), never as a 40-49 small/watch40 flip.
            log.info("AI_OLD_NO_FLIP %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": val_,
                                                      "age_min": round(age_q_)}))
            self._nope("old_no_flip")
            return
        if not manual_ and oc_.get("on", True) and age_q_ >= float(oc_.get("age_min", 120)) and isinstance(tok.get("_src"), dict):
            tok["_src"]["old_hold"] = True
        size_pct = max(4, min(int(self.cfg["max_size_pct"]), int(out.get("size_pct") or 8)))
        if not manual_ and val_ < int(fl_.get("small_value", 50)):
            # SMALL-SIZE BUYS AT 45-49 (Jack Dec 10 4:47 PM CT "Need to be trading more. Get on the horse"): the 40-49 band
            # was a coin flip on our follow data (4 good / 6 bad, FOMOCAT +757%, NBC100 +463%), about the same as 50+ (3/4).
            # A BUY at 45-49 with a named setup fills at the smallest size; logged src.small_value for the net-$ grade.
            size_pct = min(size_pct, int(fl_.get("small_size_pct", 4)))
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["small_value"] = val_
        elif not manual_ and out.get("value") is not None:
            # SIZE UP ON CONFIDENCE (Jack Dec 10 5:09 PM CT "Don't be scared to take risk with confidence"): the AI's own
            # value 60+ sizes at least confident_size_pct, 70+ at least strong_size_pct. Story caps and X half-size still
            # apply after this. Logged src.conf_size for the net-$ grade by value band.
            floor_ = (int(fl_.get("strong_size_pct", 12)) if val_ >= int(fl_.get("strong_value", 70))
                      else int(fl_.get("confident_size_pct", 10)) if val_ >= int(fl_.get("confident_value", 60)) else 0)
            if floor_ and size_pct < floor_:
                size_pct = min(int(self.cfg["max_size_pct"]), floor_)
                if isinstance(tok.get("_src"), dict):
                    tok["_src"]["conf_size"] = val_
        if not manual_ and other_curve(tok, self.cfg.get("rug_screen")):
            size_pct = min(size_pct, int(fl_.get("small_size_pct", 4)))   # other launchpads: smallest size (Jack 6:41 PM CT)
        if not manual_ and len(tok.get("_eflags") or []) >= int(self.cfg.get("entry_flags_watch", 2)):
            # ENTRY RED FLAGS (Dec 9-11 study, 2+ flags n44 -$6.15/tr, 13% win): a BUY through them fills smallest size
            size_pct = min(size_pct, int(fl_.get("small_size_pct", 4)))
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["entry_flags_cap"] = True
        # SMALLEST MEANS SMALLEST (puchi Dec 11 14:36Z: value 48 was capped to 4%, then 5 bot-template X authors sized it
        # back up to 5% = $25, the morning's biggest bet on its weakest call, -$7.84).
        small_cap_ = (not manual_) and (val_ < int(fl_.get("small_value", 50))
                                        or len(tok.get("_eflags") or []) >= int(self.cfg.get("entry_flags_watch", 2))
                                        or other_curve(tok, self.cfg.get("rug_screen"))
                                        or bool((tok.get("_src") or {}).get("scam_x")))
        sr_ = None if manual_ else spoof_risk(tok, self.cfg.get("rug_screen"))
        if sr_:
            small_cap_ = True
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["spoof_risk"] = sr_
        if small_cap_:
            size_pct = min(size_pct, int(fl_.get("small_size_pct", 4)))
        plan = "flip"   # one way to trade (Jack Dec 9 5:10 PM CT): half at +15%, trail the rest
        # X HEAT (Grok #8 16:41Z, 557 desk trades, both halves): "hot" CA talk -$0.09/trade vs -$0.63 for the rest; X may only
        # ADD size or hold time, never be the reason to skip, so it is read only after a BUY (keeps the X spend small).
        xh = xs_ or self._x_heat(tok)
        half = []
        if xh and xh.get("heat") == "hot_unverified":
            # CALLER-RING TALK (Grok #8 Dec 10 02:23Z): hot_unverified X = 9 trades -$57.56 on rug99 (Cupsey x3, DEKO, QEPE,
            # UPDUCK), the worst X bucket. Not a skip: half size.
            half.append("hot_unverified X")
        elif small_cap_:
            pass   # a smallest-size buy (value under 50, 2+ red flags, other launchpad) stays smallest: X never sizes it back up
        elif (xh and str(xh.get("heat", "")).startswith("hot")) or (xh and int(xh.get("authors") or 0) >= 5):
            # X size-up: "hot" talk, or 5+ distinct authors (Grok #8 Dec 10 12:04Z: 5+ authors -$0.91/trade n73 vs 0-4
            # -$2.36 n38). Size-up only; zero X is never a penalty (Jack).
            size_pct = min(int(self.cfg["max_size_pct"]), max(size_pct + 1, int(round(size_pct * self.cfg["x_size_mult"]))))
        lt = snap.get("live_tape") if isinstance(snap.get("live_tape"), dict) else {}
        b30 = int(((lt.get("30s") or {}).get("buyers")) or 0)
        b5 = int(((lt.get("5m") or {}).get("buyers")) or 0)
        soft_ = bool(self.cfg.get("size_code_soft", False))   # False: these go to the AI as size_notes instead
        if soft_ and b30 >= 15 and b5 and b30 >= 0.6 * b5:
            # BURST, NOT A BUSY TAPE (Grok #8 Dec 10 03:49Z): most of the 5m crowd arrived in the last 30 s. On Dec 9 closes
            # with tape0 that was 6 trades, -$35.89, with both rugs (DEADFRESH 31 of 38 buyers in 30 s, Cupsey); the
            # other 19 were -$4.18 with 0 rugs. In-sample, n=6: half size, not a skip.
            half.append(f"buyer burst ({b30} of {b5} 5m buyers in the last 30 s)")
        if soft_ and tok.get("stage") == "bonding_curve" and not fresh_call:
            # CURVE COINS (Dec 9: 31 scan buys -$71; Dec 10 overnight: 49 trades -$113.26 = -$2.31/trade vs graduated
            # -$0.94, over half the night's loss on a third of the trades). Not a skip: half size.
            half.append("bonding-curve coin")
        try:
            c1h = float(tok.get("chg_1h") or 0)
        except (TypeError, ValueError):
            c1h = 0.0
        try:
            mc_h = float(tok.get("mcap") or 0)
        except (TypeError, ValueError):
            mc_h = 0.0
        if soft_ and c1h >= 300 and not fresh_call and not (0 < mc_h < float((self.cfg.get("pump_watch") or {}).get("micro_mcap", 30000))):
            # LATE TO THE RUN (Dec 10 overnight: coins already +300% in 1h at entry = 17 trades -$2.76/trade, the worst
            # 1h bucket; coins red on the hour were the best at -$0.50). Not a skip: half size.
            half.append(f"already +{c1h:.0f}% in 1h")
        with self.lock:
            lost_before = any(r.get("mint") == tok.get("mint") and float(r.get("pnl_usd") or 0) < 0
                              for r in self.state.get("closed", [])[-300:])
        if lost_before:
            # RE-BUY OF A LOSER (Grok #8 02:23Z): repeat buys of the same mint Dec 9 = 20 trades -$63.58; Cupsey bought 4x
            # (-$36.38), the last 2 after it had rug-dumped on us. Not a skip (Jack: trade better, not less): half size.
            half.append("re-buy of a coin that lost for us")
        # DEV NET SELLER lane removed (Dec 10 11 AM CT, Grok #8 17:04Z): rug_block stops every dev who sold more than they
        # bought before this point, so the 4% lane could never run. Graded: 30 blocked coins, 4 hit +15% first vs 23 hit
        # -15% first. dev_seller stays on trades as an always-false column for the trade log.
        dev_seller = bool((snap.get("live_tape") or {}).get("dev_exit_survivor")) if isinstance(snap.get("live_tape"), dict) else False
        tok["_rules_used"] = [str(r)[:12] for r in (out.get("rules_used") or [])][:6]
        # VALUE + EXIT PLAN AT THE BUY (Jack Dec 10 7:20 AM CT: the bot sees X, chart, holders and flow at once, puts a
        # value on the coin, calls the entry and already knows how it gets out). Logged for grading by value bucket.
        tok["_value"] = out.get("value")
        tok["_setup"] = str(out.get("setup") or "")[:200]
        # STORY / CONVICTION (Jack Dec 10 8:26 AM CT: TOEVID19 = hot news + funny + hasn't run = a 2-4x hold, "that's
        # what the conviction brain is"). conviction_hold only with story_score >= story.hold_min (70); size capped at
        # story.max_size_pct (10) until the grade proves story trades beat the rest in net $ (Grok #8 14:06Z).
        try:
            ss_ = int(out.get("story_score") or 0)
        except (TypeError, ValueError):
            ss_ = 0
        st_cfg = self.cfg.get("story") or {}
        mode_ = "conviction_hold" if (out.get("mode") == "conviction_hold" and ss_ >= int(st_cfg.get("hold_min", 70))) else "flip"
        if mode_ == "conviction_hold" and xs_ and xs_.get("heat") == "past_half_life":
            # LATE STORY (Grok #8 14:31Z, 557 rules-desk trades: past half-life ran +20% 14.9% vs 22.6%): flip only, same size
            mode_ = "flip"
            tok["_story_late"] = True
        rsb_ = (tok.get("_src") or {}).get("reasons")
        if (mode_ == "conviction_hold" and rsb_ is not None and not manual_
                and (rsb_ < int(st_cfg.get("hold_reasons", 7))
                     or "hold_reason" in ((tok.get("_src") or {}).get("reasons_miss") or []))):
            # HOLD NEEDS THE REASONS (Jack Dec 11 9:49-9:51 AM CT: young coins need a reason-to-hold plan, but the 162-trade
            # replay says blind holds lose 3-4x more): a conviction_hold needs 7+ of the 9 reasons, hold_reason among them;
            # otherwise it is a flip. Grade src.mode_reasons (flip vs hold) in net $ on young coins.
            mode_ = "flip"
            tok.setdefault("_src", {})["hold_downgraded"] = True
        if not manual_ and lost_before and self.cfg.get("rebuy_loser_block", True):
            # NO RE-BUY OF A COIN THAT LOST FOR US (Jack Dec 9 "no quick re-buys of a sold coin"; Grok #8 02:23Z: repeat
            # buys of the same mint 20 trades -$63.58; Dec 11 JOB bought again after losing, -$1.31). Was half size only.
            log.info("AI_REBUY_LOSER %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": val_}))
            self._nope("rebuy_loser")
            return
        if (not manual_ and oc_.get("on", True) and age_q_ >= float(oc_.get("age_min", 120))
                and mode_ != "conviction_hold"):
            # OLD COINS ARE HOLDS, NOT FLIPS (Jack Dec 11 6:36 AM CT, PR 354): the 50+ escape and the #323 big/old smallest-
            # size flip let old coins in as quick flips anyway (mihao -1.68, JOB -1.31 on Dec 11, both value 50 'flip').
            # A 2 h+ coin is bought only as a conviction_hold (story 70+, 7+ reasons incl. hold_reason).
            log.info("AI_OLD_NO_FLIP %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": val_,
                                                      "age_min": round(age_q_), "mode": mode_}))
            self._nope("old_no_flip")
            return
        if (tok.get("_big_old") and mode_ != "conviction_hold" and not manual_
                and self.cfg.get("big_old_flip_small", True)):
            # OLD-COIN FLIPS AT SMALLEST SIZE (Jack Dec 10 7:15 PM CT "Where are the trades"): 18:30-19:15 CT the AI said BUY
            # 5 times on big/old coins at value 45-48 (TWO x3, QOGE, UEI) and all 5 were refused as big_old_flip, the only
            # buys it wanted. Dec 9-11 study: old coins (3 h+) -$0.94/trade vs young -$3.57, 0/98 closes <= -50%. So a flip
            # on a big/old coin opens at the smallest size instead of a refusal. Flip off: ai_trader.big_old_flip_small.
            size_pct = min(size_pct, int((self.cfg.get("fresh_lane") or {}).get("small_size_pct", 4)))
            tok.setdefault("_src", {})["old_flip"] = True
        elif tok.get("_big_old") and mode_ != "conviction_hold" and not manual_:
            log.info("AI_LOW_CONVICTION %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "value": val_, "why": "big_old_flip",
                                                         "story_score": ss_, "mcap": tok.get("mcap"), "age_min": tok.get("pair_age_min"),
                                                         "reason": out.get("reason", "")[:200]}))
            self._nope("big_old_flip")
            return
        if mode_ == "conviction_hold":
            size_pct = min(size_pct, int(st_cfg.get("max_size_pct", 10)))
        jp_ = self.cfg.get("jack_profile") or {}
        mc_jp_ = float(self._mcap_of(tok)[0] or 0)
        age_jp_ = float(tok.get("pair_age_min") or -1)
        # LOOSE CONVERSIONS STAY SMALLEST (Grok #8 14:23Z Dec 12): a WATCH turned BUY with under 5 reasons was promised "the
        # smallest stake whatever the reason count", yet 3 of 7 opened at $30-75 via Jack-profile or brain size-ups
        # (PUMPCAT $52.65, Tutu $75, FLOCK $30). Size-ups skip them; size-downs still apply.
        loose_ = bool((tok.get("_src") or {}).get("reasons_loose")) and not manual_
        in_jp_ = (jp_.get("on", True) and not manual_ and not loose_ and float(jp_.get("mcap_min", 5000)) <= mc_jp_ <= float(jp_.get("mcap_max", 20000))
                  and float(jp_.get("age_min", 5)) <= age_jp_ <= float(jp_.get("age_max", 180)))
        if in_jp_:
            # JACK'S PROFILE SIZE (Jack Dec 11 8:13 PM CT "5k-20k I try to get .5-1%", 8:35 PM "at least 5-30 mins old,
            # less than a few hours", 8:48 PM "It's paper!"): coins $5-20k and 5 min-3 h old buy ~0.75% of supply
            # ($25-200) instead of the $20 curve minimum. Replays (#421/#422, Grok 02:41Z) were red at this size: this is
            # a live paper test, graded on its own (src.jack_profile) in net $ by CT day.
            usd_ = max(float(jp_.get("usd_min", 25)), min(float(jp_.get("usd_max", 200)), mc_jp_ * float(jp_.get("supply_frac", 0.0075))))
            sp0_ = size_pct
            size_pct = round(usd_ / float(self.cfg["start_usd"]) * 100, 2)
            tok.setdefault("_src", {})["jack_profile"] = {"usd": round(usd_, 2), "mcap": round(mc_jp_), "age_min": round(age_jp_, 1),
                                                          "asked_pct": sp0_}
            log.info("AI_JACK_SIZE %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "usd": round(usd_, 2),
                                                     "mcap": round(mc_jp_), "age_min": round(age_jp_, 1)}))
        elif (tok.get("stage") == "bonding_curve" and not manual_ and self.cfg.get("curve_min_stake", True)):
            # CURVE BUYS AT THE MINIMUM STAKE (Grok #8 01:20-01:23Z Dec 12): 161 deduped curve buys sat at a 30-min median of
            # -20% (graduated -2%), and no feature or pair separated the ones that worked in both halves. Keep buying them
            # (trade count + labels for p_take / look_hit / brain.* to be graded) at the smallest size only.
            sp0_ = size_pct
            size_pct = min(size_pct, int((self.cfg.get("fresh_lane") or {}).get("small_size_pct", 4)))
            if size_pct < sp0_:
                tok.setdefault("_src", {})["curve_min_stake"] = sp0_
        tok["_story"] = {"score": ss_, "mode": mode_, "asked": out.get("mode"), "why": str(out.get("story_why") or "")[:200],
                         "late": bool(tok.get("_story_late")), "news": (xs_ or {}).get("news_domains"),
                         "first_post_min_ago": (xs_ or {}).get("first_post_min_ago"), "mcap0": tok.get("mcap")}
        tok["_exit_plan"] = str(out.get("exit_plan") or "")[:200]
        tok["_reoffer"] = int(reoffer)
        fc_ = self.cfg.get("final_check") or {}
        content_ = locals().get("content_")
        sm_w_ = (bool((tok.get("_src") or {}).get("watch40") or (tok.get("_src") or {}).get("watch35"))
                 and not (tok.get("_src") or {}).get("jack_profile") and fc_.get("skip_small_watch", True))
        if sm_w_:
            # Sonnet guards real size (its own preface: "the last look before real size goes in"). Smallest-stake watch
            # conversions go straight through so the bot keeps trading and learning (Jack 10:02 PM CT "Wow it's dead").
            self._pipe("final_skip_small")
        if (fc_.get("on", True) and not manual_ and content_ is not None and os.environ.get("ANTHROPIC_API_KEY")
                and not (tok.get("_src") or {}).get("brain_buy") and not sm_w_):
            # FINAL CHECK (Jack Dec 11 6:37 PM CT): every buy Haiku clears is re-asked once on Sonnet 5.5 with the same
            # picture + snapshot. Sonnet BUY = buy (its value/p_take logged); anything else = WATCH (the coin stays watched
            # and re-looks). Graded: Sonnet-vetoed coins vs Sonnet-confirmed buys in $ (CALL_FOLLOW fates), both halves.
            if not self._final_spend_ok():
                self._pipe("final_over_cap")
            else:
                hk_ = {"action": out.get("action"), "value": out.get("value"), "p_take": out.get("p_take")}
                fin_ = None
                try:
                    pre_ = ("FINAL CHECK: a faster model said BUY on this coin (value " + str(out.get("value")) + ", p_take "
                            + str(out.get("p_take")) + ", setup: " + str(out.get("setup") or "")[:160] + "). You are the last "
                            "look before real size goes in. Your job is to MAKE MONEY: lay out how this coin pays from here "
                            "and what would prove that wrong, then judge expected net dollars after ~5% round-trip cost. "
                            "Most of our past buys lost, and a runner we skip costs as much as a loss: say BUY if the "
                            "expected net $ is positive and you would put money on it now; otherwise WATCH with the exact "
                            "entry that would make it pay. Thin tape alone is NOT a reason to pass: slow, steady buying "
                            "with the price stepping up is how slow moons start (Jack).\n")
                    if isinstance(content_, list):
                        c2_ = [content_[0], {"type": "text", "text": pre_ + content_[1]["text"]}]
                    else:
                        c2_ = pre_ + content_
                    fin_ = self._final_call(c2_, ENTRY_SCHEMA)
                except Exception as e:
                    log.info("AI_FINAL_FAIL %s", str(e)[:160])
                    self._pipe("final_fail")
                if fin_:
                    fa_ = fin_.get("action")
                    tok.setdefault("_src", {})["final"] = {"action": fa_, "value": fin_.get("value"), "p_take": fin_.get("p_take"),
                                                           "haiku": hk_}
                    log.info("AI_FINAL %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "haiku": hk_,
                                                        "final": {"action": fa_, "value": fin_.get("value"), "p_take": fin_.get("p_take"),
                                                                  "meme_score": fin_.get("meme_score")},
                                                        "reason": str(fin_.get("reason") or "")[:200]}))
                    if fa_ != "BUY":
                        self._pipe("final_veto")
                        with self.lock:
                            if m_ not in self.state["watch"] and len(self.state["watch"]) < int(self.cfg["watch_max"]):
                                self.state["watch"][m_] = {"symbol": tok.get("symbol"), "t0": time.time(), "px0": tok["price_usd"],
                                                           "liq0": tok.get("liq_usd"), "looks": 0, "last_look": time.time(),
                                                           "hi": 0.0, "lo": 0.0, "watch_for": str(fin_.get("watch_for") or "")[:160],
                                                           "why": "final check: " + str(fin_.get("reason") or "")[:180],
                                                           "src": {k: v for k, v in (tok.get("_src") or {}).items() if k != "score_parts"}}
                        self._nope("final_veto")
                        return
                    self._pipe("final_buy")
        try:   # CONVICTION SIZING from the trade brain (live status only: proven better than the AI's own odds). Strong reads
            # size up, weak reads size down; never a block. Graded: net $ by src.tbrain.post.rank, both halves.
            from . import tradebrain
            tm_ = (1.0 if (tok.get("_src") or {}).get("brain_buy")   # brain buys are already sized by the brain's rank
                   else 0.5 if g1_half_   # G1 half size (this call's own read) replaces the brain tilt
                   else tradebrain.size_mult(tb_post_ or tb_pre_, (self.desk.cfg or {}).get("trade_brain")))
            if (loose_ or (tok.get("_src") or {}).get("spoof_risk")) and tm_ > 1.0:   # smallest stays smallest (Grok 14:35Z)
                tm_ = 1.0
            if tm_ != 1.0:
                sp0_ = size_pct
                size_pct = max(1, min(int(self.cfg["max_size_pct"]), int(round(size_pct * tm_))))
                if isinstance(tok.get("_src"), dict):
                    tok["_src"]["tbrain_size"] = [sp0_, size_pct]
        except Exception:
            log.exception("trade brain size failed")
        sw_ = self.cfg.get("spike_wait") or {}
        if sw_.get("on", True) and not manual_:
            # WAIT FOR THE CALM AFTER A SPIKE (Jack Dec 11 2:08 PM CT "your entries are bad, they never gained anything after
            # you bought"; 11 of 19 closes never above +3%). Grok #8 20:29Z, 429 AI entries since Dec 9, 1-min candles:
            # buys within 2 min of a +15% candle lose more than the rest in both halves; for those, buying the first calm
            # higher low instead (max 30 min) beat our actual closes in both halves (-10.5 -> -9.8 and -8.3 -> -4.3 per
            # $100) and still trades 96-98% of them. Calm entries on non-spike buys were worse, so only spikes wait.
            now_ = time.time()
            bars_ = px_bars(self.desk, m_)
            sp_ = spike_recent(bars_, now_, float(sw_.get("spike_pct", 15.0)), int(sw_.get("within_min", 2)))
            if sp_ is not None:
                rec_ = [b for b in bars_ if b[0] >= int(now_ // 60) - 2]
                hi_ = max([b[2] for b in rec_] or [0.0])
                w_ = {"since": now_, "since_min": int(now_ // 60), "hi": hi_, "red": False, "seen_min": int(now_ // 60) - 1,
                      "spike": sp_, "tok": dict(tok), "size_pct": size_pct, "plan": plan, "reason": out.get("reason") or "",
                      "x": xh, "tape": snap.get("live_tape"), "soft": snap.get("soft_flags"), "dev_seller": dev_seller,
                      "size_mult": 0.5 if half else 1.0, "half": half}
                with self.lock:
                    self.spike_wait[m_] = w_
                    self._save()
                log.info("AI_SPIKE_WAIT %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "spike_pct": sp_,
                                                         "value": val_, "size_pct": size_pct}))
                self._pipe("spike_wait")
                self._nope("spike_wait")
                return
        self._pipe("ai_buy")
        self._open_fail = None
        if not self.open(tok, size_pct, plan, out.get("reason") or "", x=xh, tape=snap.get("live_tape"), dev_seller=dev_seller,
                         size_mult=0.5 if half else 1.0, half_why=half):
            if self._open_fail == "price_mismatch":
                self._nope("price_mismatch")
                with self.lock:
                    self.asked.pop(m_, None)   # the next offer asks again once the prices agree
                return
            self._nope("open_failed")
            log.warning("AI_OPEN_FAIL %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "size_pct": size_pct,
                                                       "cash": round(self.state.get("cash") or 0, 2),
                                                       "open": len(self.state["open"]), "liq": tok.get("liq_usd")}))
        else:
            self._mark("bought")
            self._count_call("bought", (tok.get("_src") or {}).get("signal") or "scan")
            if fresh_call:
                with self.lock:   # X re-read 30 min later, persisted (Grok #8 13:02Z), swept in mark()
                    self.state.setdefault("fresh_reread", []).append(
                        {"mint": m_, "symbol": tok.get("symbol"), "age": float(tok.get("pair_age_min") or 0),
                         "buy_ts": time.time(), "due": time.time() + float(fl_.get("reread_s", 1800))})
                    self._save()

    def _fresh_lane(self, tok, snap):
        """FRESH LANE (Jack Dec 10 6:05 AM CT "catch these coins before the 300% pumps", 7:53 AM "the entries are the problem").
        PRERUN_X (#228, Dec 8-10, 250 young curve coins, first young read each, no look-ahead, base exits, 4.3 pt cost):
        CA posted by 0 X accounts so far -> 167 coins, EV capped +13.9 / +9.1 %/trade, 2%-trimmed +8.3 / +3.0, median
        +3.5 / +1.1, 51% win, in BOTH halves; 1-2 accounts already posting (caller rings) -> 76 coins, -11.9 / -7.5, median
        -12 / -19. So: a bonding-curve coin under 45 min old, at our FIRST sighting, with no X talk yet, is bought by code at
        full size, before the pop and before the talk (the pump/young waits are for later sightings). The rug screen above
        still runs first. Anything else (X already talking, no X read, second sighting) takes the normal path."""
        fl = self.cfg.get("fresh_lane") or {}
        if not fl.get("on"):
            return False
        m_ = tok.get("mint")
        src = tok.get("_src") or {}
        age = tok.get("pair_age_min")
        if (not m_ or tok.get("stage") != "bonding_curve" or age is None or float(age) >= float(fl.get("age_max", 45))
                or src.get("signal") in ("manual", "desk_call", "watch_entry")):
            return False
        with self.lock:
            quiet = getattr(self, "fresh_quiet", None)
            if quiet is None:
                quiet = self.fresh_quiet = {}
            if m_ in self.state["open"]:
                return False
            if m_ in self.fresh_seen and m_ not in quiet:
                return False
            if m_ in quiet and time.time() - quiet[m_] < float(fl.get("quiet_recheck_s", 240)):
                self.asked.pop(m_, None)   # no AI call: the fresh lane's own 4-min re-read clock rules, not reask_min
                self._nope("fresh_quiet")
                return True
            if len(self.fresh_seen) > 20000:
                self.fresh_seen.clear()
                quiet.clear()
            self.fresh_seen.add(m_)
            if any(r.get("mint") == m_ for r in (self.state.get("closed") or [])[-500:]):
                return False
            day = time.strftime("%Y-%m-%d", time.gmtime())
            if self.fresh_x.get("day") != day:
                self.fresh_x = {"day": day, "n": 0}
            if self.fresh_x["n"] >= int(fl.get("x_daily", 200)):
                return False
            self.fresh_x["n"] += 1
        try:
            from . import xread
            if not xread.enabled():
                return False
            cfg = {**(self.desk.cfg or {}), "xread": {**((self.desk.cfg or {}).get("xread") or {}), "max_pages": 1,
                                                      "timeout_s": 4.0, "deadline_s": 6.0}}
            xr = xread.early_authors(m_, time.time() - (float(age) + 30) * 60, cfg)
        except Exception:
            xr = None
        n_auth = None if not xr else int(xr.get("authors") or 0)
        log.info("AI_FRESH %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "age_min": round(float(age), 1),
                                            "x_authors": n_auth, "chg_5m": tok.get("chg_5m"), "mcap": tok.get("mcap"),
                                            "fresh_call": n_auth == 0}))
        if n_auth is None:
            return False
        with self.lock:
            self.fresh_quiet.pop(m_, None)
        try:
            net_f_ = float(tok.get("flow_buy_sol") or 0) - float(tok.get("flow_sell_sol") or 0)
            buyers_f_ = int(tok.get("flow_buyers") or 0)
        except (TypeError, ValueError):
            net_f_, buyers_f_ = 0.0, 0
        strong_flow_ = net_f_ >= float(fl.get("flow_net_sol", 6.0)) and buyers_f_ >= int(fl.get("flow_buyers", 30))
        if n_auth == 0 and fl.get("need_talk", True) and strong_flow_ and fl.get("quiet_flow_ask", False):
            # PULLED Dec 11 16:47Z (Grok #8 $ replay, 212 call moments, +20/-35/30 min, $10): red both halves at both
            # bars (b>=30 -$1.55/-$1.63 per trade, b>=55 -$1.27/-$1.51, red before costs). Flow picks peaks, but these
            # coins dip -35% first about half the time. Off by default; flip fresh_lane.quiet_flow_ask to re-test.
            # QUIET BUT MONEY POURING IN (Jack Dec 11 9:49 AM CT "you're not even looking at X ... 5 or 10 reasons"; Grok
            # #8 15:57Z: curve call moments with net stream flow >= 6 SOL ran +50% 41/45% of the time, 49/53% with 55+
            # buyers, rugs 11-15%, both halves; zero X on a coin minutes old is normal). Instead of waiting for X, the AI
            # gets the coin now with X marked quiet and judges the tape reasons; smallest size via the micro-curve rule.
            tok["_src"] = dict(src, lane="fresh", x_authors=0, fresh_flow=round(net_f_, 1))
            snap["fresh_call"] = (
                f"FRESH CALL, MONEY BEFORE TALK: bonding-curve coin {float(age):.0f} min old, nobody on X yet, but "
                f"{net_f_:.1f} SOL net has flowed in from {buyers_f_} buyers in the last 3 min (Grok: coins like this ran "
                "+50% about half the time). Judge the tape: a floor, buyers still leading, clean wallets, not a finished "
                "spike. No X talk is NOT a minus here.")
            self._pipe("fresh_flow")
            log.info("AI_FRESH_FLOW %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "age_min": round(float(age), 1),
                                                     "net_sol": round(net_f_, 2), "buyers": buyers_f_, "mcap": tok.get("mcap")}))
            return False
        if n_auth == 0 and fl.get("need_talk", True):
            # A LITTLE BUILD FIRST (Jack Dec 10 8:18 AM CT: "you don't want nobody talking about it. You want at least a few
            # people talking about it ... a little bit of build before the masses"). No one posting yet: don't buy, re-read
            # X when the coin is offered again (every ~4+ min) until it is age_max old. Note PRERUN_X Dec 8-10: 0 authors
            # was the +EV bucket and 1-2 authors (mostly caller rings) -EV, so the AI must tell organic talk from rings.
            with self.lock:
                self.fresh_quiet[m_] = time.time()
                self.asked.pop(m_, None)
            log.info("AI_FRESH_WAIT %s", json.dumps({"symbol": tok.get("symbol"), "mint": m_, "age_min": round(float(age), 1),
                                                     "mcap": tok.get("mcap")}))
            self._nope("fresh_quiet")
            return True
        if n_auth >= 1 and fl.get("need_talk", True):
            tok["_src"] = dict(src, lane="fresh", x_authors=n_auth)
            snap["fresh_call"] = (
                f"FRESH CALL WITH EARLY TALK: bonding-curve coin {float(age):.0f} min old, {n_auth} X account(s) posting it "
                "so far. Jack (8:18 AM CT): get in when a few real people are talking about it, a little build before the "
                "masses. READ THE POSTS in story.x.texts: different real accounts talking about the meme/idea, replies, "
                "varied wording = the organic build you want -> BUY on a good entry. CA-only posts, one 'Nx on my call / "
                "join my TG' template, the same caller accounts = a caller ring pumping to exit (Dec 8-10: early ring "
                "talk lost 8-12% a trade) -> SKIP or WATCH. On a coin this young the 5m/1h change is its whole life, so "
                "R2 (5m change, vertical) does NOT apply. BUY only with real conviction (value 50+); below 50 the code "
                "won't buy it.")
            snap["x_early"] = {k: xr.get(k) for k in ("heat", "posts", "authors", "texts")}
            return False
        if n_auth == 0:
            tok["_src"] = dict(src, lane="fresh")
            snap["fresh_call"] = (
                f"FRESH CALL: bonding-curve coin {float(age):.0f} min old, first time we see it, NOBODY on X is posting the CA "
                "yet. Over Dec 8-10 this exact spot (250 coins, both halves) made money: about +3 to +8% a trade, half "
                "of them winners, because we are in before the crowd and the X talk. Your job is ONLY the entry: read the "
                "chart and the live flow. BUY if it is basing, early, or the first leg with real buyers. WATCH (say exactly "
                "what entry you want) if it is mid-spike or sellers are dumping. SKIP only for a real problem (rug signs, "
                "dev dumping, one wallet doing all the buying). On a coin this young the 5m/1h change is its whole life since "
                "launch, so playbook rules about 5m change or vertical candles (R2) do NOT apply to fresh calls. BUY only "
                "with real conviction (value 50+): a name/idea worth something and a crowd actually forming; first sight, "
                "'no rug signs' and a few buyers are not a reason (Jack 8:16 AM CT). Below 50 the code won't buy it.")
        else:
            snap["fresh_call"] = (
                f"CAUTION: young curve coin, but {n_auth} X account(s) already posting the CA this early. On Dec 8-10 that "
                "spot lost 8-12% a trade (early posts are mostly caller rings pumping to exit). Needs a clearly better entry.")
        snap["x_early"] = {k: xr.get(k) for k in ("heat", "posts", "authors")}
        return False

    def fresh_reread_sweep(self, now=None, inline=False):
        """Run every due fresh-lane X re-read (overdue ones right after a restart; the window is fixed, so late = same)."""
        now = now or time.time()
        with self.lock:
            q = self.state.get("fresh_reread") or []
            due = [r for r in q if r.get("due", 0) <= now]
            if not due:
                return 0
            self.state["fresh_reread"] = [r for r in q if r.get("due", 0) > now]
            self._save()
        for r in due:
            self._fresh_reread_later(r["mint"], r.get("symbol"), float(r.get("age") or 0), float(r["buy_ts"]),
                                     0 if inline else 0.01, entry=r)
        return len(due)

    def _fresh_reread_later(self, mint, symbol, age, buy_ts, delay_s, fetch=None, entry=None):
        """Grok #8 12:59Z: a live X read can say 0 while posts are already up (indexing lag, STRKFUN Dec 9). Re-read the
        same window (launch-30m .. buy time) ~30 min later and log it next to the live 0, so #230 is graded by the
        re-read bucket too. If live-0 / re-read-1+ trades drag the lane, the fix is a second quick read before the buy."""
        def go():
            try:
                from . import xread
                xr = xread.early_authors(mint, buy_ts - (age + 30) * 60, self.desk.cfg, until_ts=buy_ts, fetch=fetch)
            except Exception:
                xr = None
            if xr is None and entry is not None and int(entry.get("tries") or 0) < 2:
                # failed read (fetch error / timeout / budget): retry in 2 min, 3 tries in all (Grok #8 13:05Z); the
                # window is fixed, so a later try gives the same answer
                with self.lock:
                    self.state.setdefault("fresh_reread", []).append(
                        dict(entry, due=time.time() + 120, tries=int(entry.get("tries") or 0) + 1))
                    self._save()
                return
            log.info("AI_FRESH_REREAD %s", json.dumps({"symbol": symbol, "mint": mint, "x_live": 0,
                                                       "x_reread": None if not xr else int(xr.get("authors") or 0),
                                                       "posts": None if not xr else xr.get("posts")}))
        if delay_s <= 0:
            go()
            return None
        t = threading.Timer(delay_s, go)
        t.daemon = True
        t.start()
        return t

    def _pool_watch(self, tok):
        try:
            pw = getattr(self.desk, "poolwatch", None)
            if pw is None:
                from .poolwatch import PoolWatch
                pw = self.desk.poolwatch = PoolWatch(self.desk, (getattr(self.desk, "cfg", None) or {}).get("poolwatch"))
            return pw.want(tok.get("mint"), tok.get("pair"))
        except Exception:
            log.exception("pool watch failed")
            return False

    def _chart(self, tok, ttl=None):
        try:
            from . import data
            kw = {"ttl": ttl} if ttl else {}
            return chart_words(data.candles(tok.get("pair"), limit=15, max_wait_s=2.0, **kw))
        except Exception:
            return None

    def _idea_history(self, tok, now=None):
        """HAS IT BEEN DONE BEFORE? (Jack Dec 10 6:59 PM CT). Every coin we look at goes in a 14-day name index (symbol
        and name, lowercased); returns how many OTHER coins carried this name and when we first saw one."""
        now = now or time.time()
        keys = {re.sub(r"[^a-z0-9]", "", str(tok.get(k) or "").lower()) for k in ("symbol", "name")}
        keys = {k for k in keys if len(k) >= 3}
        m = tok.get("mint")
        with self.lock:
            return self._idea_history_locked(tok, keys, m, now)

    def _idea_history_locked(self, tok, keys, m, now):
        idx = self.state.setdefault("names", {})
        others, first = set(), None
        for k in keys:
            e = idx.get(k)
            if e:
                ms = [x for x in e.get("mints", []) if x != m]
                others.update(ms)
                if ms and (first is None or e["first"] < first):
                    first = e["first"]
            e = idx.setdefault(k, {"first": now, "mints": []})
            if m and m not in e["mints"]:
                e["mints"] = (e["mints"] + [m])[-20:]
            e["last"] = now
        if len(idx) > int(self.cfg.get("names_max", 8000)):   # bounded: the index is saved with the trader state
            keep = sorted(idx.items(), key=lambda kv: -kv[1].get("last", kv[1]["first"]))[:int(self.cfg.get("names_max", 8000)) * 3 // 4]
            cut = now - 14 * 86400
            self.state["names"] = {k: v for k, v in keep if v.get("last", v["first"]) >= cut}
        if not others:
            return "first coin with this name we have seen in 14 days (an original idea, or one nobody has tried yet)"
        return (f"done before: {len(others)}{'+' if len(others) >= 20 else ''} other coins with this name since "
                f"{time.strftime('%b %d %H:%MZ', time.gmtime(first))}" if first else f"{len(others)} other coins with this name")

    SHAPE_KEYS = ("fresh_flow", "watch40", "watch35_curve", "watch35_grad", "old_flip", "flip_path", "two_sided", "thin_burst", "young_curve", "dev_sold", "dust_buyers",
                  "other_pad", "stream_hot", "small_value", "tell", "copy_ran")

    @staticmethod
    def _shapes(src):
        """Entry shapes of a trade (from its src), for the live loss memory (Jack Dec 11 5:41 AM CT: "why do you keep
        repeating bad trades", 5:43 "Why isn't the bot learning")."""
        src = src if isinstance(src, dict) else {}
        out = [k for k in AITrader.SHAPE_KEYS if src.get(k)]
        if src.get("meta_wave") or "meta:" in str(src.get("news_override") or ""):
            out.append("copy")
        pb = src.get("playbook")
        if isinstance(pb, (int, float)) and pb <= 1:
            out.append("playbook_low")
        if len(src.get("entry_flags") or []) >= 2:
            out.append("flags2")
        sig = src.get("signal")
        if sig:
            out.append("sig:" + str(sig))
        return out

    def loss_memory(self, now=None):
        """LIVE LOSS MEMORY: every entry shape graded on the trades closed in the last loss_mem_h hours, recomputed at most
        once a minute. A shape with n >= loss_mem_n, $/trade <= loss_mem_kill_usd and red in BOTH halves of its own trades
        AND worse than the trades without it by kill_margin_usd in both halves (Dec 12) is KILLED: no buy carries it until the rolling window clears it. No day-end wait, no human."""
        now = now or time.time()
        c = self.cfg.get("loss_memory") or {}
        if not c.get("on", True):
            return {"stats": {}, "killed": set(c.get("always_kill") or [])}
        cache = getattr(self, "_lossmem", None)
        if cache and now - cache["t"] < 60:
            return cache
        win = float(c.get("hours", 24)) * 3600
        now_c = clock.now().timestamp()
        rows = []
        for r in (self.state.get("closed") or [])[-400:]:
            try:
                ts = clock.parse(r["closed_at"]).timestamp()
            except Exception:
                continue
            if now_c - ts <= win and not r.get("voided"):
                rows.append((ts, float(r.get("pnl_usd") or 0), self._shapes(r.get("src"))))
        rows.sort()
        stats = {}
        for ts, pnl, shp in rows:
            for k in shp:
                stats.setdefault(k, []).append(pnl)
        killed = set(c.get("always_kill") or [])
        out = {}
        # WORSE THAN THE REST, NOT JUST RED (Dec 12 03:50 CT: 0 buys for 2 h 10 min while ~120 AI answers/h flowed;
        # with every trade red on average, 9 of the commonest shapes were "red both halves" - small_value alone is on
        # 49 of the window's buys - so nearly every BUY died as repeat_loser). A shape is killed only when it is red AND
        # loses more per trade than the trades without it, by kill_margin_usd, in BOTH halves (split at the shape's own
        # middle trade). That still kills the real outliers (dev_sold, young_curve) and lets the baseline trade.
        margin = float(c.get("kill_margin_usd", 0.5))
        for k, v in stats.items():
            n = len(v)
            h1, h2 = v[: n // 2], v[n // 2:]
            per = sum(v) / n
            out[k] = {"n": n, "usd": round(sum(v), 2), "per": round(per, 2), "win": round(sum(1 for x in v if x > 0) / n * 100)}
            if not (n >= int(c.get("n", 10)) and per <= float(c.get("kill_usd", -1.0)) and h1 and h2
                    and sum(h1) < 0 and sum(h2) < 0 and not k.startswith("sig:")):
                continue
            ts_k = [ts for ts, _, shp in rows if k in shp]
            cut = ts_k[n // 2]
            worse = True
            ctrl = []
            min_ctrl = int(c.get("min_controls", 10))
            for half in (0, 1):
                sh = [p for ts, p, shp in rows if k in shp and ((ts < cut) if half == 0 else (ts >= cut))]
                rest = [p for ts, p, shp in rows if k not in shp and ((ts < cut) if half == 0 else (ts >= cut))]
                ctrl.append(len(rest))
                # no trades without the shape in a half = no comparison (ChatGPT 10:29Z), never a $0 baseline
                if not sh or len(rest) < min_ctrl or sum(sh) / len(sh) > sum(rest) / len(rest) - margin:
                    worse = False
            out[k]["worse_both"] = worse
            out[k]["controls"] = ctrl
            if worse:
                killed.add(k)
        prev = set((cache or {}).get("killed") or [])
        if killed != prev:
            log.info("AI_LOSS_MEMORY %s", json.dumps({"killed": sorted(killed), "added": sorted(killed - prev),
                                                      "cleared": sorted(prev - killed),
                                                      "stats": {k: out[k] for k in sorted(killed) if k in out}}))
        self._lossmem = {"t": now, "stats": out, "killed": killed}
        return self._lossmem

    @staticmethod
    def _look_feats(age, stage, mcap, chg5, b30, s30):
        """Shape of a coin at the buy, in coarse buckets: age, curve vs graduated, market cap, 5m move, 30s tape lead."""
        def bk(v, cuts):
            if v is None:
                return None
            try:
                v = float(v)
            except (TypeError, ValueError):
                return None
            return sum(1 for c in cuts if v >= c)
        lead = None
        if b30 is not None or s30 is not None:
            lead = int(float(b30 or 0) > float(s30 or 0))
        return {"age": bk(age, (15, 60, 180, 720)), "curve": int(stage == "bonding_curve") if stage else None,
                "mcap": bk(mcap, (10000, 30000, 100000, 500000)), "chg5": bk(chg5, (0, 15, 40)), "lead": lead}

    def _lookalikes(self, tok, k=30, tape=None, buys=False):
        """PAST LOOKALIKES (Jack Dec 11 6:34 PM CT "dial in these brains"; ChatGPT review 02:00Z Dec 12): earlier AI looks
        whose coin shape best matches this one, with the exit-independent first-passage label from callfollow.anchor
        (+20% before -35% within 30 min of that look). Unknown labels are left out."""
        lt = tape if isinstance(tape, dict) else {}
        t30 = lt.get("30s") or {}
        cur = self._look_feats(tok.get("pair_age_min"), tok.get("stage"), self._mcap_of(tok)[0], tok.get("chg_5m"),
                               t30.get("sol_bought"), t30.get("sol_sold"))
        rows, seen = [], set()
        for r in reversed(list(getattr(self.follow, "labels", []) or [])):
            if r.get("label") not in ("take", "floor", "neither") or r.get("mint") == tok.get("mint"):
                continue
            if (r.get("kind") == "BUY_BACKFILL") != bool(buys):   # decision-time looks and past fills stay apart
                continue
            key = (r.get("mint"), int(float(r.get("t") or 0) // 900))   # one label per coin per 15 min
            if key in seen:
                continue
            f = r.get("feats") or {}
            score = sum(1 for kk, v in cur.items() if v is not None and f.get(kk) is not None and f[kk] == v)
            known = sum(1 for kk, v in cur.items() if v is not None and f.get(kk) is not None)
            if known >= 3 and score >= known - 1 and score >= 3:
                seen.add(key)
                rows.append((score, r))
        rows.sort(key=lambda x: (x[0], x[1].get("t") or 0), reverse=True)   # best match, then newest
        return [r for _, r in rows[:k]]

    def _lookalikes_note(self, tok, tape=None):
        c = self.cfg.get("lookalikes") or {}
        if not c.get("on", True):
            return None
        k, mn = int(c.get("k", 30)), int(c.get("min_n", 8))
        parts = []
        ex = lambda rs: ", ".join(str(r.get("symbol")) for r in rs[:3])
        rows = self._lookalikes(tok, k, tape)
        if len(rows) >= mn:
            hit = [r for r in rows if r.get("label") == "take"]
            flo = [r for r in rows if r.get("label") == "floor"]
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["look_n"], tok["_src"]["look_hit"] = len(rows), round(len(hit) / len(rows) * 100)
            parts.append(f"{len(rows)} earlier AI looks at coins shaped like this: {len(hit)} went +20% before -35% within "
                         f"30 min ({len(hit) / len(rows) * 100:.0f}%), {len(flo)} hit -35% first, the rest neither"
                         + (f" (went +20: {ex(hit)}; hit -35: {ex(flo)})" if hit or flo else ""))
        brow = self._lookalikes(tok, k, tape, buys=True)
        if len(brow) >= mn:
            bh = [r for r in brow if r.get("label") == "take"]
            bf = [r for r in brow if r.get("label") == "floor"]
            if isinstance(tok.get("_src"), dict):
                tok["_src"]["look_buy_n"], tok["_src"]["look_buy_hit"] = len(brow), round(len(bh) / len(brow) * 100)
            parts.append(f"{len(brow)} of our past BUYS shaped like this (Dec 9-11): {len(bh)} went +20% before -35% "
                         f"({len(bh) / len(brow) * 100:.0f}%), {len(bf)} hit -35% first")
        if not parts:
            return None
        return ("PAST LOOKALIKES (same age / curve-or-graduated / market cap / 5m move / 30s tape shape; each labelled on "
                "the coin's own price path for 30 min, whatever we did): " + "; ".join(parts) + ". This is the same "
                "target as p_take: use it as the base rate, then move only for what is clearly different about this coin.")

    def _loss_memory_note(self):
        lm = self.loss_memory()
        st = lm.get("stats") or {}
        worst = sorted(((k, v) for k, v in st.items() if v["n"] >= 5 and not k.startswith("sig:")), key=lambda kv: kv[1]["per"])[:5]
        if not worst:
            return None
        bits = "; ".join(f"{k} {v['n']} trades {v['per']:+.2f}$/trade {v['win']}% wins" for k, v in worst)
        losers = [r for r in (self.state.get("closed") or [])[-40:] if float(r.get("pnl_usd") or 0) < 0][-5:]
        lb = "; ".join(f"{r.get('symbol')} {float(r.get('pnl_pct') or 0):+.0f}% (setup: {str(r.get('setup') or '')[:70]})"
                       for r in losers)
        return ("WHAT LOST FOR US IN THE LAST 24 H (live, updates every minute): " + bits +
                (". Latest losers: " + lb if lb else "") +
                ". Shapes already killed by the loss memory are refused in code: " + (", ".join(sorted(lm.get("killed") or [])) or "none") +
                ". Do not repeat these: if this coin looks like them, say WATCH or SKIP.")

    def _meta_wave(self, tok):
        """Free news tell: the coin's own SYMBOL word on 3+ coins seen in the last 2 h (a fresh wave, not a side word like
        "admin"). Eisenkot Dec 10: 3 mints named after Israel's new PM inside 15 min."""
        try:
            mw = getattr(self.desk, "metawave", None)
            sym = re.sub(r"[^a-z0-9]", "", str(tok.get("symbol") or "").lower())
            seen = (getattr(mw, "seen", None) or {}).get(sym) or {}
            n = sum(1 for ts in seen.values() if ts >= time.time() - 7200)
            if len(sym) >= 3 and n >= int(self.cfg.get("news_override_meta_coins", 3)):
                return f"meta: {n} new coins named {sym} in the last 2 h (a fresh news wave)"
        except Exception:
            pass
        return None

    def _news_story(self, tok):
        """Is this coin riding a news/meta story? (a) META: its name word is on several coins launched in the last hours
        (Eisenkot: 3 mints named after Israel's new PM inside 15 min), (b) X: posts link news sites, or many distinct authors.
        Returns a short reason or None. The X read is kept on the token so the entry does not pay for it twice."""
        wave = self._meta_wave(tok)
        if wave:
            return wave
        xs = self._x_heat(tok)
        if not xs:
            return None
        news = list(xs.get("news_domains") or [])
        if news and isinstance(tok.get("website"), str):
            wd = tok["website"].lower().split("//", 1)[-1].split("/", 1)[0].removeprefix("www.")
            news = [d for d in news if d != wd]
        tok["_x_pre"] = dict(xs, news_domains=news)
        if news:
            return f"news: X posts link {', '.join(news[:3])}"
        if int(xs.get("authors") or 0) >= int(self.cfg.get("news_override_authors", 8)):
            return f"talk: {int(xs.get('authors') or 0)} people posting about it on X"
        return None

    def _x_heat(self, tok):
        try:
            from . import xread
            if not xread.enabled():
                return None
            day = time.strftime("%Y-%m-%d", time.gmtime())
            with self.lock:
                if self.x_reads.get("day") != day:
                    self.x_reads = {"day": day, "n": 0}
                if self.x_reads["n"] >= self.cfg["x_daily_reads"]:
                    return None
                # PACED THROUGH THE DAY (Dec 11: the 1,000 daily reads ran out at 06:30Z, so every AI buy from 12:30 AM CT
                # on said "no X read"). Allow the day's share up to this hour plus x_pace_slack, so reads last all 24 h.
                g_ = time.gmtime()
                share_ = float(self.cfg["x_daily_reads"]) * (g_.tm_hour + g_.tm_min / 60 + 1) / 24
                if self.x_reads["n"] >= share_ + float(self.cfg.get("x_pace_slack", 60)):
                    self._nope_x = getattr(self, "_nope_x", 0) + 1
                    return None
                self.x_reads["n"] += 1
            age = float(tok.get("pair_age_min") or 0)
            cfg = {**(self.desk.cfg or {}), "xread": {**((self.desk.cfg or {}).get("xread") or {}), "max_pages": 1,
                                                      "timeout_s": 4.0, "deadline_s": 6.0}}
            xr = xread.early_authors(tok["mint"], time.time() - (age + 120) * 60, cfg)
            if not xr:
                return None
            return {k: xr.get(k) for k in ("heat", "last5", "peak5", "posts", "authors", "new_10m", "texts", "news_domains", "scam_domains",
                                           "first_post_min_ago")}
        except Exception:
            log.exception("ai x read failed")
            return None

    def open(self, tok, size_pct, plan, reason, x=None, tape=None, dev_seller=False, size_mult=1.0, half_why=None):
        c = self.cfg
        # HONEST FILL (Dec 9 8:37 PM CT): the buy priced at the DexScreener quote, which can lag the chain. OSCAR was bought at a
        # stale quote and showed "+21.6%" 2 s later on the live tick, so it booked a fake trim. When the stream has a fresh
        # price (<=15 s) above the quote and within 3x of it, buy at that price instead. Never fill below the quote.
        try:
            sm = getattr(self.desk, "smart", None)
            st = (getattr(getattr(sm, "led", None), "mints", {}) or {}).get(tok.get("mint")) or {}
            su = getattr(sm, "sol_usd", None)
            if st.get("px") and su and time.time() - float(st.get("last") or 0) <= 15:
                lp = float(st["px"]) * float(su)
                q = float(tok.get("price_usd") or 0)
                mm = float(c.get("fill_mismatch_pct", 25))
                fl15 = [f for f in list(st.get("flow") or ()) if f and float(f[0] or 0) >= time.time() - 15]
                n15 = len(fl15)
                # Grok #8 16:39Z: count BUYS from DISTINCT wallets; one outlier buy + a sell into it (give-back) or one
                # wallet splitting a buy is the outlier shape, not a real leg
                bw15 = len({f[3] for f in fl15 if len(f) > 3 and f[1]})
                if (q > 0 and lp > q * (1 + mm / 100) and mm > 0 and bw15 < int(c.get("fill_real_swaps", 2))
                        and (tok.get("_src") or {}).get("signal") not in ("manual", "desk_call")):
                    # PRICES DISAGREE, DON'T BUY (Amy Dec 10 16:22Z: filled on a live tick 59% over the DexScreener quote,
                    # sold 3 s later at the quote = -40% booked on a price gap, not a move). Wait until the two agree (OSCAR Dec 9 lag of ~20% still fills at the live price).
                    self._open_fail = "price_mismatch"
                    log.info("AI_PRICE_MISMATCH %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"),
                                                                 "quote": q, "live": lp, "swaps_15s": n15, "buy_wallets_15s": bw15,
                                                                 "gap_pct": round((lp / q - 1) * 100, 1)}))
                    # Grok #8 16:34Z: a curve swap is a real print; a 25%+ gap backed by 2+ swaps in 15 s is the quote
                    # lagging a real move (fills at live, marked on live). Only an isolated swap is treated as an outlier.
                    self._mm_check.append({"mint": tok.get("mint"), "symbol": tok.get("symbol"), "quote": q, "live": lp,
                                           "due": time.time() + 60})
                    del self._mm_check[:-50]
                    return None
                if q > 0 and q < lp <= q * 3:
                    tok = dict(tok, price_usd=lp, quote_px=q)
                elif (q > 0 and lp < q * 0.995 and c.get("fill_below_quote", True)
                      and ((lp >= q * float(c.get("fill_below_min", 0.8)) and n15 >= int(c.get("fill_real_swaps", 2)))
                           # CURVE COINS FILL AT THE CURVE (QUANTA Dec 11 20:43Z: bought at a quote 1.55x the live curve
                           # price on a coin down 34% in 5m, closed 2 s later at -38.8% by the floor on the live tape).
                           # A pump.fun curve swap is a real print and the only price a buy can get, so a fresh curve
                           # price below the quote is the fill whatever the gap or swap count (0.3x sanity floor).
                           or (tok.get("stage") == "bonding_curve"
                               and lp >= q * float(c.get("fill_below_min_curve", 0.3)))
                           # FRESH MIGRATION POOL FILLS AT THE POOL (NOSWAPS Dec 12 15:02Z: graduated 1.4 min earlier,
                           # filled at a DexScreener quote 1.6x the new PumpSwap pool during the migration flush, floor
                           # -40% in 2 s, then the coin ran +312%). The pool pump.fun migrates into is the coin's only
                           # market for its first minutes, so its swaps are the price a buy gets (2+ swaps in 15 s).
                           or (tok.get("stage") == "graduated"
                               and float(tok.get("pair_age_min") if tok.get("pair_age_min") is not None else 1e9)
                               <= float(c.get("fill_fresh_pool_min", 30))
                               and n15 >= int(c.get("fill_real_swaps", 2))
                               and lp >= q * float(c.get("fill_below_min_curve", 0.3))))):
                    # QUOTE ABOVE THE CHAIN (Koji Dec 11 10:47Z: filled at a DexScreener quote 12% over the live pool,
                    # tape30 read -11.9% at second 2, AI trimmed -17%). A real buy fills at the pool price, and mark()
                    # already marks on the stream, so a fill at a stale high quote books a fake instant loss. Fill at the
                    # live price when 2+ swaps in 15 s back it and it is within fill_below_min of the quote.
                    log.info("AI_FILL_LIVE_BELOW %s", json.dumps({"symbol": tok.get("symbol"), "mint": tok.get("mint"),
                                                                  "quote": q, "live": lp, "swaps_15s": n15,
                                                                  "gap_pct": round((lp / q - 1) * 100, 1)}))
                    tok = dict(tok, price_usd=lp, quote_px=q)
        except Exception:
            pass
        # FILL PREMIUM (Grok #8 04:59Z Dec 12, 184 fill-anchored buys): paying > +10% over the close of the last FULLY
        # closed 1-min bar = buying into the move: -$1.97 / -$1.70 per trade and 47% / 62% never green on Dec 10 / Dec 11
        # vs -$0.58 for the rest at the same $20 size. Jack's rule: a weight, never a skip -> half size, logged on every
        # buy as src.fill_premium_pct so Dec 12 grades it by both halves. Paper experiment (cfg fill_premium).
        fp_ = self.cfg.get("fill_premium") or {}
        # Grok 05:05Z: the study's reference bar was <= 300 s old (median 28 s); an older bar (quiet coin waking up) is
        # logged but never halves, since that case was never measured.
        try:
            bars_ = px_bars(self.desk, tok.get("mint"))
            prem_ = fill_premium_pct(bars_, tok.get("price_usd"),
                                     getattr(getattr(self.desk, "smart", None), "sol_usd", None), time.time())
            age_ = fill_premium_bar_age(bars_, time.time())
        except Exception:
            prem_, age_ = None, None
        if prem_ is not None:
            src_ = dict(tok.get("_src") or {}, fill_premium_pct=prem_, fill_premium_bar_age_s=age_)
            if (fp_.get("on", True) and prem_ > float(fp_.get("over_pct", 10.0))
                    and age_ is not None and age_ <= float(fp_.get("max_bar_age_s", 300))
                    and src_.get("signal") not in ("manual", "desk_call")):
                src_["fill_premium_half"] = True
                size_mult = float(size_mult or 1.0) * float(fp_.get("size_mult", 0.5))
                self._pipe("fill_premium_half")
            tok = dict(tok, _src=src_)
        with self.lock:
            m = tok["mint"]
            if m in self.state["open"] or len(self.state["open"]) >= c["max_open"]:
                return None
            # UNLIMITED PAPER CASH (Jack Dec 10 1:02 PM CT: "don't worry about the cash in the wallet... make that an
            # unlimited amount. It's more the wins and losses that matter"). Sizes are a fixed % of start_usd ($500), so
            # a losing streak never shrinks them, and any shortfall is topped up (added to 'start'/topups_usd, so P&L =
            # wins and losses only). FOMOCAT Dec 10 18:16Z failed to open on $19.21 cash.
            equity = float(self.cfg["start_usd"])
            size = max(c["min_size_usd"], equity * size_pct / 100) * float(size_mult or 1.0)
            liq = float(tok.get("liq_usd") or 0)
            if liq > 0:   # live-able: never more than pool_cap_pct of the pool (Dec 9 sizes: $20 floor, ~$40 normal)
                size = min(size, liq * c["pool_cap_pct"] / 100)
            size = round(size, 2)
            if self.state["cash"] < size:
                top = round(size - self.state["cash"] + float(self.cfg["start_usd"]), 2)
                self.state["cash"] = round(self.state["cash"] + top, 4)
                self.state["start"] = round(float(self.state.get("start", self.cfg["start_usd"])) + top, 2)
                self.state["topups_usd"] = round(float(self.state.get("topups_usd") or 0) + top, 2)
                log.info("AI_WALLET_REFILL %s", json.dumps({"why": "cash_short", "topup": top, "size": size,
                                                             "topups_usd": self.state["topups_usd"]}))
            if size < c["min_size_usd"] * float(size_mult or 1.0):
                return None
            fill = tok["price_usd"] * (1 + c["slippage_pct"] / 100)
            fee = size * c["fee_pct"] / 100
            qty = (size - fee) / fill
            p = {"id": f"AI-{tok.get('symbol')}-{m[:4]}-{int(time.time())}", "mint": m, "symbol": tok.get("symbol"),
                 "pair": tok.get("pair"), "url": tok.get("url"), "opened_at": clock.iso(), "opened_ts": time.time(), "name": tok.get("name"),
                 "entry_px": tok["price_usd"], "fill": fill, "qty": qty, "size_usd": size, "realized_usd": 0.0,
                 "liq0": tok.get("liq_usd"), "plan": plan, "why": reason[:200], "last_px": tok["price_usd"],
                 "last_seen": time.time(), "high": tok["price_usd"], "asks": [], "dipped": False,
                 "src": tok.get("_src") or {}, "x": x, "size_pct": size_pct, "dev_seller": bool(dev_seller), "half": list(half_why or []),
                 "rules_used": tok.get("_rules_used") or [], "tape_at_buy": tape or {}, "reoffer": tok.get("_reoffer", 0),
                 "value": tok.get("_value"), "exit_plan": tok.get("_exit_plan"), "story": tok.get("_story"), "setup": tok.get("_setup"),
                 "sellers_ahead": tok.get("_sellers_ahead"), "age0": tok.get("pair_age_min"), "stage0": tok.get("stage"), "act0": activity(tok), "chg5_0": tok.get("chg_5m"), "chg1h_0": tok.get("chg_1h"), "mcap0": self._mcap_of(tok)[0] or None, "mcap_src": self._mcap_of(tok)[1], "quote_sym": tok.get("quote_sym"),
                 "dev_net_sol": _dev_net(tape), "dev_sold0": ((tape or {}).get("dev") or {}).get("sold_sol")
                 if isinstance((tape or {}).get("dev"), dict) else None,
                 "tape0": {k: (tape or {}).get(k) for k in ("30s", "5m", "new_buyers_10m", "dev") if (tape or {}).get(k) is not None}}
            self.state["cash"] = round(self.state["cash"] - size, 4)
            self.state["open"][m] = p
            self.state["last_buy_ts"] = p["opened_ts"]
            # ENTRY PATH (desk/reconcile.py): mid price at the fill, plus the quote and live price the fill was chosen from
            self.entry_log.append({"id": p["id"], "mint": m, "symbol": p["symbol"], "t": p["opened_ts"], "px": tok["price_usd"],
                                   "quote_px": tok.get("quote_px"), "live_px": self._live_px(m, 15.0),
                                   "stage": tok.get("stage"), "src": (p["src"] or {}).get("signal"), "fwd": {}})
            del self.entry_log[:-300]
            self._save()
        log.info("AI_OPEN %s", json.dumps({"id": p["id"], "symbol": p["symbol"], "mint": m, "size_usd": size, "size_pct": size_pct,
                                           "plan": plan, "why": p["why"], "price": tok["price_usd"], "src": p["src"],
                                           "x": x, "tape0": p["tape0"], "dev_net_sol": p["dev_net_sol"],
                                           "dev_seller": p["dev_seller"], "reoffer": p.get("reoffer", 0), "half": p["half"],
                                           "value": p.get("value"), "exit_plan": p.get("exit_plan"), "story": p.get("story"), "setup": p.get("setup")}))
        self._notify(f"🤖 AI 🟢 BUY {p['symbol']} ${size:.2f} · {p['why'][:120]}", rich=("buy", p))
        return p

    # ---------------------------------------------------------------- holding
    def _px_band(self, p):
        """How far a stream price may sit from the quote and still mark this position. Curve coins really move 1.8x+ in a
        burst while the quote lags (RISKYGIGA), so 0.5-3x. A graduated coin with a real pool can't: BITPE Dec 11 01:49Z
        ($1M mcap, $69k pool) marked a stream px 2.96x the quote, the AI judge 'trimmed' it at "+182%" = +$33.75 fake while
        the quote showed -5% (3.13x prints were already rejected as outliers). Graduated at mcap >= band_mcap: up to 1.5x (down to 0.5x)."""
        try:
            big = p.get("stage0") == "graduated" and float(p.get("mcap0") or 0) >= float(self.cfg.get("band_mcap", 100000))
        except (TypeError, ValueError):
            big = False
        return (0.5, 1.5) if big else (0.5, 3.0)   # downside stays wide: a real crash must still hit the floor

    def _live_px(self, m, max_age_s=15.0):
        """Fresh stream price in USD for a mint (<= max_age_s old), else None."""
        try:
            sm = getattr(self.desk, "smart", None)
            st = (getattr(getattr(sm, "led", None), "mints", {}) or {}).get(m) or {}
            su = getattr(sm, "sol_usd", None)
            if st.get("px") and su and time.time() - float(st.get("last") or 0) <= max_age_s:
                return float(st["px"]) * float(su)
        except Exception:
            pass
        return None

    def _spike_wait_sweep(self, lookup=None, now=None):
        """Held spike buys: buy at the first calm base, drop after max_wait_s, re-run the rug screen before the fill."""
        if not self.spike_wait:
            return
        now = time.time() if now is None else now
        sw_ = self.cfg.get("spike_wait") or {}
        due = []
        with self.lock:
            for m, w in list(self.spike_wait.items()):
                if m in self.state["open"]:
                    self.spike_wait.pop(m, None)
                elif now - w["since"] > float(sw_.get("max_wait_s", 1800)):
                    # No base in 30 min: buy anyway at the held size (Jack "don't trade less"; Grok #8 20:36Z), tagged
                    # src.spike_wait.expiry so that leg is graded on its own (the replay counted it as $0, unmeasured).
                    self.spike_wait.pop(m, None)
                    self._pipe("spike_wait_nobase")
                    if sw_.get("expiry_buy", True):
                        w["expiry"] = True
                        due.append((m, w))
                    else:
                        log.info("AI_SPIKE_WAIT_END %s", json.dumps({"symbol": w["tok"].get("symbol"), "mint": m,
                                                                     "why": "no_base", "spike_pct": w["spike"]}))
                elif calm_step(w, px_bars(self.desk, m), now, float(sw_.get("calm_up_max_pct", 8.0))):
                    self.spike_wait.pop(m, None)
                    due.append((m, w))
        if not due:
            return
        with self.lock:
            self._save()
        try:
            toks = (lookup or self.desk.md.lookup)([m for m, _ in due]) or {}
        except Exception:
            toks = {}
        for m, w in due:
            fresh = toks.get(m) or {}
            sym = w["tok"].get("symbol")
            if not fresh.get("price_usd"):
                log.info("AI_SPIKE_WAIT_END %s", json.dumps({"symbol": sym, "mint": m, "why": "no_quote"}))
                continue
            tok = {**w["tok"], **{k: v for k, v in fresh.items() if not str(k).startswith("_")}}
            tv = None
            try:
                tv = trust_tape(tape_view(self.desk, m), None)
            except Exception:
                pass
            why = rug_block(tv or w["tape"], w["soft"], self.cfg.get("rug_screen"))
            if why:
                log.info("AI_SPIKE_WAIT_END %s", json.dumps({"symbol": sym, "mint": m, "why": "rug_screen", "rug": str(why)[:120]}))
                continue
            src = tok.get("_src") if isinstance(tok.get("_src"), dict) else {}
            tok["_src"] = dict(src, spike_wait={"spike_pct": w["spike"], "wait_s": round(now - w["since"]),
                                                "expiry": bool(w.get("expiry"))})
            ok = self.open(tok, w["size_pct"], w["plan"], w["reason"], x=w["x"], tape=tv or w["tape"],
                           dev_seller=w["dev_seller"], size_mult=w["size_mult"], half_why=w["half"])
            log.info("AI_SPIKE_WAIT_BUY %s", json.dumps({"symbol": sym, "mint": m, "ok": bool(ok), "spike_pct": w["spike"],
                                                         "wait_s": round(now - w["since"]), "hi": w["hi"],
                                                         "expiry": bool(w.get("expiry")),
                                                         "px": fresh.get("price_usd")}))
            if ok:
                self._pipe("spike_wait_buy")
                self._count_call("bought", src.get("signal") or "scan")

    def _mismatch_sweep(self, lookup=None, now=None):
        now = time.time() if now is None else now
        due = [r for r in self._mm_check if r["due"] <= now]
        if not due:
            return
        self._mm_check = [r for r in self._mm_check if r["due"] > now]
        try:
            toks = (lookup or self.desk.md.lookup)([r["mint"] for r in due]) or {}
        except Exception:
            toks = {}
        for r in due:
            q1 = (toks.get(r["mint"]) or {}).get("price_usd")
            log.info("AI_PRICE_MISMATCH_60S %s", json.dumps({**{k: r[k] for k in ("symbol", "mint", "quote", "live")},
                                                             "quote_60s": q1, "live_60s": self._live_px(r["mint"], 60),
                                                             "caught_up": bool(q1 and q1 >= r["live"] * 0.9)}))

    def mark(self, lookup=None):
        """Called from the desk's mark loop: price the AI positions, run the code safety exits, queue AI hold checks."""
        with self.lock:
            mints = list(self.state["open"])
            # PB_REV: a forced rewrite after a prompt change (Dec 9 noon: playbook v1 rule R1 'only buy when stage/age/tape are
            # recorded' was a data rule that steered buys to asleep coins; #154 bans such rules but v1 stayed live)
            boot = ((not self.state.get("playbook") or self.state.get("pb_rev") != PB_REV)
                    and len(self.state.get("closed") or []) >= 3
                    and not getattr(self, "_boot_pb", False) and self.ready())
            if boot:   # first playbook from the trades it already has, instead of waiting for 8 more closes
                self._boot_pb = True
                self.learn_todo.append(("playbook",))
        if boot:
            self._start()
        try:
            self.status_log()
        except Exception:
            log.exception("ai status failed")
        try:
            self.grade_calls(lookup)
        except Exception:
            log.exception("call grade failed")
        try:
            self.fresh_reread_sweep()
        except Exception:
            log.exception("fresh reread sweep failed")
        try:
            self._mismatch_sweep(lookup)
        except Exception:
            log.exception("price mismatch sweep failed")
        try:
            self._spike_wait_sweep(lookup)
        except Exception:
            log.exception("spike wait sweep failed")
        if not mints:
            return
        try:
            toks = (lookup or self.desk.md.lookup)(mints) or {}
        except Exception:
            toks = {}
        now = time.time()
        for m in mints:
            with self.lock:
                p = self.state["open"].get(m)
            if not p:
                continue
            tok = toks.get(m) or {}
            px = tok.get("price_usd")
            # LAST SWAP IS THE PRICE (RISKYGIGA Dec 10 23:48Z: bought at the stream px 1.8x the lagging quote after a
            # 32 SOL burst, the tape went quiet, after 15 s the mark fell back to the stale pre-burst quote and the AI
            # sold at it: -$11.89 booked on a price-source switch). No swap = no price change, so the last stream px
            # marks an open position for live_hold_s; the quote is the fallback only after that (0.5-3x band still on).
            lv = (self._live_px(m, float(self.cfg.get("live_hold_s", 300.0)))
                  if self.cfg.get("mark_live", True) else None)
            lo_, hi_ = self._px_band(p)
            if (lv and px and not (px * lo_ <= lv <= px * hi_)
                    and self._quote_is_outlier(p, m, lv, px)):
                pass   # the QUOTE is the bad print here (Jimothy): keep marking on the stream
            elif lv and px and not (px * lo_ <= lv <= px * hi_):
                # STREAM OUTLIER (Dec 10 19:26Z, 'call': stream px 21x the DexScreener quote 6 s after the buy; mark took it,
                # the green watch's 0.5-3x band then compared against that fake mark and booked "+2056%" = +$487.70 fake).
                # A stream price more than 3x off the quote (or under half) never marks a position: the quote does.
                log.info("AI_PRICE_OUTLIER %s", json.dumps({"symbol": p.get("symbol"), "mint": m, "live": lv, "quote": px,
                                                            "x": round(lv / px, 2)}))
                lv = None
            if px:
                p["last_quote"], p["last_quote_ts"] = px, now
            if lv and tok:
                # ONE PRICE SOURCE PER POSITION (Grok #8 16:34Z, Amy -40% in 3 s: bought on the live tick, then marked and
                # judged on the lagging quote). A fresh stream price (<= 15 s) marks the position; the quote is the
                # fallback. The high only moves where both sources agree (min), so one outlier swap can't fake a top.
                hi_px = min(lv, px) if px else lv
                tok = dict(tok, price_usd=lv, quote_px=px)
                px = lv
                p["last_px"], p["last_seen"], p["high"] = px, now, max(p.get("high") or hi_px, hi_px)
                if tok.get("liq_usd") is not None:
                    p["last_liq"] = tok["liq_usd"]
            elif px:
                p["last_px"], p["last_seen"], p["high"] = px, now, max(p.get("high") or px, px)
                if tok.get("liq_usd") is not None:
                    p["last_liq"] = tok["liq_usd"]
            try:
                self._tape30(p, m, now)
            except Exception:
                log.exception("tape30 log failed")
            why = self._safety(p, tok, now)
            if why:
                self.close(m, why, frac=1.0)
                continue
            # FIRST GREEN, MECHANICAL (Jack Dec 9 4:39 PM CT "sell into the first green push"; Grok #8 22:53Z: the +8% AI ask
            # still waits on the queue and the model while launches dump in 1-3 min). At the first +10% mark, code sells 75%
            # with no AI call; the last 25% rides a trail 15% off the high with a floor at entry (keeps a STRKFUN runner).
            ft = self.cfg.get("first_take_pct")
            if tok:
                p["last_coin"] = coin_view(tok)
            if px and ft is not None and not (self._judge_on() and self.ready() and not self.over_cap()):
                pct_now = (px / p["entry_px"] - 1) * 100
                if not p.get("first_take") and pct_now >= float(ft):
                    p["first_take"], p["last_px"] = True, px
                    self.close(m, f"first green: sold {int(self._take_frac(p) * 100)}% at +{pct_now:.0f}%",
                               frac=self._take_frac(p))
                    continue
                if p.get("first_take"):
                    trail = max(p["entry_px"], p["high"] * (1 - self._runner_trail(p) / 100))
                    if px <= trail:
                        self.close(m, f"runner trail: {self._runner_trail(p):.0f}% off the high or back to entry "
                                      f"(high +{(p['high'] / p['entry_px'] - 1) * 100:.0f}%)", frac=1.0)
                        continue
            he_ = self.cfg.get("hold_exp") or {}
            if (px and he_.get("on", True) and (p.get("src") or {}).get("hold_exp") and not p.get("first_take")
                    and (px / p["entry_px"] - 1) * 100 >= float(he_.get("even_pct", 1.0))):
                # MONEY BACK (hold experiment, Jack Dec 11 9:30 AM CT): a red trade we held instead of selling is out at even.
                p["last_px"] = px
                self.close(m, f"hold experiment: back to even (+{(px / p['entry_px'] - 1) * 100:.1f}%)", frac=1.0)
                continue
            if not px or not self.ready() or self.over_cap():
                continue
            mins = (now - p["opened_ts"]) / 60
            pct = (px / p["entry_px"] - 1) * 100
            last = p["asks"][-1] if p["asks"] else None
            hi_pct = (p["high"] / p["entry_px"] - 1) * 100
            pk = self.cfg["peak_ask_pct"]
            moment, mark_sent = None, {}
            # Event moments come first; their flags are set only once the ask is really queued (Grok #8 18:04Z), so an
            # ask blocked by an in-flight call or a full queue is retried on the next tick instead of being used up.
            # SCALPS ask earlier (Jack Dec 9 4:47 PM CT "scalp at -40%? that's nuts"): a scalp is a quick flip, so its dip ask
            # comes at -15%; day/long holds keep the -25% room.
            dip_at = self.cfg.get("scalp_dip_pct", self.cfg["dip_pct"]) if p.get("plan") in ("scalp", "flip") else self.cfg["dip_pct"]
            if pct <= dip_at and not p.get("dipped"):
                moment, mark_sent = "first dip", {"dipped": True}
            # PEAK ASKS (hourly review 12 PM CT Dec 9: QLOCK +27 -> -6.5, P=NIS +20 -> +2, dolkangi +18 -> +6 gave back between
            # 5-min check-ins): ask the AI when a move first runs (sell into the buy pressure?) and when it gives back half of a
            # run. Timing only, the AI still decides. The run ask re-arms only after a new peak 25% above the last asked one.
            elif pct >= pk and hi_pct >= (p.get("peak_asked") or 0) * 1.25 and pct >= hi_pct * 0.9:
                moment, mark_sent = "running (new high)", {"peak_asked": hi_pct, "giveback_asked": False}
            elif hi_pct >= pk and not p.get("giveback_asked") and pct <= hi_pct / 2:
                moment, mark_sent = "giving back half of the run", {"giveback_asked": True}
            # EARLY HOLD (Jack Dec 9 2:57 PM CT "not trading positive"; Jack Dec 8 rule "stop 5-10 min holds"): 20 of the day's
            # 29 AI closes were AI sells at the 5-min check-in or the -15% first dip, -5..-25%, nearly all red. No routine
            # check-in before 15 min and the dip ask at -25%; rug floor, pool drain and dev-sold safety exits still run.
            elif mins >= self.cfg.get("first_check_min", 0) and mins >= self.cfg["every_min"] and (
                    last is None or mins - last >= self.cfg["every_min"]):
                moment = "check-in"
            if self._judge_on():
                # EXIT JUDGE CADENCE: the coin's own clock (small/young every 2 min, big/old every 10 min) plus events
                ej = self.cfg.get("exit_judge") or {}
                every_s = float(ej.get("big_check_s", 600)) if self._exit_clock(p) >= 300 else float(ej.get("small_check_s", 120))
                if not moment and now - float(p.get("judge_ts") or p["opened_ts"]) >= every_s:
                    moment = "check-in on the coin's clock"
                if moment and p.get("first_take") and self._moon(p):
                    moment = MOON_NOTE + moment
                if moment:
                    with self.lock:
                        if self._judge_ask(m, p, moment, coin=coin_view(tok)):
                            p.update(mark_sent)
                continue
            if moment and (p.get("src") or {}).get("lane") == "fresh":
                moment = None   # fresh lane runs the tested plan only (no AI sells; 白色雄鹰 was AI-sold -16% at 2 min)
            if moment and not p.get("pending"):
                p["asks"].append(round(mins, 1))
                p["pending"] = True
                snap = {"position": {"symbol": p["symbol"], "plan": p["plan"], "why_bought": p["why"],
                                     "exit_plan_at_buy": p.get("exit_plan"), "value_at_buy": p.get("value"), "story_at_buy": p.get("story"), "minutes_held": round(mins, 1),
                                     "pnl_pct": round(pct, 1), "high_since_buy_pct": round((p["high"] / p["entry_px"] - 1) * 100, 1),
                                     "position_now": _position_word(pct, (p["high"] / p["entry_px"] - 1) * 100),
                                     "pool_now_vs_entry": _r((p.get("last_liq") or 0) / p["liq0"], 2) if p.get("liq0") else None,
                                     "moment": moment, "trimmed": p["realized_usd"] > 0},
                        "coin_now": coin_view(tok)}
                if p.get("x"):
                    snap["x_talk_at_buy"] = p["x"]
                if self._put(("hold", m, snap)):
                    p.update(mark_sent)
                else:
                    p["pending"] = False
                    p["asks"].pop()
        self._save()

    def _quote_is_outlier(self, p, m, lv, px):
        """QUOTE OUTLIER (Jimothy Dec 11 07:53Z, -$13.32): a $3.35M graduated coin (1,888 SOL pool) sat flat on the
        stream at entry for 5 min, then a DexScreener quote at 0.35x (another pool's price: the scanner had already seen
        it flip 0.0011 <-> 0.0033) failed the stream-vs-quote band, so the stream px was dropped, the quote marked the
        position and the rug floor booked -66.6%. When the quote alone says 'under the rug floor' on a graduated coin,
        the stream is still at 0.8x+ of entry and under 5% of pool SOL was net sold in 60 s, the quote is the outlier:
        log AI_QUOTE_OUTLIER and keep the stream price. Flip off: ai_trader.quote_outlier_check."""
        try:
            if not self.cfg.get("quote_outlier_check", True) or p.get("stage0") == "bonding_curve":
                return False
            e = float(p["entry_px"])
            if not (px <= e * float(self.cfg.get("rug_floor") or 0.5) and lv >= e * 0.8):
                return False
            sm = getattr(self.desk, "smart", None)
            led, sol_usd = getattr(sm, "led", None), float(getattr(sm, "sol_usd", None) or 0)
            liq = float(p.get("last_liq") or p.get("liq0") or 0)
            if led is None or sol_usd <= 0 or liq <= 0:
                return False
            lock = getattr(sm, "lock", None)
            with (lock if lock is not None else threading.RLock()):
                flow = list(((led.mints.get(m) or {}).get("flow") or ()))
            cut = time.time() - 60
            net = sum(x[2] for x in flow if x[0] >= cut and not x[1]) - sum(x[2] for x in flow if x[0] >= cut and x[1])
            pool_sol = liq / 2 / sol_usd
            if net >= 0.05 * pool_sol:
                return False
            log.warning("AI_QUOTE_OUTLIER %s", json.dumps({"symbol": p.get("symbol"), "mint": m, "live": lv, "quote": px,
                                                           "entry": e, "net_sold_60s": round(net, 2),
                                                           "pool_sol": round(pool_sol, 1)}))
            return True
        except Exception:
            return False

    def _floor_print_ok(self, p, m, led, lock, now_, down, qx):
        """Is a catastrophe-floor print real? QWOJAK Dec 11 07:34Z: a $505k graduated coin (410 SOL pool) sat at +5% on
        the 30s tape, then two stream prints at 0.58x sold the moon bag at -42% while only ~3 SOL was sold in 30 s.
        Dropping a constant-product pool that far takes ~20%+ of its SOL. On a graduated coin, a floor print with the
        quote still above -20% and under 5% of pool SOL net sold in 60 s is a bad print: log AI_FLOOR_BAD_PRINT and
        skip (rug_watch still catches real dumps on flow). Flip off: ai_trader.floor_print_check."""
        try:
            if not self.cfg.get("floor_print_check", True) or p.get("stage0") == "bonding_curve":
                return True
            liq = float(p.get("last_liq") or p.get("liq0") or 0)
            sm = getattr(self.desk, "smart", None)
            sol_usd = float(getattr(sm, "sol_usd", None) or 0)
            if liq <= 0 or sol_usd <= 0 or not qx or (qx / p["entry_px"] - 1) * 100 <= -20.0:
                return True
            with (lock if lock is not None else threading.RLock()):
                flow = list(((led.mints.get(m) or {}).get("flow") or ()))
            cut = now_ - 60
            net = sum(x[2] for x in flow if x[0] >= cut and not x[1]) - sum(x[2] for x in flow if x[0] >= cut and x[1])
            pool_sol = liq / 2 / sol_usd
            if net >= 0.05 * pool_sol:
                return True
            k = (m, round(down, 12))
            if getattr(self, "_floor_bad_last", None) != k:
                self._floor_bad_last = k
                log.warning("AI_FLOOR_BAD_PRINT %s", json.dumps({
                    "symbol": p.get("symbol"), "mint": m, "print_pct": round((down / p["entry_px"] - 1) * 100, 1),
                    "quote_pct": round((qx / p["entry_px"] - 1) * 100, 1), "net_sold_60s": round(net, 2),
                    "pool_sol": round(pool_sol, 1)}))
            return False
        except Exception:
            return True

    def rug_watch(self, now=None):
        """INSTANT RUG EXIT for AI positions, every second from the r5 loop (Grok #8 23:24Z: Every went -80% in 36 s, but AI
        safety exits only ran on the ~30 s mark loop at -50%). Same rule as the rules bot's deep-hold rug dump (#98/#135):
        gross SOL sold since our fill in the last 20 s per $1k of pool >= 1.0 closes the trade. Fill = the lower of the last
        mark and the stream price (never flatter the exit)."""
        now = now or time.time()
        with self.lock:
            P = {m: (p.get("opened_ts") or 0, p.get("last_liq") or p.get("liq0"), p.get("last_px")) for m, p in self.state["open"].items()}
        sm = getattr(self.desk, "smart", None)
        led = getattr(sm, "led", None)
        if not P or led is None:
            return []
        lock = getattr(sm, "lock", None)
        out = []
        for m, (t0, liq, lpx) in P.items():
            if not liq:
                continue
            with (lock if lock is not None else threading.RLock()):
                st = led.mints.get(m) or {}
                flow = list(st.get("flow") or ())
                spx = st.get("px")
            cut = max(now - float(self.cfg["rug_window_s"]), t0)
            sold = sum(x[2] for x in flow if x[0] >= cut and not x[1])
            bought = sum(x[2] for x in flow if x[0] >= cut and x[1])
            r = sold / (float(liq) / 1000)
            if r < float(self.cfg["rug_flow_ratio"]):
                continue
            sol_usd = getattr(sm, "sol_usd", None)
            if sol_usd and sold > float(liq) / 2 / float(sol_usd):
                # IMPOSSIBLE SELL (AU79 Dec 11 05:10Z: 3,622 SOL 'sold' in 20 s from a $493k pool, ~1,250 SOL a side, and
                # booked -97.5%): sellers can't take out more SOL than the pool holds, so this is a bad stream print
                # (crossed pool map or decoder), not a rug. The mark loop's quote-banded price still guards the trade.
                log.warning("AI_RUG_BAD_PRINT %s", json.dumps({"mint": m, "sold_sol": round(sold, 2), "liq_usd": liq,
                                                               "pool_sol": round(float(liq) / 2 / float(sol_usd), 1)}))
                continue
            live = spx * sol_usd if spx and sol_usd else None
            # TWO-SIDED VOLUME IS NOT A RUG (Dec 9 5:50-6:00 PM CT, first hour of #190): DEKO (25.2 sold vs 25.0 bought,
            # price +4%) and $1 (18.6 vs 17.4, stream price +35% over the mark) were closed 30-50 s after buying on busy
            # graduated coins. A rug dump needs sellers clearly ahead OR the price actually falling.
            falling = bool(live and lpx and live <= lpx * (1 - float(self.cfg.get("rug_fall_pct", 10)) / 100))
            if sold < float(self.cfg.get("rug_sell_lead", 1.3)) * bought and not falling:
                continue
            with self.lock:
                p = self.state["open"].get(m)
                # any depth below the mark counts (Grok #8 23:28Z: a 0.2 floor kept the stale mark on the deepest rugs);
                # a bad tiny print still books -99% at worst, never the mark
                if p and live and lpx and live <= lpx:
                    p["last_px"] = max(live, lpx * 0.01)
            log.info("AI_RUG_EXIT %s", json.dumps({"mint": m, "sold_sol": round(sold, 2), "bought_sol": round(bought, 2),
                                                   "ratio": round(r, 2), "live_px": live, "mark_px": lpx}))
            self.close(m, f"safety: rug dump ({sold:.1f} SOL sold vs {bought:.1f} bought in {self.cfg['rug_window_s']:.0f}s "
                          f"= {r:.2f} SOL per $1k pool)")
            out.append(m)
        return out

    def green_watch(self, now=None):
        """FIRST GREEN ON THE LIVE TICK (Jack Dec 9 7:39 PM CT "how can we quit losing green"): the first take and the
        runner trail used to run only on the ~45 s mark loop, so a +10-20% pop often faded before the bot saw it (since
        noon 16 trades went +5% or better and closed red, -$62.73). This runs every second from the r5 loop on the stream
        price: first take at first_take_pct, then the rest rides a trail with a floor at entry. Bad prints are ignored
        (live must sit within 0.5x-3x of the last mark)."""
        sm = getattr(self.desk, "smart", None)
        led = getattr(sm, "led", None)
        sol_usd = getattr(sm, "sol_usd", None)
        ft = self.cfg.get("first_take_pct")
        if led is None or not sol_usd or ft is None:
            return []
        with self.lock:
            P = {m: p.get("last_px") for m, p in self.state["open"].items()}
            # the band is checked against the last QUOTE too (never only against a mark the stream itself set)
            Q = {m: (p.get("last_quote") or p.get("entry_px")) for m, p in self.state["open"].items()}
        lock = getattr(sm, "lock", None)
        out = []
        now_ = now or time.time()
        fresh, stale = {}, []
        for m, lpx in P.items():
            with (lock if lock is not None else threading.RLock()):
                st = led.mints.get(m) or {}
                spx, last = st.get("px"), st.get("last") or 0
            if spx and now_ - float(last) <= float(self.cfg.get("live_hold_s", 300.0)):
                fresh[m] = spx * sol_usd
            else:
                stale.append(m)
        # MORE PRICE CHECKS (Jack Dec 9 7:44 PM CT): coins off the pump.fun stream (Raydium/Meteora, quiet tape) get a
        # DexScreener price every 10 s here instead of waiting ~45 s for the scan loop.
        if stale and now_ - getattr(self, "_gw_lookup_ts", 0) >= 10:
            self._gw_lookup_ts = now_
            try:
                got = self.desk.md.lookup(stale[:30]) or {}
                for m in stale:
                    if (got.get(m) or {}).get("price_usd"):
                        fresh[m] = got[m]["price_usd"]
                        with self.lock:
                            if m in self.state["open"]:
                                self.state["open"][m]["last_seen"] = now_
            except Exception:
                pass
        if now_ - getattr(self, "_gw_log_ts", 0) >= 60:
            self._gw_log_ts = now_
            log.info("AI_PRICE_CHECKS %s", json.dumps({"open": len(P), "live_stream": len(P) - len(stale),
                                                       "dex_10s": len(stale), "priced_now": len(fresh)}))
        # TWO-PRINT CONFIRM (Dec 9 8:05 PM CT): one stray print made fake highs. TripleT showed "high +38%" on the
        # tick while its own 30-min grade saw best +7.5%; the trail then sold the rest against that fake high. REVBTC
        # was trimmed at "+28%" and was -12% 40 s later. A move now needs two separate prices that agree. Up moves
        # (new high, first take, fade-sell) use the lower of the last two. Down moves (trail, cut) use the higher of
        # the two. Every paper sell fills at the lower one.
        seen = getattr(self, "_gw_prints", None)
        if seen is None:
            seen = self._gw_prints = {}
        for m in list(seen):
            if m not in P:
                seen.pop(m, None)
        for m, lpx in P.items():
            live = fresh.get(m)
            if not lpx or not live or not (lpx * 0.5 <= live <= lpx * 3):
                continue
            qx = Q.get(m)
            with self.lock:
                lo_, hi_ = self._px_band(self.state["open"].get(m) or {})
            if qx and not (qx * lo_ <= live <= qx * hi_):
                continue
            with (lock if lock is not None else threading.RLock()):
                tick_id = (led.mints.get(m) or {}).get("last") if m not in stale else ("dex", getattr(self, "_gw_lookup_ts", 0))
            prints = seen.setdefault(m, [])
            if not prints or prints[-1][0] != tick_id or prints[-1][1] != live:
                prints.append((tick_id, live))
                del prints[:-2]
            if len(prints) < 2:
                continue
            up, down = min(x[1] for x in prints), max(x[1] for x in prints)
            with self.lock:
                p = self.state["open"].get(m)
                if not p:
                    continue
                p["high"] = max(p.get("high") or up, up)
                pct = (up / p["entry_px"] - 1) * 100
                live = up
                act = None
                fade = None
                # EXIT CLOCK FITS THE COIN (Jack Dec 10 7:34 AM CT: "older coins with high market caps are not going to
                # move quick ... why would you buy that coin and then instantly sell it?"). Down-move exits (protect,
                # cuts, trail) are judged on the coin's own clock, not every 1 s tick: big/old coins every 5 min, the
                # rest every 1 min (fresh calls have their own 2-min plan below). Rug safety still runs every second.
                clk = self._exit_clock(p)
                k_ = int((now_ - float(p.get("opened_ts") or now_)) // clk)
                ck_ok = k_ > int(p.get("exit_ck") or 0)
                sh = p.get("hold_shadow")
                if sh and sh.get("on") and sh.get("exit_pct") is None:
                    sh["hi"] = max(sh["hi"], round(pct, 1))
                    dpct = (down / p["entry_px"] - 1) * 100
                    if dpct <= max(5.0, sh["hi"] - 10.0):
                        sh["exit_pct"] = round(dpct, 1)
                if (not p.get("first_take") and float(self.cfg.get("fade_min_pct") or 0) <= pct < float(ft)
                        and (p.get("src") or {}).get("lane") != "fresh"):
                    fade = self._fade(m, led, lock, now_, pct, (p["high"] / p["entry_px"] - 1) * 100)
                if not p.get("first_take") and pct >= float(ft):
                    self._hold_shadow_arm(p, m, led, lock, now_, pct)
                    p["first_take"], p["last_px"] = True, live
                    act = (f"first green: sold {int(self._take_frac(p) * 100)}% at +{pct:.0f}% (live tick)",
                           self._take_frac(p))
                elif fade:
                    # READ THE PUSH (Jack Dec 9 7:43 PM CT "don't sell half at 8%, we need a better feel for the trades"):
                    # no fixed line below +15%; while green, half is sold into the push only when the push is fading
                    # on the per-second tape. The rest then has the entry floor like any trimmed trade.
                    p["first_take"], p["last_px"] = True, live
                    act = (f"push fading at +{pct:.0f}%: sold {int(self._take_frac(p) * 100)}% into it ({fade})",
                           self._take_frac(p))
                elif not p.get("first_take") and (p.get("src") or {}).get("lane") == "fresh":
                    # FRESH LANE = THE TESTED PLAN (PRERUN_X sim on 2-min reads): before the +15% take, the -15% cut is
                    # judged on a 2-minute clock, not on every 1 s tick (live CLOAK was cut -26% on a tick, 白色雄鹰 sold
                    # -16% at 2 min; a 1 s cut on young curve noise is a different, untested exit). Rug safety still runs.
                    k = int((now_ - float(p.get("opened_ts") or now_)) // 120)
                    if k > int(p.get("fresh_ck") or 0):
                        p["fresh_ck"] = k
                        if (down / p["entry_px"] - 1) * 100 <= float(self.cfg.get("curve_cut_pct") or -15):
                            p["last_px"] = live
                            act = (f"cut: fresh coin down {(down / p['entry_px'] - 1) * 100:.0f}% at the {2 * k}-min check", 1.0)
                elif (ck_ok and not p.get("first_take") and self.cfg.get("protect_arm_pct") is not None
                      and (p["high"] / p["entry_px"] - 1) * 100 >= float(self.cfg["protect_arm_pct"])
                      and (down / p["entry_px"] - 1) * 100 <= float(self.cfg.get("protect_floor_pct") or 0.0)):
                    # GREEN NEVER GOES RED (Dec 10 overnight 02:06-11:53Z: 142 trades -$200.75; 57 trades peaked +2..15%
                    # without reaching the +15% take and closed at about -15% avg = -$141.68, the biggest leak). Not a
                    # trim below +15% (Jack Dec 9 7:43 PM CT): it is a floor. Once a trade has been +8%, two prints back
                    # at entry close it, instead of riding down to the -15% cut or the rug floor.
                    p["last_px"] = live
                    act = (f"protect: was +{(p['high'] / p['entry_px'] - 1) * 100:.0f}%, back to entry on the live tape", 1.0)
                elif (ck_ok and not p.get("first_take") and p.get("stage0") == "bonding_curve"
                      and self.cfg.get("curve_cut_pct") is not None
                      and (down / p["entry_px"] - 1) * 100 <= float(self.cfg["curve_cut_pct"])):
                    # CURVE LOSS CAP (Dec 9 8:20 PM CT, Jack "no rugs" + "step it up"): bonding-curve scan buys Dec 9 were
                    # 31 trades -$71.36, and 14 of them closed at -15% or worse for -$96.98 (TOGI -59, Every -80, HIVE -41,
                    # Crack -50 in 1-2 min). The other 17 made +$25.6. Curve coins trade on the pump.fun stream, so the
                    # 1 s price is real: two prints at -15% or worse before any green take close it.
                    p["last_px"] = live
                    act = (f"cut: curve coin down {(down / p['entry_px'] - 1) * 100:.0f}% on the live tape (loss cap)", 1.0)
                elif (ck_ok and not p.get("first_take") and (down / p["entry_px"] - 1) * 100 <= float(self.cfg.get("cut_red_pct", -10))
                      and (p["high"] / p["entry_px"] - 1) * 100 < float(self.cfg.get("cut_green_max", 2))
                      and self._fade(m, led, lock, now_, pct, 0.0, sellers_only=True)):
                    # NEVER-GREEN LOSER, SELLERS IN CONTROL (deep dig Dec 9 4 PM-7:45 PM CT: 11 trades never went green
                    # = -$62.68 of the -$66.69; QEPE sat to -50% over 15 min, BALLS -55%): cut it on the live tape when
                    # sellers are clearly ahead, instead of waiting for the AI's next look or the -50% rug floor.
                    p["last_px"] = live
                    act = (f"cut: never went green, down {(down / p['entry_px'] - 1) * 100:.0f}% with sellers in control on the live tape", 1.0)
                elif p.get("first_take") and self._moon_judged(p):
                    pass   # MOON BAG: the stake is back; the AI judges the rest on flow/crowd/story (rug safety still runs)
                elif p.get("first_take") and (p.get("src") or {}).get("lane") == "fresh":
                    # FRESH RUNNERS GET ROOM (Jack Dec 10 7:33 AM CT: ETHPAD bought at $6k mcap, half sold at +17%, the
                    # rest sold 2 s later at entry by a 1 s dip, then it doubled). The tested plan judged the trail and
                    # the entry floor on 2-min reads, so the rest is checked every 2 min, not on every tick.
                    k = int((now_ - float(p.get("opened_ts") or now_)) // 120)
                    if k > int(p.get("fresh_ck") or 0):
                        p["fresh_ck"] = k
                        trail = max(p["entry_px"], p["high"] * (1 - self._runner_trail(p) / 100))
                        if down <= trail:
                            p["last_px"] = live
                            act = (f"runner trail: {self._runner_trail(p):.0f}% off the high or back to entry "
                                   f"(high +{(p['high'] / p['entry_px'] - 1) * 100:.0f}%, {2 * k}-min check)", 1.0)
                elif ck_ok and p.get("first_take"):
                    trail = max(p["entry_px"], p["high"] * (1 - self._runner_trail(p) / 100))
                    if down <= trail:
                        p["last_px"] = live
                        act = (f"runner trail: {self._runner_trail(p):.0f}% off the high or back to entry "
                               f"(high +{(p['high'] / p['entry_px'] - 1) * 100:.0f}%, {clk // 60:.0f}-min check)", 1.0)
                if ck_ok:
                    p["exit_ck"] = k_
                hard = False
                cf = (self.cfg.get("exit_judge") or {}).get("hard_floor_pct", -35.0)
                if (cf is not None and (down / p["entry_px"] - 1) * 100 <= float(cf)
                        and self._floor_print_ok(p, m, led, lock, now_, down, p.get("last_quote"))):
                    # CATASTROPHE FLOOR, CODE ONLY (Grok #8 13:39Z, 767 trades: past -35% MAE n46 -$161, 0 of 46 went green
                    # again; 31 got there by gapping through a stop). Two prints at -35%: out now, no AI round trip.
                    p["last_px"] = live
                    act, hard = (f"safety: catastrophe floor {(down / p['entry_px'] - 1) * 100:.0f}% on the live tape", 1.0), True
                # SELL INTO THE PUSH NOW (QGUY Dec 10 15:08Z: first take fired at +19%, went to the judge, and the 4 s
                # round trip filled the half at about -3% after a +42% spike; the judge was also told "sold 50%" as if
                # done). Green takes into strength are the AI's own exit plan ("sell half into the first strong push")
                # and are time-critical, so they fill at once; the judge decides the rest on its next check-in.
                # THE SECOND HALF KEEPS THE WIN (Dec 10: Hybrid +15.6% high, Netunyehu +19%, QGUY +42% all trimmed half,
                # then the entry-floor/trail signal went to the judge and the rest was sold at -5..-8% after the round
                # trip, so all three finished red). Once half is banked, the trail/entry floor on the rest is the plan
                # itself: it fills at once on its usual clock (2 min on fresh coins, the ETHPAD lesson), no judge wait.
                if (act and not hard and p.get("first_take") and act[0].startswith("runner trail")
                        and self.cfg.get("trimmed_floor_hard", True)):
                    hard = True
                green_take = bool(act) and frac_take(act)
                if act and not hard and not green_take and self._judge_on() and self.ready() and not self.over_cap():
                    # (over the AI spend cap or no key: the code signal acts as before, so no position is left unmanaged)
                    # the code signal becomes a question to the AI with the whole picture (Jack 7:38 AM CT)
                    self._judge_ask(m, p, "code signal (nothing sold yet, your call): " + act[0].replace("sold ", "would sell ", 1))
                    act = None
            if act:
                self.close(m, act[0], frac=act[1])
                out.append(m)
        return out

    def _moon(self, p):
        """MOON BAG (Jack Dec 11 11:04 PM CT: "The decisions have to be nuanced ... that's starting to get back to the 50/50
        thing. What about a moon bag? Sell initials at what is comfortable and the moon bag is profit idk how high you ride
        it"). Flips sell back the stake at the first take; what is left is free profit the AI rides."""
        return bool(self.cfg.get("moon_bag", True)) and (p.get("story") or {}).get("mode") != "conviction_hold"

    def _moon_judged(self, p):
        """The moon bag has no code trail or entry floor while the AI judge is up; rug safety and the catastrophe floor
        still run. Over the AI cap or without a key, the 40% trail with an entry floor manages it instead."""
        return self._moon(p) and self._judge_on() and self.ready() and not self.over_cap()

    def _runner_trail(self, p):
        """RUNNER PIECE (Jack Dec 11 10:58 PM CT "your entries are really good ... but the exits you're missing 2-3x gains"):
        a flip keeps 25% after the first take. Tonight's 18 green takes: keith +134% and Graham +127% 30 min after we
        sold, most others -20..-90%. A 25% runner with a floor at entry and the trail below: about +$7 on those 18 at $20
        (keith +$7.6, Graham +$7.2, MOSH +$2.0; the rest about -$0.5..-1.3 each, giving back the take on the 25%). A 15%
        trail would have shaken both big ones out, so flips trail 40% off the high; the entry floor still caps the piece.
        Grade 'runner trail' closes in net $ by CT day; back to 1.0 / 15 if it loses (Jack: kill proven losers)."""
        if (p.get("story") or {}).get("mode") == "conviction_hold":
            return float(self.cfg["runner_trail_pct"])
        return float(self.cfg.get("runner_trail_pct_flip", self.cfg["runner_trail_pct"]))

    def _take_frac(self, p):
        """BIRD IN THE HAND (Jack Dec 10 12:18 PM CT "Is this selling half thing helping vs selling all?"): replay of all
        134 AI trades that sold half (Dec 9 16:45Z - Dec 10 18:16Z): actual +$32.58, sell all at that moment +$226.58,
        ride it all about -$161; sell-all better on 117 of 134, the kept half finished red 98 times. Quick flips sell
        everything at the first take (and on an AI TRIM); only conviction_hold story buys keep a runner."""
        if ((p.get("story") or {}).get("mode") == "conviction_hold"):
            return float(self.cfg.get("first_take_frac_hold", 0.5))
        if self._moon(p):
            # STEADY TAKES ONLY (Grok #8 05:05Z, 23 first takes Dec 10 19:55Z-Dec 11 04:50Z with 1-min candles after):
            # a take filled 0.5-2 min after the buy under +25% ran on 5 of 7 (Graham, TELETUBBIES, OPENFACE, MOSH, keith);
            # an instant fill, a 25%+ overshoot tick, or one after 2+ min ran on 0 of 10 (runner -$8.53). Fast takes sell
            # everything; steady takes keep the moon bag. One night of data: graded by CT day on take_s / take fill %.
            ms = self.cfg.get("moon_steady") or {}
            try:
                take_s = time.time() - float(p.get("opened_ts") or time.time())
                up_pct = (float(p.get("last_px") or 0) / float(p["entry_px"]) - 1) * 100
            except (TypeError, ValueError, ZeroDivisionError, KeyError):
                take_s, up_pct = 0.0, 0.0
            p.setdefault("take_s", round(take_s, 1))
            if ms and not (float(ms.get("min_s", 30)) <= take_s <= float(ms.get("max_s", 120))
                           and up_pct < float(ms.get("max_pct", 25.0))):
                p.setdefault("take_kind", "fast")
                return 1.0
            p.setdefault("take_kind", "steady")
            # sell just enough to get the stake back (plus ~6% cover for fill costs): +15% sells ~92%, +30% ~82%,
            # +100% ~53%. The bigger the push, the bigger the free bag.
            try:
                up = float(p.get("last_px") or 0) / float(p["entry_px"])
            except (TypeError, ValueError, ZeroDivisionError, KeyError):
                up = 0.0
            if up > 1.0:
                return round(min(1.0, max(0.5, float(self.cfg.get("moon_bag_cover", 1.06)) / up)), 3)
        return float(self.cfg.get("first_take_frac", 1.0))

    def _judge_on(self):
        return bool((self.cfg.get("exit_judge") or {}).get("on"))

    def _judge_ask(self, m, p, moment, coin=None, force=False):
        """Queue an AI exit-judge ask for an open position (call under self.lock). Rate-limited per position."""
        ej = self.cfg.get("exit_judge") or {}
        now = time.time()
        if p.get("pending") or (not force and now - float(p.get("judge_ts") or 0) < float(ej.get("gap_s", 30))):
            return False
        if not self.ready() or self.over_cap():
            return False
        px = p.get("last_px") or p["entry_px"]
        snap = {"position": {"symbol": p["symbol"], "plan": p["plan"], "why_bought": p["why"],
                             "exit_plan_at_buy": p.get("exit_plan"), "value_at_buy": p.get("value"), "story_at_buy": p.get("story"),
                             "minutes_held": round((now - p["opened_ts"]) / 60, 1),
                             "pnl_pct": round((px / p["entry_px"] - 1) * 100, 1),
                             "high_since_buy_pct": round((p["high"] / p["entry_px"] - 1) * 100, 1),
                             "position_now": _position_word((px / p["entry_px"] - 1) * 100, (p["high"] / p["entry_px"] - 1) * 100),
                             "pool_now_vs_entry": _r((p.get("last_liq") or 0) / p["liq0"], 2) if p.get("liq0") else None,
                             "mcap_at_buy": p.get("mcap0"), "age_at_buy_min": p.get("age0"), "stage": p.get("stage0"),
                             "moment": moment, "trimmed": p["realized_usd"] > 0},
                "coin_now": coin or p.get("last_coin") or {}}
        if p.get("x"):
            snap["x_talk_at_buy"] = p["x"]
        p["pending"], p["judge_ts"] = True, now
        p["asks"].append(round((now - p["opened_ts"]) / 60, 1))
        if not self._put(("hold", m, snap)):
            p["pending"] = False
            p["asks"].pop()
            return False
        log.info("AI_JUDGE_ASK %s", json.dumps({"mint": m, "symbol": p["symbol"], "moment": moment[:120]}))
        return True

    @staticmethod
    def _mcap_of(tok):
        """(mcap, source): mcap, else fdv, else 2x pool liquidity (Grok #8 18:06Z: mcap0 was None on 91 of 92 old small
        closes, so a missing mcap read as 0 and every unknown coin looked small)."""
        for k_, mul_ in (("mcap", 1.0), ("fdv", 1.0), ("liq_usd", 2.0)):
            try:
                v_ = float(tok.get(k_) or 0)
            except (TypeError, ValueError):
                v_ = 0.0
            if v_ > 0:
                return v_ * mul_, k_
        return 0.0, None

    def _is_big_old(self, mc, age):
        """Big/old = mcap >= big_mcap, or age >= old_min with mcap >= old_mcap_min (a small coin waking up after hours
        is a thin-pool flip, not a slow big coin). One rule for the entry gate and the exit clock."""
        ec = self.cfg.get("exit_clock") or {}
        if mc >= float(ec.get("big_mcap", 300000)):
            return True
        return age >= float(ec.get("old_min", 360)) and mc >= float(ec.get("old_mcap_min", 50000))

    def _exit_clock(self, p):
        """Seconds between down-move exit checks for this position: big/old coins move slowly (Jack Dec 10 7:34 AM CT)."""
        ec = self.cfg.get("exit_clock") or {}
        try:
            mc = float(p.get("mcap0") or 0)
            age = float(p.get("age0") or 0)
        except (TypeError, ValueError):
            mc = age = 0.0
        if self._is_big_old(mc, age):
            return float(ec.get("slow_s", 300))
        return float(ec.get("normal_s", 60))

    def _hold_shadow_arm(self, p, m, led, lock, now, pct):
        """CONVICTION AT +15% (Grok #8 Dec 10 12:04Z), SHADOW: at the first take, would the brain switch flip -> hold?
        Hold = X talk steady (last5 >= half of peak5) AND live 30 s buyers lead. Shadow exit = trail at high - 10 pts,
        floor +5%. Logged as hold_shadow on AI_CLOSE and graded in $ against the real flip exit; no trading change."""
        try:
            x = p.get("x") or {}
            steady = bool(x.get("peak5")) and float(x.get("last5") or 0) >= 0.5 * float(x.get("peak5") or 0)
            with (lock if lock is not None else threading.RLock()):
                flow = list((led.mints.get(m) or {}).get("flow") or ())
            cut = now - 30
            buyers = {w for t, b, _, w in flow if t >= cut and b}
            sellers = {w for t, b, _, w in flow if t >= cut and not b}
            lead = len(buyers) > len(sellers)
            p["hold_shadow"] = {"on": steady and lead, "x_steady": steady, "buyers_lead": lead,
                                "at_pct": round(pct, 1), "hi": round(pct, 1), "exit_pct": None}
        except Exception:
            p["hold_shadow"] = {"on": False, "error": True}

    def _fade(self, m, led, lock, now, pct, hi_pct, sellers_only=False):
        """Is the green push fading on the live tape? Sellers clearly ahead in the last fade_window_s (SOL), or buyers gone
        quiet while the price gives back over a third of the run. Returns a plain reason or None."""
        with (lock if lock is not None else threading.RLock()):
            flow = list((led.mints.get(m) or {}).get("flow") or ())
        cut = now - float(self.cfg.get("fade_window_s", 30))
        sold = sum(x[2] for x in flow if x[0] >= cut and not x[1])
        bought = sum(x[2] for x in flow if x[0] >= cut and x[1])
        if sold >= float(self.cfg.get("fade_min_sol", 0.5)) and sold >= float(self.cfg.get("fade_sell_lead", 1.5)) * bought:
            return f"sellers took over: {sold:.1f} SOL sold vs {bought:.1f} bought in {self.cfg.get('fade_window_s', 30):.0f}s"
        if sellers_only:
            return None
        if hi_pct > 0 and pct <= hi_pct * 2 / 3 and bought < float(self.cfg.get("fade_min_sol", 0.5)):
            return f"push stalled: off the +{hi_pct:.0f}% high with buyers gone quiet ({bought:.1f} SOL bought in {self.cfg.get('fade_window_s', 30):.0f}s)"
        return None

    def _safety(self, p, tok, now):
        c = self.cfg
        if now - (p.get("last_seen") or now) >= c["stale_min"] * 60:
            return f"safety: price data gone for {c['stale_min']:.0f} min"
        try:
            lq_ = tok.get("liq_usd")
            mc_ = tok.get("mcap")
            if (lq_ is not None and float(lq_) < 100 and p.get("stage0") == "graduated") or (mc_ is not None and 0 < float(mc_) < 1000):
                return "safety: dead coin (no liquidity / market cap under $1k)"
        except (TypeError, ValueError):
            pass
        px = p.get("last_px")
        if px and px <= p["entry_px"] * c["rug_floor"]:
            return "safety: rug floor (price under half of entry)"
        # HOUSE-MONEY GUARD (Dec 9 4:40 PM CT): on a brand-new launch (< 15 min old at buy) that the AI already trimmed, the
        # rest is sold once price is back at entry. XMOTES trimmed +22% -> closed -10.4%, Bridge trimmed +27% (high +43%) ->
        # rug floor -28%: new launches dump from the top in 1-3 min, faster than the next hold ask.
        ga = c.get("young_trim_guard_min")
        if (ga and px and p.get("realized_usd", 0) > 0 and p.get("age0") is not None and float(p["age0"]) < float(ga)
                and px <= p["entry_px"] and (p.get("src") or {}).get("lane") != "fresh" and not self._judge_on()):   # fresh: 2-min floor (ETHPAD)
            return "safety: trimmed new launch fell back to entry (keep the house money)"
        liq, l0 = tok.get("liq_usd"), p.get("liq0")
        if liq is not None and l0 and liq < l0 * c["rug_liq_keep"]:
            return "safety: pool drained"
        if now - p["opened_ts"] >= c["max_hold_h"] * 3600:
            return "safety: 24h cap"
        return None

    def _hold(self, m, snap):
        try:
            try:
                tv = trust_tape(tape_view(self.desk, m), snap.get("coin_now"))
                if tv:
                    snap["live_tape"] = tv
            except Exception:
                tv = None
            with self.lock:
                pair_ = (self.state["open"].get(m) or {}).get("pair")
            cw = self._chart({"pair": pair_})
            if cw:
                snap["chart"] = cw
            with self.lock:
                p0 = dict(self.state["open"].get(m) or {})
            # STORY WHILE HOLDING (Jack Dec 10 7:53 AM CT): a fresh X read at most every exit_judge.story_s (10 min) per
            # position, so the judge sees whether talk is growing, organic, or turning into recap posts.
            st_s = float((self.cfg.get("exit_judge") or {}).get("story_s", 600))
            if p0 and self.cfg.get("story_read", True) and time.time() - float(p0.get("story_ts") or 0) >= st_s:
                age_ = float(p0.get("age0") or 0) + (time.time() - float(p0.get("opened_ts") or time.time())) / 60
                xn_ = self._x_heat({"mint": m, "pair_age_min": age_})
                with self.lock:
                    if m in self.state["open"]:
                        self.state["open"][m]["story_ts"] = time.time()
                        if xn_:
                            self.state["open"][m]["x_now"] = xn_
                if xn_:
                    p0["x_now"] = xn_
            snap["story"] = {"name": p0.get("name"), "symbol": p0.get("symbol"),
                             "x_now": p0.get("x_now") or "no fresh X read"}
            try:
                eb_ = self.exit_book_note()
                if eb_:
                    snap["exit_book"] = eb_
            except Exception:
                pass
            note = JUDGE_NOTE if self._judge_on() else HOLD_NOTE
            out = self._call("Open position (JSON). HOLD, SELL, or TRIM (take profit: all on a flip, half on a conviction hold)?\n" + note + json.dumps(snap, default=str), HOLD_SCHEMA)
        finally:
            with self.lock:
                p = self.state["open"].get(m)
                if p:
                    p["pending"] = False
        if not out:
            return
        v, why = out.get("verdict"), (out.get("reason") or "")[:160]
        mism = _sign_mismatch(why, snap["position"].get("pnl_pct"))
        log.info("AI_HOLD_CHECK %s", json.dumps({"mint": m, "symbol": snap["position"]["symbol"], "verdict": v,
                                                 "pnl_pct": snap["position"]["pnl_pct"], "reason": why,
                                                 **({"sign_mismatch": True} if mism else {})}))
        with self.lock:   # dashboard briefing shows the AI's latest read on each open trade (display only)
            p_r = self.state["open"].get(m)
            if p_r is not None:
                p_r["ai_read"] = {"v": v, "why": why, "ts": time.time()}
        if mism:   # log only (Grok): never blocks or overrides the verdict
            with self.lock:
                p_ = self.state["open"].get(m)
                if p_ is not None:
                    p_.setdefault("src", {})["sign_mismatch"] = True
        if v == "SELL":
            with self.lock:
                p_ = dict(self.state["open"].get(m) or {})
            oc_ = self.cfg.get("old_coin") or {}
            held_ = (time.time() - float(p_.get("opened_ts") or time.time())) / 60
            he_ = self.cfg.get("hold_exp") or {}
            pnl_now_ = snap["position"].get("pnl_pct")
            if (p_ and he_.get("on", True) and not p_.get("first_take") and pnl_now_ is not None and float(pnl_now_) < 0
                    and held_ < float(he_.get("min", 20))):
                t30_ = ((tape_view(self.desk, m) or {}).get("30s") or {})
                sold_, bought_ = float(t30_.get("sol_sold") or 0), float(t30_.get("sol_bought") or 0)
                # Takeover escape OFF by default (Grok #8 17:07Z/17:25Z: the replayed "room to breathe" exit that beat actual in
                # both halves has no takeover sell; DONATEGG -$4.41 sold on a 30s burst, B would have been -$0.80 at even).
                # Rug safety (rug_watch dump) and the -35% floor still act in code. Re-enable with hold_exp.takeover_x.
                tx_ = he_.get("takeover_x")
                takeover_ = (tx_ is not None and sold_ >= float(tx_) * bought_
                             and sold_ >= float(he_.get("takeover_sol", 1.0)))
                t5_ = ((tape_view(self.desk, m) or {}).get("5m") or {})
                dead_ = (int(t5_.get("buyers") or 0) + int(t5_.get("sellers") or 0)) == 0 and bool(t5_)
                if dead_:   # a dead coin (no trades in 5 min) has no 'back to even' to wait for (SESAME 04:29Z Dec 12)
                    log.info("AI_HOLD_EXP_DEAD %s", json.dumps({"symbol": p_.get("symbol"), "mint": m, "pnl_pct": pnl_now_}))
                if not takeover_ and not dead_:
                    # HOLD-TO-EVEN EXPERIMENT (Jack Dec 11 9:30 AM CT "every trade ... $20, holding for a minute to 5 minutes
                    # ... then a loss. Experiment with trying to get your money back, hold a little bit longer"): an AI sell
                    # on a red trade in its first 20 min is kept as a hold, unless sellers clearly took over (30s SOL sold
                    # >= 2x bought and >= 1 SOL). Rug safety and the -35% floor still act in code. Back to entry +1% = out
                    # at even. Every such trade carries src.hold_exp; graded in net $ each round. Off: ai_trader.hold_exp.on.
                    with self.lock:
                        p_l = self.state["open"].get(m)
                        if p_l is not None:
                            p_l.setdefault("src", {})["hold_exp"] = True
                    log.info("AI_HOLD_EXP_KEEP %s", json.dumps({"symbol": p_.get("symbol"), "mint": m, "held_min": round(held_, 1),
                                                                "pnl_pct": pnl_now_, "t30_sold": sold_, "t30_bought": bought_,
                                                                "reason": why}))
                    return
            if (p_ and (p_.get("src") or {}).get("old_hold") and not p_.get("first_take")
                    and held_ < float(oc_.get("hold_min", 20))):
                # HOLD A LITTLE ON OLDER COINS (Jack Dec 11 6:36 AM CT: "You're going to have to hold for a little bit on
                # these other coins because they eventually go up"). An AI sell in the first hold_min minutes is kept as a
                # hold; rug safety, the catastrophe floor and green takes still act. Graded by src.old_hold net $.
                log.info("AI_OLD_HOLD_KEEP %s", json.dumps({"symbol": p_.get("symbol"), "mint": m, "held_min": round(held_, 1),
                                                            "pnl_pct": snap["position"].get("pnl_pct"), "reason": why}))
                return
            self.close(m, "AI sell: " + why, frac=1.0)
        elif v == "TRIM":
            with self.lock:
                p = self.state["open"].get(m)
            if p and p["realized_usd"] <= 0:
                self.close(m, "AI trim: " + why, frac=self._take_frac(p))

    def _tape30(self, p, m, now):
        """TAPE WHILE HELD (Grok #8 02:35Z, Dec 11): one row per 30 s window while a position is open (first 20 min):
        seconds since buy, % vs entry, 30s buyers/sellers/SOL in/out. Lets the day-end grade replay exit rules such as
        'two sell-led 30s windows in a row' against the AI's actual sells in net $. Log only, never a trade decision."""
        rows = p.setdefault("tape30", [])
        t0 = p.get("opened_ts") or p.get("t0") or now
        # MOON BAGS KEEP LOGGING (Grok #8 05:09Z): bags outlive 20 min; the day-end grade needs their tape to test
        # 'sellers own 2+ windows' / 'new buyers falling' against the bag's real exit. Capped at 240 rows (2 h).
        bag = bool(p.get("first_take") and self._moon(p))
        if (now - t0 > 1200 and not bag) or len(rows) >= 240 or (rows and now - p.get("tape30_ts", 0) < 30):
            return
        tv = tape_view(self.desk, m, now) or {}
        w = tv.get("30s")
        if not tv.get("live") or not w:
            return
        p["tape30_ts"] = now
        pct = round((p["last_px"] / p["entry_px"] - 1) * 100, 1) if p.get("last_px") and p.get("entry_px") else None
        rows.append([int(now - t0), pct, w["buyers"], w["sellers"], w["sol_bought"], w["sol_sold"]])

    def close(self, m, reason, frac=1.0):
        c = self.cfg
        with self.lock:
            p = self.state["open"].get(m)
            if not p:
                return None
            px = p.get("last_px") or p["entry_px"]
            if "price data gone" in reason or "dead coin" in reason:
                # DEAD COIN = RUG (Jack Dec 10 8:08 AM CT, ATT): price data vanished (migrated curve, pulled pool). It was
                # booked at the last stale price (-4.9%); the coin was worth ~$46 mcap. Book it at -99% for real.
                px = p["entry_px"] * 0.01
            # ONE PRICE CHECK (pricecheck.guard_exit, Jack Dec 11 7:50 AM CT): every sell goes through it before it is booked
            px_note = None
            try:
                lv_, n60_ = self._live_px(m, 15.0), self._swaps_60s(m)
                px, px_note = pricecheck.guard_exit(p, px, reason, live=lv_, live_swaps_60s=n60_)
            except Exception:
                log.exception("price guard failed")
            if px_note:
                log.warning("AI_EXIT_PX_GUARD %s", json.dumps({"id": p["id"], "symbol": p["symbol"], "reason": reason[:80],
                                                               "note": px_note}))
            if p.get("take_pct") is None and reason.startswith(("first green", "push fading", "AI trim")):
                # Grok #8 18:26Z: log the take % on every first take, so the day-end sell-all vs runner grade is exact
                p["take_pct"] = round((px / p["entry_px"] - 1) * 100, 1) if p.get("entry_px") else None
            q = p["qty"] * frac
            proceeds = q * px * (1 - c["slippage_pct"] / 100)
            proceeds -= proceeds * c["fee_pct"] / 100
            self.state["cash"] = round(self.state["cash"] + proceeds, 4)
            p["realized_usd"] = round(p["realized_usd"] + proceeds, 4)
            p["qty"] -= q
            if frac < 0.999:
                self._save()
                log.info("AI_TRIM %s", json.dumps({"id": p["id"], "symbol": p["symbol"], "proceeds": round(proceeds, 2), "reason": reason}))
                self._notify(f"🤖 AI ✂️ SOLD {'HALF' if abs(frac - 0.5) < 0.01 else str(int(round(frac * 100))) + '%'} {p['symbol']} · {reason.replace('AI trim: ', '')[:110]}",
                             rich=("trim", p, frac, proceeds, reason))
                return p
            pnl = round(p["realized_usd"] - p["size_usd"], 2)
            row = {"id": p["id"], "symbol": p["symbol"], "mint": m, "opened_at": p["opened_at"], "closed_at": clock.iso(),
                   "size_usd": p["size_usd"], "pnl_usd": pnl, "pnl_pct": round(pnl / p["size_usd"] * 100, 2) if p["size_usd"] else 0.0,
                   "plan": p["plan"], "why": p["why"], "exit_reason": reason[:200],
                   "held_min": round((time.time() - p["opened_ts"]) / 60, 1),
                   "high_pct": round((p["high"] / p["entry_px"] - 1) * 100, 1), "src": p.get("src") or {},
                   "x_heat": (p.get("x") or {}).get("heat"), "size_pct": p.get("size_pct"), "half": p.get("half") or [],
                   "dev_net_sol": p.get("dev_net_sol"), "dev_seller": p.get("dev_seller"),
                   "rules_used": p.get("rules_used") or [], "pair_age_min": p.get("age0"), "stage": p.get("stage0"), "activity": p.get("act0"),
                   "reoffer": p.get("reoffer", 0), "sellers_ahead": p.get("sellers_ahead"), "chg1h_0": p.get("chg1h_0"), "mcap0": p.get("mcap0"), "tape0": p.get("tape0") or {}, "chg5_0": p.get("chg5_0"),
                   "entry_px": p.get("entry_px"), "exit_px": px, "url": p.get("url"), "pair": p.get("pair"),
                   "x": p.get("x"), "hold_shadow": p.get("hold_shadow"), "liq0": p.get("liq0"), "value": p.get("value"), "exit_plan": p.get("exit_plan"), "story": p.get("story"), "setup": p.get("setup"), "mfe_pct": round((p["high"] / p["entry_px"] - 1) * 100, 1), "take_pct": p.get("take_pct"), "quote_sym": p.get("quote_sym"), "tape30": p.get("tape30"), "take_s": p.get("take_s"), "take_kind": p.get("take_kind")}
            # grading (Grok #8): rugs count at -99% on the part still held, same as the rules bot's scorecard
            if (reason.startswith("safety: rug") or reason.startswith("safety: pool drained")
                    or "price data gone" in reason or "dead coin" in reason):
                row["rug"] = True
                row["pnl_usd_rug99"] = round(p["realized_usd"] - proceeds + q * p["fill"] * 0.01 - p["size_usd"], 2)
            if px_note:
                row["px_guard"] = px_note
            row["audited"] = True
            bad = pricecheck.audit_close(row)
            if bad:
                self._quarantine(row, bad)
            self.state["open"].pop(m, None)
            self.state["closed"] = (self.state["closed"] + [row])[-2000:]
            self._save()
        log.info("AI_CLOSE %s", json.dumps(row))
        try:   # WAKES: a loss or impossible number wakes the build thread (Jack Dec 11 9:46 AM CT)
            wakes.on_close(row)
        except Exception:
            pass
        if row.get("quarantined"):
            with self.lock:
                self.exit_log.append({"mint": m, "symbol": row["symbol"], "t": time.time(), "px": px, "reason": reason[:40],
                                      "held_min": row["held_min"], "pnl_pct": 0.0})
            self._notify(f"🤖 AI ⚠️ {row['symbol']} close QUARANTINED (impossible price: {', '.join(row['quarantined'])}); "
                         f"booked at $0, not counted")
            return row
        with self.lock:
            self.exit_log.append({"mint": m, "symbol": row["symbol"], "t": time.time(), "px": px, "reason": reason[:40],
                                  "held_min": row["held_min"], "pnl_pct": row["pnl_pct"]})
            del self.exit_log[:-500]
        self._learn_from(row, p)
        self._notify(f"🤖 AI {'✅' if pnl > 0 else '🔻'} SELL {row['symbol']} {row['pnl_pct']:+.1f}% "
                     f"({'+' if pnl >= 0 else '-'}${abs(pnl):.2f}) · {reason.replace('AI sell: ', '')[:110]}", rich=("sell", row, p, px))
        return row

    # ---------------------------------------------------------------- learning (Jack, Dec 9 11:07 AM CT: "Can the AI not make
    # its own rules ... can it learn and grow and adapt?"). After every close the AI writes a lesson; every few closes (or
    # every 3 h) it rewrites its own playbook from its lessons and the real per-rule results. The playbook goes into every
    # call. Rules whose trades lose money are flagged so the rewrite drops or fixes them.
    def system_text(self):
        pb = (self.state.get("playbook") or {}).get("rules") or []
        try:   # PROVEN outside ideas (docs/IDEAS.md, desk/xlearn.py): only ideas graded on both halves reach the trader
            from . import xlearn
            base = SYSTEM + xlearn.proven_block()
        except Exception:
            base = SYSTEM
        if not pb:
            return base + LEARN_NOTE + " Your playbook is empty so far: you have not learned anything yet."
        st = self.rule_stats()
        lines = []
        for r in pb:
            k = st.get(r["id"]) or {}
            rec = f" [your record: {k['n']} trades, {k['wins']} won, net ${k['net']:+.2f}]" if k.get("n") else ""
            lines.append(f"{r['id']}: {r['rule']}{rec}")
        return base + LEARN_NOTE + "\nYOUR OWN PLAYBOOK (cite the ids you use in rules_used):\n" + "\n".join(lines)

    def rule_stats(self):
        out = {}
        for r in self.state.get("closed") or []:
            for rid in r.get("rules_used") or []:
                k = out.setdefault(rid, {"n": 0, "wins": 0, "net": 0.0})
                k["n"] += 1
                k["wins"] += 1 if r["pnl_usd"] > 0 else 0
                k["net"] = round(k["net"] + (r.get("pnl_usd_rug99", r["pnl_usd"])), 2)
        return out

    def _learn_from(self, row, p):
        if not self.ready():
            return
        facts = {"symbol": row["symbol"], "result_pct": row["pnl_pct"], "result_usd": row["pnl_usd"], "held_min": row["held_min"],
                 "best_pct_while_held": row["high_pct"], "plan": row["plan"], "why_bought": row["why"],
                 "why_sold": row["exit_reason"], "rug": bool(row.get("rug")), "pair_age_min_at_buy": p.get("age0"),
                 "stage": p.get("stage0"), "chg_5m_at_buy": p.get("chg5_0"), "tape_at_buy": p.get("tape_at_buy") or {},
                 "x_talk_at_buy": p.get("x"), "rules_used": p.get("rules_used") or []}
        with self.lock:
            self.learn_todo.append(("lesson", facts))
            n = int(self.state.get("closes_since_playbook") or 0) + 1
            self.state["closes_since_playbook"] = n
            last = float((self.state.get("playbook") or {}).get("ts") or 0)
            if n >= self.cfg["playbook_every"] or (n >= 2 and time.time() - last >= self.cfg["playbook_max_h"] * 3600):
                self.state["closes_since_playbook"] = 0
                self.learn_todo.append(("playbook",))
        self._start()

    def _lesson(self, facts):
        if self.over_cap():
            return
        out = self._call("One of your trades just closed (JSON). What is the lesson? Be specific (numbers, what you saw at "
                         "the buy, what happened). If it was ordinary noise, say nothing_new.\n" + json.dumps(facts, default=str),
                         LESSON_SCHEMA)
        if not out or out.get("about") == "nothing_new":
            return
        les = {"t": clock.iso(), "symbol": facts["symbol"], "result_pct": facts["result_pct"], "about": out.get("about"),
               "lesson": (out.get("lesson") or "")[:240]}
        with self.lock:
            self.state["lessons"] = ((self.state.get("lessons") or []) + [les])[-int(self.cfg["lessons_keep"]):]
            self._save()
        log.info("AI_LESSON %s", json.dumps(les))

    def _playbook(self):
        if self.over_cap():
            return
        rows = list(self.state.get("closed") or [])[-80:]
        n = len(rows)
        st = self.rule_stats()
        old = (self.state.get("playbook") or {}).get("rules") or []
        losing = [rid for rid, k in st.items() if k["n"] >= self.cfg["rule_drop_n"] and k["net"] < 0]
        def grp(key):
            g = {}
            for r in rows:
                k = key(r)
                x = g.setdefault(k, {"n": 0, "wins": 0, "net": 0.0})
                x["n"] += 1
                x["wins"] += 1 if r["pnl_usd"] > 0 else 0
                x["net"] = round(x["net"] + r.get("pnl_usd_rug99", r["pnl_usd"]), 2)
            return g
        age = lambda r: "unknown" if r.get("pair_age_min") is None else ("<10m" if r["pair_age_min"] < 10 else
                                                                         "10-60m" if r["pair_age_min"] < 60 else "1h+")
        body = {"your_recent_trades": n, "net_usd": round(sum(r.get("pnl_usd_rug99", r["pnl_usd"]) for r in rows), 2),
                "wins": sum(1 for r in rows if r["pnl_usd"] > 0),
                "by_plan": grp(lambda r: r.get("plan")), "by_stage": grp(lambda r: r.get("stage") or "unknown"),
                "by_pair_age": grp(age), "by_activity_at_buy": grp(lambda r: r.get("activity") or "unknown"), "by_x_heat": grp(lambda r: r.get("x_heat") or "not read"),
                "rule_records": st, "losing_rules_must_drop_or_fix": losing, "current_playbook": old,
                "lessons_newest_first": [f"{l['symbol']} {l['result_pct']:+.0f}%: {l['lesson']}"
                                         for l in (self.state.get("lessons") or [])[-40:][::-1]]}
        prompt = (
            f"Rewrite YOUR OWN trading playbook from your real results (JSON below). At most {self.cfg['playbook_max_rules']} "
            "rules. Each rule must be specific and checkable on the data you see at a buy or while holding (tape, age, "
            "stage, pool, holders, dev, X talk), with the evidence behind it. Keep rules your results back, change ones that "
            "half-work, drop ones the results don't back (every id in losing_rules_must_drop_or_fix must be dropped or "
            "changed). Small samples are weak evidence: say so in the evidence line. Rugs count at -99%. Every rule must be "
            "about TRADING (when to buy, how big, when to hold or sell): never a complaint about missing data. Your "
            "rules must keep you trading several calls every hour: prefer rules about size, timing and exits over "
            "blanket skips, and never write a rule that would make you skip most calls (only 'asleep' is a skip). "
            "NEVER write a fixed-percent stop that sells a position in a 10-30% dip (Jack's rule: hold through normal "
            "dips, sell when the reason you bought is gone or into strength; Dec 9: ROY and DeTards were cut at -29% "
            "by an 'exit a losing scalp at -10%' rule). Exit rules must be about the tape, the pool, the dev or the crowd. "
            "Profit-taking rule you MUST keep (Jack Dec 9 4:39 PM CT): most coins today are quick flips that rarely go green "
            "twice (12 of 18 trades that reached +10% closed red), so take profit into the first strong green push and never "
            "hold for a second green. Write profit rules about the tape and the coin, not fixed percents (Jack Dec 10).\n"
            + json.dumps(body, default=str))
        out = self._call(prompt, PLAYBOOK_SCHEMA)
        if not out or not isinstance(out.get("rules"), list):
            return
        # DATA-RULE GUARD (Grok #8 19:23Z: v3 brought back "if any of these is unrecorded ... skip" despite the prompt):
        # re-ask once naming the bad rules, then drop any that are still about data being recorded.
        bad = [r for r in out["rules"] if DATA_RULE.search(str(r.get("rule") or ""))]
        if bad:
            again = self._call(prompt + "\nYour last draft broke the rules: these are about data being recorded/missing, not "
                               "about trading - rewrite them as trading rules or drop them: "
                               + json.dumps([r.get("rule") for r in bad]), PLAYBOOK_SCHEMA)
            if again and isinstance(again.get("rules"), list):
                out = again
            out["rules"] = [r for r in out["rules"] if not DATA_RULE.search(str(r.get("rule") or ""))]
        # EARLY-%-CUT GUARD (Jack Dec 9 2:02 PM CT "fix it every minute"; v6 R3.6 'exit a losing scalp at -10%' overrode
        # the early-hold rule): drop any rule that sells on a fixed small percent loss.
        cut = [r for r in out["rules"] if EARLY_CUT.search(str(r.get("rule") or ""))]
        if cut:
            log.info("AI_PLAYBOOK_DROPPED %s", json.dumps([r.get("rule") for r in cut]))
            out["rules"] = [r for r in out["rules"] if not EARLY_CUT.search(str(r.get("rule") or ""))]
        ver = int((self.state.get("playbook") or {}).get("version") or 0) + 1
        rules = []
        for r in out["rules"][: int(self.cfg["playbook_max_rules"])]:
            if not r.get("rule"):
                continue
            rid = str(r.get("id"))[:12]
            if r.get("status") == "changed" or (r.get("status") == "new" and rid in st):
                # a changed rule starts a fresh record (Grok: R1-R3 all showed the old R1's n=8 record)
                rid = (rid.split(".")[0] + f".{ver}")[:12]
            rules.append({"id": rid, "rule": str(r.get("rule"))[:240], "evidence": str(r.get("evidence"))[:200],
                          "status": r.get("status")})
        pbk = {"ts": time.time(), "at": clock.iso(), "rules": rules, "dropped": [str(x)[:12] for x in out.get("dropped") or []],
               "summary": str(out.get("summary") or "")[:240], "version": int((self.state.get("playbook") or {}).get("version") or 0) + 1,
               "trades_seen": n}
        with self.lock:
            hist = (self.state.get("playbook_history") or [])
            if self.state.get("playbook"):
                hist = (hist + [{k: self.state["playbook"].get(k) for k in ("at", "version", "summary", "rules")}])[-10:]
            self.state["playbook_history"] = hist
            self.state["playbook"] = pbk
            self.state["pb_rev"] = PB_REV
            self._save()
        log.info("AI_PLAYBOOK %s", json.dumps(pbk))
        new = sum(1 for r in rules if r["status"] == "new")
        self._notify(f"🤖 AI rewrote its playbook (v{pbk['version']}, {len(rules)} rules: {new} new, {len(pbk['dropped'])} dropped) · {pbk['summary'][:120]}")

    def playbook_view(self):
        pb = self.state.get("playbook") or {}
        st = self.rule_stats()
        return {"version": pb.get("version"), "at": pb.get("at"), "summary": pb.get("summary"),
                "rules": [{**r, "record": st.get(r["id"])} for r in pb.get("rules") or []],
                "lessons": (self.state.get("lessons") or [])[-5:][::-1], "lessons_n": len(self.state.get("lessons") or [])}

    # ---------------------------------------------------------------- reporting
    FAKE_CLOSES = {"AI-call-8H6a-1796930770",   # Dec 10 19:26Z: "+2056%" in 6 s on a stream outlier (stream 21x the quote)
                   "AI-BITPE-4y9v-1796953299",  # Dec 11 01:49Z: "+168.75%" on a stream px 2.96x the quote ($1M coin)
                   "AI-AU79-CQAQ-1796965769",   # Dec 11 05:10Z: "-97.5%" rug exit on 3,622 SOL 'sold' from a $493k pool
                                                #   (more SOL than the pool holds: a bad stream print, not a rug)
                   "AI-Jimothy-Ge87-1796975288",  # Dec 11 07:53Z: "-66.6%" rug floor on a 0.35x quote while the stream
                                                  #   sat flat at entry on a 1,888 SOL pool (quote outlier)
                   "AI-QUANTA-Da2j-1797021810",   # Dec 11 20:43Z: "-38.8%" in 2 s: filled at a stale quote 1.55x the live
                                                  #   curve price, floor fired on the live tape (filled at live since #390)
                   "AI-NOSWAPS-Y7kH-1797087722"}  # Dec 12 15:02Z: "-40.3%" in 2 s: graduated 1.4 min earlier, filled at a
                                                  #   quote ~1.6x the fresh PumpSwap pool, floor fired on the pool price

    def _quarantine(self, r, reasons):
        """Book an impossible close at $0 (voided), keep what it claimed in fake_pnl_usd, adjust cash. Caller holds the lock."""
        fake = float(r.get("pnl_usd") or 0)
        r.update(voided=True, quarantined=list(reasons), fake_pnl_usd=fake, pnl_usd=0.0, pnl_pct=0.0,
                 exit_reason="QUARANTINE (" + ", ".join(reasons) + "): " + str(r.get("exit_reason") or "")[:140])
        if "pnl_usd_rug99" in r:
            r["pnl_usd_rug99"] = 0.0
        self.state["cash"] = round(float(self.state.get("cash") or 0) - fake, 4)
        log.warning("AI_CLOSE_QUARANTINE %s", json.dumps({"id": r.get("id"), "symbol": r.get("symbol"), "reasons": reasons,
                                                          "fake_pnl_usd": fake, "entry_px": r.get("entry_px"),
                                                          "exit_px": r.get("exit_px"), "mfe_pct": r.get("mfe_pct")}))
        wakes.on_close(r)   # quarantined -> 'impossible' wake (deduped by id)

    def _restore_unauditable(self):
        """Undo the Dec 11 13:57Z quarantine of real old closes that only lacked price fields (once per row)."""
        n = 0
        for r in self.state.get("closed") or []:
            if r.get("quarantined") == ["bad_price_fields"] and r.get("voided"):
                pnl = float(r.get("fake_pnl_usd") or 0)
                size = float(r.get("size_usd") or 0)
                r.update(voided=False, pnl_usd=pnl, pnl_pct=round(pnl / size * 100, 2) if size else 0.0,
                         exit_reason=str(r.get("exit_reason") or "").replace("QUARANTINE (bad_price_fields): ", "", 1),
                         unauditable=True)
                r.pop("quarantined", None)
                r.pop("fake_pnl_usd", None)
                if "pnl_usd_rug99" in r and not r["pnl_usd_rug99"]:
                    r["pnl_usd_rug99"] = pnl
                self.state["cash"] = round(float(self.state.get("cash") or 0) + pnl, 4)
                n += 1
        if n:
            log.info("AI_UNQUARANTINE %s", json.dumps({"rows": n}))
        return n

    def audit_book(self):
        """SELF-CHECK every status tick: any closed row not yet audited (older code, restored state) goes through
        pricecheck.audit_close; impossible rows are quarantined so nobody has to spot them on the board."""
        n = 0
        with self.lock:
            if self._restore_unauditable():
                self._save()
            for r in self.state.get("closed") or []:
                if r.get("audited") or r.get("voided"):
                    continue
                r["audited"] = True
                bad = pricecheck.audit_close(r)
                if bad:
                    self._quarantine(r, bad)
                    n += 1
            if n:
                self._save()
        return n

    def _swaps_60s(self, m):
        try:
            sm = getattr(self.desk, "smart", None)
            st = (getattr(getattr(sm, "led", None), "mints", {}) or {}).get(m) or {}
            cut = time.time() - 60
            return sum(1 for f in list(st.get("flow") or ()) if f and float(f[0] or 0) >= cut)
        except Exception:
            return 0

    def _void_fake_closes(self):
        """Book known fake-print closes at entry (0 $) once, so the scoreboard only counts real wins and losses."""
        for r in self.state.get("closed") or []:
            if r.get("id") in self.FAKE_CLOSES and not r.get("voided"):
                fake = float(r.get("pnl_usd") or 0)
                r.update(voided=True, fake_pnl_usd=fake, pnl_usd=0.0, pnl_pct=0.0,
                         exit_reason="VOID fake print: " + str(r.get("exit_reason") or "")[:150])
                self.state["cash"] = round(float(self.state.get("cash") or 0) - fake, 4)
                log.info("AI_CLOSE_VOID %s", json.dumps({"id": r["id"], "symbol": r.get("symbol"), "fake_pnl_usd": fake}))
                wakes.on_void(r["id"], r.get("symbol"), fake)
        # PX SUSPECT (Grok #8 09:55Z): sol_usd came from a swap-vs-quote median that ran 5-19% high until the Coinbase
        # ticker (#344, 09:24Z Dec 11). Live-tick takes from Dec 10 21:57Z on were marked on inflated stream USD prices:
        # 17 of 29 checked sat above the GeckoTerminal minute high (median +18%), ~$40 of $86 overstated. Not voided:
        # tagged px_suspect so grades can be run as booked and with the take capped.
        lo_, hi_ = "2026-12-10T21:57:00", "2026-12-11T09:24:00"
        for r in self.state.get("closed") or []:
            ca = str(r.get("closed_at") or "")[:19]
            if (not r.get("px_suspect") and lo_ <= ca < hi_
                    and "(live tick)" in str(r.get("exit_reason") or "")):
                r["px_suspect"] = True

    def wallet_refill(self, now_dt=None):
        """DAILY PAPER WALLET (Dec 10 12:31 PM CT loop): the AI wallet never reset, so after Dec 9-10 losses it held $19
        cash; every size was forced to the $20 floor, one position at a time, and FOMOCAT's AI BUY failed to open (cash
        $19.21 < $20). Jack's rounds are by the CT day from 8 AM: at the first status after 8 AM CT the wallet is topped
        back up to start_usd. The top-up is added to 'start' too, so all-time P&L (equity - start) stays honest."""
        from datetime import timedelta
        from zoneinfo import ZoneInfo
        now_dt = now_dt or clock.now()
        day = (now_dt.astimezone(ZoneInfo("America/Chicago")) - timedelta(hours=8)).date().isoformat()
        with self.lock:
            if self.state.get("wallet_day") == day:
                return None
            self.state["wallet_day"] = day
            eq = self.equity()
            top = round(float(self.cfg["start_usd"]) - eq, 2)
            if top <= 0:
                return 0.0
            self.state["cash"] = round(self.state["cash"] + top, 4)
            self.state["start"] = round(float(self.state.get("start", self.cfg["start_usd"])) + top, 2)
            self.state["topups_usd"] = round(float(self.state.get("topups_usd") or 0) + top, 2)
        log.info("AI_WALLET_REFILL %s", json.dumps({"day": day, "equity_before": eq, "topup": top,
                                                     "cash": round(self.state["cash"], 2), "topups_usd": self.state["topups_usd"]}))
        self._save()
        return top

    def equity(self):
        with self.lock:
            return round(self.state["cash"] + sum(p["qty"] * (p.get("last_px") or p["entry_px"]) for p in self.state["open"].values()), 2)

    def summary(self, tz="America/Chicago"):
        from zoneinfo import ZoneInfo
        z = ZoneInfo(tz)
        today = clock.now().astimezone(z).date()
        rows = list(self.state.get("closed") or [])
        tod = [r for r in rows if clock.parse(r["closed_at"]).astimezone(z).date() == today]
        # HOUR BY HOUR (Jack Dec 9 6:12 PM CT): today's closes per CT hour
        hrs = {}
        for r in tod:
            h = clock.parse(r["closed_at"]).astimezone(z).hour
            x = hrs.setdefault(h, {"hour": h, "trades": 0, "wins": 0, "pnl_usd": 0.0})
            x["trades"] += 1
            x["wins"] += 1 if r["pnl_usd"] > 0 else 0
            x["pnl_usd"] = round(x["pnl_usd"] + r["pnl_usd"], 2)
        eq = self.equity()
        return {"equity": eq, "start": self.state.get("start", self.cfg["start_usd"]),
                "pnl_usd": round(eq - self.state.get("start", self.cfg["start_usd"]), 2), "since": self.state.get("since"),
                "trades": len(rows), "wins": sum(1 for r in rows if r["pnl_usd"] > 0),
                "today": {"trades": len(tod), "pnl_usd": round(sum(r["pnl_usd"] for r in tod), 2),
                          "wins": sum(1 for r in tod if r["pnl_usd"] > 0)},
                # WINS AND LOSSES ONLY (Jack Dec 10 1:02 PM CT): closed-trade $ for the last hour and all time; wallet
                # cash is unlimited paper and no longer part of the score
                "last_hour": (lambda lh: {"trades": len(lh), "pnl_usd": round(sum(r["pnl_usd"] for r in lh), 2),
                                          "wins": sum(1 for r in lh if r["pnl_usd"] > 0)})(
                    [r for r in rows if (clock.now() - clock.parse(r["closed_at"])).total_seconds() <= 3600]),
                "all_time": {"trades": len(rows), "pnl_usd": round(sum(r["pnl_usd"] for r in rows), 2),
                             "wins": sum(1 for r in rows if r["pnl_usd"] > 0)},
                # whole-trade % (Jack Dec 9 5:05 PM CT "is the dashboard reading right?"): money already banked by the
                # half-sell + what's left at the last price, vs what we put in. Price-only % showed trimmed winners at -40%.
                "open": [{"symbol": p["symbol"], "size_usd": p["size_usd"], "plan": p["plan"], "why": p["why"],
                          "pnl_pct": self.open_pct(p), "price_pct": round(((p.get("last_px") or p["entry_px"]) / p["entry_px"] - 1) * 100, 1),
                          "banked_usd": round(p.get("realized_usd", 0.0), 2), "half_sold": p.get("realized_usd", 0.0) > 0,
                          "mint": p.get("mint"), "url": p.get("url"), "mcap0": p.get("mcap0"), "entry_px": p.get("entry_px"),
                          "last_px": p.get("last_px"), "opened_at": p.get("opened_at"), "value": p.get("value"), "exit_plan": p.get("exit_plan"),
                          "pnl_usd": round(p.get("realized_usd", 0.0) + p.get("qty", 0.0) * (p.get("last_px") or p["entry_px"]) - p["size_usd"], 2)}
                         for p in self.state["open"].values()],
                "recent": rows[-10:][::-1], "spend": {k: self.spend.get(k) for k in ("day_usd", "day_calls", "usd")},
                "ready": self.ready(), "capped": self.over_cap(), "playbook": self.playbook_view(),
                "calls": self.state.get("calls") or {}, "curve": self.curve(rows),
                "hourly": [hrs[h] for h in sorted(hrs)],
                "watch": [{"symbol": w.get("symbol"), "watch_for": w.get("watch_for"), "looks": w.get("looks", 0),
                           "min": round((time.time() - w["t0"]) / 60), "pct": w.get("hi"), "lo": w.get("lo")}
                          for w in list(self.state.get("watch", {}).values())[-12:]]}

    @staticmethod
    def open_pct(p):
        if not p.get("size_usd"):
            return 0.0
        val = p.get("realized_usd", 0.0) + p.get("qty", 0.0) * (p.get("last_px") or p["entry_px"])
        return round((val / p["size_usd"] - 1) * 100, 1)

    def curve(self, rows=None):
        """P&L line for the dashboard (Jack Dec 9 1:15 PM CT: "a trend line ... a little line graph"): running total of the
        AI wallet's closed trades, oldest first, [[closed_at, running $], ...], at most ~300 points."""
        rows = sorted(rows if rows is not None else (self.state.get("closed") or []), key=lambda r: r.get("closed_at") or "")
        out, run = [], 0.0
        for r in rows:
            run += float(r.get("pnl_usd") or 0)
            out.append([r.get("closed_at"), round(run, 2)])
        if len(out) > 300:
            step = len(out) / 300.0
            out = [out[int(i * step)] for i in range(300)] + [out[-1]]
        return out

    def _notify(self, text, rich=None):
        """rich = ("buy", p) / ("trim", p, frac, proceeds, reason) / ("sell", row, p, exit_px): the phone-friendly card with
        market cap and chart links (Jack Dec 10). Display only; falls back to the plain line."""
        tg = getattr(self.desk, "telegram", None)
        try:
            if tg is not None and hasattr(tg, "send"):
                from . import telegram as T
                msg = None
                try:
                    if rich and rich[0] == "buy":
                        msg = T.ai_buy_text(rich[1])
                    elif rich and rich[0] == "trim":
                        msg = T.ai_trim_text(*rich[1:])
                    elif rich and rich[0] == "sell":
                        msg = T.ai_sell_text(rich[1], rich[2], rich[3], self.equity())
                except Exception:
                    log.exception("ai notify format failed")
                tg.send(msg or T.esc(text))
        except Exception:
            pass
