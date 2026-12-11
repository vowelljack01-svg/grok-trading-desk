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


def test_soft_cautions_go_to_the_ai_not_a_code_halving():
    from desk.aitrader import DEFAULTS
    assert DEFAULTS["size_code_soft"] is False and DEFAULTS["pump_watch"]["on"] is False


def test_launch_block_pump_fun_only():
    from desk.aitrader import launch_block
    assert launch_block({"mint": "A5uLjxNRJEJeR7gUGYGJJePXkFC6Wijq7neJnh3s5AaL"})            # not a pump.fun mint
    assert launch_block({"mint": "2Bt4xxpump", "stage": "bonding_curve",
                         "_src": {"found_by": "pumpportal:migration"}})                       # ATT: dead curve price
    assert launch_block({"mint": "Xpump", "stage": "graduated", "liq_usd": 40})              # no liquidity
    assert launch_block({"mint": "Xpump", "stage": "graduated", "liq_usd": 40000}) is None
    assert launch_block({"mint": "Xpump", "stage": "bonding_curve", "_src": {"found_by": "dexscreener:search"}}) is None


def test_launch_block_checks_the_pool_not_just_the_mint():
    from desk.aitrader import launch_block
    assert launch_block({"mint": "Xpump", "stage": "graduated", "liq_usd": 50000, "dex": "meteora"})
    assert launch_block({"mint": "Xpump", "stage": "graduated", "liq_usd": 50000, "dex": "pumpswap"}) is None


def test_launch_block_passes_pump_graduate_with_bigger_meteora_pool():
    from desk.aitrader import launch_block
    ok = {"mint": "Xpump", "stage": "graduated", "liq_usd": 50000, "dex": "meteora",
          "origin": ["mint suffix 'pump'", "dexId=pumpswap (pump.fun AMM)"]}
    assert launch_block(ok) is None
    vanity = dict(ok, origin=["mint suffix 'pump'"])
    assert launch_block(vanity)


def test_xread_news_domains_and_first_post_age():
    tw = [{"author": {"userName": "a"}, "text": "Fauci lol", "createdAt": "Thu Dec 10 13:50:00 +0000 2026",
           "entities": {"urls": [{"expanded_url": "https://www.nytimes.com/2026/12/10/fauci"},
                                 {"expanded_url": "https://dexscreener.com/solana/x"}]}}]
    out = xread.early_authors("MINTnews1", 0, {}, fetch=lambda q, *a: {"tweets": tw}, now=1796911800 + 600)
    assert out["news_domains"] == ["nytimes.com"] and out["first_post_min_ago"] is not None


def test_news_domains_keep_post_outlets_and_reddit():
    urls = ["https://nypost.com/a", "https://www.reddit.com/r/x", "https://t.co/abc", "https://dexscreener.com/solana/x"]
    tw = [{"author": {"userName": "a"}, "text": "x", "createdAt": "Thu Dec 10 13:50:00 +0000 2026",
           "entities": {"urls": [{"expanded_url": u} for u in urls]}}]
    out = xread.early_authors("MINTnews2", 0, {}, fetch=lambda q, *a: {"tweets": tw}, now=1796912400)
    assert out["news_domains"] == ["nypost.com", "reddit.com"]


def test_other_launchpad_curve_coins_reach_the_ai_graduated_ones_stay_blocked():
    # Jack Dec 10 6:41 PM CT tapped "Yes, curve coins at smallest size" (JOHNNY/PIXIE/bob were blocked as non-pump)
    from desk.aitrader import launch_block
    curve = {"mint": "GW7rmNW8sKYTAcdDGLjKKo3g5dx94VZCLmcK9wfQ3pix", "stage": "bonding_curve", "dex": "launchlab",
             "origin": ["dexId=launchlab"]}
    assert launch_block(curve) is None
    assert launch_block(dict(curve, stage="graduated", liq_usd=50000))           # graduated non-pump pool: LP can be pulled
    assert launch_block(curve, {"other_curves": False})                           # the switch turns it off


def test_stream_hot_curve_coins_are_not_tagged_as_migrations(monkeypatch):
    """Dec 11 04:30Z: stream hot/smart coins rode in as 'pumpportal:migration', so busy curve coins were refused as
    'migrated coin priced off its finished bonding curve' (38 coins/h). Each extra coin keeps its own tag now."""
    from desk import data
    from desk.aitrader import launch_block
    monkeypatch.setattr(data, "get_json", lambda url, ttl=None: {"pairs": []} if "search" in url else [])
    data._GECKO_CACHE.clear()
    ucfg = {"search_queries": [], "gecko_sources": [], "gecko_calls_per_cycle": 0, "max_universe": 10}
    mints, src, _ = data.discover(ucfg, {"MIGpump": "pumpportal:migration", "HOTpump": "stream:hot", "SMpump": "stream:smart"})
    assert set(mints) == {"MIGpump", "HOTpump", "SMpump"}
    assert data.LAST_SRC["HOTpump"] == "stream:hot" and data.LAST_SRC["MIGpump"] == "pumpportal:migration"
    hot = {"mint": "HOTpump", "stage": "bonding_curve", "_src": {"found_by": data.LAST_SRC["HOTpump"]}}
    mig = {"mint": "MIGpump", "stage": "bonding_curve", "_src": {"found_by": data.LAST_SRC["MIGpump"]}}
    assert launch_block(hot) is None
    assert launch_block(mig)                       # a real migration priced off the curve is still refused
    mints, _, _ = data.discover(ucfg, ["OLDpump"])  # the old list shape still means migrations
    assert data.LAST_SRC["OLDpump"] == "pumpportal:migration"
