from desk import xread


def test_early_authors_counts_distinct():
    d = {"tweets": [{"author": {"userName": "a"}}, {"author": {"userName": "b"}}, {"author": {"userName": "a"}}],
         "has_next_page": False}
    r = xread.early_authors("MINTX1", 0, {}, fetch=lambda q: d, now=1000.0)
    assert r["authors"] == 2 and r["posts"] == 3 and r["sample"] == ["a", "b"]
    # cached
    r2 = xread.early_authors("MINTX1", 0, {}, fetch=lambda q: {"tweets": []}, now=1100.0)
    assert r2["authors"] == 2


def test_disabled_without_key(monkeypatch):
    monkeypatch.delenv("TWITTERAPI_KEY", raising=False)
    assert not xread.enabled()
    assert xread.early_authors("MINTX2", 0, {}) is None


def test_new_10m_growth_and_retweets():
    from desk import xread
    now = 1_800_000_000

    def ct(sec_ago):
        import datetime
        return datetime.datetime.fromtimestamp(now - sec_ago, datetime.timezone.utc).strftime("%a %b %d %H:%M:%S +0000 %Y")
    tws = [{"author": {"userName": f"u{i}"}, "createdAt": ct(60 * i)} for i in range(12)]          # u0..u11, 0-11 min ago
    tws.append({"author": {"userName": "u1"}, "createdAt": ct(1200)})                               # u1 posted 20 min ago too
    tws.append({"author": {"userName": "rt"}, "createdAt": ct(30), "retweeted_tweet": {"id": "9"}})
    out = xread.early_authors("MINTgrow", now - 7200, {}, fetch=lambda q: {"tweets": tws}, now=now)
    assert out["authors"] == 13 and out["retweets"] == 1 and out["rt_origs"] == 1
    assert out["new_10m"] == 11          # u0, u2..u10 + the retweeted original once (u1 first posted 20 min ago; u11 11 min ago)
    assert out["growth_ok"]


def test_plan_x_growth_part():
    from desk import plans
    tok = {"mcap": 100000, "liq_usd": 25000}
    assert plans.score(tok, None, {"authors": 15, "new_10m": 2})["parts"].get("x_growth") is None
    assert plans.score(tok, None, {"authors": 3, "new_10m": 10})["parts"]["x_growth"] == 10


def test_retweet_wave_and_paging():
    from desk import xread
    now = 1_800_000_000

    def ct(sec_ago):
        import datetime
        return datetime.datetime.fromtimestamp(now - sec_ago, datetime.timezone.utc).strftime("%a %b %d %H:%M:%S +0000 %Y")
    raid = {"id": "1", "author": {"userName": "GoatGems"}, "createdAt": ct(3000)}
    wave = [{"author": {"userName": f"r{i}"}, "createdAt": ct(20 * i), "retweeted_tweet": raid} for i in range(15)]
    out = xread.early_authors("MINTraid", now - 7200, {}, fetch=lambda q, *a: {"tweets": wave}, now=now)
    assert out["new_10m"] == 0      # 15 retweets of one raid post = one old author

    pages = {None: {"tweets": [{"author": {"userName": f"a{i}"}, "createdAt": ct(10 * i)} for i in range(20)],
                    "has_next_page": True, "next_cursor": "c2"},
             "c2": {"tweets": [{"author": {"userName": f"a{i}"}, "createdAt": ct(900 + i)} for i in range(5)],
                    "has_next_page": True, "next_cursor": "c3"},
             "c3": {"tweets": [{"author": {"userName": "a5"}, "createdAt": ct(1800)}], "has_next_page": False}}
    out = xread.early_authors("MINTpage", now - 7200, {}, fetch=lambda q, cur=None: pages[cur], now=now)
    assert out["pages"] == 3 and out["growth_ok"] and out["new_10m"] == 14   # a0..a4 posted at -15 min, a5 at -30 min
    out = xread.early_authors("MINTcap", now - 7200, {"xread": {"max_pages": 2}}, fetch=lambda q, cur=None: pages[cur], now=now)
    assert not out["growth_ok"] and out["new_10m"] == 15   # a5's -30 min post (page 3) unread: looks new, so no +10
    from desk import plans
    assert plans.score({"mcap": 1e5, "liq_usd": 2.5e4}, None, {"new_10m": 20, "growth_ok": False})["parts"].get("x_growth") is None


def test_spend_survives_restart():
    import importlib
    from desk import xread

    class DB:
        def __init__(self):
            self.m = {}

        def get_meta(self, k):
            return self.m.get(k)

        def set_meta(self, k, v):
            self.m[k] = dict(v)
    db = DB()
    xread._SPEND.update(month=None, tweets=0)
    xread.set_store(db)
    xread._charge(70)
    assert db.m["xread_spend"]["tweets"] == 70
    importlib.reload(xread)                 # a deploy: fresh module state
    xread.set_store(db)
    assert xread._budget_ok(10.0)
    assert xread._SPEND["tweets"] == 70
    xread._charge(66667)
    assert not xread._budget_ok(10.0)
    xread.set_store(None)


