"""Shadow brain fields (research thread docs/BRAIN_RESEARCH.md; Grok #8 00:44Z Dec 12 could not grade bot share,
early-buyer bag, dev launch count or copy pictures without them). Logged only, never a gate."""
import time

from desk import memeread
from desk.smartmoney import Ledger


def _sm():
    return Ledger({"max_mints": 1000, "min_buy_sol": 0.0, "bundle_s": 2})


def test_brain_fields_bot_share_bag_and_dev_launches():
    sm, now = _sm(), time.time()
    sm.on_create({"mint": "M1", "user": "DEV"}, now - 100)
    sm.on_create({"mint": "M0", "user": "DEV"}, now - 200)
    st = sm.mints["M1"]
    for i in range(3):   # same-size bot
        st["flow"].append((now - 5 - i, True, 0.5, "BOT"))
    st["flow"].append((now - 3, True, 1.234, "HUMAN"))
    st["first20"], st["f20_bag"] = ["A", "B"], {"A": 3e7, "B": -1e6}
    out = sm.brain_fields("M1", now=now)
    assert out["bot_share_30s"] == 75 and out["dev_launches"] == 2
    assert out["first20_hold_pct"] == 3.0 and out["first20_n"] == 2
    assert sm.brain_fields("nope") == {}


def test_copy_picture_is_flagged_on_the_second_coin():
    img = {"media_type": "image/png", "data": "AAAA"}
    fj = lambda url: {"image_uri": "https://x/i.png"}
    a = memeread.read(None, {"mint": "CopyA111pump"}, fetch_json=fj, fetch_image=lambda u: dict(img))
    b = memeread.read(None, {"mint": "CopyB111pump"}, fetch_json=fj, fetch_image=lambda u: dict(img))
    assert a.get("img_seen") is None and b.get("img_seen") == "CopyA111pump"
