import json
from pathlib import Path


def test_stage_size_mult_config():
    c = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text())
    assert c["risk"]["stage_size_mult"]["bonding_curve"] == 0.5


def test_risk_applies_stage_size_mult_source():
    src = (Path(__file__).resolve().parents[1] / "desk" / "agents.py").read_text()
    assert 'stage_size_mult' in src
