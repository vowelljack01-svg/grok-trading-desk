"""Copycat filter (Jack, Dec 8 12:08 PM CT: "you just bought STC when there's already a coin called Shitcoin. You don't buy copies. Day one stuff.").

Every scan feeds the registry with the coins it saw. A candidate is a copycat when its name or ticker copies a coin that is
$100k+ and older (the original runner). Size vs the copy does not matter (Grok, Dec 8 18:14Z: the second STC was
$215k vs Shitcoin $255k; a copy is most dangerous once it has caught up): same name/ticker, the original's name inside its name ("Baby Shitcoin",
"Shitcoin 2.0"), or a short ticker that abbreviates the original's name (STC -> SHiTCoin).
"""
import re
import threading
import time

DEFAULTS = {"enabled": True, "min_orig_mcap": 100_000, "min_ratio": 0.0, "min_older_min": 30,
            "keep_hours": 6, "max_entries": 5000, "min_contain_len": 4}
_lock = threading.Lock()
_reg = {}   # mint -> {"sym", "name", "mcap", "born", "seen", "label"}


def _key(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _born(tok, now):
    age = tok.get("pair_age_min")
    return now - age * 60 if age is not None else now


def observe(toks, now=None, cfg=None):
    c = {**DEFAULTS, **(cfg or {})}
    now = now or time.time()
    with _lock:
        for mint, t in (toks or {}).items():
            if not t:
                continue
            r = _reg.get(mint)
            mc = t.get("mcap") or 0
            if r is None:
                _reg[mint] = {"sym": _key(t.get("symbol")), "name": _key(t.get("name")), "mcap": mc,
                              "born": _born(t, now), "seen": now, "label": t.get("name") or t.get("symbol") or mint[:6]}
            else:
                r["mcap"] = max(r["mcap"], mc)
                r["seen"] = now
        if True:
            cut = now - c["keep_hours"] * 3600
            for m in [m for m, r in _reg.items() if r["seen"] < cut]:
                del _reg[m]
            if len(_reg) > c["max_entries"]:
                for m, _ in sorted(_reg.items(), key=lambda kv: kv[1]["mcap"])[:len(_reg) - c["max_entries"]]:
                    del _reg[m]


def _abbrev(short, long_):
    """STC abbreviates SHITCOIN: 3-5 chars, same first letter, letters appear in order, name not much longer."""
    if not (3 <= len(short) <= 5) or len(long_) <= len(short) or len(long_) > 14 or short[0] != long_[0]:
        return False
    it = iter(long_)
    return all(ch in it for ch in short)


def match(cand_sym, cand_name, orig_sym, orig_name, min_len=4):
    cs, cn = _key(cand_sym), _key(cand_name)
    for ok in {orig_sym, orig_name} - {""}:
        if len(ok) < 3:
            continue
        if ok in (cs, cn):
            return "same name"
        if len(ok) >= min_len and (ok in cn or ok in cs):
            return "uses its name"
    if orig_name and _abbrev(cs, orig_name):
        return "ticker abbreviates its name"
    return None


def check(mint, tok, now=None, cfg=None):
    """Returns a reason string if `tok` copies a bigger, older coin we have seen, else None."""
    c = {**DEFAULTS, **(cfg or {})}
    if not c["enabled"] or not tok:
        return None
    now = now or time.time()
    mc = tok.get("mcap") or 0
    born = _born(tok, now)
    with _lock:
        items = list(_reg.items())
    best = None
    for m, r in items:
        if m == mint or r["mcap"] < c["min_orig_mcap"] or r["mcap"] < c["min_ratio"] * max(mc, 1):
            continue
        if born - r["born"] < c["min_older_min"] * 60:
            continue
        why = match(tok.get("symbol"), tok.get("name"), r["sym"], r["name"], c["min_contain_len"])
        if why and (best is None or r["mcap"] > best[1]["mcap"]):
            best = (why, r)
    if best:
        return f"copycat of {best[1]['label']} (${best[1]['mcap']/1000:.0f}k, older): {best[0]}"
    return None


def reset():
    with _lock:
        _reg.clear()
