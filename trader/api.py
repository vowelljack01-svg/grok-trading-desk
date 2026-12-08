"""What the brain calls. submit(order) -> fill/resting dict; status() -> wallet snapshot.

    from trader import api
    api.submit({"side": "buy", "chain": "base", "token": "0x...", "size_usd": 25,
                "exits": {"tp": [[20, 0.5]], "sl_pct": 12, "trail_pct": 15, "trail_arm_pct": 10}})
"""
_engine = None


def install(engine):
    global _engine
    _engine = engine


def engine():
    return _engine


def submit(order):
    if _engine is None:
        return {"ok": False, "error": "trader engine not running"}
    return _engine.submit(order)


def cancel(oid=None, chain=None, token=None):
    return _engine.cancel(oid=oid, chain=chain, token=token) if _engine else 0


def status():
    return _engine.snapshot() if _engine else {"ok": False, "error": "trader engine not running"}
