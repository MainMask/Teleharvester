"""Stand-ins for aiogram's objects, as the bot's routers use them, recording what the bot shows. They follow aiogram:
FSMContext.clear() wipes the data and the state, get_data() gives a copy, a callback's answer() is a pop-up."""
import contextlib
import io
from datetime import datetime, timezone
from types import SimpleNamespace as ns

import conftest


class State:
    """aiogram's FSMContext."""

    def __init__(self, data=None, state=None):
        self.data, self.state, self.cleared = dict(data or {}), state, False

    async def set_state(self, state=None):
        self.state = state

    async def get_state(self):
        return getattr(self.state, "state", self.state)  # aiogram's: the state's name

    async def update_data(self, data=None, **kwargs):
        self.data.update(data or {}, **kwargs)
        return dict(self.data)

    async def set_data(self, data):
        self.data = dict(data)

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.data, self.state, self.cleared = {}, None, True


class Bot:
    """aiogram's Bot: what it sends, edits and gives out as files (`file`: a document's bytes, or an exception
    its download raises)."""

    def __init__(self, file=b"", file_path="documents/file"):
        self.file, self.file_path = file, file_path
        self.sent, self.edits, self.documents = [], [], []  # sent: (text, reply_markup)
        self.edit_markups = []  # each edit's reply_markup, by the edits' order

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.sent.append((text, reply_markup))
        return Message(text, bot=self, message_id=len(self.sent))

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        self.edit_markups.append(kwargs.get("reply_markup"))

    async def send_document(self, chat_id, document, **kwargs):
        self.documents.append(document)

    async def get_file(self, file_id, request_timeout=None):
        if isinstance(self.file, Exception):
            raise self.file
        return ns(file_path=self.file_path)

    async def download_file(self, file_path, timeout=30):
        return io.BytesIO(self.file)


class Message:
    """aiogram's Message: what the bot shows in its chat is kept — `answers` and `edits` as (text, reply_markup),
    `shown` both in order, `texts` their texts; an answer returns the message sent (its own Message)."""

    def __init__(self, text=None, document=None, *, chat_id=1, bot=None, file=b"", file_path="documents/file",
                 message_id=1):
        self.text, self.document, self.message_id = text, document, message_id
        self.entities = self.caption_entities = None  # as Telegram marks a link or an @mention: none
        self.chat, self.from_user = ns(id=chat_id), ns(id=chat_id)
        self.date, self.edit_date = datetime.now(timezone.utc), None  # as Telegram's
        self.bot = bot or Bot(file, file_path)
        self.answers, self.edits, self.shown, self.sent = [], [], [], []
        self.markups, self.documents, self.deleted = [], [], False

    @property
    def texts(self) -> list:
        return [text for text, _ in self.shown]

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append((text, reply_markup))
        self.shown.append((text, reply_markup))
        self.sent.append(Message(text, bot=self.bot, chat_id=self.chat.id))
        return self.sent[-1]

    reply = answer

    async def edit_text(self, text, reply_markup=None, **kwargs):
        self.edits.append((text, reply_markup))
        self.shown.append((text, reply_markup))
        return self

    async def edit_reply_markup(self, reply_markup=None, **kwargs):
        self.markups.append(reply_markup)

    async def answer_document(self, document, **kwargs):
        self.documents.append(document)

    async def delete(self):
        self.deleted = True


class Callback:
    """aiogram's CallbackQuery: its answer() (a pop-up when `show_alert`) is kept as (text, show_alert)."""

    def __init__(self, message=None, bot=None, data=None, user_id=1):
        self.message = message or Message(bot=bot)
        self.bot, self.data, self.from_user = bot or self.message.bot, data, ns(id=user_id)
        self.answers = []

    async def answer(self, text=None, show_alert=False, **kwargs):
        self.answers.append((text, show_alert))

    @property
    def answered(self) -> bool:
        return bool(self.answers)

    @property
    def alerts(self) -> list:
        return [text for text, _ in self.answers if text]

    @property
    def alert(self):
        """The last pop-up's text, or None."""
        return next((text for text, show_alert in reversed(self.answers) if show_alert), None)


