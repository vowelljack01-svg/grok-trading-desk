"""Multi-chain volume scanner, SHADOW ONLY (Jack, Dec 8 12:28 PM CT: "go where the volume's at... opportunities across all
chains"; example 0xb87f... "Buy and retire" on the Robinhood chain, +763% since its pair opened).

Every `interval_s` it reads DexScreener's cross-chain attention feeds (latest profiles, latest/top boosts), looks up the
non-Solana tokens' pairs per chain, and logs:
  MULTICHAIN_SNAPSHOT  chain ranking by 1h volume + the top movers per chain
  MULTICHAIN_GRADE     each token followed for `follow_h` hours from first sight: max multiple, end multiple, rugged?
The grade is what tells us whether our runner reads (volume burst, buyers leading, pool holding, crowd) carry over to
other chains before any buying there. No trading here; execution on other chains belongs to the separate trading-bot build.
"""
import json, logging, threading, time

from . import data

log = logging.getLogger("desk.multichain")

# PAPER entries on other chains through the trader engine (Jack, Dec 8 12:55 PM CT: "incorporate some of that into paper").
# Tag mc_runner so its dollars stay separate from the Solana desk. First-pass rule, graded daily like everything else.
CHAIN_MAP = {"base": "base", "bsc": "bsc", "ethereum": "eth", "arbitrum": "arb"}
PAPER = {"enabled": True, "size_usd": 10.0, "min_liq": 15000, "min_vol_1h": 20000, "buy_ratio": 1.3, "min_chg_1h": 15.0,
         "max_chg_1h": 500.0, "min_age_h": 0.25, "max_mcap": 5_000_000, "max_open": 5,
         "exits": {"tp": [[30, 0.5]], "sl_pct": 15, "trail_pct": 20, "trail_arm_pct": 20, "max_minutes": 240}}
DEFAULTS = {"enabled": True, "interval_s": 600, "follow_h": 3.0, "max_follow": 400, "top_n": 5, "paper": PAPER,
            "feeds": ["token-profiles/latest/v1", "token-boosts/latest/v1", "token-boosts/top/v1"]}
META_KEY = "multichain_follow"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def best_pair(pairs):
    pairs = [p for p in pairs or [] if p]
    return max(pairs, key=lambda p: _f((p.get("liquidity") or {}).get("usd")) or 0) if pairs else None


def row_of(p, now_ms):
    vol, chg, txns = p.get("volume") or {}, p.get("priceChange") or {}, p.get("txns") or {}
    h1 = txns.get("h1") or {}
    return {"chain": p.get("chainId"), "token": (p.get("baseToken") or {}).get("address"),
            "symbol": (p.get("baseToken") or {}).get("symbol"), "name": (p.get("baseToken") or {}).get("name"),
            "dex": p.get("dexId"), "quote": (p.get("quoteToken") or {}).get("symbol"),
            "px": _f(p.get("priceUsd")), "mcap": _f(p.get("marketCap") or p.get("fdv")),
            "liq": _f((p.get("liquidity") or {}).get("usd")), "vol_1h": _f(vol.get("h1")), "vol_24h": _f(vol.get("h24")),
            "chg_1h": _f(chg.get("h1")), "chg_24h": _f(chg.get("h24")),
            "buys_1h": h1.get("buys"), "sells_1h": h1.get("sells"),
            "age_h": round((now_ms - p["pairCreatedAt"]) / 3.6e6, 2) if p.get("pairCreatedAt") else None}


def rank(rows, top_n=5):
    by = {}
    for r in rows:
        c = by.setdefault(r["chain"], {"chain": r["chain"], "tokens": 0, "vol_1h": 0.0, "top": []})
        c["tokens"] += 1
        c["vol_1h"] += r.get("vol_1h") or 0
        c["top"].append(r)
    out = sorted(by.values(), key=lambda c: -c["vol_1h"])
    for c in out:
        c["vol_1h"] = round(c["vol_1h"])
        c["top"] = [{k: r.get(k) for k in ("symbol", "token", "mcap", "liq", "vol_1h", "chg_1h", "age_h", "buys_1h", "sells_1h")}
                    for r in sorted(c["top"], key=lambda r: -(r.get("vol_1h") or 0))[:top_n]]
    return out


def update_follow(follow, rows, now, cfg):
    """Track each token from first sight; returns the grades that completed."""
    done = []
    seen = {}
    for r in rows:
        if r.get("token") and r.get("px"):
            seen[(r["chain"], r["token"])] = r
    for key, r in seen.items():
        k = "|".join(key)
        f = follow.get(k)
        if f is None:
            if len(follow) < cfg["max_follow"]:
                follow[k] = {"chain": r["chain"], "token": r["token"], "symbol": r["symbol"], "t0": now, "px0": r["px"],
                             "max_px": r["px"], "last_px": r["px"], "first": {x: r.get(x) for x in
                             ("mcap", "liq", "vol_1h", "chg_1h", "age_h", "buys_1h", "sells_1h")}}
        else:
            f["max_px"] = max(f["max_px"], r["px"])
            f["last_px"] = r["px"]
            f["last_liq"] = r.get("liq")
    for k in [k for k, f in follow.items() if now - f["t0"] >= cfg["follow_h"] * 3600]:
        f = follow.pop(k)
        done.append({**{x: f[x] for x in ("chain", "token", "symbol", "first")},
                     "max_x": round(f["max_px"] / f["px0"], 3), "end_x": round(f["last_px"] / f["px0"], 3),
                     "rugged": (f["last_px"] / f["px0"]) < 0.1})
    return done


