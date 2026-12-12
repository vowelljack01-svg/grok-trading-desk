import json
import time

from desk import sourceboard


def test_source_board_grades_halves(tmp_path):
    rows = []
    for i in range(80):
        src = "stream:hot" if i % 2 else "gecko:trending_pools-cached"
        peak = 150 if (src == "stream:hot" and i % 4 == 1) else 10
        rows.append({"ts": f"2026-12-11T{(i // 4):02d}:00:00Z", "data": json.dumps({
            "verdict": "miss", "peak_pct": peak, "low_pct": -30, "end_pct": -10, "feat": {"found_by": src, "lane": "x"}})})

    class FakeDB:
        def query(self, q, args):
            return rows
    b = sourceboard.board(FakeDB(), now=time.mktime(time.strptime("2026-12-12", "%Y-%m-%d")), days=5)
    names = {r["name"]: r for r in b["rows"] if r["by"] == "src"}
    assert "gecko:trending_pools" in names
    assert names["stream:hot"]["beats_base"] and not names["gecko:trending_pools"]["beats_base"]


def test_recent_launches_skips_pump():
    from desk.pumpportal import PumpPortalFeed
    f = PumpPortalFeed()
    now = time.time()
    f.new_tokens.appendleft(("A", now - 600, "bonk"))
    f.new_tokens.appendleft(("B", now - 600, "pump"))
    f.new_tokens.appendleft(("C", now - 10, "bonk"))
    f.new_tokens.appendleft(("D", now - 600))
    assert f.recent_launches(now=now) == [("A", "bonk")]
