"""Solana venue: Jupiter swap quotes (read-only; no signing, nothing sent).

Keyless works at 0.5 req/s; JUP_API_KEY (free plan, 1 req/s) in Railway gives more headroom.
"""
import os
import urllib.parse

from .net import Limiter, NetError, http_get

SOL = "So11111111111111111111111111111111111111112"
BASE = os.environ.get("JUP_BASE", "https://api.jup.ag")


class Jupiter:
    chain = "sol"
    native = SOL
    native_decimals = 9

    def __init__(self, api_key=None, getter=None, min_gap_s=None, gas_native=0.0006):
        self.key = api_key if api_key is not None else os.environ.get("JUP_API_KEY", "")
        self._get = getter or http_get
        self.lim = Limiter(min_gap_s if min_gap_s is not None else (1.05 if self.key else 2.1))
        self.gas_native = gas_native   # network + priority fee per swap, in SOL (paper estimate)

    def _call(self, path, params):
        self.lim.wait()
        h = {"Accept": "application/json", "User-Agent": "grok-trading-desk-paper/2.0"}
        if self.key:
            h["x-api-key"] = self.key
        return self._get(f"{BASE}{path}?{urllib.parse.urlencode(params)}", h)

    def quote(self, token_in, token_out, amount_raw, native_usd=None):
        p = {"inputMint": token_in, "outputMint": token_out, "amount": int(amount_raw), "slippageBps": 300}
        try:
            q = self._call("/swap/v2/order", p)
        except NetError as e2:
            try:
                q = self._call("/swap/v1/quote", p)
            except NetError as e1:
                raise NetError(f"v2: {e2} | v1: {e1}") from None
        if not isinstance(q, dict) or not q.get("outAmount"):
            msg = (q or {}).get("error") or (q or {}).get("errorMessage") if isinstance(q, dict) else None
            raise NetError(f"no route ({msg or 'empty'})")
        imp = q.get("priceImpactPct", q.get("priceImpact", 0)) or 0
        try:   # priceImpactPct is a fraction ("0.0123" = 1.23%)
            imp = abs(float(imp)) * (100.0 if "priceImpactPct" in q else 1.0)
        except (TypeError, ValueError):
            imp = 0.0
        route = "+".join(str((r.get("swapInfo") or {}).get("label") or "") for r in (q.get("routePlan") or [])
                         if isinstance(r, dict)) or str(q.get("router") or "jupiter")
        return {"out": int(q["outAmount"]), "impact_pct": round(imp, 3), "route": route[:60],
                "gas_usd": self.gas_native * native_usd if native_usd else 0.0}
