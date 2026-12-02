"""Login codes and adding an account by phone (modules/login.py, bot/services/login.py,
bot/routers/login.py; the codes, from an account's card: bot/routers/accounts/card.py)."""

import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as ns

import pytest
from telethon import errors
from telethon.tl.types.auth import SentCodeTypeApp

from bot.callbacks import MenuAction, MenuCB
from bot.routers import accounts
from bot.routers import login as router
from bot.routers._common import STALE_BUTTON
from bot.services import login as logins
from bot.services.delegation import Interrupted
from bot.states import AddByPhone
from modules import login as sign_in
from modules.generators.windows import WindowsAPI
from modules.generators.telegram_android import TelegramAppAPI
from modules.types.proxy import Proxy

import conftest
from fakes import Callback, Message, State

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_logins(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(logins, "_logins", {})


# --- login codes -----------------------------------------------------------------

def test_code_extraction_and_spacing():
    assert sign_in.extract_code("Login code: 12345. Do not give this code to anyone") == "12345"
    assert sign_in.extract_code("Код для входа в Telegram: 654321") == "654321"
    assert sign_in.extract_code("no code 1234 or 1234567") is None
    assert sign_in.spaced("12345") == "1 2 3 4 5"


def test_only_codes_of_the_last_minutes():
    messages = [ns(message="Login code: 11111", date=NOW - timedelta(minutes=2)),
                ns(message="Login code: 22222", date=NOW - timedelta(minutes=40)),
                ns(message="New login from Linux", date=NOW)]
    assert sign_in.recent_codes(messages, NOW) == [("11111", NOW - timedelta(minutes=2))]


class _Worker:
    def __init__(self, messages=()):
        self.messages, self.connected = list(messages), False
        self.session = ns(_entities={1})

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def iter_dialogs(self, limit):
        yield ns(entity=ns(id=42))
        yield ns(entity=ns(id=sign_in.SERVICE_ID))

    async def get_messages(self, entity, limit):
        assert entity.id == sign_in.SERVICE_ID
        return self.messages


def _pool(busy=False, scraping=None):
    return ns(busy=lambda path: busy, scraping=scraping, borrowed=Counter(),
              scraped=lambda path: scraping is not None and scraping.path == path)


def test_free_worker_read_then_disconnected_and_cache_cleared():
    worker = _Worker([ns(message="Login code: 12345", date=datetime.now(timezone.utc))])
    codes = asyncio.run(logins.fetch_codes(_pool(), worker, "sessions/w.jsession"))
    assert [code for code, _ in codes] == ["12345"]
    assert not worker.connected and worker.session._entities == set()


def test_busy_worker_stays_connected():
    worker = _Worker()
    asyncio.run(logins.fetch_codes(_pool(busy=True), worker, "sessions/w.jsession"))
    assert worker.connected  # its job (or the auto-reply) disconnects it


def test_an_account_is_busy_while_its_codes_are_read():
    """A scrape must not start on it meanwhile: its own client would share the key."""
    from bot.services.delegation import WorkerPool

    pool, seen = WorkerPool(ns(sessions=[], get_session_path=lambda c: None)), []

    class _Watched(_Worker):
        async def get_messages(self, entity, limit):
            seen.append(pool.busy("personal_sessions/me.jsession"))
            return []
    worker = _Watched()
    asyncio.run(logins.fetch_codes(pool, worker, "personal_sessions/me.jsession"))
    assert seen == [True] and not pool.busy("personal_sessions/me.jsession") and not worker.connected


def test_a_double_refresh_keeps_the_account_connected_until_the_last_read():
    """Two 🔄 at once on one account: the first read to end must not disconnect the second."""
    from bot.services.delegation import WorkerPool

    pool = WorkerPool(ns(sessions=[], get_session_path=lambda c: None))
    path = "sessions/w.jsession"
    code = ns(message="Login code: 12345", date=datetime.now(timezone.utc))

    class _Slow(_Worker):
        async def get_messages(self, entity, limit):
            await asyncio.sleep(0)  # both reads are in flight here
            assert self.connected  # the other read has not disconnected it
            return [code]
    worker = _Slow()

    async def both():
        return await asyncio.gather(logins.fetch_codes(pool, worker, path), logins.fetch_codes(pool, worker, path))
    first, second = asyncio.run(both())
    assert first == second and len(first) == 1
    assert not worker.connected and not pool.busy(path) and path not in pool.borrowed


def test_a_borrowed_read_cut_by_a_release_is_an_exception_the_button_takes():
    """A job's end cancels the borrowed client's request: Interrupted, not a CancelledError that would end the
    handler's task — the account is freed all the same."""
    class _Cut(_Worker):
        async def get_messages(self, entity, limit):
            raise asyncio.CancelledError

    pool, worker = _pool(), _Cut()
    with pytest.raises(Interrupted):
        asyncio.run(logins.fetch_codes(pool, worker, "sessions/w.jsession"))
    assert not pool.borrowed and not worker.connected


def test_a_read_cut_by_a_release_says_so(monkeypatch):
    """A job's end disconnects the account mid-read: Telethon cancels the request; the button answers."""
    async def cut(pool, client, path):
        raise Interrupted()
    monkeypatch.setattr(logins, "fetch_codes", cut)
    account = ns(path="sessions/w.jsession", label="W", client=_Worker())
    text, markup = asyncio.run(accounts.card._codes(_pool(), account, 0))
    assert "соединение прервано" in text and markup is not None


def test_scraping_worker_is_not_connected():
    worker = _Worker()
    account = ns(path="sessions/w.jsession", label="W", client=worker)
    text, _ = asyncio.run(accounts.card._codes(_pool(scraping=ns(path=account.path)), account, 0))
    assert "занят парсингом" in text and not worker.connected


def test_codes_text_spaces_digits():
    text = accounts.card._codes_text(ns(label="Ann (@ann)"), [("12345", NOW - timedelta(minutes=3))], NOW)
    assert "<code>1 2 3 4 5</code> · 3 мин назад" in text and "12345" not in text


# --- adding by phone ---------------------------------------------------------------

def test_phone_and_code_parsing():
    assert sign_in.normalize_phone("+7 (999) 123-45-67") == "79991234567"
    assert sign_in.normalize_phone("12345") is None
    assert sign_in.code_digits("1 2-3 4 5") == "12345"
    assert sign_in.code_digits("abc") is None


class _Client:
    def __init__(self, sign_in_errors=(), me=None):
        self.errors = list(sign_in_errors)  # raised by the sign_in calls, in turn
        self.me = me or ns(id=555, phone="79991234567", first_name="Ann", last_name=None, username="ann")
        self.connected = self.logged_out = False
        self.codes_sent = 0
        self.signed, self.requests = [], []
        self.setup_error = None  # raised by every request of the new worker's setup
        self.api_id, self.api_hash = 6, "hash"
        self._init_request = ns(device_model="Pixel", app_version="8.8.5", system_version="10 Q (29)",
                                system_lang_code="en", lang_pack="")
        self.session = ns(save=lambda: "KEY")

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def send_code_request(self, phone):
        self.codes_sent += 1
        return ns(type=SentCodeTypeApp(length=5))

    async def sign_in(self, phone=None, code=None, password=None):
        self.signed.append((code, password))
        if self.errors:
            raise self.errors.pop(0)
        return self.me

    async def log_out(self):
        self.logged_out = True

    async def __call__(self, request):
        self.requests.append(request)
        if self.setup_error:
            raise self.setup_error


class _Storage:
    directory = "sessions"
    home = property(lambda self: conftest.home())

    def __init__(self, phones=(), proxies=()):
        self.phones = set(phones)
        self.jsessions_paths = {f"p{i}": ns(account=ns(proxy=p)) for i, p in enumerate(proxies)}
        self.added = []

    def is_phone_exists(self, phone):
        return phone in self.phones

    def add_jsession(self, path):
        self.added.append(path)
        return object()


POOL_PROXY = Proxy("socks5", "9.9.9.9", 1080, None, None)


def _start(monkeypatch, client, storage=None, personal=None, proxy=POOL_PROXY, role="worker", data=None):
    """phone_input with `client` as the new sign-in's client (its proxy: client.proxy); (state, pool, msg)."""
    storage = storage or _Storage()
    pool = ns(storage=storage, count=lambda: len(storage.added))

    def new_client(p, phone):
        client.proxy = p
        return client, ns(lang_pack="android")
    monkeypatch.setattr(sign_in, "new_client", new_client)
    monkeypatch.setattr(sign_in.tdata_import, "load_proxies", lambda path: [proxy] if proxy else [])
    state, msg = State({"role": role, **(data or {})}), Message("+7 999 123 45 67", chat_id=7)

    async def go():
        await router.phone_input(msg, state, pool, personal)
    asyncio.run(go())
    return state, pool, msg


def _send(handler, text, state, pool, personal=None):
    msg = Message(text, chat_id=7)

    async def go():
        await handler(msg, state, pool, personal)
    asyncio.run(go())
    return msg


def test_signs_in_saves_and_joins_the_pool(monkeypatch, tmp_path):
    proxy = Proxy("socks5", "1.1.1.1", 1080, "u", "p")
    client = _Client()
    state, pool, msg = _start(monkeypatch, client, proxy=proxy)
    assert state.state == AddByPhone.code and client.codes_sent == 1 and "1 2 3 4 5" in msg.texts[-1]

    reply = _send(router.code_input, "1 2-3 4 5", state, pool)

    assert client.signed == [("12345", None)] and reply.deleted
    saved = json.loads((tmp_path / "sessions" / "79991234567.jsession").read_text())
    assert saved["auth_key"] == "KEY" and saved["proxy"]["ip"] == "1.1.1.1" and saved["password"] is None
    assert saved["own_key"] is True  # signed in by the bot: its key no seller has, no reissue needed
    assert saved["application"]["lang_pack"] == "android" and saved["account"]["user_id"] == 555
    assert pool.storage.added == ["sessions/79991234567.jsession"]
    assert logins._logins == {} and not client.connected and state.cleared
    assert "Воркер добавлен" in reply.texts[-1]
    # set up as an imported worker: no personal channel, the number hidden
    assert client.requests == [request for _, request in sign_in.tdata_import.NEW_WORKER_SETUP]


def test_a_worker_s_batch_is_asked_first_and_kept_only_once_it_is_in(monkeypatch, tmp_path):
    from bot.callbacks import MenuAction, MenuCB
    from modules import batches, costs

    callback, state = Callback(), State()
    monkeypatch.setattr(sign_in.tdata_import, "load_proxies", lambda path: [POOL_PROXY])
    asyncio.run(router.phone_role(callback, MenuCB(action=MenuAction.BY_PHONE), state, ns(project_id=3),
                                  ns(storage=ns(home=conftest.home()))))
    assert state.state == AddByPhone.batch and "🏷 партия" in callback.message.texts[-1]
    msg = Message("50 ПродавецX")
    asyncio.run(router.batch_typed(msg, state))
    assert state.state == AddByPhone.phone and state.data["batch"] == ["ПродавецX", 50]
    assert "🏷 ПродавецX · 💸 50" in msg.texts[-1] and costs.load(conftest.home()) == []  # not in yet: nothing spent

    client = _Client()
    monkeypatch.setattr(sign_in, "new_client", lambda p, phone: (client, ns(lang_pack="android")))
    monkeypatch.setattr(sign_in.tdata_import, "load_proxies", lambda path: [POOL_PROXY])
    storage = _Storage()
    pool = ns(storage=storage, count=lambda: len(storage.added))
    _send(router.phone_input, "+7 999 123 45 67", state, pool)
    reply = _send(router.code_input, "12345", state, pool)
    assert "🏷 Партия: ПродавецX · 💸 50 ₽ в расходах проекта" in reply.texts[-1]
    assert costs.load(conftest.home())[0]["note"] == "аккаунты: ПродавецX"
    assert batches._load()["accounts"]["555"] == {"batch": "ПродавецX"}

    msg = Message("-5 ошибка")
    asyncio.run(router.batch_typed(msg, State(state=AddByPhone.batch)))
    assert msg.texts[-1] == batches.BAD_PRICE


def test_a_personal_account_is_asked_no_batch():
    from bot.callbacks import MenuAction, MenuCB

    callback, state = Callback(), State()
    asyncio.run(router.phone_role(callback, MenuCB(action=MenuAction.PERSONAL), state, ns(project_id=3), ns()))
    assert state.state == AddByPhone.phone


def test_what_the_setup_missed_is_in_the_summary(monkeypatch, tmp_path):
    client = _Client()
    client.setup_error = RuntimeError("FLOOD")
    state, pool, _ = _start(monkeypatch, client)

    reply = _send(router.code_input, "12345", state, pool)

    assert pool.storage.added == ["sessions/79991234567.jsession"]  # added all the same
    assert "Воркер добавлен" in reply.texts[-1] and "⚠️ не удалось скрыть номер: FLOOD" in reply.texts[-1]


def test_a_hung_setup_is_timed_out_and_told(monkeypatch, tmp_path):
    monkeypatch.setattr(sign_in, "FETCH_TIMEOUT", 0.01)

    async def hang(client, phone):
        await asyncio.sleep(1)
    monkeypatch.setattr(sign_in.tdata_import, "set_up_new_worker", hang)
    state, pool, _ = _start(monkeypatch, _Client())

    reply = _send(router.code_input, "12345", state, pool)

    assert pool.storage.added == ["sessions/79991234567.jsession"]
    assert "⚠️ Telegram не ответил" in reply.texts[-1] and "не настроены" in reply.texts[-1]


def test_two_step_password(monkeypatch, tmp_path):
    client = _Client([errors.SessionPasswordNeededError(request=None),
                      errors.PasswordHashInvalidError(request=None)])
    state, pool, _ = _start(monkeypatch, client)

    asked = _send(router.code_input, "12345", state, pool)
    assert state.state == AddByPhone.password
    assert asked.texts[-1].startswith("<b>🔐 Пароль 2FA</b> — ")  # a prompt's bold title, as every one's
    wrong = _send(router.password_input, "bad", state, pool)
    assert "Неверный пароль" in wrong.texts[-1] and wrong.deleted
    _send(router.password_input, " my pass ", state, pool)

    saved = json.loads((tmp_path / "sessions" / "79991234567.jsession").read_text())
    assert saved["password"] == " my pass " and client.signed[-1] == (None, " my pass ")


def test_wrong_code_keeps_the_sign_in(monkeypatch):
    client = _Client([errors.PhoneCodeInvalidError(request=None)])
    state, pool, _ = _start(monkeypatch, client)
    reply = _send(router.code_input, "11111", state, pool)
    assert "Неверный код" in reply.texts[-1] and 7 in logins._logins and client.connected


def test_expired_code_offers_a_new_one(monkeypatch):
    client = _Client([errors.PhoneCodeExpiredError(request=None)])
    state, pool, _ = _start(monkeypatch, client)
    reply = _send(router.code_input, "11111", state, pool)
    assert "истёк" in reply.texts[-1] and 7 in logins._logins

    callback = Callback(Message(chat_id=7))
    asyncio.run(router.phone_resend(callback, state))
    assert client.codes_sent == 2 and state.state == AddByPhone.code
    # in the prompt's place: one prompt, however many times the code is sent anew
    assert callback.message.answers == [] and callback.message.edits[-1][0].startswith("📨 Новый код отправлен (")


def test_a_resend_after_the_flow_was_left_ends_the_sign_in(monkeypatch):
    client = _Client()
    state, _, _ = _start(monkeypatch, client, role=sign_in.PERSONAL)
    asyncio.run(state.clear())  # a menu button: the role is gone, the sign-in still waits

    callback = Callback(Message(chat_id=7))
    asyncio.run(router.phone_resend(callback, state))
    # no code step without its role: a personal account would be saved as a worker
    assert state.state is None and client.codes_sent == 1
    assert "Вход устарел" in callback.message.texts[-1]
    assert 7 not in logins._logins and not client.connected


def test_a_hung_resend_is_timed_out(monkeypatch):
    monkeypatch.setattr(sign_in, "FETCH_TIMEOUT", 0.01)
    client = _Client()
    state, _, _ = _start(monkeypatch, client)

    async def hang(phone):
        await asyncio.sleep(1)
    client.send_code_request = hang
    callback = Callback(Message(chat_id=7))
    asyncio.run(router.phone_resend(callback, state))
    assert callback.message.texts[-1] == "⚠️ Код не отправлен: TimeoutError." and 7 in logins._logins


def test_a_hung_sign_in_is_timed_out(monkeypatch):
    """A dead proxy after the code was sent: the code's step ends with a reason, not unanswered."""
    client = _Client()
    state, pool, _ = _start(monkeypatch, client)
    monkeypatch.setattr(sign_in, "FETCH_TIMEOUT", 0.01)

    async def hang(phone=None, code=None, password=None):
        await asyncio.sleep(1)
    client.sign_in = hang
    reply = _send(router.code_input, "1 2 3 4 5", state, pool)
    assert reply.texts[-1] == "⚠️ Вход не удался: Telegram не ответил вовремя"
    assert state.cleared and 7 not in logins._logins and not client.connected


@pytest.mark.parametrize("where", ["workers", "personal"])
def test_known_number_gets_no_code(monkeypatch, where):
    client = _Client()
    storage = _Storage(phones={"79991234567"}) if where == "workers" else _Storage()
    personal = _Storage(phones={"+79991234567"}) if where == "personal" else None
    state, _, msg = _start(monkeypatch, client, storage=storage, personal=personal)
    assert client.codes_sent == 0 and not client.connected and state.cleared
    assert logins._logins == {}


def test_full_proxies_get_no_code(monkeypatch):
    proxy = Proxy("socks5", "1.1.1.1", 1080, None, None)
    client = _Client()
    state, _, msg = _start(monkeypatch, client, storage=_Storage(proxies=[proxy] * 5), proxy=proxy)
    assert client.codes_sent == 0 and "прокси заняты" in msg.texts[-1]


def test_a_file_on_disk_is_not_overwritten(monkeypatch, tmp_path):
    # the account is not loaded (its connect failed at the menu's start), but its file is there
    (tmp_path / "sessions").mkdir()
    existing = tmp_path / "sessions" / "79991234567.jsession"
    existing.write_text("OLD")
    client = _Client()
    state, pool, _ = _start(monkeypatch, client)
    reply = _send(router.code_input, "12345", state, pool)
    assert existing.read_text() == "OLD" and client.logged_out and pool.storage.added == []
    assert "не сохранён" in reply.texts[-1]


def test_personal_account_found_after_sign_in_is_logged_out(monkeypatch, tmp_path):
    client = _Client()
    personal = _Storage()
    personal.jsessions_paths = {"p": ns(account=ns(account=ns(user_id=555)))}
    state, pool, _ = _start(monkeypatch, client, personal=personal)
    _send(router.code_input, "12345", state, pool, personal)
    assert client.logged_out and pool.storage.added == [] and not (tmp_path / "sessions").exists()


def test_the_role_is_asked_before_the_number():
    callback = Callback(Message(chat_id=7))
    state = State()
    asyncio.run(router.phone_role(callback, MenuCB(action=MenuAction.PERSONAL, project=1), state, ns(project_id=1),
                                  ns()))
    assert state.state == AddByPhone.phone and state.data == {"role": "personal", "project": 1}  # its ⬅️ at the end


def test_personal_signs_in_without_a_proxy_and_stays_out_of_the_pool(monkeypatch, tmp_path):
    proxy = Proxy("socks5", "1.1.1.1", 1080, "u", "p")
    client, personal = _Client(), _Storage()
    state, pool, _ = _start(monkeypatch, client, personal=personal, proxy=proxy, role="personal")
    reply = _send(router.code_input, "1 2 3 4 5", state, pool, personal)

    saved = json.loads((tmp_path / "personal_sessions" / "79991234567.jsession").read_text())
    assert saved["proxy"] is None and saved["account"]["user_id"] == 555
    assert personal.added == [str(tmp_path / "personal_sessions" / "79991234567.jsession")]
    assert pool.storage.added == []
    assert not (tmp_path / "sessions").exists() and "Личный аккаунт добавлен" in reply.texts[-1]
    assert client.requests == []  # the main account's profile is left as it is


def test_personal_2fa_password_is_not_kept(monkeypatch, tmp_path):
    client, personal = _Client([errors.SessionPasswordNeededError(request=None)]), _Storage()
    state, pool, _ = _start(monkeypatch, client, personal=personal, role="personal")
    _send(router.code_input, "12345", state, pool, personal)
    reply = _send(router.password_input, "secret", state, pool, personal)

    saved = json.loads((tmp_path / "personal_sessions" / "79991234567.jsession").read_text())
    assert saved["password"] is None and "пароль не сохранён" in reply.texts[-1]


@pytest.mark.parametrize("where", ["workers", "personal"])
def test_known_number_gets_no_personal_code(monkeypatch, where):
    client = _Client()
    storage = _Storage(phones={"79991234567"}) if where == "workers" else _Storage()
    personal = _Storage(phones={"+79991234567"}) if where == "personal" else _Storage()
    state, _, msg = _start(monkeypatch, client, storage=storage, personal=personal, role="personal")
    assert client.codes_sent == 0 and state.cleared and logins._logins == {}


def test_cancel_closes_the_sign_in_at_once(monkeypatch):
    from bot.routers import menu

    client = _Client()
    state, pool, _ = _start(monkeypatch, client)
    assert client.connected and 7 in logins._logins

    class _FormState(State):
        async def get_state(self):
            return AddByPhone.code.state

    msg = Message("/cancel", chat_id=7)
    asyncio.run(menu.cancel(msg, _FormState(), manager=ns(active=False)))
    assert not client.connected and logins._logins == {} and msg.texts[-1] == "Отменено."


def test_abandoned_sign_in_is_closed(monkeypatch):
    monkeypatch.setattr(logins, "LOGIN_TIMEOUT", 0)
    client = _Client()

    async def go():
        logins.open_login(7, sign_in.Login(client, "79991234567", None, ns(lang_pack="")))
        client.connected = True
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert logins._logins == {} and not client.connected


@pytest.mark.parametrize("meanwhile", ["cancelled", "another number"])
def test_a_number_left_during_the_country_check_asks_no_code(monkeypatch, meanwhile):
    """✖️ (or a newer number) while the pool's countries are checked: this number's sign-in goes no further."""
    client = _Client()
    state = State({"role": "worker"})

    async def ensure(home, before=None):  # the operator acts while it runs
        if meanwhile == "cancelled":
            await state.clear()
        else:
            await state.update_data(checking="newer")

    monkeypatch.setattr(router.proxy_geo, "ensure", ensure)
    monkeypatch.setattr(sign_in, "new_client", lambda p, phone: pytest.fail("no sign-in client for a dropped number"))
    msg = Message("+7 999 123 45 67", chat_id=7)
    asyncio.run(router.phone_input(msg, state, ns(storage=_Storage(), count=lambda: 0), None))
    assert client.codes_sent == 0 and msg.texts == []


def test_an_old_resend_button_at_the_password_step_is_stale():
    from bot.routers import login

    state = State({"role": "worker"})
    state.state = AddByPhone.password
    callback = Callback()
    asyncio.run(login.phone_resend(callback, state))
    assert callback.alerts == [STALE_BUTTON] and callback.message.shown == []
    assert state.state == AddByPhone.password  # the sign-in stays at its password, no new code asked


class TestGenerators:
    def test_the_versions_speak_telethon_s_layer(self):
        """An app version of another MTProto layer than the one Telethon announces is a mismatch Telegram sees:
        a Telethon update needs the apps' versions of its layer (the generators' comments say where to read it)."""
        from telethon.tl.alltlobjects import LAYER
        assert LAYER == WindowsAPI.LAYER == TelegramAppAPI.LAYER

    def test_windows(self):
        for _ in range(50):
            device, system, version = WindowsAPI.profile()
            assert system in dict(WindowsAPI.devices)[device] and version in WindowsAPI.app_versions
        # as TDesktop names a device: at most 15 characters, an HP one at most 32
        assert all(len(name) <= (32 if name.startswith("HP ") else 15) for name, _ in WindowsAPI.devices)

    def test_an_android_s_system_is_one_its_device_runs(self):
        for _ in range(50):
            device, system, version = TelegramAppAPI.profile()
            assert system in {f"SDK {sdk}" for sdk in dict(TelegramAppAPI.devices)[device]}
            assert version in TelegramAppAPI.app_versions

    def test_system_lang_code_is_the_number_s_country_s(self):
        # as each app sends it: Android's locale lower-cased, Windows' UI language's name
        assert TelegramAppAPI.system_lang_code("79161234567") == "ru-ru"  # Russia
        assert WindowsAPI.system_lang_code("+77011234567") == "ru-RU"  # Kazakhstan
        assert TelegramAppAPI.system_lang_code("380501234567") == "en-us"
        assert WindowsAPI.system_lang_code(None) == WindowsAPI.system_lang_code("seller_file") == "en-US"

    @pytest.mark.parametrize("system, app", [("ru-RU", "ru"), ("ru-ru", "ru"), ("en-US", "en"),
                                             ("ru", "ru"), ("zh-hans", "zh-hans")])  # an older account's: as it is
    def test_the_app_s_language_is_the_system_s(self, system, app):
        from modules.generators.application import lang_code
        assert lang_code(system) == app

    def test_a_new_client_sends_its_app_s_lang_pack(self, monkeypatch):
        """Telethon sends none ("for official apps only"): an official api_id without it is no official app."""
        for generator in sign_in.GENERATORS:
            monkeypatch.setattr(sign_in.random, "choice", lambda items, generator=generator: (
                generator if items is sign_in.GENERATORS else items[0]))
            client, _ = sign_in.new_client(None, "79161234567")
            init = client._init_request
            assert (init.lang_pack, init.lang_code) == (generator.lang_pack, "ru")
            assert init.system_lang_code == generator.system_lang_code("79161234567")


def test_telegram_s_captcha_is_told_in_plain_words():
    err = errors.RPCError(None, "RECAPTCHA_CHECK_signup__6LdcRsEqAAAAAHUaNCc1GUe47g5jKlOzbJJiyIZt", 403)
    text = sign_in.send_error(err)
    assert "капчу" in text and "IP сервера" in text and "📎 Из файлов" in text and "RECAPTCHA" not in text


def test_a_worker_is_refused_while_the_project_has_no_proxies(monkeypatch):
    """Its first login never from the server's IP: no code is asked."""
    client = _Client()
    state, pool, msg = _start(monkeypatch, client, proxy=None)
    assert client.codes_sent == 0 and pool.storage.added == []
    assert sign_in.tdata_import.NO_PROXIES in msg.texts[-1] and "🌐 Прокси" in msg.texts[-1]


def test_with_no_proxies_a_worker_is_warned_and_added_without_one_only_if_chosen(monkeypatch):
    from bot.callbacks import NavCB

    monkeypatch.setattr(sign_in.tdata_import, "load_proxies", lambda path: [])
    callback, state = Callback(), State()
    asyncio.run(router.phone_role(callback, MenuCB(action=MenuAction.BY_PHONE), state, ns(project_id=3),
                                  ns(storage=ns(home=conftest.home()))))
    text, markup = callback.message.shown[-1]
    assert state.state == AddByPhone.no_proxy and "нет прокси" in text and "IP сервера" in text
    buttons = [button for row in markup.inline_keyboard for button in row]
    assert [b.text for b in buttons] == ["🌐 Загрузить прокси", "⚠️ Добавить без прокси", "✖️ Отмена"]
    assert NavCB.unpack(buttons[0].callback_data).project == 3

    chosen = Callback()
    asyncio.run(router.no_proxy_chosen(chosen, state))
    assert state.state == AddByPhone.batch and state.data["no_proxy"] is True
    assert "🏷 партия" in chosen.message.edits[-1][0]  # in the warning's place

    client = _Client()
    state, pool, msg = _start(monkeypatch, client, proxy=None, data={"no_proxy": True})
    assert client.codes_sent == 1 and client.proxy is None  # the code asked, from the server's IP
