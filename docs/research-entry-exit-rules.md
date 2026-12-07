# Memecoin / pump.fun trading research -> bot rules (Dec 7, 2026)

| Finding | Source | Rule in bot |
|---|---|---|
| Don't chase a green candle; missed the first leg -> wait for a pullback or skip | trader posts on X (e.g. x.com/DegenAnalytix/status/2124589076430897293, x.com/dosha0x/status/2123042245301739781); thrive.fi pump.fun guide ("avoid buying immediately after big pumps") | **R1** (hard, not explored): 5m >= +30% and within 5% of the 15m high -> no entry, waitlist for pullback |
| Dips are often the bad coins; buying a dip blind loses; confirmation (4 red then 2 green 1m candles) raised the +10% hit rate to 79% | pumpdata.fun/research/do-pump-fun-dips-bounce; medium.com/@dexsnipecom (dip rule on 2,023 buys) | **R2**: pullback entry needs a 12-40% dip, then 2 consecutive higher prints (>=3% bounce) with buys >= sells; >40% dip = falling knife, dropped |
| Post-graduation: ~5 min buy-back pump, then dump; median -60% at 10 min; big-holder dump median 2.2 min | aporius.com/blog/pump-fun-boost-what-happens-after-graduation; dev.to/launchtape (2,193 graduations); medium.com/coinmonks (1,634 graduations); belphor.com/data/migration-outcomes | **R3**: no entry in the first 10 min after migration; wait for a confirmed higher print |
| <50 holders is a red flag; top-10 >50% / one wallet >20% / dev >5% are red flags | nemira.ai/learn/token-holders; memeassist.com due-diligence checklist; docs.mobula.io snipers/bundlers | **R4** few_holders feature (our data: <50 holders -22%/trade, n=16); SKEPTIC already hard-rejects top1 >15%, top10 >50%, creator >15% |
| Take initials out at ~2x, ladder, trail the rest; exit when volume fades; stops gap on thin coins -> small size | memecoin.guru/learn/memecoin-trading; airdropalert.com take-profit; techbullion ladders; fomotrendings sizing | playbook partial take-profit (25%/half now, learner can pick 40% or 100% "initials at 2x"), trailing rest, sell-pressure exit, no-follow-through exit |
| Launch snipes: exit if no traction in 10-15 min | thrive.fi pump.fun guide | fresh_launch time stop 15 min |

Needs data we don't have yet: VWAP/EMA reclaim and candle-level higher-low structure (needs GeckoTerminal 1m OHLCV per candidate,
not just per open position), bundled/sniper supply % and dev-sell events (PumpPortal trade stream per mint / a bundle API),
curve fill speed at graduation (flash vs slow climb: -2% vs -75% median at 10 min), volume-fade exit (needs entry vol_5m stored).
