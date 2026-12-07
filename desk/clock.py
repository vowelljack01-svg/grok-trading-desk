import datetime as dt
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc
_now_override = None  # tests can freeze time


def now():
    return _now_override or dt.datetime.now(UTC)


def set_now(t):
    global _now_override
    _now_override = t


def iso(t=None):
    return (t or now()).astimezone(UTC).isoformat(timespec="seconds")


def parse(s):
    t = dt.datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def minutes_since(s, ref=None):
    return ((ref or now()) - parse(s)).total_seconds() / 60


def local_day(cfg, t=None):
    """Trading day = calendar day in the desk timezone (America/Chicago)."""
    return (t or now()).astimezone(ZoneInfo(cfg.get("timezone", "America/Chicago"))).date().isoformat()


def local_str(s, cfg, fmt="%b %d %I:%M %p"):
    if not s:
        return ""
    t = parse(s) if isinstance(s, str) else s
    z = ZoneInfo(cfg.get("timezone", "America/Chicago"))
    return t.astimezone(z).strftime(fmt) + " " + t.astimezone(z).tzname()
