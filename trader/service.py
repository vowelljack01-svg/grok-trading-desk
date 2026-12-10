"""Starts the engine inside the Gronkbot process: one daemon thread, leader only, never raises into the desk."""
import logging
import os
import threading
import time

from . import api
from .engine import Engine
from .jup import Jupiter
from .kyber import CHAINS, Kyber
from .prices import DexPrices

log = logging.getLogger("trader.service")


def build_engine(store=None, notify=None):
    venues = {"sol": Jupiter()}
    for c in os.environ.get("TRADER_EVM_CHAINS", "base,bsc,eth,arb,polygon,avax,op,sonic").split(","):
        c = c.strip()
        if c in CHAINS:
            venues[c] = Kyber(c)
    hl = None
    # Hyperliquid = market DATA only (macro desk); trading it is refused in Engine.submit (hl_trading False: US geo-block,
    # Jack Dec 8 2:18 PM CT "only paper trade what we can 100 percent do live"). TRADER_PERPS=0 drops the client entirely.
    if os.environ.get("TRADER_PERPS", "1") != "0":
        from .hl import Hyperliquid
        hl = Hyperliquid()
    cbf = None
    # Coinbase US perpetual-style futures (CFTC-regulated, open to US retail): the tradable perps venue.
    if os.environ.get("TRADER_CB_FUTURES", "1") != "0":
        from .cbf import CoinbaseFutures
        cbf = CoinbaseFutures()
    return Engine(venues, DexPrices(), store=store, start_usd=float(os.environ.get("TRADER_START_USD", "500")),
                  notify=notify, hl=hl, cbf=cbf)


# self-check targets per chain: stablecoin first, then a big native token (one success = venue works)
CHECK = {"sol": ["EPjFWdd5AufqSSqWnUbPDYAPiAn9LuGPJx1Gc2gVrtgk", "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
                 "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"],
         "base": ["0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"],
         "bsc": ["0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d"],
         "eth": ["0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"],
         "arb": ["0xaf88d065e77c8cC2239aaf3e2f6EA5e7DD7Bc531", "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
                 "0x912CE59144191C1204E64559FE8253a0e49E6548"],
         # USDC per chain added in #211 (BasedBot thread: otherwise they log a bare FAIL at boot)
         "polygon": ["0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359"],
         "avax": ["0xB97EF9Ef8734C71904D8002F8b6Bc66Dd9c48a6E"],
         "op": ["0x0b2C639c533813f4Aa9D7837CAf62653d097Ff85"],
         "sonic": ["0x29219dd400f2Bf60E5a23d13Be72B486D4038894"]}


def self_check(eng):
    """One line per venue at startup: can we price and quote? (the Claude sandbox can't reach these APIs)."""
    res = {}
    for c, v in eng.venues.items():
        fails = []
        for tok in CHECK.get(c, []):
            step = "price"
            try:
                eng.refresh_prices([f"{c}:{tok}"])
                nusd = eng.native_usd.get(c)
                mark = eng.px.get(f"{c}:{tok}")
                if not nusd or not mark:
                    raise RuntimeError("no price")
                step = "quote"
                q = v.quote(v.native, tok, int(10 / nusd * 10 ** v.native_decimals), native_usd=nusd)
                res[c] = (f"ok native=${nusd:.2f} $10 -> {tok[:6]} impact {q['impact_pct']:.2f}% gas ${q['gas_usd']:.3f} "
                          f"via {q['route']}" + (f" (failed first: {'; '.join(fails)})" if fails else ""))
                break
            except Exception as e:
                fails.append(f"{tok[:6]} at {step}: {str(e)[:90]}")
        else:
            res[c] = "FAIL " + "; ".join(fails)
    if eng.perps is not None:
        try:
            m = eng.perps.hl.all_markets()
            b = eng.perps.hl.book("BTC")
            stocks = sum(1 for k in m if ":" in k)
            res["hl"] = f"ok {len(m)} markets ({stocks} on builder dexes) BTC {m['BTC']['mark']:.0f} ask {b['asks'][0][0]:.0f}"
        except Exception as e:
            res["hl"] = f"FAIL {str(e)[:80]}"
    cb = getattr(eng, "perpv", {}).get("cb")
    if cb is not None:
        try:
            m = cb.hl.all_markets()
            b = cb.hl.book("BTC") if "BTC" in m else None
            top = ", ".join(f"{c} {v['max_lev']}x" for c, v in sorted(m.items(), key=lambda kv: -kv[1]["vol_24h"])[:12])
            res["cb"] = (f"ok {len(m)} US perps: {top}" + (f" | BTC lot {m['BTC']['lot']:g} mark {m['BTC']['mark']:.0f} "
                         f"ask {b['asks'][0][0]:.0f} funding/h {m['BTC']['funding']:.6f}" if b else ""))
        except Exception as e:
            res["cb"] = f"FAIL {str(e)[:100]}"
    for c, r in res.items():
        log.info("TRADER_SELFCHECK %s %s", c, r)
    return res


def start_trader(desk, tg=None):
    if os.environ.get("TRADER_ENABLED", "1") == "0":
        return None
    try:
        notify = (lambda text: tg.send(text)) if tg is not None and os.environ.get("TRADER_NOTIFY", "1") == "1" else None
        eng = build_engine(store=getattr(desk, "db", None), notify=notify)
    except Exception as e:
        log.warning("trader: not started: %s", e)
        return None
    api.install(eng)
    if eng.perps is not None and not eng.hl_trading:   # HL is data-only now: flatten paper perps, stop copying wallets
        try:
            with eng.lock:
                for coin in list(eng.perps.book):
                    r = eng.perps.close(coin, 1.0, "HL off: not tradable live from the US")
                    log.info("TRADER hl flatten %s: %s", coin, (r or {}).get("ok"))
                if eng.copier is not None:
                    for addr in list(eng.copier.wallets):
                        eng.copier.unwatch(addr)
                        log.info("TRADER hl copy unwatch %s", addr)
        except Exception as e:
            log.warning("trader: hl flatten failed: %s", e)
    every = float(os.environ.get("TRADER_TICK_S", "5"))

    def loop():
        checked = False
        while not desk.stop_event.is_set():
            if not checked and getattr(desk, "is_leader", False):
                checked = True
                try:
                    self_check(eng)
                except Exception as e:
                    log.warning("trader: self check failed: %s", e)
            if getattr(desk, "is_leader", False):
                try:
                    eng.tick()
                except Exception as e:   # never let the engine take the desk down
                    log.warning("trader: tick failed: %s", e)
            desk.stop_event.wait(every)

    threading.Thread(target=loop, name="trader", daemon=True).start()
    log.info("trader engine up (paper): chains=%s", ",".join(sorted(eng.venues)))
    return eng