class Storage:
    """A project's workers as a function sees them (modules/storages/sessions_storage.SessionsStorage), offline:
    `sessions` the clients, no file behind them."""
    home = property(lambda self: conftest.home())

    def __init__(self, sessions=()):
        self.sessions = list(sessions)
        self.forgotten = []
        self.jsessions_paths = {}

    @contextlib.asynccontextmanager
    async def ainitialize_session(self, session):
        yield

    def forget_session(self, path):
        self.forgotten.append(path)

    def get_session_path(self, session):
        return None

    def remember_username(self, session, username):
        pass

    def remember_name(self, session, first_name, last_name):
        pass


def full_user(bio="", channel=None):
    """users.getFullUser's answer: the worker's `bio`, `channel` the username of the channel in its profile (None:
    none)."""
    return ns(users=[ns(premium=False)], chats=[ns(id=50, username=channel)],
              full_user=ns(about=bio, personal_channel_id=50 if channel else None))


class Session:
    """A worker's Telethon client: its requests and messages succeed, and are kept."""

    def __init__(self, name="A"):
        self.name = name
        self.requests = []

    async def get_me(self):
        return ns(first_name=self.name, last_name=None, id=1, phone="12025550123")

    def __call__(self, request):
        async def _c():
            self.requests.append(request)
            return full_user() if type(request).__name__ == "GetFullUserRequest" else "ok"
        return _c()

    async def send_message(self, *a, **k):
        self.requests.append(("send_message", a, k))
        return "ok"


class Worker:
    """A worker's Telethon client that is `me`: its requests and messages kept, nothing answered."""

    def __init__(self, me):
        self.me, self.requests = me, []

    async def get_me(self):
        return self.me

    async def __call__(self, request):
        self.requests.append(request)

    async def send_message(self, *args, **kwargs):
        self.requests.append(args)

    async def get_input_entity(self, peer):  # a private link's chat, from the cache
        return peer


class Pool:
    """A project's WorkerPool as a job sees it: run() hands the job these workers (as WorkerPool.delegate)."""

    def __init__(self, workers=()):
        self.workers = list(workers)

    async def run(self, instance, bot_function, factory, report, only=None):
        instance.sessions = self.workers
        await factory(instance)


SPAMBOT_CLEAN = "Good news, no limits are currently applied."
SPAMBOT_FOREVER = "Unfortunately...\nyou are limited forever."


def app_config(**values):
    """help.getAppConfig's answer with these keys (freeze_since_date=…, …)."""
    from telethon.tl.types import JsonNumber, JsonObject, JsonObjectValue, JsonString

    return ns(config=JsonObject([JsonObjectValue(key, JsonString(value) if isinstance(value, str) else
                                                 JsonNumber(value)) for key, value in values.items()]))


class SpamBotSession:
    """A worker @SpamBot can be asked about (it answers `reply`); `dead`: a banned / logged-out account (me=None);
    `frozen`: its app config's freeze_* keys. It records what it was asked to add; `people`: {username: user id} a
    base row's username resolves to."""
    people: dict = {}

    def __init__(self, uid, tmp_path, reply=SPAMBOT_CLEAN, dead=False, frozen=None):
        self.uid, self.path, self.sent, self.added = uid, str(tmp_path / "sessions" / f"w{uid}.jsession"), [], []
        self.reply, self.dead, self.frozen = reply, dead, frozen or {}
        self.session = ns(_entities=set())

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def get_me(self):
        return None if self.dead else ns(id=self.uid, username=f"w{self.uid}", first_name="w", last_name=None)

    async def get_input_entity(self, username):
        return ns(username=username, user_id=self.people.get(username))

    async def __call__(self, request):
        from telethon.tl.functions.help import GetAppConfigRequest

        if isinstance(request, GetAppConfigRequest):
            return app_config(**self.frozen)
        self.added.append(request.id)

    def conversation(self, *_):
        reply = self.reply

        class _Conv:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def send_message(self, text):
                pass

            async def get_response(self):
                return ns(message=reply)

        return _Conv()


