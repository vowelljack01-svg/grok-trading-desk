import datetime, os, sys
import pytest
os.environ.setdefault("SMART_MONEY_STREAM", "0")  # never open the live chain stream in tests
os.environ.setdefault("TRADER_ENABLED", "0")
os.environ.setdefault("PIPE_STRICT", "1")  # any coin dropped from the AI entry path without a named reason fails the test  # never start the execution engine thread in tests
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from desk import clock, config
from desk.db import DB
from desk.alerts import Alerts

MINT = "TESTmint1111111111111111111111111111111pump"


def tok(price=0.01, stage="graduated", liq=120000.0, c5=3.0, c1h=20.0, **kw):
    t = {"mint": MINT, "symbol": "TEST", "name": "Synthetic", "stage": stage, "dex": "pumpswap", "pair": "PAIR",
         "url": "https://dexscreener.com/solana/PAIR", "origin": ["synthetic"], "price_usd": price, "mcap": 300000.0,
         "liq_usd": liq, "vol_5m": 4000.0, "vol_1h": 30000.0, "vol_24h": 90000.0, "chg_5m": c5, "chg_1h": c1h, "chg_24h": 40.0,
         "buys_5m": 40, "sells_5m": 30, "buys_1h": 600, "sells_1h": 450, "pair_age_min": 300.0}
    t.update(kw)
    return t


GOOD_HOLDERS = {"available": True, "mint_authority": None, "freeze_authority": None, "top1_pct": 5.0, "top10_pct": 25.0,
                "insider_holders": 0, "total_holders": 900, "rugged": False, "launchpad": "pump_fun", "danger_risks": [],
                "warn_risks": [], "creator": "C", "creator_pct": 0.5, "creator_tokens": 1, "rc_score": 1}


class FakeMD:
    def __init__(self):
        self.toks = {MINT: tok()}
        self.holders = dict(GOOD_HOLDERS)
        self.low = None

    def discover(self, ucfg, extra=()):
        return list(self.toks), {"fake": len(self.toks)}, []

    def lookup(self, mints):
        return {m: dict(self.toks[m]) for m in mints if m in self.toks}

    def holder_check(self, mint, **kw):
        return dict(self.holders)

    def candle_low(self, pair, since_epoch=0):
        return self.low


class Recorder(Alerts):
    def __init__(self):
        super().__init__("")
        self.events = []

    def send(self, event, payload):
        self.events.append((event, payload))


@pytest.fixture
def cfg():
    """Strict profile (the original tuned settings) - used by the rule tests."""
    c = config.load(path=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "configs", "strict.json"), env={})
    c["costs"] = {**(c.get("costs") or {}), "impact_enabled": False}   # rule tests assert exact fills; impact has its own test
    c["risk"]["round_guard"] = {"enabled": False}   # round guard has its own tests (test_r6fix); rule tests assert sizes
    c["tape"] = {"enabled": False}   # no live chain stream in tests; the tape check has its own tests (test_tape)
    return c


@pytest.fixture
def learning_cfg():
    """Active config.json = learning mode (wallet-size mechanics tested on the $100 basis the tests were written for)."""
    c = config.load(env={})
    c["costs"] = {**(c.get("costs") or {}), "impact_enabled": False}
    c["starting_balance_usd"] = 100
    c["call_bot"] = {"trade": True}   # rules-trading mechanics tests; live config is call-bot only (Dec 9)
    c["risk"]["min_trade_usd"] = 5   # the $20 live floor (Dec 9) is for the $500 wallet; $100-basis tests keep $5
    c["risk"]["per_trade_pct_of_equity"] = 5
    c["risk"]["round_guard"] = {"enabled": False}
    c["tape"] = {"enabled": False}
    c["plans"] = {"enabled": False}   # conviction plans have their own tests (test_plans); these assert the old exits
    return c


@pytest.fixture
def desk(cfg, tmp_path):
    from desk.service import Desk
    clock.set_now(datetime.datetime(2026, 12, 7, 18, 0, tzinfo=clock.UTC))  # 12:00 PM Chicago
    d = Desk(cfg, db=DB(url="", sqlite_path=str(tmp_path / "t.sqlite3")), md=FakeMD(), alerts=Recorder())
    yield d
    clock.set_now(None)


def advance(minutes):
    clock.set_now(clock.now() + datetime.timedelta(minutes=minutes))


@pytest.fixture(autouse=True)
def _no_builtin_rollover(monkeypatch):
    """The one-off built-in round-6 -> round-7 rollover is exercised only by its own test."""
    from desk import rounds
    monkeypatch.setattr(rounds, "BUILTIN_ROLLOVERS", {})


@pytest.fixture(autouse=True)
def _no_meme_network(monkeypatch):
    """The meme read (token picture + description) never touches the network in tests."""
    from desk import memeread
    monkeypatch.setattr(memeread, "_get_json", lambda *a, **k: None)
    monkeypatch.setattr(memeread, "_get_image", lambda *a, **k: None)
    memeread._CACHE.clear()


@pytest.fixture(autouse=True)
def _no_final_check(monkeypatch):
    """The Sonnet final check (an extra AI call on each buy) is off in tests that script one answer per ask; it has its
    own end-to-end tests in tests/test_pipeline.py (test_final_check_*)."""
    import desk.aitrader as A
    monkeypatch.setitem(A.DEFAULTS, "final_check", dict(A.DEFAULTS["final_check"], on=False))
