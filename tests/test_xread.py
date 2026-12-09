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
    assert out["new_10m"] == 11          # u0, u2..u10 and rt (u1 first posted 20 min ago; u11 is 11 min ago)


def test_plan_x_growth_part():
    from desk import plans
    tok = {"mcap": 100000, "liq_usd": 25000}
    assert plans.score(tok, None, {"authors": 15, "new_10m": 2})["parts"].get("x_growth") is None
    assert plans.score(tok, None, {"authors": 3, "new_10m": 10})["parts"]["x_growth"] == 10
