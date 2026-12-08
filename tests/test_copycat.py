from desk import copycat


def setup_function(_):
    copycat.reset()


def tok(sym, name, mcap, age):
    return {"symbol": sym, "name": name, "mcap": mcap, "pair_age_min": age}


def test_stc_copies_shitcoin():
    copycat.observe({"ORIG": tok("Shitcoin", "Shitcoin", 300_000, 300)}, now=10_000)
    why = copycat.check("STCm", tok("STC", "Shit The Coin", 20_000, 10), now=10_000)
    assert why and "Shitcoin" in why


def test_baby_and_same_name():
    copycat.observe({"O": tok("HOE", "House of Eagles", 500_000, 200)}, now=10_000)
    assert copycat.check("a", tok("HOE", "hoe", 30_000, 5), now=10_000)
    assert copycat.check("b", tok("BHOE", "Baby House of Eagles", 30_000, 5), now=10_000)


def test_original_itself_and_unrelated_pass():
    copycat.observe({"O": tok("Shitcoin", "Shitcoin", 300_000, 300)}, now=10_000)
    assert copycat.check("O", tok("Shitcoin", "Shitcoin", 300_000, 300), now=10_000) is None
    assert copycat.check("x", tok("PEPE", "Pepe Frog", 20_000, 10), now=10_000) is None
    assert copycat.check("y", tok("COIN", "coin", 20_000, 10), now=10_000) is None   # short words don't match the long name


def test_needs_bigger_and_older_original():
    copycat.observe({"O": tok("Shitcoin", "Shitcoin", 50_000, 300)}, now=10_000)
    assert copycat.check("c", tok("Shitcoin", "Shitcoin", 20_000, 10), now=10_000) is None   # original too small
    copycat.reset()
    copycat.observe({"O": tok("Shitcoin", "Shitcoin", 300_000, 20)}, now=10_000)
    assert copycat.check("c", tok("Shitcoin", "Shitcoin", 20_000, 10), now=10_000) is None   # not older by 30 min


def test_copy_that_caught_up_is_still_a_copy():
    copycat.observe({"O": tok("Shitcoin", "Shitcoin", 255_000, 300)}, now=10_000)
    assert copycat.check("FD55", tok("STC", "Shitcoin", 215_700, 10), now=10_000)