def test_spend_charged_before_store_is_added():
    import importlib
    from desk import xread
    importlib.reload(xread)

    class DB:
        m = {}

        def get_meta(self, k):
            return self.m.get(k)

        def set_meta(self, k, v):
            self.m[k] = dict(v)
    db = DB()
    db.m["xread_spend"] = {"month": xread._month(), "tweets": 70}
    xread._charge(30)                      # early scan, store not set yet
    xread.set_store(db)
    assert xread._budget_ok(10.0) and xread._SPEND["tweets"] == 100 and db.m["xread_spend"]["tweets"] == 100
    xread.set_store(None)


def test_failed_later_page_keeps_and_bills_what_was_read():
    from desk import xread
    now = 1_800_000_000

    def fetch(q, cur=None):
        if cur:
            raise OSError("timed out")
        return {"tweets": [{"author": {"userName": "a"}}], "has_next_page": True, "next_cursor": "c2"}
    out = xread.early_authors("MINTfail", now - 7200, {}, fetch=fetch, now=now)
    assert out["authors"] == 1 and out["pages"] == 2 and not out["growth_ok"]


def test_overall_deadline():
    import time as _t
    from desk import xread
    now = 1_800_000_000
    full = lambda q, cur=None: {"tweets": [{"author": {"userName": f"{cur}{i}"}} for i in range(20)],
                                "has_next_page": cur != "p4", "next_cursor": {None: "p2", "p2": "p3", "p3": "p4"}.get(cur)}
    out = xread.early_authors("MINTfast", now - 7200, {"xread": {"max_pages": 5, "deadline_s": 6}}, fetch=full, now=now)
    assert out["pages"] == 4 and out["growth_ok"]

    def slow(q, cur=None):
        _t.sleep(0.4)
        return {"tweets": [{"author": {"userName": f"{cur}x"}}], "has_next_page": True, "next_cursor": f"{cur}n"}
    t0 = _t.time()
    out = xread.early_authors("MINTslow", now - 7200, {"xread": {"max_pages": 50, "deadline_s": 1.0}}, fetch=slow, now=now)
    assert _t.time() - t0 < 1.5 and not out["growth_ok"]


def test_x_heat_tags():
    from desk import xread
    now = 1_800_000_000

    def ct(sec_ago):
        import datetime
        return datetime.datetime.fromtimestamp(now - sec_ago, datetime.timezone.utc).strftime("%a %b %d %H:%M:%S +0000 %Y")
    hot = [{"author": {"userName": f"h{i}"}, "createdAt": ct(30 * i)} for i in range(4)]
    assert xread.early_authors("MINTh", now - 7200, {}, fetch=lambda q, *a: {"tweets": hot}, now=now)["heat"] == "hot"
    old = [{"author": {"userName": f"o{i}"}, "createdAt": ct(3000 + 20 * i)} for i in range(8)]
    assert xread.early_authors("MINTo", now - 7200, {}, fetch=lambda q, *a: {"tweets": old}, now=now)["heat"] == "past_half_life"
    assert xread.early_authors("MINTn", now - 7200, {}, fetch=lambda q, *a: {"tweets": []}, now=now)["heat"] == "none"


def test_hot_on_truncated_read_is_unverified():
    from desk import xread
    now = 1_800_000_000

    def ct(sec_ago):
        import datetime
        return datetime.datetime.fromtimestamp(now - sec_ago, datetime.timezone.utc).strftime("%a %b %d %H:%M:%S +0000 %Y")
    p1 = {"tweets": [{"author": {"userName": f"n{i}"}, "createdAt": ct(30 * i)} for i in range(4)], "has_next_page": True, "next_cursor": "p2"}
    out = xread.early_authors("MINTtrunc", now - 7200, {"xread": {"max_pages": 1}}, fetch=lambda q, cur=None: p1, now=now)
    assert out["heat"] == "hot_unverified" and out["heat_complete"] is False


def test_empty_read_rechecked_after_2_min():
    """STRKFUN Dec 9: a cached 0-post read hid two CA posts at buy time. Empty reads re-check after 2 min; full ones keep 10."""
    t = {"posts": [{"author": {"userName": "a"}, "createdAt": "Wed Dec 09 21:30:49 +0000 2026"}]}
    r = xread.early_authors("MINTempty", 0, {}, fetch=lambda q: {"tweets": []}, now=1000.0)
    assert r["posts"] == 0
    assert xread.early_authors("MINTempty", 0, {}, fetch=lambda q: {"tweets": t["posts"]}, now=1060.0)["posts"] == 0  # 1 min: cached
    assert xread.early_authors("MINTempty", 0, {}, fetch=lambda q: {"tweets": t["posts"]}, now=1130.0)["posts"] == 1  # >2 min: re-read
    assert xread.early_authors("MINTempty", 0, {}, fetch=lambda q: {"tweets": []}, now=1400.0)["posts"] == 1  # non-empty: 10 min
