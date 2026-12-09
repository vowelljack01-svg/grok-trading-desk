import threading
from desk.r5 import spike_half


class Book:
    def __init__(self, t):
        self.lock = threading.RLock()
        self.open = {t["id"]: t}


class Ex:
    def __init__(self):
        self.calls = []

    def partial(self, t, px, frac, why):
        self.calls.append((px, frac))
        t["partial_taken"] = True


class Desk:
    def __init__(self, t, cfg):
        self.book, self.executor, self.cfg = Book(t), Ex(), cfg


def test_spike_half_once_at_plus20():
    t = {"id": "a", "entry_ref": 1.0}
    d = Desk(t, {"spike_half": {"pct": 20, "frac": 0.5}})
    assert not spike_half(d, t, 1.15)
    assert spike_half(d, t, 1.21)
    assert not spike_half(d, t, 1.5)          # only once
    assert d.executor.calls == [(1.21, 0.5)]


def test_spike_half_off_and_scalps_skip():
    t = {"id": "a", "entry_ref": 1.0}
    assert not spike_half(Desk(t, {}), t, 2.0)
    t2 = {"id": "b", "entry_ref": 1.0, "partial_frac": 1.0}
    assert not spike_half(Desk(t2, {"spike_half": {"pct": 20}}), t2, 2.0)
