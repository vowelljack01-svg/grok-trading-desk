"""Jack's Live ON/OFF switch. Jack's only control: the bot runs everything else.

Live can only turn on when ALL are true:
  1. a real-money broker exists in this code (NOT YET: phase 4, separate reviewed change),
  2. Railway env TRADER_LIVE_ARMED=1 and a wallet key env are set by Jack (never in chat),
  3. Jack sends "/live on" in the Gronkbot chat.
Until then the switch answers that it's locked and everything stays paper. "/live off" always works instantly.
"""
import os

META = "trader_live_wanted"
BROKER_BUILT = False   # flips only in the phase 4 PR that adds signed execution


def wanted(store):
    try:
        return (store.get_meta(META) or "0") == "1" if store else False
    except Exception:
        return False


def is_live(store):
    return BROKER_BUILT and os.environ.get("TRADER_LIVE_ARMED") == "1" and wanted(store)


def set_live(store, on):
    if not on:
        if store:
            store.set_meta(META, "0")
        return "Live is OFF. Everything is paper."
    if not BROKER_BUILT:
        return "Live is locked: the real-money part isn't built yet. Everything stays paper."
    if os.environ.get("TRADER_LIVE_ARMED") != "1":
        return "Live is locked: the wallet isn't set up in Railway yet. Everything stays paper."
    store.set_meta(META, "1")
    return "Live is ON."
