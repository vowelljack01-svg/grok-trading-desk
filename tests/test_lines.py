"""Dashboard strategy lines + live-capable venues (Jack Dec 8 2:19 PM CT)."""
from desk import lines


def test_classify():
    assert lines.classify({"signal": "desk call: jim conv 6"}).startswith("Desk calls")
    assert lines.classify({"strategy": "revival", "signal": "[revival] comeback (peak ...)"}).startswith("Comebacks")
    assert lines.classify({"strategy": "pump", "signal": "1h +80%"}) == "Solana memes (bot)"


def test_build_lines_and_venues(desk):
    out = lines.build(desk, engine_state={"closed": [
        {"chain": "base", "net_usd": 1.5, "cost_usd": 10, "closed_at": 4102444800},
        {"chain": "hl", "net_usd": -0.5, "cost_usd": 10, "closed_at": 4102444800}]})
    names = [l["line"] for l in out["lines"]]
    assert "Solana memes (bot)" in names and "Other chains spot (Base/BSC/ETH/Arb)" in names
    hl = [l for l in out["lines"] if l["line"].startswith("Hyperliquid")][0]
    assert hl["live"] is False and hl["net_usd"] == -0.5
    v = {x["venue"].split(" ")[0]: x["live"] for x in out["venues"]}
    assert v["Hyperliquid"] is False and v["Solana"] is True
