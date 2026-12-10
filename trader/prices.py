"""USD prices for any chain from DexScreener's free token endpoint (deepest pool wins)."""
import urllib.parse

from .net import Limiter, http_get

DS_CHAIN = {"sol": "solana", "base": "base", "bsc": "bsc", "eth": "ethereum", "arb": "arbitrum", "polygon": "polygon",
            "avax": "avalanche", "op": "optimism", "sonic": "sonic"}
_LIM = Limiter(0.25)   # 300 req/min public limit


class DexPrices:
    def __init__(self, getter=None):
        self._get = getter or http_get

    def prices(self, chain, tokens):
        """{token: {"usd", "liq", "vol_24h", "symbol"}}; tokens with no pool are left out."""
        out = {}
        toks = list(dict.fromkeys(t for t in tokens if t))
        for i in range(0, len(toks), 30):
            _LIM.wait()
            rows = self._get(f"https://api.dexscreener.com/tokens/v1/{DS_CHAIN[chain]}/"
                             f"{urllib.parse.quote(','.join(toks[i:i + 30]), safe=',')}", {"Accept": "application/json"})
            best = {}
            for p in rows if isinstance(rows, list) else []:
                t = ((p or {}).get("baseToken") or {}).get("address")
                if not t or not p.get("priceUsd"):
                    continue
                key = next((x for x in toks if x.lower() == t.lower()), None)
                if key is None:
                    continue
                liq = float(((p.get("liquidity") or {}).get("usd")) or 0)
                if key not in best or liq > best[key][0]:
                    best[key] = (liq, p)
            for t, (liq, p) in best.items():
                out[t] = {"usd": float(p["priceUsd"]), "liq": liq, "vol_24h": float((p.get("volume") or {}).get("h24") or 0),
                          "symbol": (p.get("baseToken") or {}).get("symbol") or ""}
        return out
