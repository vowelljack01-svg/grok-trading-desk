"""EVM venue: KyberSwap aggregator quotes on Base, BNB, Ethereum, Arbitrum and more (read-only, free public API)."""
import os
import urllib.parse

from .net import Limiter, NetError, http_get

NATIVE = "0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE"
BASE = os.environ.get("KYBER_BASE", "https://aggregator-api.kyberswap.com")
# our chain id -> (kyber slug, wrapped native used for its USD price, native symbol)
CHAINS = {
    "base": ("base", "0x4200000000000000000000000000000000000006", "ETH"),
    "bsc": ("bsc", "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c", "BNB"),
    "eth": ("ethereum", "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2", "ETH"),
    "arb": ("arbitrum", "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1", "ETH"),
    # more chains (Jack Dec 9 10:44 PM CT "add as many chains"): KyberSwap slugs, wrapped native for the USD price
    "polygon": ("polygon", "0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270", "POL"),
    "avax": ("avalanche", "0xB31f66AA3C1e785363F0875A1B74E27b85FD66c7", "AVAX"),
    "op": ("optimism", "0x4200000000000000000000000000000000000006", "ETH"),
    "sonic": ("sonic", "0x039e2fB66102314Ce7b64Ce5Ce3E5183bc94aD38", "S"),
}
_LIM = Limiter(0.4)   # public limit is 3 req/s across all chains: share one limiter


class Kyber:
    native = NATIVE
    native_decimals = 18

    def __init__(self, chain, getter=None, client_id=None):
        if chain not in CHAINS:
            raise ValueError(f"unknown EVM chain {chain}")
        self.chain = chain
        self.slug, self.wrapped, self.symbol = CHAINS[chain]
        self._get = getter or http_get
        self.client_id = client_id or os.environ.get("KYBER_CLIENT_ID", "paper-trader")

    def quote(self, token_in, token_out, amount_raw, native_usd=None):
        q = {"tokenIn": token_in, "tokenOut": token_out, "amountIn": str(int(amount_raw)), "gasInclude": "true"}
        _LIM.wait()
        r = self._get(f"{BASE}/{self.slug}/api/v1/routes?{urllib.parse.urlencode(q)}",
                      {"Accept": "application/json", "x-client-id": self.client_id})
        rs = ((r or {}).get("data") or {}).get("routeSummary") if isinstance(r, dict) else None
        if not rs or not rs.get("amountOut") or int(rs["amountOut"]) <= 0:
            raise NetError(f"no route ({(r or {}).get('message') if isinstance(r, dict) else 'empty'})")
        try:
            iu, ou = float(rs.get("amountInUsd") or 0), float(rs.get("amountOutUsd") or 0)
            imp = max(0.0, 100 * (1 - ou / iu)) if iu > 0 and ou > 0 else 0.0
        except (TypeError, ValueError):
            imp = 0.0
        gas = float(rs.get("gasUsd") or 0) + float(rs.get("l1FeeUsd") or 0)
        srcs = []
        for hop in rs.get("route") or []:
            for leg in hop or []:
                ex = (leg or {}).get("exchange")
                if ex and ex not in srcs:
                    srcs.append(ex)
        return {"out": int(rs["amountOut"]), "impact_pct": round(imp, 3), "route": ("+".join(srcs) or "kyber")[:60],
                "gas_usd": round(gas, 4)}
