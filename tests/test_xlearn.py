import json

from desk import xlearn


class _DB:
    def __init__(self):
        self.meta = {}

    def get_meta(self, k, default=None):
        return self.meta.get(k, default)

    def set_meta(self, k, v):
        self.meta[k] = json.loads(json.dumps(v))

    def query(self, q, args=()):
        return []


class _Desk:
    def __init__(self):
        self.db, self.cfg = _DB(), {}


def _tw(i, user, text, likes=500):
    return {"id": str(i), "author": {"userName": user, "followers": 10000}, "likeCount": likes, "text": text}


def test_run_stores_new_ideas_dedupes_and_discovers_accounts(monkeypatch):
    monkeypatch.setattr(xlearn.time, "sleep", lambda s: None)
    d = _Desk()
    qs = []

    def search(q, cursor=None):
        qs.append(q)
        return {"tweets": [_tw(1, "trader1", "I only buy pump.fun coins after the first higher low with buyers still arriving, "
                                         "never the vertical candle"),
                           _tw(2, "shill", "CA: 7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr"),
                           _tw(3, "shill2", "100x gem")], "has_next_page": False}

    def call(msg):
        assert "trader1" in msg and "shill" not in msg   # CA-only and short posts never reach the model
        return {"ideas": [{"title": "Buy the first higher low", "claim": "c", "reasoning": "r", "testable_rule": "t",
                           "data": "have", "topic": "entry", "handles": ["trader1"], "post_ids": ["1"], "strength": 4}],
                "meta_today": "xmas coins", "learned": "higher lows", "accounts_worth_following": ["trader1"]}
    day = xlearn.run(d, now=1_765_500_000, search=search, call=call)
    assert day["new_ideas"] == 1 and any("min_faves:50" in q for q in qs)
    st = d.db.meta["xlearn"]
    assert st["ideas"][0]["status"] == "new" and st["ideas"][0]["id"].startswith("X2025")
    assert "trader1" in st["discovered"]
    day2 = xlearn.run(d, now=1_765_590_000, search=search, call=call)   # same title next day -> not stored twice
    assert day2["new_ideas"] == 0 and len(d.db.meta["xlearn"]["ideas"]) == 1
    assert any("from:trader1" in q for q in qs)   # discovered accounts are followed the next day


def test_proven_block_reads_only_the_proven_section(tmp_path):
    p = tmp_path / "IDEAS.md"
    p.write_text("# x\n## PROVEN\n(note)\n- Buy the first higher low (n60/60, +$0.4/tr both halves)\n\n## NEW\n- not yet\n")
    out = xlearn.proven_block(str(p))
    assert "first higher low" in out and "not yet" not in out
    p.write_text("# x\n## PROVEN\n(none yet)\n## NEW\n- x\n")
    assert xlearn.proven_block(str(p)) == ""


def test_promo_posts_are_dropped():
    keep = xlearn.keep_post
    assert not keep({"text": "Bot turned $75 into $4,200 overnight on pump.fun, here is how the entry looked on the chart, wild"})
    assert not keep({"text": "$PEPE 12x from my call, told you all early, join my TG for the next one t.me/abc stay tuned frens"})
    assert keep({"text": "I wait for the first higher low after the launch pop and only buy if new wallets keep arriving, then sell into strength"})


def test_is_due_boot_run_does_not_eat_the_days_read():
    import calendar
    from desk.xlearn import is_due
    t = lambda d, h, m=0: calendar.timegm((2026, 12, d, h, m, 0))
    assert is_due(None, t(12, 4))
    assert not is_due(t(12, 3, 46), t(12, 10, 59))      # before 11Z: the boot run counts for the Dec 11 slot
    assert is_due(t(12, 3, 46), t(12, 11, 5))           # Dec 12 bug: boot run at 03:46Z used to skip the 11Z read
    assert not is_due(t(12, 11, 5), t(12, 23, 0))
    assert not is_due(t(12, 11, 5), t(13, 10, 0))
    assert is_due(t(12, 11, 5), t(13, 11, 0))
