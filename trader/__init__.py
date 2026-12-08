"""Jack's private trading bot (BasedBot-style), PAPER ONLY.

Separate from the Gronkbot brain (desk/). Phase 1 = Solana spot: paste a contract, buy/sell, TP/SL, trailing stop,
limit, TWAP, scale (ladder) and chase orders, filled on real Jupiter quotes. No wallet, key or signer exists here:
every fill is simulated. Real execution needs a separate, reviewed change and Jack's explicit go-live.
"""
