"""#102: dashboard API answers are cached briefly so slow builds don't pile up."""
from desk import web


def test_cached_reuses_answer_within_ttl():
    calls = []
    f = lambda: calls.append(1) or str(len(calls))
    web._CACHE.pop("t", None)
    assert web._cached("t", f, ttl=60) == "1"
    assert web._cached("t", f, ttl=60) == "1" and len(calls) == 1
    assert web._cached("t", f, ttl=0) == "2"
