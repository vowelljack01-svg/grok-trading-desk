"""Telegram live feed for the PAPER desk.

Env: TELEGRAM_BOT_TOKEN (secret, never logged) and TELEGRAM_CHAT_ID (the owner's chat; the only chat we answer).

What it does (only on the instance holding the Postgres leader lock, i.e. when desk.is_leader):
- instant BUY / SELL messages (detected by polling the trades table, so no hooks inside the trading code)
- a short digest every minute (TELEGRAM_DIGEST_SECONDS, default 60)
- alerts when a data source / the DB / scanning goes bad, and when it recovers
- a startup message
- commands by long-polling getUpdates: /status /positions /trades /pause /resume /help
  (/pause blocks NEW entries only via meta key `entries_paused`; exits keep running)

Every Telegram failure is caught and logged; nothing here can raise into the trading loops.
"""
import collections, datetime, itertools, html, json, logging, os, queue, re, threading, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

from . import clock, data, progress
from .plans import LABEL as PLAN_LABEL

# health alert debounce (seconds)
HEALTH_CONFIRM_S = 180     # a problem must persist this long before Telegram gets an alert
HEALTH_CLEAR_S = 300       # ...and stay clear this long before a single 'recovered' message
HEALTH_REALERT_S = 1800    # at most one repeat alert per problem per 30 min
HEALTH_SRC_CONFIRM_S = 1800   # Dec 9 (Jack: confusing): a data-source hiccup must last 30 min before Telegram hears about it


def _source_name(err):
    e = (err or "").lower()
    if e.startswith("dex") or "dexscreener" in e:
        return "DexScreener"
    if e.startswith("gecko"):
        return "GeckoTerminal"
    if "rugcheck" in e:
        return "RugCheck"
    return (err or "?").split(":")[0][:40]

log = logging.getLogger("desk.telegram")

PAUSE_KEY = "entries_paused"
OFFSET_KEY = "telegram_update_offset"
DAILY_KEY = "telegram_daily_scorecard_day"
DAILY_SCORECARD_HOUR = 20
CA_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
AI_UPDATES_KEY = "telegram_ai_update_last"
AI_UPDATES_URL = "https://raw.githubusercontent.com/vowelljack01-svg/grok-trading-desk/ai-updates/updates.jsonl"
MIN_SEND_GAP_S = 1.05
MAX_LEN = 4000


# ------------------------------------------------------------------ formatting helpers
def esc(x):
    return html.escape(str(x if x is not None else ""), quote=False)


def money(x, sign=False):
    """1234.5 -> '1,234.50'; with sign=True -> '+$1,234.50' / '-$3.20' (includes the $)."""
    if x is None:
        return "?"
    if sign:
        return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"
    return f"{x:,.2f}"


def usd(x):
    """Always shows a leading $ (negative: -$1.00)."""
    if x is None:
        return "?"
    return f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def px(x):
    if x is None:
        return "?"
    x = float(x)
    if x == 0:
        return "0"
    return f"{x:.6g}" if x >= 1e-4 else f"{x:.4g}"


def pct(x, sign=True):
    if x is None:
        return "?"
    return f"{x:+.1f}%" if sign else f"{x:.1f}%"


def stage_label(stage):
    return {"graduated": "graduated", "bonding_curve": "bonding curve"}.get(stage or "", stage or "?")


def coin_link(symbol, url=None, mint=None):
    u = url or (f"https://dexscreener.com/solana/{mint}" if mint else None)
    name = esc((symbol or "?").strip() or "?")
    return f'<a href="{html.escape(u, quote=True)}">{name}</a>' if u else name


