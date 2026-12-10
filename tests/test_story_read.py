"""Story read (Jack Dec 10 7:53-7:56 AM CT): X post texts, dex_paid, micro-cap % swings."""
from desk import callscore, xread


def test_xread_returns_post_texts_one_per_author():
    tw = [{"author": {"userName": "a"}, "text": "Fauci   meme lol", "createdAt": "Thu Dec 10 13:50:00 +0000 2026"},
          {"author": {"userName": "a"}, "text": "again", "createdAt": "Thu Dec 10 13:49:00 +0000 2026"},
          {"author": {"userName": "b"}, "text": "24x on my call", "createdAt": "Thu Dec 10 13:48:00 +0000 2026"}]
    out = xread.early_authors("MINTstory1", 0, {}, fetch=lambda q, *a: {"tweets": tw}, now=1796911900)
    assert out["texts"] == ["@a: Fauci meme lol", "@b: 24x on my call"]


def test_micro_cap_run_is_not_late_and_dex_paid_scores():
    base = {"chg_1h": 390, "stage": "graduated", "pair_age_min": 60}
    _, p_small = callscore.score(dict(base, mcap=12000, dex_paid=True))
    _, p_big = callscore.score(dict(base, mcap=500000))
    assert "late" not in p_small and p_small.get("dex_paid") == 10
    assert p_big.get("late") == -10
