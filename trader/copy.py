"""Track and copy any Hyperliquid perps wallet (phase 3), PAPER ONLY.

Every poll reads each watched wallet's public positions (main dex + builder dexes it trades) and diffs them with the
last read: OPEN / ADD / CUT / CLOSE / FLIP events. Events are logged (TRADER_COPY ...) and sent to the chat; when a
wallet has copy on, the engine mirrors it on paper with our own fixed margin per position, same direction, the
leader's leverage (capped by `max_lev`), and closes/cuts in proportion when the leader does.
"""
import logging

from .net import NetError

log = logging.getLogger("trader.copy")


class Copier:
    def __init__(self, engine, hl, poll_s=30.0):
        self.e = engine
        self.hl = hl
        self.poll_s = float(poll_s)
        self._last_poll = 0.0
        engine.state.setdefault("watch", {})

    @property
    def wallets(self):
        return self.e.state.setdefault("watch", {})

    def watch(self, addr, label="", copy_usd=0.0, max_lev=10.0):
        addr = addr.strip()
        if not (addr.startswith("0x") and len(addr) == 42):
            return {"ok": False, "error": "need a 0x… Hyperliquid wallet address"}
        w = self.wallets.setdefault(addr.lower(), {"label": label or addr[:6] + "…" + addr[-4:], "pos": None, "events": 0})
        w["copy_usd"] = float(copy_usd or 0)
        w["max_lev"] = float(max_lev or 10)
        self.e._save()
        return {"ok": True, "wallet": addr.lower(), "copy_usd": w["copy_usd"]}

    def unwatch(self, addr):
        n = self.wallets.pop(addr.strip().lower(), None)
        self.e._save()
        return n is not None

    def _read(self, addr, w):
        dexes = {""} | {self.hl.dex_of(c) for c in (w.get("pos") or {})}
        if len(self.wallets) <= 5:   # few wallets: also scan every builder dex (stocks) each poll
            dexes |= set(self.hl.dexes())
        out = {}
        for d in sorted(dexes):
            out.update(self.hl.user_positions(addr, d))
        return out

    @staticmethod
    def diff(old, new):
        ev = []
        for c, p in new.items():
            o = old.get(c)
            if o is None:
                ev.append(("OPEN", c, p, 1.0))
            elif (o["szi"] > 0) != (p["szi"] > 0):
                ev.append(("FLIP", c, p, 1.0))
            elif abs(p["szi"]) > abs(o["szi"]) * 1.02:
                ev.append(("ADD", c, p, abs(p["szi"]) / abs(o["szi"]) - 1))
            elif abs(p["szi"]) < abs(o["szi"]) * 0.98:
                ev.append(("CUT", c, p, 1 - abs(p["szi"]) / abs(o["szi"])))
        for c, o in old.items():
            if c not in new:
                ev.append(("CLOSE", c, o, 1.0))
        return ev

    def poll(self, now):
        if not self.wallets or now - self._last_poll < self.poll_s:
            return []
        self._last_poll = now
        events = []
        for addr, w in list(self.wallets.items()):
            try:
                new = self._read(addr, w)
            except NetError as e:
                log.warning("copy: %s read failed: %s", w["label"], e)
                continue
            old = w.get("pos")
            w["pos"] = new
            if old is None:      # first read = baseline: never copy positions opened before we started watching
                continue
            for kind, coin, p, frac in self.diff(old, new):
                w["events"] += 1
                side = "long" if p["szi"] > 0 else "short"
                msg = f"COPY {w['label']} {kind} {coin} {side} {abs(p['szi']):g} @ {p['entry']:.6g} ({p['lev']:g}x)"
                log.info("TRADER_%s", msg)
                self.e._say(msg)
                events.append((addr, kind, coin, p, frac))
                if w.get("copy_usd"):
                    self._mirror(w, kind, coin, p, frac)
        self.e._save()
        return events

    def _mirror(self, w, kind, coin, p, frac):
        mine = self.e.perps.book.get(coin) if self.e.perps else None
        sub = self.e.submit
        if kind in ("CLOSE", "FLIP") and mine:
            sub({"side": "sell", "chain": "hl", "token": coin, "reduce": True, "source": "copy", "tag": w["label"]})
        if kind == "CUT" and mine:
            sub({"side": "sell", "chain": "hl", "token": coin, "reduce": True, "pct": 100 * frac, "source": "copy", "tag": w["label"]})
        if kind in ("OPEN", "FLIP") or (kind == "ADD" and mine):
            usd = w["copy_usd"] if kind != "ADD" else min(w["copy_usd"] * frac, w["copy_usd"])
            sub({"side": "buy" if p["szi"] > 0 else "sell", "chain": "hl", "token": coin, "size_usd": usd,
                 "lev": min(p["lev"], w["max_lev"]), "source": "copy", "tag": w["label"]})