def mcap_str(x):
    """52100 -> '$52.1K', 1234567 -> '$1.23M'."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "?"
    if x <= 0:
        return "?"
    if x >= 1e9:
        return f"${x / 1e9:.2f}B"
    if x >= 1e6:
        return f"${x / 1e6:.2f}M"
    if x >= 1e3:
        return f"${x / 1e3:.1f}K"
    return f"${x:.0f}"


def chart_urls(mint, url=None, chain="solana"):
    """Tappable pages for a coin (Jack, Dec 10: "click it and go to DexScreener"). Built from the mint, so they work even
    when the stored url points at GeckoTerminal."""
    if not mint:
        return [("📈 Chart", url)] if url else []
    m = urllib.parse.quote(str(mint), safe="")
    out = [("📈 Chart", f"https://dexscreener.com/{chain}/{m}")]
    if chain == "solana":
        out += [("GMGN", f"https://gmgn.ai/sol/token/{m}"), ("RugCheck", f"https://rugcheck.xyz/tokens/{m}")]
    return out


def links_line(mint, url=None):
    return " · ".join(f'<a href="{html.escape(u, quote=True)}">{esc(n)}</a>' for n, u in chart_urls(mint, url))


def _mcap_at(mcap0, entry_px, px_now):
    """Market cap now, scaled from the mcap at the buy by the price move (same supply)."""
    try:
        if mcap0 and entry_px and px_now:
            return float(mcap0) * float(px_now) / float(entry_px)
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return None


def _sym(s):
    s = (s or "?").strip() or "?"
    return esc(s if s.startswith("$") else "$" + s)


def _short_why(reason, n=110):
    r = str(reason or "")
    for p in ("AI sell: ", "AI trim: "):
        if r.startswith(p):
            r = r[len(p):]
    return esc(r[:n])


def ai_buy_text(p):
    """AI trader buy, phone friendly: coin, size, market cap, plan, why, chart links."""
    plan = ({"flip": "Quick flip"}.get(p.get("plan")) or PLAN_LABEL.get(p.get("plan"), p.get("plan"))) if p.get("plan") else None
    lines = [f"🤖 🟢 <b>BOUGHT {_sym(p.get('symbol'))}</b> · {usd(p.get('size_usd'))}",
             f"Market cap <b>{mcap_str(p.get('mcap0'))}</b>" + (f" · {esc(plan)}" if plan else "")]
    if p.get("value") is not None:
        try:
            lines[1] += f" · AI score <b>{float(p['value']):.0f}</b>/100"
        except (TypeError, ValueError):
            pass
    if ((p.get("src") or {}).get("lane")) == "fresh":
        lines[1] += " · fresh coin"
    if p.get("why"):
        lines.append(f"Why: {_short_why(p.get('why'), 140)}")
    if p.get("exit_plan"):
        lines.append(f"Exit plan: {esc(str(p['exit_plan'])[:120])}")
    lk = links_line(p.get("mint"), p.get("url"))
    if lk:
        lines.append(lk)
    return "\n".join(lines)


def ai_trim_text(p, frac, proceeds, reason):
    part = "HALF" if abs(frac - 0.5) < 0.01 else f"{int(round(frac * 100))}%"
    mc_now = _mcap_at(p.get("mcap0"), p.get("entry_px"), p.get("last_px"))
    move = ((float(p["last_px"]) / float(p["entry_px"]) - 1) * 100) if p.get("last_px") and p.get("entry_px") else None
    lines = [f"🤖 ✂️ <b>SOLD {part} {_sym(p.get('symbol'))}</b> · {usd(proceeds)} banked",
             f"Market cap {mcap_str(p.get('mcap0'))} → <b>{mcap_str(mc_now)}</b>" + (f" ({pct(move)})" if move is not None else "")
             + " · still holding the rest"]
    if reason:
        lines.append(f"Why: {_short_why(reason)}")
    lk = links_line(p.get("mint"), p.get("url"))
    if lk:
        lines.append(lk)
    return "\n".join(lines)


def ai_sell_text(row, p=None, exit_px=None, equity=None):
    p = p or {}
    pnl = float(row.get("pnl_usd") or 0)
    mc0 = row.get("mcap0") or p.get("mcap0")
    mc1 = _mcap_at(mc0, p.get("entry_px") or row.get("entry_px"), exit_px or row.get("exit_px"))
    lines = [f"🤖 {'✅' if pnl > 0 else '🔻'} <b>SOLD {_sym(row.get('symbol'))}</b> <b>{money(pnl, True)}</b> ({pct(row.get('pnl_pct'))})",
             f"Market cap {mcap_str(mc0)} → <b>{mcap_str(mc1)}</b> · held {dur(row.get('held_min'))}"
             + (f" · {usd(row.get('size_usd'))} in" if row.get("size_usd") else "")]
    if row.get("exit_reason"):
        lines.append(f"Why: {_short_why(row.get('exit_reason'))}")
    if equity is not None:
        lines.append(f"AI wallet {usd(equity)}")
    lk = links_line(row.get("mint") or p.get("mint"), p.get("url"))
    if lk:
        lines.append(lk)
    return "\n".join(lines)


def dur(minutes):
    if minutes is None:
        return "?"
    if minutes < 1:
        return f"{minutes * 60:.0f}s"
    if minutes < 90:
        return f"{minutes:.0f}m"
    return f"{minutes / 60:.1f}h"


def exit_label(reason):
    r = (reason or "").lower()
    for key, label in (("profit lock", "profit lock"), ("trailing", "trailing stop"), ("time stop", "time stop"), ("liquidity", "liquidity collapsed"),
                       ("no price", "no price data")):
        if key in r:
            return label
    if "stop" in r:
        return "stop loss"
    return reason or "closed"


def _loads(v, default):
    if isinstance(v, (dict, list)):
        return v
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default


def reason_bucket(reason):
    """Group similar rejection reasons by the words before the first number:
    'volume $606/1h < $1.0k' -> 'volume'; 'not moving (1h -8%)' -> 'not moving'; 'buy/sell ratio 0.16 out of range' -> 'buy/sell ratio ... out of range'."""
    r = reason or ""
    m = re.search(r"\d", r)
    if not m:
        return r.strip() or "?"
    head = r[:m.start()].rstrip(" (+-$,:/")
    tail = r[m.start():]
    m2 = re.search(r"[a-zA-Z][a-zA-Z /'-]*$", tail)
    rest = m2.group(0).strip() if m2 else ""
    rest = re.sub(r"^(?:[kKmMxX]\b|%|/\d*[mhd]\b|\d*[mhd]\b)\s*", "", rest).strip()
    out = head + (" ... " + rest if rest and rest != head else "")
    return out.strip() or r.strip()


# ------------------------------------------------------------------ HTTP client

class TelegramAPI:
    def __init__(self, token):
        self._token = token

    def call(self, method, params=None, timeout=20):
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        body = json.dumps(params or {}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                return json.load(e)
            except Exception:
                return {"ok": False, "error_code": e.code, "description": str(e.reason)}
        except Exception as e:  # network errors: never include the URL (it carries the token)
            return {"ok": False, "description": f"{type(e).__name__}: {str(e).replace(self._token, '***')[:150]}"}


    def upload_photo(self, chat_id, png, caption=None, timeout=30):
        """sendPhoto with the PNG bytes as multipart/form-data (the chart picture)."""
        url = f"https://api.telegram.org/bot{self._token}/sendPhoto"
        bnd = "deskchart" + str(int(time.time() * 1000))
        parts = [("chat_id", str(chat_id))]
        if caption:
            parts += [("caption", caption), ("parse_mode", "HTML")]
        body = b"".join(f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in parts)
        body += (f'--{bnd}\r\nContent-Disposition: form-data; name="photo"; filename="chart.png"\r\n'
                 f'Content-Type: image/png\r\n\r\n').encode() + png + f"\r\n--{bnd}--\r\n".encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={bnd}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                return json.load(e)
            except Exception:
                return {"ok": False, "error_code": e.code, "description": str(e.reason)}
        except Exception as e:
            return {"ok": False, "description": f"{type(e).__name__}: {str(e).replace(self._token, '***')[:150]}"}


# ------------------------------------------------------------------ feed
class TelegramFeed:
    def __init__(self, desk, token, chat_id, api=None, digest_s=None):
        self.desk = desk
        self.chat_id = str(chat_id)
        self.api = api or TelegramAPI(token)
        # simple feed (Dec 8): one short card an hour by default (config telegram.digest_seconds wins over the env)
        self.digest_s = float(digest_s or ((desk.cfg.get("telegram") or {}).get("digest_seconds"))
                              or os.environ.get("TELEGRAM_DIGEST_SECONDS", 3600))
        self.out = queue.PriorityQueue()
        self._seq = itertools.count()
        self.started = False
        self._threads = []
        # trade tracking
        self.seen_open, self.seen_closed = set(), set()
        self._baseline_done = False
        # health
        self.health_bad = {}          # key -> message
        self.health_state = {}        # key -> debounce state for Telegram alerts
        self.last_src_errors = dict(data.STATS.get("errors", {}))
        self.last_cycle = None
        self.last_cycle_at = time.time()
        self.sent = self.failed = 0
        self.update_offset = None
        self.install_pause_hook()

    # ------------------------------------------------------------ pause (new entries only)
    def install_pause_hook(self):
        book = self.desk.book
        if getattr(book, "_telegram_pause_hook", False):
            return
        orig = book.lock_state

        def lock_state():
            locked, why = orig()
            if locked:
                return locked, why
            try:
                p = book.db.get_meta(PAUSE_KEY)
            except Exception:
                p = None
            if p:
                return True, "paused from Telegram (/pause): no new entries, exits still run"
            return False, None

        book.lock_state = lock_state
        book._telegram_pause_hook = True

    def paused(self):
        try:
            return bool(self.desk.db.get_meta(PAUSE_KEY))
        except Exception:
            return False

    # ------------------------------------------------------------ lifecycle
    def start(self):
        if self.started:
            return
        self.started = True
        for target, name in ((self._sender_loop, "tg-sender"), (self._watch_loop, "tg-watch"), (self._poll_loop, "tg-commands"),
                             (self._ai_updates_loop, "tg-ai-updates")):
            t = threading.Thread(target=self._guard(target, name), name=name, daemon=True)
            t.start()
            self._threads.append(t)
        log.info("telegram feed armed (waits for the leader lock before sending)")

    def _guard(self, fn, name):
        def run():
            while not self.desk.stop_event.is_set():
                try:
                    fn()
                    return
                except Exception:
                    log.exception("telegram %s crashed; restarting in 10s", name)
                    self.desk.stop_event.wait(10)
        return run

    # ------------------------------------------------------------ Claude+Grok updates (Jack, Dec 8 12:08 PM CT: "every ~15 min")
    def _fetch_ai_updates(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "desk", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
        out = []
        for line in body.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("id") and d.get("text"):
                out.append(d)
        return out

    def ai_updates_new(self, items, last_id):
        """Lines after last_id. Unknown/none -> only the newest line (never replay the backlog)."""
        if not items:
            return []
        ids = [str(d["id"]) for d in items]
        if last_id is not None and str(last_id) in ids:
            return items[ids.index(str(last_id)) + 1:]
        return items[-1:]

    def _ai_updates_loop(self):
        tc = self.desk.cfg.get("telegram") or {}
        url = tc.get("ai_updates_url", AI_UPDATES_URL)
        every = float(tc.get("ai_updates_poll_s", 120))
        if not url:
            return
        while not self.desk.stop_event.is_set():
            if self._active():
                try:
                    items = self._fetch_ai_updates(url)
                    last = self.desk.db.get_meta(AI_UPDATES_KEY)
                    new = self.ai_updates_new(items, last)
                    for d in new[-3:]:
                        self.send("🧠 <b>Claude + Grok</b>\n" + esc(d["text"])[:3500])
                    if new:
                        self.desk.db.set_meta(AI_UPDATES_KEY, str(new[-1]["id"]))
                except Exception as e:
                    log.warning("ai updates fetch failed: %s", str(e)[:120])
            self.desk.stop_event.wait(every)

    def _active(self):
        return bool(self.desk.is_leader) and not self.desk.stop_event.is_set()

    def send(self, text, priority=False):
        self.out.put((0 if priority else 1, next(self._seq), text))

    def send_card(self, text, priority=False):
        """The simple card with the chart picture on top (Jack, Dec 8 9:19 AM CT). Falls back to text only."""
        png = None
        try:
            from . import chart
            png = chart.from_desk(self.desk)
        except Exception:
            log.exception("chart render failed")
        if png is None or not hasattr(self.api, "upload_photo"):
            return self.send(text, priority)
        self.out.put((0 if priority else 1, next(self._seq), ("photo", png, text)))

    # ------------------------------------------------------------ sender (rate limited ~1 msg/s)
    def _sender_loop(self):
        last = 0.0
        while not self.desk.stop_event.is_set():
            try:
                _, _, text = self.out.get(timeout=1)
            except queue.Empty:
                continue
            wait = MIN_SEND_GAP_S - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            if isinstance(text, tuple):   # ("photo", png, caption)
                self._send_photo(text[1], text[2])
                last = time.monotonic()
                continue
            for chunk in self._chunks(text):
                self._send_one(chunk)
                last = time.monotonic()

    @staticmethod
    def _chunks(text):
        if len(text) <= MAX_LEN:
            return [text]
        out, cur = [], ""
        for line in text.split("\n"):
            if len(cur) + len(line) + 1 > MAX_LEN:
                out.append(cur)
                cur = ""
            cur += line + "\n"
        if cur.strip():
            out.append(cur)
        return out

    def _send_photo(self, png, caption):
        cap = caption if caption and len(caption) <= 1024 else None
        r = self.api.upload_photo(self.chat_id, png, caption=cap)
        if r.get("ok"):
            self.sent += 1
            if caption and cap is None:
                for chunk in self._chunks(caption):
                    self._send_one(chunk)
            return True
        log.warning("telegram sendPhoto failed (%s): %s", r.get("error_code"), str(r.get("description"))[:150])
        for chunk in self._chunks(caption or ""):
            if chunk.strip():
                self._send_one(chunk)
        return False

    def _send_one(self, text):
        for attempt in range(3):
            r = self.api.call("sendMessage", {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                                              "link_preview_options": {"is_disabled": True}}, timeout=15)
            if r.get("ok"):
                self.sent += 1
                return True
            retry = (r.get("parameters") or {}).get("retry_after")
            log.warning("telegram sendMessage failed (%s): %s", r.get("error_code"), str(r.get("description"))[:150])
            if retry:
                time.sleep(min(float(retry), 30))
            elif r.get("error_code") == 400:
                break
            else:
                time.sleep(2)
        self.failed += 1
        return False

    # ------------------------------------------------------------ watcher: startup, trades, digest, health
    def _watch_loop(self):
        while not self.desk.stop_event.is_set() and not self.desk.is_leader:
            self.desk.stop_event.wait(2)
        if self.desk.stop_event.is_set():
            return
        self._baseline()
        log.info("telegram feed up: %s", self.startup_text().replace("\n", " | ")[:300])   # no Telegram post: every deploy restarts
        next_digest = time.time() + self.digest_s
        last_health = 0.0
        while not self.desk.stop_event.is_set():
            if not self.desk.is_leader:
                self.desk.stop_event.wait(2)
                continue
            try:
                self._check_trades()
            except Exception:
                log.exception("telegram trade check failed")
            if time.time() - last_health >= 20:
                last_health = time.time()
                try:
                    self._check_health()
                except Exception:
                    log.exception("telegram health check failed")
            if time.time() >= next_digest:
                next_digest = time.time() + self.digest_s
                try:
                    self.send(self.digest_text())
                except Exception:
                    log.exception("telegram digest failed")
            try:
                self._check_daily_scorecard()
            except Exception:
                log.exception("telegram daily scorecard failed")
            self.desk.stop_event.wait(2)

    def _check_daily_scorecard(self):
        """Daily scorecard at 8:00 PM Chicago (once per Chicago day; sent late if the desk was down at 8)."""
        tz = ZoneInfo(self.desk.cfg.get("timezone", "America/Chicago"))
        now = clock.now().astimezone(tz)
        if now.hour < DAILY_SCORECARD_HOUR:
            return
        day = now.date().isoformat()
        if self.desk.db.get_meta(DAILY_KEY) == day:
            return
        self.desk.db.set_meta(DAILY_KEY, day)
        from . import simple
        self.send(simple.board_card(self.desk, title=f"🌙 <b>Day end</b> · {now.strftime('%b %d')} · paper"), priority=True)

    def cmd_progress(self):
        return progress.scorecard_text(progress.build_progress(self.desk))

    def _all_trades(self):
        return self.desk.db.trades("1=1", order="opened_at DESC", limit=500)

    def _baseline(self):
        for t in self._all_trades():
            self.seen_open.add(t["id"])
            if t["status"] == "closed":
                self.seen_closed.add(t["id"])
        self._baseline_done = True

    def _check_trades(self):
        rows = sorted(self._all_trades(), key=lambda t: t["opened_at"] or "")
        for t in rows:
            if t["id"] not in self.seen_open:
                self.seen_open.add(t["id"])
                self.send(self.buy_text(t), priority=True)
        for t in sorted(rows, key=lambda t: t.get("closed_at") or ""):
            if t["status"] == "closed" and t["id"] not in self.seen_closed:
                self.seen_closed.add(t["id"])
                self.send(self.sell_text(t), priority=True)

    # ------------------------------------------------------------ messages
    def _local(self, fmt="%I:%M %p"):
        return clock.local_str(clock.iso(), self.desk.cfg, fmt).lstrip("0")

    def _equity_line(self):
        s = self.desk.summary()
        r = s.get("rounds") or {}
        if r.get("enabled") and r.get("current_round") is not None:
            return s, (f"🎯 Round {r['current_round']}: <b>{usd(r.get('round_equity_now', s['balance']))}</b> "
                       f"({money(r.get('round_pnl_usd', 0), True)}, {pct(r.get('round_pnl_pct', 0))}) on ${float(r.get('start_balance') or 100):.0f} · "
                       + (f"{r.get('closed_in_round', 0)} trades today" if r.get("mode") == "daily" else
                          f"{r.get('closed_in_round', 0)}/{r.get('round_size', 100)} trades")
                       + (f"\n📉 All rounds so far: <b>{money(r['all_time_pnl_usd'], True)}</b> net"
                          if r.get("all_time_pnl_usd") is not None else "")
                       + (f"\n🛡️ {((s.get('headline') or {}).get('guard') or {}).get('text')}"
                          if ((s.get('headline') or {}).get('guard') or {}).get('text') else "") + self._ai_line())
        return s, f"Balance <b>{usd(s['balance'])}</b>" + self._ai_line()

    def _ai_line(self):
        ai = getattr(self.desk, "aitrader", None)
        if ai is None:
            return ""
        try:
            a = ai.summary()
            t = a.get("today") or {}
            return (f"\n🤖 AI trader wallet <b>{usd(a['equity'])}</b> ({money(a['pnl_usd'], True)}) · today {t.get('trades', 0)} "
                    f"trades {money(t.get('pnl_usd', 0), True)} · {len(a.get('open') or [])} open")
        except Exception:
            return ""

    def startup_text(self):
        s = self.desk.summary()
        restart = self.desk.cycle_no > 0
        lines = [f"{'🔄 Desk restarted' if restart else '✅ Desk started'} · <b>PAPER</b> · {self._local('%b %d %I:%M %p')}",
                 self._equity_line()[1] + f" · open positions {len(s['open'])}",
                 f"Profile: {esc(s.get('profile') or self.desk.cfg.get('profile', 'default'))}"
                 + (" · <b>entries PAUSED</b> (/resume)" if self.paused() else ""),
                 "You'll get every buy/sell instantly, a digest every minute, and alerts if something breaks. /help for commands."]
        return "\n".join(lines)

    def buy_text(self, t):
        """One line per buy, labeled RULES (Jack, Dec 9 10:53 AM CT: Telegram was confusing next to the AI trader)."""
        from .plans import label
        pl = label(t)
        th = (t.get("thesis") or {}).get("why") if isinstance(t.get("thesis"), dict) else None
        why = th or t.get("entry_reason") or ""
        return (f"📐 RULES 🟢 BUY {coin_link(t.get('symbol'), t.get('url'), t.get('mint'))} {usd(t.get('size_usd'))}"
                + (f" · {esc(pl)}" if pl else "") + (f" · {esc(str(why)[:110])}" if why else ""))

    def buy_text_full(self, t):
        sig = _loads(t.get("signal"), {}) or {}
        why = t.get("entry_reason") or sig.get("text") or ""
        entry = t.get("fill_price") or t.get("entry_ref")
        stop, arm = t.get("stop"), t.get("activation_price")
        st = self.desk.cfg["strategy"]
        stop_pct, arm_pct = -abs(st["stop_pct"]), abs(st["activation_pct"])  # configured rules
        lines = [f"🟢 <b>BUY</b> {coin_link(t.get('symbol'), t.get('url'), t.get('mint'))} · {stage_label(t.get('stage'))}",
                 f"Size {usd(t.get('size_usd'))} · entry {px(entry)}",
                 f"Stop {px(stop)} ({pct(stop_pct, False)}) · trail arms at {px(arm)} ({pct(arm_pct)})"]
        passed = []
        if why:
            passed.append(esc(why))
        sk = sig.get("skeptic")
        if sk:
            soft = sig.get("skeptic_soft") or []
            passed.append(f"RugCheck {esc(sk.lower())}" + (f" ({esc('; '.join(map(str, soft))[:160])})" if soft else ""))
        rc = t.get("rugcheck_status")
        if rc == "unavailable" and not sk:
            passed.append("RugCheck unavailable")
        if passed:
            lines.append("Why: " + " · ".join(passed))
        lv = t.get("conviction_level")
        if lv:
            top = _loads(t.get("conviction_top"), []) or []
            icon = {"high": "🔥", "medium": "⚖️", "low": "🧪"}.get(lv, "")
            style = (t.get("trade_style") or "").upper()
            lines.append(f"{icon} {lv} conviction {usd(t.get('size_usd'))}" + (f" ({style})" if style else "")
                         + (": " + esc(", ".join(str(x) for x in top)) if top else ""))
        return "\n".join(lines)

    def sell_text(self, t):
        pnl = t.get("pnl_usd") or 0
        from .simple import short_reason
        why = short_reason(t.get("exit_reason"))
        return (f"📐 RULES {'✅' if pnl > 0 else '🔻'} SELL {coin_link(t.get('symbol'), t.get('url'), t.get('mint'))} "
                f"<b>{pct(t.get('pnl_pct'))}</b> ({money(pnl, True)})" + (f" · {esc(why)}" if why else ""))

    def sell_text_full(self, t):
        hold = None
        if t.get("opened_at") and t.get("closed_at"):
            try:
                hold = (clock.parse(t["closed_at"]) - clock.parse(t["opened_at"])).total_seconds() / 60
            except Exception:
                hold = None
        if hold is None:
            hold = t.get("hold_minutes")
        pnl = t.get("pnl_usd") or 0
        icon = "✅" if pnl > 0 else "🔻"
        try:
            eq = self.desk.book.equity()
        except Exception:
            eq = None
        lines = [f"{icon} <b>SELL</b> {coin_link(t.get('symbol'), t.get('url'), t.get('mint'))} · {stage_label(t.get('stage'))}"
                 f" · {esc(exit_label(t.get('exit_reason')))}",
                 f"P&amp;L <b>{money(pnl, True)}</b> ({pct(t.get('pnl_pct'))}) · held {dur(hold)}",
                 f"Entry {px(t.get('fill_price'))} → exit {px(t.get('exit_price'))}",
                 f"Balance <b>{usd(eq)}</b>"]
        cause = t.get("outcome_cause")
        if cause:
            fac = _loads(t.get("outcome_factors"), []) or []
            st = (t.get("trade_style") or "").upper()
            cause = cause.replace("won:", f"won{' (' + st + ')'}:", 1) if st else cause
            if fac:
                cause += ", " + ", ".join(str(x) for x in fac if x not in cause)
            lines.append(("✅ " if pnl > 0 else "❌ ") + esc(cause))
        return "\n".join(lines)

    def _open_lines(self, s, limit=10):
        out = []
        for p in s["open"][:limit]:
            tail = " · trail ON" if p.get("trail_armed") else ""
            out.append(f"• {coin_link(p['symbol'], p.get('url'))} {usd(p['size_usd'])} · <b>{pct(p['pnl_pct'])}</b> "
                       f"({money(p['pnl_usd'], True)}) · {dur(p.get('minutes_open'))}{tail}")
        if len(s["open"]) > limit:
            out.append(f"… +{len(s['open']) - limit} more")
        return out

    def _scan_window(self, seconds):
        since = clock.iso(clock.now() - datetime.timedelta(seconds=seconds))
        rows = self.desk.db.query("SELECT ts, cycle, mint, symbol, stage, url, verdict, reasons, chg_1h, signal_strength "
                                  "FROM snapshots WHERE ts >= ? ORDER BY id", (since,))
        latest = {}
        for r in rows:
            latest[r["mint"]] = r  # keep newest per coin
        cycles = {r["cycle"] for r in rows}
        if not rows:  # no scan finished inside the window: fall back to the most recent scan
            last = self.desk.db.one("SELECT MAX(cycle) AS c FROM snapshots")
            if last and last["c"] is not None:
                rows = self.desk.db.query("SELECT ts, cycle, mint, symbol, stage, url, verdict, reasons, chg_1h, signal_strength "
                                          "FROM snapshots WHERE cycle = ?", (last["c"],))
                latest = {r["mint"]: r for r in rows}
        sigs = self.desk.db.query("SELECT agent, verdict, symbol, reasons FROM signals WHERE ts >= ?", (since,))
        return list(latest.values()), len(cycles), sigs

    def digest_text(self):
        from . import simple
        s = self.desk.summary()
        return simple.board_card(self.desk, open_rows=s.get("open"))

    def digest_text_full(self):
        s = self.desk.summary()
        _, eq_line = self._equity_line()
        snaps, n_cycles, sigs = self._scan_window(self.digest_s + 5)
        lines = [f"⏱ <b>{self._local()}</b> · PAPER" + (" · ⏸ entries paused" if self.paused() else ""), eq_line]
        if s["open"]:
            lines.append(f"<b>Open ({len(s['open'])})</b>")
            lines += self._open_lines(s, 12)
        else:
            lines.append("Open: none")
        grad = sum(1 for r in snaps if r["stage"] == "graduated")
        if n_cycles:
            lines.append(f"Scanned: <b>{len(snaps)}</b> coins ({grad} grad / {len(snaps) - grad} curve) in {n_cycles} scan(s)")
        elif snaps:
            age = dur(clock.minutes_since(max(r["ts"] for r in snaps)))
            lines.append(f"No scan finished this minute · last scan ({age} ago): <b>{len(snaps)}</b> coins "
                         f"({grad} grad / {len(snaps) - grad} curve)")
        else:
            lines.append("Scanned: no scans yet")
        cands = [r for r in snaps if r["verdict"] == "candidate"]
        if cands:
            cands.sort(key=lambda r: -(r.get("signal_strength") or 0))
            lines.append("Top candidates: " + ", ".join(
                f"{coin_link(r['symbol'], r.get('url'))} ({pct(r.get('chg_1h'))} 1h)" for r in cands[:5]))
        # pipeline outcomes in the window
        pipe = collections.Counter(f"{g['agent'].lower()} {g['verdict'].lower()}" for g in sigs
                                   if g["verdict"] in ("NOISE", "REJECTED", "NOT_FILLED", "CHALLENGED"))
        if pipe:
            lines.append("Desk checks: " + ", ".join(f"{k} {v}" for k, v in pipe.most_common(4)))
        rej = collections.Counter()
        for r in snaps:
            if r["verdict"] in ("skip", "waiting", "watch only", "cooldown"):
                first = (r["reasons"] or "").split("; ")[0]
                rej[reason_bucket(first)] += 1
        if rej:
            lines.append("Skipped mainly: " + ", ".join(f"{esc(k)} ({v})" for k, v in rej.most_common(4)))
        dl = progress.digest_line(s.get("progress"), top_shown=bool((s.get("rounds") or {}).get("enabled") and (s.get("rounds") or {}).get("current_round") is not None))
        if dl:
            lines.append(dl)
        from .revival import revival_digest_line
        rl = revival_digest_line(s.get("revival"))
        if rl:
            lines.append(rl)
        lines.append("Health: " + self.health_line(s))
        return "\n".join(lines)

    def _last_scan(self):
        if self.desk.last_scan:
            return self.desk.last_scan
        try:
            return self.desk.db.get_meta("last_scan")
        except Exception:
            return None

    def health_line(self, s=None):
        s = s or self.desk.summary()
        parts = []
        ls = s["scan"].get("last_scan") or self._last_scan()
        parts.append(f"last scan {dur(clock.minutes_since(ls))} ago" if ls else "no scan yet")
        confirmed = [k for k in self.health_bad if (self.health_state.get(k) or {}).get("alerted")]
        transient = [k for k in self.health_bad if k not in confirmed]
        if confirmed:
            parts.append("⚠️ " + "; ".join(esc(self.health_bad[k]) for k in confirmed))
        elif transient:
            parts.append("ok (brief " + ", ".join(esc(k.split(":", 1)[-1]) for k in transient) + " hiccup, retrying)")
        else:
            parts.append("ok")
        pp = s["scan"].get("pumpportal")
        if pp is not None:
            parts.append("pumpportal " + ("live" if pp.get("connected") else "down"))
        return " · ".join(parts)

    # ------------------------------------------------------------ health alerts
    def _check_health(self):
        d = self.desk
        bad = {}
        # DB
        try:
            d.db.one("SELECT 1 AS ok")
        except Exception as e:
            bad["db"] = f"database error: {type(e).__name__}"
        # scan freshness
        ls = self._last_scan() if "db" not in bad else d.last_scan
        limit_min = max(3.0, d.cfg["timing"]["scan_interval_s"] * 3 / 60)
        if ls and clock.minutes_since(ls) > limit_min:
            bad["scan"] = f"no scan for {dur(clock.minutes_since(ls))}"
        elif not ls and time.time() - self.last_cycle_at > limit_min * 60:
            bad["scan"] = "no scan since start"
        # per-source API errors since last check
        errs = dict(data.STATS.get("errors", {}))
        for host, n in errs.items():
            delta = n - self.last_src_errors.get(host, 0)
            if delta >= 3:
                ok_at = data.STATS.get("last_ok", {}).get(host)
                if not ok_at or time.time() - ok_at > 120:
                    bad[f"src:{host}"] = f"{host} failing ({delta} errors)"
        self.last_src_errors = errs
        # data-source errors of the last scan: one entry per source (not per endpoint), so a burst of 429s on
        # several DexScreener endpoints is a single condition instead of several flapping alerts
        for e in (d.scan_errors or [])[:5]:
            srcname = _source_name(e)
            bad.setdefault(f"scanerr:{srcname}", f"{srcname} scan errors (e.g. {e[:80]})")
        rv = getattr(d, "revival", None)
        for e in ((getattr(rv, "last", None) or {}).get("errors") or [])[:3]:
            srcname = _source_name(e)
            bad.setdefault(f"scanerr:{srcname}", f"{srcname} scan errors (e.g. {e[:80]})")
        # pumpportal
        if d.feed is not None:
            try:
                pp = d.feed.status()
                if not pp.get("connected") and (pp.get("last_msg_age_s") or 999) > 180:
                    bad["pumpportal"] = "pump.fun live feed disconnected"
            except Exception:
                pass
        self.health_bad = bad
        self._debounce_health(bad)

    def _debounce_health(self, bad):
        """Telegram health messages without spam:
        - a problem must persist HEALTH_CONFIRM_S before one alert is sent,
        - at most one alert per problem per HEALTH_REALERT_S,
        - one 'recovered' message only if an alert was sent, and only after the problem stayed clear
          HEALTH_CLEAR_S (so flapping rate limits don't alternate alert/recovered)."""
        now = time.time()
        st = self.health_state   # key -> {"first_bad", "last_bad", "alerted_at", "alerted"}
        for k in bad:
            e = st.setdefault(k, {"first_bad": now, "last_bad": now, "alerted_at": 0.0, "alerted": False})
            if now - e["last_bad"] > HEALTH_CLEAR_S:
                e["first_bad"] = now          # a fresh episode
            e["last_bad"] = now
            confirm = HEALTH_SRC_CONFIRM_S if k.startswith(("src:", "scanerr:")) else 0   # data-source hiccups are debounced
            if now - e["first_bad"] >= confirm and (not e["alerted"] or now - e["alerted_at"] >= HEALTH_REALERT_S):
                e["alerted"], e["alerted_at"] = True, now
                mins = (now - e["first_bad"]) / 60
                self.send(f"⚠️ <b>Alert</b>: {esc(bad[k])} · ongoing {mins:.0f} min", priority=True)
        for k in list(st):
            e = st[k]
            if k in bad:
                continue
            clear = HEALTH_CLEAR_S if k.startswith(("src:", "scanerr:")) else 0
            if now - e["last_bad"] >= clear:
                if e["alerted"]:
                    self.send(f"✅ <b>Recovered</b>: {esc(k.split(':', 1)[-1])} back to normal", priority=True)
                st.pop(k, None)

    # ------------------------------------------------------------ commands
    def _poll_loop(self):
        # Continue after the last update we handled (persisted in meta) so commands sent while the desk was
        # restarting are still answered, and already-handled ones are never replayed.
        try:
            self.update_offset = self.desk.db.get_meta(OFFSET_KEY)
        except Exception:
            self.update_offset = None
        while not self.desk.stop_event.is_set():
            if not self.desk.is_leader:
                self.desk.stop_event.wait(3)
                continue
            params = {"timeout": 20, "allowed_updates": ["message"]}
            if self.update_offset is not None:
                params["offset"] = self.update_offset
            r = self.api.call("getUpdates", params, timeout=35)
            if not r.get("ok"):
                desc = str(r.get("description"))[:150]
                if r.get("error_code") == 409:
                    log.warning("telegram getUpdates conflict (webhook set or another poller): %s", desc)
                    time.sleep(30)
                else:
                    log.warning("telegram getUpdates failed: %s", desc)
                    time.sleep(5)
                continue
            for u in r.get("result", []):
                self.update_offset = u["update_id"] + 1
                try:
                    self._handle_update(u)
                except Exception:
                    log.exception("telegram command failed")
                try:
                    self.desk.db.set_meta(OFFSET_KEY, self.update_offset)
                except Exception:
                    log.warning("telegram: could not persist update offset")

    def _handle_update(self, u):
        msg = u.get("message") or {}
        chat = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip()
        if chat != self.chat_id:
            return
        rd = getattr(self, "room_reader", None)
        if rd is not None and not text.startswith("/") and rd.waiting:
            from .callroom import parse_code
            code = parse_code(text)
            if code:
                self.send("Got it, logging the call room reader in..." if rd.submit_code(code)
                          else "No login is waiting right now.", priority=True)
                return
        if cmd_ := (text.split()[0].split("@")[0].lower() if text.startswith("/") else None):
            if cmd_ in ("/callroom", "/callgroup"):
                arg_ = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
                if rd is None:
                    self.send("Call room reader is not set up.", priority=True)
                elif cmd_ == "/callgroup" and arg_:
                    rd.set_names([arg_])
                    self.send(f"Call room: now reading groups named like '{esc(arg_)}'.", priority=True)
                else:
                    self.send(esc(rd.status()), priority=True)
                return
        if not text.startswith("/"):
            m = CA_RE.fullmatch(text)
            if m:   # a pasted contract address = paper buy (Jack, Dec 8: our own BasedBot-style bot)
                self.send(self.cmd_buy(text), priority=True)
            return
        cmd = text.split()[0].split("@")[0].lower()
        arg = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        if cmd in ("/buy", "/sell", "/sellall"):
            fn = {"/buy": self.cmd_buy, "/sell": self.cmd_sell, "/sellall": lambda _a: self.cmd_sellall()}[cmd]
            self.send(fn(arg), priority=True)
            return
        if cmd in ("/live", "/engine", "/ebuy", "/esell", "/elong", "/eshort", "/eclose", "/ewatch", "/eunwatch", "/ewallets"):   # execution engine (trader/): Jack's Live ON/OFF switch + backup commands
            try:
                from trader import tg as trader_tg
                reply = trader_tg.handle(cmd, arg, self.desk.db)
            except Exception as e:
                reply = f"Engine error: {esc(str(e)[:150])}"
            self.send(reply or "Engine: unknown command", priority=True)
            return
        handler = {"/status": self.cmd_status, "/positions": self.cmd_positions, "/trades": self.cmd_trades,
                   "/pause": self.cmd_pause, "/resume": self.cmd_resume, "/help": self.cmd_help,
                   "/progress": self.cmd_progress,
                   "/start": self.cmd_help, "/tuner": self.cmd_tuner, "/rounds": self.cmd_rounds, "/brain": self.cmd_brain}.get(cmd)
        reply = handler() if handler else f"Unknown command {esc(cmd)}. /help"
        if cmd == "/status":
            self.send_card(reply, priority=True)
        else:
            self.send(reply, priority=True)

    def cmd_help(self):
        return ("<b>Commands</b> (paper)\nPaste a contract – buy it (after safety checks)\n/sell &lt;symbol or contract&gt; – sell one\n"
                "/sellall – sell every open position\n/status – this round's balance and P&amp;L, health\n/positions – open positions with live P&amp;L\n"
                "/trades – last 10 closed trades\n/progress – scorecard: is it getting better?\n/pause – stop NEW entries (exits keep running)\n/resume – allow new entries\n"
                "/tuner – auto-tuner adjustments and segment results\n/rounds – trading rounds (100 closed trades each)\n"
                "/live – Live ON/OFF switch (locked to paper for now)\n/engine – multi-chain engine wallet and positions\n/elong /eshort /eclose – Coinbase US perps (paper)\n/ewatch /ewallets – track or copy a perps wallet\n"
                "/help – this list")

    def cmd_status(self):
        from . import simple
        s = self.desk.summary()
        return simple.board_card(self.desk, title=f"📊 <b>Status</b> · {self._local()} · paper · today", open_rows=s.get("open"))

    def cmd_status_full(self):
        s = self.desk.summary()
        _, eq = self._equity_line()
        lines = [f"📊 <b>Status</b> · PAPER · {self._local()}", eq,
                 f"Cash {usd(s['cash'])} · exposure {usd(s['exposure'])} · open {len(s['open'])}",
                 f"Round win rate {((s.get('rounds') or {}).get('round_closed_stats') or {}).get('win_rate_pct', 'n/a')}%",
                 f"Entries: {'⏸ PAUSED (/resume)' if self.paused() else '▶️ active'} · profile {esc(s.get('profile') or 'default')}",
                 "Health: " + self.health_line(s)]
        sm = getattr(self.desk, "smart", None)
        if sm is not None:
            lines.append(esc(sm.text()))
        try:
            c = self.desk.consistency_summary()
            rg, ed, lab = c.get("regime") or {}, c.get("edge") or {}, c.get("shadow_lab") or {}
            if rg.get("heat") is not None:
                lines.append(f"<b>Market heat</b>: {rg['heat']:.0f}/100 → size x{rg.get('mult', 1):.2f}" +
                             (f" · PAUSED: {esc(rg['paused'])}" if rg.get("paused") else ""))
            d = (ed.get("desk") or {})
            if d:
                lines.append(f"<b>Rolling edge</b>: last {d.get('n', 0)} trades avg {d.get('mean_pct') or 0:+.1f}% → size x{d.get('mult', 1):.2f}")
            vs = lab.get("variants") or {}
            if vs:
                parts = [f"{esc(k)} {v.get('trades', 0)}tr ${v['usd_per_obs']:+.3f}/cand" for k, v in vs.items() if v.get("usd_per_obs") is not None]
                lines.append("<b>Shadow lab</b>: " + ("; ".join(parts) or "collecting") +
                             (f" · promotable: {esc(', '.join(lab['promotable']))}" if lab.get("promotable") else ""))
            r5 = getattr(self.desk, "r5", None)
            if r5 is not None:
                lines.append(esc(r5.text()))
            cr = getattr(self.desk, "convrun", None)
            if cr is not None:
                lines.append(esc(cr.text()))
        except Exception:
            pass
        return "\n".join(lines)

    def cmd_positions(self):
        s = self.desk.summary()
        if not s["open"]:
            return "No open positions."
        return "\n".join([f"<b>Open positions ({len(s['open'])})</b>"] + self._open_lines(s, 20))

    def cmd_trades(self):
        rows = self.desk.db.trades("status='closed'", order="closed_at DESC", limit=10)
        if not rows:
            return "No closed trades yet."
        lines = ["<b>Last closed trades</b>"]
        total = 0.0
        for t in rows:
            total += t.get("pnl_usd") or 0
            lines.append(f"• {coin_link(t['symbol'], t.get('url'), t.get('mint'))} <b>{money(t.get('pnl_usd') or 0, True)}</b> "
                         f"({pct(t.get('pnl_pct'))}) · {esc(exit_label(t.get('exit_reason')))} · "
                         f"{clock.local_str(t['closed_at'], self.desk.cfg, '%b %d %I:%M %p')}")
        lines.append(f"Sum of these: {money(total, True)}")
        return "\n".join(lines)

    def cmd_tuner(self):
        tuner = getattr(self.desk, "tuner", None)
        return f"<b>Auto-tuner</b>\n<pre>{esc(tuner.text())}</pre>" if tuner else "Tuner not available."

    def cmd_brain(self):
        from .conviction import learned_summary
        try:
            b = learned_summary(self.desk.db)
        except Exception as e:
            return f"Brain not available ({esc(str(e)[:80])})."
        lines = [f"🧠 <b>Brain</b> · {b['closed']} closed trades explained"]
        lines.append("<b>Winners usually have:</b> " + esc("; ".join(b["win_traits"]) or "not enough data yet"))
        lines.append("<b>Losers usually have:</b> " + esc("; ".join(b["loss_traits"]) or "not enough data yet"))
        if b["top_causes"]:
            lines.append("<b>Top causes:</b> " + esc("; ".join(f"{c} ({n})" for c, n in b["top_causes"])))
        for st, d in sorted(b["styles"].items()):
            lines.append(f"<b>{esc(st.upper())}</b>: {d['n']} trades · win {100 * d['wins'] / d['n']:.0f}% · avg {d['avg_pct']:+.1f}% · "
                         f"ran to +50%: {d['ran_50']} · faded after +15%: {d['faded_after_15']}")
        for lv, d in sorted(b["levels"].items()):
            lines.append(f"conviction {esc(lv)}: {d['n']} · win {100 * d['wins'] / d['n']:.0f}% · avg {d['avg_pct']:+.1f}%")
        sm = getattr(self.desk, "smart", None)
        if sm is not None:
            lines.append(esc(sm.text()))
        try:
            c = self.desk.consistency_summary()
            rg, ed, lab = c.get("regime") or {}, c.get("edge") or {}, c.get("shadow_lab") or {}
            if rg.get("heat") is not None:
                lines.append(f"<b>Market heat</b>: {rg['heat']:.0f}/100 → size x{rg.get('mult', 1):.2f}" +
                             (f" · PAUSED: {esc(rg['paused'])}" if rg.get("paused") else ""))
            d = (ed.get("desk") or {})
            if d:
                lines.append(f"<b>Rolling edge</b>: last {d.get('n', 0)} trades avg {d.get('mean_pct') or 0:+.1f}% → size x{d.get('mult', 1):.2f}")
            vs = lab.get("variants") or {}
            if vs:
                parts = [f"{esc(k)} {v.get('trades', 0)}tr ${v['usd_per_obs']:+.3f}/cand" for k, v in vs.items() if v.get("usd_per_obs") is not None]
                lines.append("<b>Shadow lab</b>: " + ("; ".join(parts) or "collecting") +
                             (f" · promotable: {esc(', '.join(lab['promotable']))}" if lab.get("promotable") else ""))
            r5 = getattr(self.desk, "r5", None)
            if r5 is not None:
                lines.append(esc(r5.text()))
            cr = getattr(self.desk, "convrun", None)
            if cr is not None:
                lines.append(esc(cr.text()))
        except Exception:
            pass
        return "\n".join(lines)

    def cmd_rounds(self):
        rounds = getattr(self.desk, "rounds", None)
        if not rounds:
            return "Rounds not available."
        s = rounds.summary()
        cs = s["round_closed_stats"]
        lines = [f"<b>Round {s['current_round']}</b>: {s['closed_in_round']}/{s['round_size']} closed · "
                 f"equity {usd(s['round_equity_now'])} ({money(s['round_pnl_usd'], True)} on ${rounds.start_balance:.0f})",
                 f"Closed so far: win {cs['win_rate_pct']:.0f}% · avg ${cs['avg_usd_per_trade']:+.2f}/trade "
                 f"({cs['avg_pct_per_trade']:+.1f}%) · P&L {cs['pnl_pct_on_start']:+.1f}% of start"]
        from .rounds import comparison, comparison_text
        try:
            lines += ["", comparison_text(comparison(self.desk))]
        except Exception as e:
            lines.append(f"Round comparison unavailable ({esc(str(e)[:80])})")
        lines += ["", f"<i>Cumulative (not the headline): calendar-day P&amp;L {money(self.desk.summary()['today_pnl'], True)} · "
                      f"all-rounds realized {money(sum((h.get('pnl_usd') or 0) for h in s['history']) + cs['pnl_usd'], True)}</i>"]
        return "\n".join(lines)

    # ------------------------------------------------------------ trading controls (PAPER until Jack says go live)
    def cmd_buy(self, arg):
        mint = (arg or "").strip()
        if not CA_RE.fullmatch(mint):
            return "Paste a Solana contract address, or /buy &lt;contract&gt;."
        q = getattr(self.desk, "queue_manual_buy", None)
        if q is None:
            return "Manual buys are not available on this desk."
        if not getattr(self.desk, "manual_notify", None):
            self.desk.manual_notify = lambda t: self.send("🛒 " + esc(t), priority=True)
        q(mint)
        return (f"🛒 Paper buy queued for <code>{esc(mint)}</code>. It still goes through the safety checks "
                "(honeypot, copycat, pool). You'll get the BUY message, or the reason it was skipped, on the next scan.")

    def _find_open(self, key):
        k = (key or "").strip().lower().lstrip("$")
        if not k:
            return []
        opens = list(self.desk.book.open.values())
        exact = [t for t in opens if (t.get("mint") or "").lower() == k or (t.get("symbol") or "").lower() == k]
        return exact or [t for t in opens if (t.get("mint") or "").lower().startswith(k)]

    def _close_now(self, t, why):
        px = t.get("last_mark") or t.get("entry_ref")
        r5 = getattr(self.desk, "r5", None)
        try:   # use the live on-chain price when we have one
            lp, _ = r5.live_price(t) if r5 is not None else (None, None)
            px = lp or px
        except Exception:
            pass
        with self.desk.book.lock:
            if t["id"] not in self.desk.book.open:
                return False
            self.desk.executor.close(t, px, why)
        return True

    def cmd_sell(self, arg):
        hits = self._find_open(arg)
        if not hits:
            return "No open position matches that. /positions shows them."
        if len(hits) > 1:
            return "More than one match: " + ", ".join(esc(t.get("symbol")) for t in hits[:5]) + ". Use the contract."
        t = hits[0]
        ok = self._close_now(t, "manual sell (Telegram)")
        return f"✅ Sold {esc(t.get('symbol'))} (paper)." if ok else "It already closed."

    def cmd_sellall(self):
        opens = list(self.desk.book.open.values())
        if not opens:
            return "No open positions."
        n = sum(1 for t in opens if self._close_now(t, "manual sell all (Telegram)"))
        return f"✅ Sold {n} position(s) (paper). New entries keep running: /pause to stop them."

    def cmd_pause(self):
        self.desk.db.set_meta(PAUSE_KEY, True)
        self.desk.audit.append("LOGGER", "ENTRIES_PAUSED", None, {"by": "telegram"})
        return "⏸ New entries paused. Open positions still run their stops/trailing exits. /resume to continue."

    def cmd_resume(self):
        self.desk.db.set_meta(PAUSE_KEY, False)
        self.desk.audit.append("LOGGER", "ENTRIES_RESUMED", None, {"by": "telegram"})
        return "▶️ New entries resumed."


def start_telegram(desk):
    """Attach the Telegram feed if configured. Never raises."""
    try:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat:
            log.info("telegram feed off (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set)")
            return None
        feed = TelegramFeed(desk, token, chat)
        feed.start()
        try:
            desk.telegram = feed   # AI trader BUY/SELL lines go out through the same feed
        except Exception:
            pass
        _start_call_room(desk, feed)
        return feed
    except Exception:
        log.exception("telegram feed failed to start (trading continues)")
        return None


def _start_call_room(desk, feed):
    """Jack's Telegram call room reader (desk/callroom.py), leader only, never raises. Off unless TG_API_ID/TG_API_HASH/
    TG_PHONE are set in Railway."""
    try:
        from .callroom import Reader, RoomCalls
        if getattr(desk, "room", None) is None:
            desk.room = RoomCalls()
        rd = Reader(desk.db, lambda t: feed.send(esc(t), priority=True), desk.room)
        feed.room_reader = rd
        if not rd.ready():
            log.info("CALL_ROOM off: TG_API_ID / TG_API_HASH / TG_PHONE not set")
            return None

        def wait_leader():
            while not desk.stop_event.is_set() and not getattr(desk, "is_leader", False):
                desk.stop_event.wait(3)
            if not desk.stop_event.is_set():
                rd.start()
        threading.Thread(target=wait_leader, daemon=True, name="callroom-leader").start()
        return rd
    except Exception:
        log.exception("call room reader failed to start (trading continues)")
        return None
