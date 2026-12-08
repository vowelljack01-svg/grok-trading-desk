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
    for c in os.environ.get("TRADER_EVM_CHAINS", "base,bsc,eth,arb").split(","):
        c = c.strip()
        if c in CHAINS:
            venues[c] = Kyber(c)
    return Engine(venues, DexPrices(), store=store, start_usd=float(os.environ.get("TRADER_START_USD", "500")),
                  notify=notify)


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
    every = float(os.environ.get("TRADER_TICK_S", "5"))

    def loop():
        while not desk.stop_event.is_set():
            if getattr(desk, "is_leader", False):
                try:
                    eng.tick()
                except Exception as e:   # never let the engine take the desk down
                    log.warning("trader: tick failed: %s", e)
            desk.stop_event.wait(every)

    threading.Thread(target=loop, name="trader", daemon=True).start()
    log.info("trader engine up (paper): chains=%s", ",".join(sorted(eng.venues)))
    return eng
