import os

import pytest

URL = os.environ.get("TEST_PG_URL")


@pytest.mark.skipif(not URL, reason="no postgres")
def test_upsert_trade_with_bool_flags_on_postgres():
    from desk.db import DB
    db = DB(url=URL)
    t = {"id": "pg1", "mint": "m", "symbol": "S", "stage": "bonding_curve", "status": "open", "trail_armed": False,
         "went_green": True, "tuner_explore": False}
    db.upsert_trade(t)
    db.upsert_trade({**t, "went_green": True})
    r = db.trades("id='pg1'")[0]
    assert r["went_green"] == 1