def paper_pick(r, cfg):
    """None if the row passes the mc_runner rule, else the reason it doesn't."""
    if r.get("chain") not in CHAIN_MAP:
        return "chain not tradeable"
    checks = (((r.get("liq") or 0) >= cfg["min_liq"], "pool"), ((r.get("vol_1h") or 0) >= cfg["min_vol_1h"], "volume"),
              ((r.get("buys_1h") or 0) >= cfg["buy_ratio"] * max(r.get("sells_1h") or 0, 1), "buyers lead"),
              (cfg["min_chg_1h"] <= (r.get("chg_1h") or -1e9) <= cfg["max_chg_1h"], "1h move"),
              ((r.get("age_h") or 0) >= cfg["min_age_h"], "age"), ((r.get("mcap") or 0) <= cfg["max_mcap"], "mcap"))
    bad = [n for ok, n in checks if not ok]
    return ", ".join(bad) if bad else None


class MultiChain:
    def __init__(self, desk, cfg=None):
        self.desk = desk
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.follow = {}
        self.last = None

    def fetch(self):
        toks = {}
        for path in self.cfg["feeds"]:
            try:
                for x in data.get_json(f"{data.DEX}/{path}", ttl=120) or []:
                    if x.get("chainId") and x.get("chainId") != "solana" and x.get("tokenAddress"):
                        toks.setdefault(x["chainId"], set()).add(x["tokenAddress"])
            except Exception as e:
                log.warning("multichain feed %s: %s", path, str(e)[:80])
        # keep following tokens we already track even after they drop off the feeds
        for f in self.follow.values():
            toks.setdefault(f["chain"], set()).add(f["token"])
        rows, now_ms = [], time.time() * 1000
        for chain, addrs in toks.items():
            addrs = sorted(addrs)
            for i in range(0, len(addrs), 30):
                try:
                    pairs = data.get_json(f"{data.DEX}/tokens/v1/{chain}/" + ",".join(addrs[i:i + 30]), ttl=120) or []
                except Exception as e:
                    log.warning("multichain lookup %s: %s", chain, str(e)[:80])
                    continue
                by = {}
                for p in pairs:
                    by.setdefault((p.get("baseToken") or {}).get("address"), []).append(p)
                for a, ps in by.items():
                    bp = best_pair(ps)
                    if bp:
                        rows.append(row_of(bp, now_ms))
        return rows

    def cycle(self, now=None):
        now = now or time.time()
        rows = self.fetch()
        ranking = rank(rows, self.cfg["top_n"])
        self.last = {"at": now, "chains": ranking}
        log.info("MULTICHAIN_SNAPSHOT %s", json.dumps({"chains": ranking}, default=str))
        for g in update_follow(self.follow, rows, now, self.cfg):
            log.info("MULTICHAIN_GRADE %s", json.dumps(g, default=str))
        try:
            from . import copycat
            copycat.observe({r["token"]: {"symbol": r.get("symbol"), "name": r.get("name"), "mcap": r.get("mcap"),
                                          "pair_age_min": (r.get("age_h") or 0) * 60} for r in rows if r.get("token")}, now=now)
        except Exception:
            pass
        try:
            self.paper_trade(rows)
        except Exception:
            log.exception("multichain paper trade failed")
        try:
            self.desk.db.set_meta(META_KEY, self.follow)
        except Exception:
            pass

    def paper_trade(self, rows, api=None):
        pc = {**PAPER, **(self.cfg.get("paper") or {})}
        if not pc["enabled"]:
            return []
        if api is None:
            try:
                from trader import api
            except Exception:
                return []
        st = api.status()
        if not st or st.get("ok") is False:
            return []
        held = {(p["chain"], (p["token"] or "").lower()) for p in st.get("positions") or []}
        open_n = sum(1 for p in st.get("positions") or [] if p.get("source") == "brain:mc_runner")
        out = []
        from . import copycat
        for r in sorted(rows, key=lambda r: -(r.get("vol_1h") or 0)):
            if open_n >= pc["max_open"]:
                break
            if paper_pick(r, pc):
                continue
            chain = CHAIN_MAP[r["chain"]]
            if (chain, (r["token"] or "").lower()) in held:
                continue
            cc = copycat.check(r["token"], {"symbol": r.get("symbol"), "name": r.get("name"), "mcap": r.get("mcap"),
                                            "pair_age_min": (r.get("age_h") or 0) * 60})
            if cc:
                log.info("MULTICHAIN_SKIP %s %s: %s", r["chain"], r.get("symbol"), cc)
                continue
            res = api.submit({"side": "buy", "chain": chain, "token": r["token"], "size_usd": pc["size_usd"], "kind": "market",
                              "exits": pc["exits"], "symbol": (r.get("symbol") or "").strip(), "source": "brain:mc_runner",
                              "tag": "mc_runner"})
            log.info("MULTICHAIN_BUY %s", json.dumps({"row": r, "result": res}, default=str))
            if res and res.get("ok"):
                open_n += 1
                out.append(r["token"])
        return out

    def _loop(self):
        try:
            self.follow = self.desk.db.get_meta(META_KEY) or {}
        except Exception:
            self.follow = {}
        while not self.desk.stop_event.is_set():
            if getattr(self.desk, "is_leader", False):
                try:
                    self.cycle()
                except Exception:
                    log.exception("multichain cycle failed")
            self.desk.stop_event.wait(self.cfg["interval_s"])

    def start(self):
        if self.cfg["enabled"]:
            threading.Thread(target=self._loop, name="multichain", daemon=True).start()
