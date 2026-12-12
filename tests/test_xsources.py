import json

from desk import callfollow as cf
from desk import xread, xsources


class _DB:
    def __init__(self):
        self.rows = []

    def insert(self, table, row):
        if table == "call_book":
            self.rows.append(dict(row, id=len(self.rows) + 1))

    def query(self, q, args=()):
        return [r for r in self.rows if not args or r["ts"] >= args[0]]

    def get_meta(self, k, default=None):
        return default

    def set_meta(self, k, v):
        pass


def _tw(user, ts, text="lol this frog", followers=100, rt=None):
    import datetime as dt
    t = {"author": {"userName": user, "followers": followers}, "text": text,
         "createdAt": dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%a %b %d %H:%M:%S +0000 %Y")}
    if rt:
        t["retweeted_tweet"] = rt
    return t


def test_remember_credits_original_author_and_flags_templates():
    xread.SEEN.clear()
    base = 1_700_000_000
    orig = _tw("artist", base, "drew this little guy")
    xread._remember("MintA", [_tw("shill", base + 60, "CA: MintA 100x incoming 🚀"), _tw("raider", base + 120, rt=orig)])
    src = {a: (m, f, t) for a, m, f, t in xread.sources_for("MintA", base + 60)}
    assert set(src) == {"artist", "shill"}          # the retweeter is not a source
    assert src["artist"][0] == -1.0 and src["artist"][2] is False
    assert src["shill"][2] is True


def test_call_book_carries_x_src_and_board_grades_by_half():
    xread.SEEN.clear()
    db = _DB()
    f = cf.CallFollow(db=db, follow_s=100)
    t = 1_700_000_000
    for i in range(8):
        m = f"M{i}pump"
        xread._remember(m, [_tw("good", t + i * 1000 - 120), _tw("bad", t + i * 1000 - 60, "CA: gem"),
                            _tw("late", t + i * 1000 + 3600)])
        f.called({"mint": m, "symbol": m, "price_usd": 1.0, "mcap": 9000}, now=t + i * 1000)
        runner = i % 2 == 0
        f.tick({m: {"price_usd": 3.0 if runner else 0.1}}, now=t + i * 1000 + 50)
        out = f.finish([], now=t + i * 1000 + 101)
        assert out[0]["x_src"][0][0] == "good"
    for r in db.rows:   # make 'good' early only on the runners
        d = json.loads(r["data"])
        if d["peak_pct"] < 100:
            d["x_src"] = [x for x in d["x_src"] if x[0] != "good"]
        r["data"] = json.dumps(d)
        r["ts"] = "2023-11-14T22:%02d:00Z" % r["id"]
    bd = xsources.board(db, days=10000, min_n=2, now=t + 10_000)
    by = {r["handle"]: r for r in bd["top"]}
    assert "late" not in by                          # posted an hour after the call: not early
    assert by["good"]["run2x"] == 1.0 and by["good"]["proven"] is True
    assert by["bad"]["run2x"] == 0.5 and by["bad"]["proven"] is False and by["bad"]["template_share"] == 1.0
    assert bd["proven"] == ["good"]


def test_board_empty_without_rows():
    assert xsources.board(_DB(), now=1_700_000_000)["calls"] == 0


def test_backfill_picks_runners_and_controls_and_writes_x_src():
    from desk import xbackfill
    xread.SEEN.clear()
    db = _DB()
    t = 1_700_000_000
    for i in range(6):
        d = {"mint": f"B{i}", "t0": t + i * 100, "age0": 5, "mcap0": 9000 if i != 5 else 500000,
             "peak_pct": 150 if i < 2 else 10, "low_pct": -10, "verdict": "big_miss" if i < 2 else "pass_ok"}
        db.rows.append({"id": i + 1, "ts": "2023-11-14T22:%02d:00Z" % i, "data": json.dumps(d)})
    db.execute = lambda q, a: [r.update(data=a[0]) for r in db.rows if r["id"] == a[1]]
    picked = xbackfill.pick([(r["id"], json.loads(r["data"])) for r in db.rows], cap=10)
    assert {d["mint"] for _, d in picked} == {"B0", "B1", "B2", "B3", "B4"}   # B5 is outside the mcap band

    def read(m, since, until):
        xread._remember(m, [_tw("early_" + m, since + 600)])

    class D:
        pass
    desk = D()
    desk.db, desk.cfg = db, {}
    db.get_meta = lambda k, default=None: None
    xbackfill.run(desk, cap=10, pause_s=0, read=read)
    got = {json.loads(r["data"])["mint"]: json.loads(r["data"]).get("x_src") for r in db.rows}
    assert got["B0"][0][0] == "early_B0" and got["B5"] is None
