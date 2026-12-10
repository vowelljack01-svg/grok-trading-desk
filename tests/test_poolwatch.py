from desk.poolwatch import PoolWatch, find_vaults, classify, WSOL


def _tx():
    keys = [{"pubkey": "PAYER"}, {"pubkey": "USERCOIN"}, {"pubkey": "USERWSOL"}, {"pubkey": "VCOIN"}, {"pubkey": "VSOL"}]
    bal = [{"accountIndex": 1, "mint": "MINT", "owner": "PAYER"}, {"accountIndex": 2, "mint": WSOL, "owner": "PAYER"},
           {"accountIndex": 3, "mint": "MINT", "owner": "POOLAUTH"}, {"accountIndex": 4, "mint": WSOL, "owner": "POOLAUTH"}]
    return {"transaction": {"message": {"accountKeys": keys}}, "meta": {"preTokenBalances": bal, "postTokenBalances": bal}}


def test_find_vaults_picks_the_pool_authority_pair_not_the_trader():
    assert find_vaults(_tx(), "MINT") == ("VCOIN", "VSOL")
    assert find_vaults(_tx(), "OTHER") is None
    assert find_vaults({}, "MINT") is None


def test_sol_vault_delta_is_buy_or_sell():
    assert classify(100.0, 101.5) == (True, 1.5)
    assert classify(100.0, 97.0) == (False, 3.0)
    assert classify(None, 5.0) is None and classify(5.0, 5.0) is None


def test_pool_flow_counts_from_sol_vault_updates():
    pw = PoolWatch(None, {"max_pools": 10})
    pw.pools["MINT"] = {"pair": "P", "t0": 0, "coin_v": "VC", "sol_v": "VS", "sol": None,
                        "buys": 0, "sells": 0, "sol_b": 0.0, "sol_s": 0.0, "updates": 0}
    pw.subs = {7: ("MINT", "sol"), 8: ("MINT", "coin")}
    pw.on_update(7, 50.0)
    pw.on_update(7, 52.0)
    pw.on_update(7, 49.0)
    pw.on_update(8, 1000.0)
    assert pw.tape("MINT") == {"buys": 1, "sells": 1, "sol_b": 2.0, "sol_s": 3.0, "updates": 4}


def test_want_needs_a_pair_and_is_capped(monkeypatch):
    pw = PoolWatch(None, {})
    monkeypatch.setattr(pw, "start", lambda: None)
    assert pw.want("MINT", None) is False
    assert pw.want("MINT", "PAIR") is True
