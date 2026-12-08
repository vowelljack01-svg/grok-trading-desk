"""Daily rounds + end-of-day learning (Jack, Dec 8): one round = one trading day (CT); brain changes once at day end."""
import datetime

from conftest import advance
from desk import clock


def test_round_ends_at_midnight_ct_not_at_100_trades(desk):
    r = desk.rounds
    r.mode, r.enabled = "daily", True
    r.state["started_at"] = clock.iso()          # 12:00 PM CT Dec 7
    rnd = r.current()
    assert r.check() is None and r.current() == rnd
    advance(11 * 60 + 59)                          # 11:59 PM CT same day
    assert r.check() is None and r.current() == rnd
    advance(2)                                     # 12:01 AM CT next day
    r.check()
    assert r.current() == rnd + 1


def test_learner_only_learns_at_day_end(desk, monkeypatch):
    lr = desk.learner
    lr.cfg["schedule"] = "day_end"
    calls = []
    monkeypatch.setattr(lr, "check_reverts", lambda trades: calls.append("ran") or [])
    assert lr.maybe_run(force=True) is None and calls == []          # mid-day: no brain changes, even forced
    assert lr.maybe_starvation_check() is None
    lr.maybe_run(force=True, day_end=True)
    assert calls == ["ran"]


def test_day_end_round_runs_the_learner(desk, monkeypatch):
    r = desk.rounds
    r.mode, r.enabled = "daily", True
    desk.learner.cfg["schedule"] = "day_end"
    seen = []
    monkeypatch.setattr(desk.learner, "maybe_run", lambda force=False, day_end=False: seen.append(day_end))
    r.state["started_at"] = clock.iso()
    advance(13 * 60)
    r.check()
    assert seen == [True]
