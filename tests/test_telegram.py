import time
import pytest
from desk import clock
from desk.telegram import TelegramFeed, start_telegram, reason_bucket


class FakeAPI:
    def __init__(self, updates=None):
        self.sent = []
        self.updates = list(updates or [])
        self.fail_next = 0

    def call(self, method, params=None, timeout=20):
        params = params or {}
        if method == "sendMessage":
            if self.fail_next:
                self.fail_next -= 1
                return {"ok": False, "error_code": 500, "description": "boom"}
            self.sent.append(params)
            return {"ok": True, "result": {"message_id": len(self.sent)}}
        if method == "getUpdates":
            out = [u for u in self.updates if params.get("offset") is None or u["update_id"] >= params["offset"]]
            if params.get("offset") == -1:
                out = out[-1:]
            return {"ok": True, "result": out}
        return {"ok": True, "result": {}}


def mk(desk, api=None):
    f = TelegramFeed(desk, "tok", "6804924517", api=api or FakeAPI(), digest_s=60)
    desk.is_leader = True
    return f


def trade(desk, tid, status="open", **kw):
    t = {"id": tid, "mint": "M" + tid, "symbol": "SYM" + tid, "stage": "graduated", "url": "https://dexscreener.com/solana/P" + tid,
         "status": status, "opened_at": clock.iso(), "entry_ref": 0.01, "fill_price": 0.0102, "qty": 1000, "size_usd": 10.2,
         "slippage_pct": 2, "fee_pct": 0.5, "entry_fee": 0.05, "stop": 0.0088, "activation_price": 0.013,
         "signal": {"text": "1h +20%, vol accel 3x", "skeptic": "CLEARED"}}
    t.update(kw)
    desk.db.upsert_trade(t)
    return t


def drain(feed):
    out = []
    while not feed.out.empty():
        out.append(feed.out.get()[2])
    return out


