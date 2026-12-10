"""CALL ROOM READER (Jack Dec 10 4:30 PM CT: "that alpha Telegram chat, that call room ... can we connect our current call
bot to that like we did?"). Ported from the old Tookie bot (pump-alpha-radar-bot one/calls.py, PRs #430/#437/#438).

Jack's call group ("Revolutionary United Front") is private, so a bot can't join it. This reads it through Jack's own
Telegram account (Telethon user client) with an app he made on my.telegram.org. Railway variables: TG_API_ID, TG_API_HASH,
TG_PHONE (+ TG_PASSWORD if the account has a 2-step password). First start: Telegram sends Jack a login code; he sends it
to the Gronkbot chat WITH SPACES between the digits (Telegram cancels a code shared as one number). The session is kept in
the meta table, so later starts need nothing. Only chats whose title contains a call-room name are read; nothing is sent
from Jack's account, nothing else is stored. Jack ends the session any time in Telegram: Settings > Devices.

What a call does here (lesson from Oct: the room's raw calls lost about 10% a trade when bought blind): every contract
address posted in the room becomes a call-bot CANDIDATE (signal room_call) that runs the normal path: rug screen, then the
AI decides with the caller in front of it. Trusted callers get a call-score boost and a note; nobody's call is a buy on
its own."""
import asyncio
import json
import logging
import os
import re
import threading
import time

log = logging.getLogger("desk.callroom")

CALL_CHATS = ("Revolutionary United Front",)
# Jack's trusted callers (Tookie Oct 23-27, engine.trusted): usernames, plus display names for accounts without one
TRUSTED = ("@arabmon3y", "@tywild2", "@khunder_web3", "@That_Tgdude", "alpha ty", "klubber")
RECONNECT_SECS = 5
CATCH_UP = 50
CODE_RE = re.compile(r"^\s*(\d(?:[\s.\-]*\d){4,5})\s*$")
MINT_RE = re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])")
SESSION_KEY, CHATS_KEY, SAID_KEY = "tg_room_session", "tg_room_chats", "tg_room_said"


def parse_code(text):
    """The digits of a login code sent as '1 2 3 4 5' (or '12345', '1-2-3-4-5'), else None."""
    m = CODE_RE.match(text or "")
    return re.sub(r"\D", "", m.group(1)) if m else None


def mints_in(text):
    """Solana contract addresses in a message, in order, no repeats."""
    return list(dict.fromkeys(MINT_RE.findall(text or "")))


def match_chats(dialogs, names):
    low = [n.lower() for n in names]
    return {i: t for i, t in dialogs if t and any(n in t.lower() for n in low)}


def caller_name(sender):
    if sender is None:
        return None
    if getattr(sender, "username", None):
        return "@" + sender.username
    name = " ".join(x for x in (getattr(sender, "first_name", None), getattr(sender, "last_name", None)) if x)
    return name or getattr(sender, "title", None) or None


def trusted(caller, extra=None):
    """Is this caller on Jack's trusted list (case-insensitive; display names match as a substring)?"""
    if not caller:
        return False
    c = caller.lower()
    for t in list(TRUSTED) + list(extra or []):
        t = t.lower()
        if (t.startswith("@") and c == t) or (not t.startswith("@") and t in c):
            return True
    return False


