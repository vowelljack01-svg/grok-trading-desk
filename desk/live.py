"""Live trading interface: DELIBERATELY UNIMPLEMENTED AND DISABLED.

This service is paper only. There is no wallet, private key, exchange account, RPC signer or order router anywhere in
this codebase. Any future live broker must be built, reviewed and switched on explicitly by the account owner.
"""


class LiveTradingDisabled(RuntimeError):
    pass


class LiveBroker:
    enabled = False

    def __init__(self, *a, **k):
        raise LiveTradingDisabled("Live trading is not implemented. This desk is paper only.")

    def buy(self, *a, **k):  # pragma: no cover
        raise LiveTradingDisabled("paper only")

    def sell(self, *a, **k):  # pragma: no cover
        raise LiveTradingDisabled("paper only")
