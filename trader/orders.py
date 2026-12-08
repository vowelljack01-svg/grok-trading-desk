"""Order and exit-plan types the brain (or a manual command) hands to the engine."""
from dataclasses import dataclass, field, asdict
from typing import Optional

KINDS = ("market", "limit", "twap", "scale", "chase")
CHAINS = ("sol", "base", "bsc", "eth", "arb", "hl", "cb")
PERP_CHAINS = ("hl", "cb")   # hl = Hyperliquid (off: US blocked), cb = Coinbase US perpetual-style futures


@dataclass
class Exits:
    """Exit plan attached to a position. Percents are vs the average fill price (USD)."""
    tp: list = field(default_factory=list)     # [[gain_pct, sell_fraction_of_remaining], ...] e.g. [[20, 0.5], [50, 1.0]]
    sl_pct: Optional[float] = None             # stop loss: sell all at -sl_pct
    trail_pct: Optional[float] = None          # trailing stop: sell all at -trail_pct from the peak ...
    trail_arm_pct: float = 0.0                 # ... once the peak is at least +trail_arm_pct
    max_minutes: Optional[float] = None        # time stop

    @staticmethod
    def from_dict(d):
        d = dict(d or {})
        return Exits(tp=[list(x) for x in d.get("tp") or []], sl_pct=d.get("sl_pct"), trail_pct=d.get("trail_pct"),
                     trail_arm_pct=float(d.get("trail_arm_pct") or 0.0), max_minutes=d.get("max_minutes"))


@dataclass
class Order:
    side: str                                  # buy | sell
    token: str
    chain: str = "sol"                         # sol | base | bsc | eth | arb  (hl perps = phase 2)
    kind: str = "market"                       # market | limit | twap | scale | chase
    size_usd: Optional[float] = None           # buys: dollars to spend (paid in the chain's native coin)
    pct: Optional[float] = None                # sells: % of the position (default 100)
    limit_usd: Optional[float] = None          # limit: buy at/below, sell at/above this USD price
    minutes: Optional[float] = None            # twap: spread over N minutes; limit/scale/chase: expiry
    slices: int = 5                            # twap slices
    low_usd: Optional[float] = None            # scale: ladder of limit buys (or sells) from high_usd down to low_usd
    high_usd: Optional[float] = None
    levels: int = 4
    max_slip_pct: float = 5.0                  # chase: fill only within this % of the price at placement
    max_impact_pct: Optional[float] = None     # refuse a fill whose quote moves price more than this
    exits: Optional[Exits] = None
    lev: Optional[float] = None                # perps: leverage (capped at the market's max)
    reduce: bool = False                       # perps: close/reduce the position instead of opening
    symbol: str = ""
    buy_tax_pct: Optional[float] = None        # token tax in % (honeypot.is): fewer tokens on the buy
    sell_tax_pct: Optional[float] = None       # ... and smaller proceeds on every sell leg (kept on the position)
    source: str = "brain"                      # brain | manual | copy
    tag: str = ""

    def adds(self):
        """True when the order adds exposure: spot buys, or opening a perp long (buy) or short (sell)."""
        return (not self.reduce) if self.chain in PERP_CHAINS else self.side == "buy"

    def to_dict(self):
        d = asdict(self)
        return d

    @staticmethod
    def from_dict(d):
        d = dict(d)
        if "mint" in d and "token" not in d:
            d["token"] = d.pop("mint")
        ex = d.pop("exits", None)
        o = Order(**{k: v for k, v in d.items() if k in Order.__dataclass_fields__})
        o.exits = Exits.from_dict(ex) if ex is not None else None
        return o

    def validate(self):
        if self.side not in ("buy", "sell"):
            return "side must be buy or sell"
        if self.kind not in KINDS:
            return f"kind must be one of {', '.join(KINDS)}"
        if self.chain not in CHAINS:
            return f"chain must be one of {', '.join(CHAINS)}"
        if not self.token or (self.chain not in PERP_CHAINS and len(self.token) < 32):
            return "need a token contract" if self.chain not in PERP_CHAINS else "need a market, e.g. BTC"
        if self.adds() and not (self.size_usd and self.size_usd > 0):
            return "need size_usd > 0" 
        if self.kind == "limit" and not self.limit_usd:
            return "limit needs limit_usd"
        if self.kind == "scale" and not (self.low_usd and self.high_usd and self.levels >= 2):
            return "scale needs low_usd, high_usd and 2+ levels"
        if self.kind == "twap" and not (self.minutes and self.slices >= 2):
            return "twap needs minutes and 2+ slices"
        return None