class RoomCalls:
    """Calls waiting for the next scan, and recent calls for the AI's context. Thread-safe."""

    def __init__(self, keep_min=120):
        self.lock = threading.Lock()
        self.q = []                 # mints to look up on the next scan
        self.recent = {}            # mint -> {caller, trusted, chat, t, n}
        self.keep_s = keep_min * 60

    def add(self, mint, caller=None, chat=None, now=None):
        now = now or time.time()
        with self.lock:
            r = self.recent.get(mint)
            if r and now - r["t"] < self.keep_s:
                r["n"] += 1
                if caller and caller not in r["callers"]:
                    r["callers"].append(caller)
                    r["trusted"] = r["trusted"] or trusted(caller, _env_trusted())
                return False
            self.recent[mint] = {"caller": caller, "callers": [caller] if caller else [], "trusted": trusted(caller, _env_trusted()),
                                 "chat": chat, "t": now, "n": 1}
            if mint not in self.q:
                self.q.append(mint)
            for m in [m for m, r in self.recent.items() if now - r["t"] > self.keep_s]:
                self.recent.pop(m, None)
            return True

    def take(self):
        with self.lock:
            q, self.q = self.q, []
            return q

    def info(self, mint, now=None):
        now = now or time.time()
        with self.lock:
            r = self.recent.get(mint)
            if not r or now - r["t"] > self.keep_s:
                return None
            return {"caller": r["caller"], "callers": list(r["callers"])[:5], "trusted": r["trusted"], "chat": r["chat"],
                    "min_ago": round((now - r["t"]) / 60, 1), "times_called": r["n"]}


def _env_trusted():
    return [x.strip() for x in os.getenv("TG_TRUSTED_CALLERS", "").split(",") if x.strip()]


