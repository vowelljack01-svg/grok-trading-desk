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