def test_off_without_env(desk, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert start_telegram(desk) is None


def test_buy_and_sell_detected_once(desk):
    f = mk(desk)
    trade(desk, "old", "closed", closed_at=clock.iso(), pnl_usd=1, pnl_pct=10, exit_reason="trailing stop (10% off high)")
    f._baseline()
    assert drain(f) == []  # existing trades are not replayed
    trade(desk, "a")
    f._check_trades()
    msgs = drain(f)
    assert len(msgs) == 1 and "BUY" in msgs[0] and "SYM" + "a" in msgs[0] and "dexscreener.com/solana/Pa" in msgs[0]
    assert "$" in msgs[0]   # simple feed (Dec 8): one line per buy
    f._check_trades()
    assert drain(f) == []  # no duplicates
    t = desk.db.trades("id='a'")[0]
    t.update(status="closed", closed_at=clock.iso(clock.now() + __import__("datetime").timedelta(minutes=7)), exit_price=0.009, exit_reason="stop loss (-12%)", pnl_usd=-1.3, pnl_pct=-12.7,
             hold_minutes=7)
    desk.db.upsert_trade(t)
    f._check_trades()
    msgs = drain(f)
    assert len(msgs) == 1 and "SELL" in msgs[0] and "-$1.30" in msgs[0] and "-12.7%" in msgs[0] and "RULES" in msgs[0] and "stop loss" in msgs[0]


def test_open_and_close_between_polls_sends_both(desk):
    f = mk(desk)
    f._baseline()
    trade(desk, "b", "closed", closed_at=clock.iso(), exit_reason="time stop (45m, trail never armed)", pnl_usd=0.5, pnl_pct=5)
    f._check_trades()
    msgs = drain(f)
    assert len(msgs) == 2 and "BUY" in msgs[0] and "SELL" in msgs[1] and "+5.0%" in msgs[1]


def test_pause_blocks_new_entries_only(desk):
    f = mk(desk)
    assert desk.book.lock_state() == (False, None)
    assert "paused" in f.cmd_pause().lower()
    locked, why = desk.book.lock_state()
    assert locked and "Telegram" in why
    f.cmd_resume()
    assert desk.book.lock_state() == (False, None)


def test_commands_only_from_owner(desk):
    api = FakeAPI()
    f = mk(desk, api)
    f._handle_update({"update_id": 1, "message": {"chat": {"id": 111}, "text": "/pause"}})
    assert drain(f) == [] and not f.paused()
    f._handle_update({"update_id": 2, "message": {"chat": {"id": 6804924517}, "text": "/status@Tookiebird_bot"}})
    msgs = drain(f)
    assert len(msgs) == 1 and "Status" in msgs[0]
    for c in ("/positions", "/trades", "/help", "/nope"):
        f._handle_update({"update_id": 3, "message": {"chat": {"id": 6804924517}, "text": c}})
    assert len(drain(f)) == 4


def test_digest_and_startup_render(desk):
    f = mk(desk)
    d = f.digest_text()
    assert "AI TRADER" in d and "RULES BOT" in d and "Scanned" not in d   # two scoreboards (Dec 9)
    assert "RULES BOT" in f.cmd_status() and "Status" in f.cmd_status()
    assert "PAPER" in f.startup_text()


def test_sender_survives_api_failure(desk):
    api = FakeAPI()
    api.fail_next = 3
    f = mk(desk, api)
    assert f._send_one("hi") is False
    assert f.failed == 1
    assert f._send_one("hi2") is True


def test_health_alert_on_change(desk):
    f = mk(desk)
    desk.last_scan = clock.iso()
    f._check_health()
    assert drain(f) == []
    import datetime
    desk.last_scan = clock.iso(clock.now() - datetime.timedelta(minutes=30))
    f._check_health()
    msgs = drain(f)
    assert len(msgs) == 1 and "Alert" in msgs[0]
    f._check_health()
    assert drain(f) == []  # not repeated
    desk.last_scan = clock.iso()
    f._check_health()
    msgs = drain(f)
    assert len(msgs) == 1 and "Recovered" in msgs[0]


@pytest.mark.parametrize("r,exp", [("not moving (1h -8%)", "not moving"), ("volume $606/1h < $1.0k", "volume"),
                                   ("stale price (0 trades/5m)", "stale price")])
def test_reason_bucket(r, exp):
    assert reason_bucket(r) == exp


def test_chart_png_and_photo_card(desk):
    from desk import chart
    png = chart.render([1.0, -2.0, 3.5], [-2.0, 3.5], hour_labels=["8AM", "9AM"])
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 500
    assert chart.render([], []) is None

    class PhotoAPI(FakeAPI):
        def __init__(self):
            super().__init__()
            self.photos = []

        def upload_photo(self, chat_id, png, caption=None, timeout=30):
            self.photos.append((png, caption))
            return {"ok": True}
    api = PhotoAPI()
    f = mk(desk, api)
    trade(desk, "c1", status="closed", closed_at=clock.iso(), pnl_usd=1.5, pnl_pct=15, exit_reason="trail")
    f.send_card(f.digest_text())
    item = drain(f)[0]
    assert isinstance(item, tuple) and item[0] == "photo" and item[1][:4] == b"\x89PNG"
    assert f._send_photo(item[1], item[2]) is True and api.photos and "RULES BOT" in api.photos[0][1]
    f2 = mk(desk)   # api without photo support -> plain text card
    f2.send_card("hello")
    assert drain(f2) == ["hello"]


def test_ai_updates_new_only_after_last():
    from desk.telegram import TelegramFeed
    items = [{"id": "1", "text": "a"}, {"id": "2", "text": "b"}, {"id": "3", "text": "c"}]
    f = TelegramFeed.ai_updates_new
    assert [d["id"] for d in f(None, items, "1")] == ["2", "3"]
    assert [d["id"] for d in f(None, items, "3")] == []
    assert [d["id"] for d in f(None, items, None)] == ["3"]
    assert [d["id"] for d in f(None, items, "zz")] == ["3"]


def test_paste_contract_buys_then_sell_and_sellall(desk):
    from tests.conftest import MINT, tok
    desk.md.toks = {}                                   # nothing scanned: only the manual buy can open it
    f = mk(desk)
    f._handle_update({"update_id": 9, "message": {"chat": {"id": 6804924517}, "text": MINT}})
    assert "queued" in drain(f)[0]
    desk.md.toks = {MINT: tok(c5=-1.0, c1h=-5.0)}        # no strategy signal: opened only because it was asked for
    desk.md.discover = lambda ucfg, extra=(): ([], {}, [])
    desk.scan_cycle()
    opens = list(desk.book.open.values())
    msgs = drain(f)
    assert len(opens) == 1 and opens[0]["mint"] == MINT, msgs
    assert "No open position" in f.cmd_sell("nope")
    assert "Sold TEST" in f.cmd_sell("test")
    assert not desk.book.open
    assert "No open positions" in f.cmd_sellall()


def test_manual_buy_reports_skip_reason(desk):
    from tests.conftest import MINT
    f = mk(desk)
    desk.md.toks = {}
    f.cmd_buy(MINT)
    desk.scan_cycle()
    assert any("no price" in m for m in drain(f) if isinstance(m, str))


def test_data_source_hiccups_are_not_sent(desk):
    f = mk(desk)
    f._debounce_health({"scanerr:gecko": "gecko scan errors", "src:api.dexscreener.com": "dex failing"})
    for e in f.health_state.values():
        e["first_bad"] -= 600   # 10 minutes of 429s: still quiet
    f._debounce_health({"scanerr:gecko": "gecko scan errors", "src:api.dexscreener.com": "dex failing"})
    assert drain(f) == []


def test_ai_trade_cards_have_mcap_pnl_and_links():
    from desk.telegram import ai_buy_text, ai_trim_text, ai_sell_text, mcap_str
    assert mcap_str(52100) == "$52.1K" and mcap_str(1234567) == "$1.23M" and mcap_str(None) == "?"
    p = {"symbol": "PEPE", "mint": "Mint1111pump", "size_usd": 40, "mcap0": 52100, "entry_px": 0.001, "last_px": 0.0013,
         "plan": "flip", "why": "buyers piling in <fast>", "value": 72, "exit_plan": "sell into the first spike", "src": {"lane": "fresh"}}
    b = ai_buy_text(p)
    assert "BOUGHT $PEPE" in b and "$40.00" in b and "$52.1K" in b and "Quick flip" in b and "score <b>72</b>" in b
    assert "https://dexscreener.com/solana/Mint1111pump" in b and "gmgn.ai/sol/token/Mint1111pump" in b and "&lt;fast&gt;" in b
    t = ai_trim_text(p, 0.5, 25.5, "AI trim: buy pressure fading")
    assert "SOLD HALF $PEPE" in t and "$25.50 banked" in t and "$67.7K" in t and "+30.0%" in t
    row = {"symbol": "PEPE", "mint": "Mint1111pump", "pnl_usd": 8.4, "pnl_pct": 21.0, "held_min": 14, "size_usd": 40,
           "mcap0": 52100, "exit_reason": "AI sell: sellers took over"}
    s = ai_sell_text(row, p, 0.0012, 512.3)
    assert "SOLD $PEPE" in s and "+$8.40" in s and "+21.0%" in s and "$62.5K" in s and "held 14m" in s
    assert "AI wallet $512.30" in s and "dexscreener.com/solana/Mint1111pump" in s and "AI sell:" not in s


def test_board_momentum_today_line_last_hour_last10(desk):
    import datetime, types
    from desk import simple, clock
    now = clock.now()
    rows = [{"closed_at": clock.iso(now - datetime.timedelta(minutes=5 * (25 - i))), "pnl_usd": (1.0 if i >= 15 else -1.0)} for i in range(25)]
    rows.append({"closed_at": clock.iso(now - datetime.timedelta(days=3)), "pnl_usd": -800.0})
    desk.aitrader = types.SimpleNamespace(state={"closed": rows})
    m = simple._ai_momentum(desk, "America/Chicago")
    assert m["last10"] == {"trades": 10, "wins": 10, "pnl_usd": 10.0} and m["prev10"]["pnl_usd"] == -10.0
    assert m["last_hour"]["trades"] == 12 and all(v > -100 for _, v in m["today_curve"])   # old -$800 day not on today's line


def test_board_card_leads_with_today_not_all_time(desk, monkeypatch):
    from desk import simple
    real = simple.board
    def fake(d, open_rows=None):
        b = real(d, open_rows)
        b["ai"] = {"name": "AI trader", "today_pnl_usd": 12.4, "today_trades": 9, "today_win_rate": 56, "total_pnl_usd": -880.12, "open": [],
                   "last_hour": {"trades": 5, "wins": 3, "pnl_usd": 6.1}, "last10": {"trades": 10, "wins": 6, "pnl_usd": 9.3},
                   "prev10": {"trades": 10, "wins": 2, "pnl_usd": -14.2}}
        return b
    monkeypatch.setattr(simple, "board", fake)
    c = simple.board_card(desk, open_rows=[])
    lines = c.split("\n")
    assert "+$12.40" in lines[1] and "-$880" not in lines[1] and "last hour <b>+$6.10</b>" in c and "getting better" in c
    assert lines[-1] == "<i>all-time AI wallet -$880.12</i>"


def test_scoreboard_day_starts_8am_ct(desk):
    import datetime
    from desk import simple
    utc = datetime.timezone.utc
    st = simple.day_start(desk, datetime.datetime(2026, 12, 10, 13, 59, tzinfo=utc))   # 7:59 AM CT -> yesterday 8 AM
    assert (st.day, st.hour) == (9, 8)
    st = simple.day_start(desk, datetime.datetime(2026, 12, 10, 14, 1, tzinfo=utc))    # 8:01 AM CT -> today 8 AM
    assert (st.day, st.hour) == (10, 8) and st.astimezone(utc).hour == 14