def spambot_storage(monkeypatch, tmp_path, sessions):
    """A real SessionsStorage over these SpamBotSessions, the @SpamBot preflight on (conftest stubs it)."""
    from functions.base.base import BaseFunction
    from modules.storages.sessions_storage import SessionsStorage

    monkeypatch.setattr(BaseFunction, "check_workers", conftest.REAL_CHECK_WORKERS)
    (tmp_path / "sessions").mkdir(exist_ok=True)
    storage = SessionsStorage(str(tmp_path / "sessions"), 1, "x", home=conftest.home())
    for s in sessions:
        open(s.path, "w").write("x")
        storage.full_sessions[s.path] = s
        storage.jsessions_paths[s.path] = ns(account=ns(
            account=ns(user_id=s.uid, username=None, first_name="w", last_name=None, added_at=0),  # long with the bot
            save=lambda path: None, registered_at=None, registration_month=None))
    return storage


def write_jsession(directory, phone, username):
    """A worker's .jsession in `directory` (a Path), as an import writes it: id `phone`, a valid string session."""
    from telethon.crypto import AuthKey
    from telethon.sessions import StringSession

    from modules.types.account_settings import AccountSettings

    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(bytes(256))
    AccountSettings.from_dict({
        "auth_key": session.save(),
        "account": {"first_name": "W", "last_name": "", "user_id": int(phone),
                    "added_at": 0.0, "phone_number": phone, "username": username},
        "application": {"api_id": 6, "api_hash": "h", "device_name": "PC", "app_version": "1",
                        "sdk": "Linux", "lang_pack": "tdesktop", "system_lang_code": "en"},
        "proxy": None,
    }).save(str(directory / f"{phone}.jsession"))


WORKER_PATH = "sessions/w.jsession"  # worker_pool's one worker by default


def worker_pool(*paths):
    """bot/services/delegation.WorkerPool over a storage holding these session paths (one by default)."""
    from bot.services.delegation import WorkerPool

    paths = paths or (WORKER_PATH,)
    clients = [object() for _ in paths]
    by_client = dict(zip(map(id, clients), paths, strict=True))
    return WorkerPool(ns(sessions=clients, jsessions_paths={}, home=conftest.home(),
                         directory=f"{conftest.home()}/sessions", get_session_path=lambda c: by_client[id(c)]))


async def borrow_offline(pool, client, path, work, timeout):
    """delegation.borrow without connecting the stub clients: the account is busy meanwhile."""
    pool.borrowed[path] += 1
    try:
        return await work()
    finally:
        pool.borrowed[path] -= 1


def record_scrapes(monkeypatch, behaviour=None):
    """The bot's scrapes run no scraper: each do_scrape's params recorded; behaviour(params) may raise to end the
    run."""
    import asyncio

    from bot.routers import scraping as router
    from bot.services import scraping

    calls = []

    async def do_scrape(creds, params):
        calls.append(params)
        if behaviour is not None:
            result = behaviour(params)
            if asyncio.iscoroutine(result):
                await result

    monkeypatch.setattr(scraping, "do_scrape", do_scrape)
    monkeypatch.setattr(scraping, "dir_snapshot", lambda path: {})
    monkeypatch.setattr(scraping, "new_files", lambda path, before, prefixes: [])
    monkeypatch.setattr(router.scrape, "build_credentials", lambda client: None)
    return calls


def collect():
    """A report callback and the lines it got."""
    lines = []

    async def report(text):
        lines.append(text)
    return lines, report


async def no_sleep(*args, **kwargs):
    return None


def buttons(markup) -> list:
    return [button for row in markup.inline_keyboard for button in row]


def button_texts(markup) -> list:
    return [button.text for button in buttons(markup)]


def go(chat: int = 1):
    """▶️ Запустить under the run's summary the chat awaits (bot/routers/_common.ask_go), as if tapped: its run starts
    (the slot's freedom, the step: bot/routers/mailing.run_go's, tested there)."""
    import asyncio

    from bot.routers._common import take_go

    start = take_go(chat)
    assert start is not None, "no run awaits ▶️ Запустить"
    asyncio.run(start())