class Reader:
    def __init__(self, db, say, calls, env=os.environ):
        self.db, self.say, self.calls = db, say, calls
        self.api_id, self.api_hash = env.get("TG_API_ID", "").strip(), env.get("TG_API_HASH", "").strip()
        self.phone, self.password = env.get("TG_PHONE", "").strip(), env.get("TG_PASSWORD", "")
        self.loop = self.codes = self.client = None
        self.chats = {}
        self.last_ids = {}
        self.waiting = False
        self.stats = {"messages": 0, "calls": 0, "mints": 0}
        self.up = False

    def ready(self):
        return bool(self.api_id.isdigit() and self.api_hash and self.phone)

    def _get(self, k):
        try:
            return self.db.get_meta(k)
        except Exception:
            return None

    def _put(self, k, v):
        try:
            self.db.set_meta(k, v)
        except Exception:
            log.exception("callroom meta write failed")

    def names(self):
        got = self._get(CHATS_KEY)
        if got:
            return list(got)
        env = [x.strip() for x in os.getenv("TG_CALL_CHATS", "").split(",") if x.strip()]
        return env or list(CALL_CHATS)

    def set_names(self, names):
        self._put(CHATS_KEY, list(names))
        self._put(SAID_KEY, None)
        if self.loop and self.client:
            asyncio.run_coroutine_threadsafe(self._match(), self.loop)

    def start(self):
        if not self.ready():
            log.info("CALL_ROOM off: TG_API_ID / TG_API_HASH / TG_PHONE not set")
            return None
        th = threading.Thread(target=self._run, daemon=True, name="callroom")
        th.start()
        return th

    def submit_code(self, code):
        if self.waiting and self.loop and self.codes is not None:
            self.loop.call_soon_threadsafe(self.codes.put_nowait, code)
            return True
        return False

    def status(self):
        if not self.ready():
            return "Call room: off (TG_API_ID, TG_API_HASH and TG_PHONE are not set in Railway)."
        if self.waiting:
            return "Call room: waiting for your Telegram login code (send it here with spaces, like 1 2 3 4 5)."
        reading = ", ".join(sorted(self.chats.values())) or "no matching group yet (" + " / ".join(self.names()) + ")"
        return (f"Call room: {'connected' if self.up else 'reconnecting'}. Reading: {reading}. "
                f"Since start: {self.stats['calls']} calls, {self.stats['mints']} coins.")

    def _run(self):
        while True:
            began = time.time()
            try:
                asyncio.run(self._main())
            except Exception as exc:
                log.warning("CALL_ROOM error %s: %s", type(exc).__name__, str(exc)[:160])
            self.up = False
            log.info("CALL_ROOM drop after %ss", round(time.time() - began))
            time.sleep(RECONNECT_SECS)

    async def _main(self):
        from telethon import TelegramClient, events
        from telethon.sessions import StringSession
        self.loop, self.codes = asyncio.get_running_loop(), asyncio.Queue()
        self.client = TelegramClient(StringSession(self._get(SESSION_KEY) or None), int(self.api_id), self.api_hash)
        await self.client.connect()
        if not await self.client.is_user_authorized() and not await self._login():
            await self.client.disconnect()
            await asyncio.sleep(3600)
            return
        self._put(SESSION_KEY, self.client.session.save())
        await self._match()

        @self.client.on(events.NewMessage())
        async def on_message(event):
            if event.chat_id in self.chats:
                try:
                    who = caller_name(await event.get_sender())
                except Exception:
                    who = None
                self.handle(event.chat_id, event.raw_text or "", msg_id=event.id, caller=who)

        for chat, last in list(self.last_ids.items()):
            if chat in self.chats:
                async for m in self.client.iter_messages(chat, min_id=last, limit=CATCH_UP):
                    self.handle(chat, m.raw_text or "", msg_id=m.id, caller=caller_name(m.sender))
        self.up = True
        await self.client.run_until_disconnected()

    async def _login(self):
        from telethon.errors import PhoneCodeExpiredError, PhoneCodeInvalidError, SessionPasswordNeededError
        sent = await self.client.send_code_request(self.phone)
        self.waiting = True
        self.say("🔐 Telegram just sent you a login code for the call room reader. Send it here with spaces between the "
                 "digits, like 1 2 3 4 5 (Telegram cancels a code sent as one number).")
        while True:
            code = await self.codes.get()
            try:
                await self.client.sign_in(phone=self.phone, code=code, phone_code_hash=sent.phone_code_hash)
                break
            except PhoneCodeInvalidError:
                self.say("That code didn't work. Send it again with spaces, like 1 2 3 4 5.")
            except PhoneCodeExpiredError:
                sent = await self.client.send_code_request(self.phone)
                self.say("That code expired. Telegram sent a new one: send it here with spaces.")
            except SessionPasswordNeededError:
                if not self.password:
                    self.waiting = False
                    self.say("Your Telegram account has a 2-step password. Add it in Railway as TG_PASSWORD, then I'll "
                             "ask for a new code.")
                    return False
                await self.client.sign_in(password=self.password)
                break
        self.waiting = False
        return True

    async def _match(self):
        dialogs = [(d.id, d.title) async for d in self.client.iter_dialogs(limit=300) if d.is_group or d.is_channel]
        self.chats = match_chats(dialogs, self.names())
        reading = sorted(self.chats.values())
        if self.chats:
            if self._get(SAID_KEY) != reading:
                self._put(SAID_KEY, reading)
                self.say("📞 Call room reader is on. Reading: " + ", ".join(reading))
        elif self._get(SAID_KEY) != ["?"] + self.names():
            self._put(SAID_KEY, ["?"] + self.names())
            self.say("📞 Call room reader is logged in but found no group named " + " / ".join(self.names()) +
                     ". Your groups: " + "; ".join(t for _, t in dialogs[:40]) +
                     ". Reply /callgroup and part of the name, e.g. /callgroup United Front")
        log.info("CALL_ROOM reading %s", json.dumps(reading))

    def handle(self, chat_id, text, now=None, msg_id=None, caller=None):
        """A message in a call chat: every contract address in it becomes a call-bot candidate."""
        if msg_id is not None:
            if msg_id <= self.last_ids.get(chat_id, 0):
                return []
            self.last_ids[chat_id] = msg_id
        self.stats["messages"] += 1
        ms = mints_in(text)
        new = [m for m in ms if self.calls.add(m, caller=caller, chat=self.chats.get(chat_id), now=now)]
        if ms:
            self.stats["calls"] += 1
            self.stats["mints"] += len(new)
            log.info("ROOM_CALL %s", json.dumps({"chat": self.chats.get(chat_id), "caller": caller,
                                                  "trusted": trusted(caller, _env_trusted()), "mints": ms, "new": new}))
        return new
