"""A worker's reserve (modules/login.py; 🔐 Безопасность's and the warmup's 🛟 Запасная сессия): every other session
ended, the current key put aside cold, a new working one signed in through it; once Telegram ends the working key, a
new one through the reserve (the status check); 📴 Выйти с устройств leave it be."""
import asyncio
import datetime
import json
import os
from types import SimpleNamespace as ns

import pytest
from telethon import errors
from telethon.crypto import AuthKey
from telethon.sessions import StringSession
from telethon.tl.types.auth import SentCodeTypeApp

from modules import login, restricted_workers
from modules.storages.sessions_storage import SessionsStorage

import conftest
from fakes import collect

T0, T1, T2 = (datetime.datetime(2026, 11, day, tzinfo=datetime.timezone.utc) for day in (1, 10, 20))


def _key(byte: int) -> str:
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(bytes([byte]) * 256)
    return session.save()


OLD, NEW, RESERVE = _key(1), _key(2), _key(3)


def _auth(hash_, created, unconfirmed=None):
    return ns(hash=hash_, date_created=created, api_id=1, ip="1.2.3.4", device_model="d", platform="p",
              unconfirmed=unconfirmed)


class _Client:
    """A client of the account: the authorizations it lists, its password state, the ones it confirmed; a new
    sign-in's too: once signed in, listed by the client it signed in through (`seen_by`) — unconfirmed."""

    def __init__(self, authorizations=(), has_password=True, dead=False, fresh=False, key=NEW, user_id=1,
                 seen_by=None):
        self.authorizations, self.has_password, self.dead, self.fresh = list(authorizations), has_password, dead, fresh
        self.user_id, self.requests, self.reset, self.signed, self.confirmed = user_id, [], [], [], []
        self.connected = self.logged_out = False
        self.session = ns(save=lambda: key)
        self.seen_by = seen_by

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def __call__(self, request):
        name = type(request).__name__
        self.requests.append(name)
        if self.dead:
            raise errors.AuthKeyUnregisteredError(request=None)
        if name == "GetPasswordRequest":
            return ns(has_password=self.has_password)
        if name == "GetAuthorizationsRequest":
            return ns(authorizations=self.authorizations)
        if name == "ResetAuthorizationRequest":
            if self.fresh:
                raise errors.FreshResetAuthorisationForbiddenError(request=None)
            self.reset.append(request.hash)
        if name == "ChangeAuthorizationSettingsRequest" and request.confirmed:
            self.confirmed.append(request.hash)

    async def send_code_request(self, phone):
        return ns(type=SentCodeTypeApp(length=5), phone_code_hash="hash")

    async def sign_in(self, phone=None, code=None, password=None):
        self.signed.append((code, password))
        if password is None:
            raise errors.SessionPasswordNeededError(request=None)
        if self.seen_by is not None:
            self.seen_by.authorizations.append(_auth(88, T2, unconfirmed=True))
        return ns(id=self.user_id)

    async def log_out(self):
        self.logged_out = True
        return True


@pytest.fixture(autouse=True)
def _restores(monkeypatch):
    """No pause after a restore; no restore of another test remembered."""
    monkeypatch.setattr(login, "RESTORE_PAUSE", (0, 0))
    monkeypatch.setattr(login, "_code_asked", {})


@pytest.fixture(autouse=True)
def _codes(monkeypatch):
    """The service chat: a code from before the sign-in, then the one it asked for."""
    monkeypatch.setattr(login, "CODE_WAIT", 0.03)
    monkeypatch.setattr(login, "CODE_POLL", 0.01)
    reads = iter([[("11111", None)]])

    async def read_codes(client):
        return next(reads, [("22222", None), ("11111", None)])

    monkeypatch.setattr(login, "read_codes", read_codes)


def _storage(tmp_path, clients: dict, **fields):
    """A real storage of one worker's .jsession (`fields` in it); the clients it builds, by their key ("": a new
    sign-in)."""
    directory = tmp_path / "sessions"
    directory.mkdir(exist_ok=True)
    path = directory / "79990001122.jsession"
    path.write_text(json.dumps({
        "auth_key": OLD,
        "account": {"first_name": "A", "last_name": None, "user_id": 1, "added_at": 0, "phone_number": "79990001122"},
        "application": {"api_id": 1, "api_hash": "h", "device_name": "d", "app_version": "v", "sdk": "s",
                        "lang_pack": "tdesktop", "system_lang_code": "en"},
        "proxy": None, "password": "2401", "own_key": True, **fields,
    }))
    storage = SessionsStorage(str(directory), 1, "h")
    storage.build_jsession_client = (  # type: ignore[method-assign]  # the test's clients, not new ones
        lambda session: clients.get(session.account.auth_key, object()))
    return storage, str(path)


def _on_disk(path) -> dict:
    return json.loads(open(path).read())


# --- made ---

def test_the_others_end_the_current_key_goes_aside_and_a_new_one_works(tmp_path):
    current = _Client([_auth(0, T1), _auth(55, T0)])  # the account's phone app, signed in before
    new = _Client([_auth(0, T2), _auth(77, T1)], seen_by=current)
    storage, path = _storage(tmp_path, {"": new})
    done = asyncio.run(login.make_reserve(storage, current, path))
    assert current.reset == [55] and not current.logged_out  # the reserve: alive, cold
    assert current.confirmed == [88]  # the new one, held unconfirmed: confirmed by the reserve-to-be
    assert new.signed == [("22222", None), (None, "2401")] and not new.connected
    saved = _on_disk(path)
    assert (saved["auth_key"], saved["reserve_auth_key"], saved["reserve_hash"]) == (NEW, OLD, 77)
    assert saved["old_auth_key"] is None  # nothing to log out
    assert done == "запасная сессия отложена, задачи идут через новую"


@pytest.mark.parametrize("fields, has_password, why", [
    ({"own_key": False}, True, "куплен"),
    ({"reserve_auth_key": RESERVE}, True, "уже есть"),
    ({"password": None}, True, "неизвестен"),
])
def test_a_bought_key_a_reserve_there_or_an_unknown_password_is_refused_before_any_change(tmp_path, fields,
                                                                                         has_password, why):
    current, new = _Client([_auth(0, T1), _auth(55, T0)], has_password=has_password), _Client()
    storage, path = _storage(tmp_path, {"": new}, **fields)
    before = _on_disk(path)
    with pytest.raises(login.NotReissuable, match=why):
        asyncio.run(login.make_reserve(storage, current, path))
    assert current.reset == [] and new.signed == [] and _on_disk(path) == before


def test_a_session_worker_has_no_place_for_a_reserve():
    storage = ns(jsessions_paths={})
    with pytest.raises(login.NotReissuable, match=".session"):
        asyncio.run(login.make_reserve(storage, _Client(), "sessions/a.session"))


def test_a_key_younger_than_a_day_tries_again_tomorrow(tmp_path):
    current, new = _Client([_auth(0, T1), _auth(55, T0)], fresh=True), _Client()
    storage, path = _storage(tmp_path, {"": new})
    before = _on_disk(path)
    with pytest.raises(ValueError, match="завтра"):
        asyncio.run(login.make_reserve(storage, current, path))
    assert new.signed == [] and _on_disk(path) == before


def test_a_key_younger_than_a_day_with_no_others_to_end_asks_no_code(tmp_path):
    """Nothing to end, so Telegram refuses nothing — yet the key could not confirm the new sign-in."""
    current = _Client([_auth(0, datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1))])
    new = _Client(seen_by=current)
    storage, path = _storage(tmp_path, {"": new})
    before = _on_disk(path)
    with pytest.raises(ValueError, match="завтра"):
        asyncio.run(login.make_reserve(storage, current, path))
    assert not new.connected and new.signed == [] and _on_disk(path) == before


def test_a_code_that_never_comes_or_a_reserve_not_found_leaves_the_worker_as_it_was(tmp_path, monkeypatch):
    for listed, why in (([_auth(0, T2)], "запасная сессия не нашлась"),
                        ([_auth(0, T2), _auth(77, T1)], "не пришёл")):
        if why == "не пришёл":
            async def no_new_code(client):
                return [("11111", None)]

            monkeypatch.setattr(login, "read_codes", no_new_code)
        current = _Client([_auth(0, T1)])
        new = _Client(listed, seen_by=current)
        storage, path = _storage(tmp_path, {"": new})
        before = _on_disk(path)
        with pytest.raises(ValueError, match=why):
            asyncio.run(login.make_reserve(storage, current, path))
        assert new.logged_out and _on_disk(path) == before  # its authorization ended, the worker's key kept


# --- restored ---

def test_a_new_working_key_is_signed_in_through_the_reserve_and_kept(tmp_path):
    reserve = _Client([_auth(0, T1)])
    new = _Client(seen_by=reserve)
    storage, path = _storage(tmp_path, {RESERVE: reserve, "": new}, reserve_auth_key=RESERVE, reserve_hash=77)
    client = storage.full_sessions[path]
    asyncio.run(login.restore_worker(storage, path))
    saved = _on_disk(path)
    assert (saved["auth_key"], saved["reserve_auth_key"], saved["reserve_hash"]) == (NEW, RESERVE, 77)
    assert saved["old_auth_key"] is None  # the dead key: nothing to log out
    assert storage.full_sessions[path] is not client  # the pool's next use is the new key's client
    assert not reserve.connected and not reserve.logged_out  # cold again
    assert reserve.confirmed == [88]  # the new working one confirmed by the reserve


def test_a_reserve_telegram_ended_too_is_lost_and_no_code_asked_for(tmp_path):
    reserve, new = _Client(dead=True), _Client()
    storage, path = _storage(tmp_path, {RESERVE: reserve, "": new}, reserve_auth_key=RESERVE, reserve_hash=77)
    with pytest.raises(login.ReserveLost):
        asyncio.run(login.restore_worker(storage, path))
    saved = _on_disk(path)
    assert saved["reserve_auth_key"] is None and saved["reserve_hash"] is None and saved["auth_key"] == OLD
    assert new.signed == []


def test_a_restore_stopped_after_the_sign_in_ends_the_new_authorization(tmp_path, monkeypatch):
    """⏹ of the status check between the new sign-in and its key kept: no live authorization left that no one holds."""
    async def stopped(old, known, api_id):
        raise asyncio.CancelledError

    monkeypatch.setattr(login, "_confirm", stopped)
    reserve = _Client([_auth(0, T1)])
    new = _Client(seen_by=reserve)
    storage, path = _storage(tmp_path, {RESERVE: reserve, "": new}, reserve_auth_key=RESERVE, reserve_hash=77)
    before = _on_disk(path)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(login.restore_worker(storage, path))
    assert new.signed and new.logged_out and _on_disk(path) == before


def test_restores_are_one_at_a_time_with_a_pause_between(monkeypatch):
    """A mass end of sessions: the status check asks of every worker at once, the sign-ins come one by one."""
    monkeypatch.setattr(login, "RESTORE_PAUSE", (0.05, 0.05))
    storage = ns(jsessions_paths={path: ns(account=ns(auth_key="DEAD")) for path in ("a", "b", "c")})
    spans, running = [], []

    async def restore(storage, path, settings):
        running.append(path)
        assert len(running) == 1  # never two at once
        start = asyncio.get_running_loop().time()
        await asyncio.sleep(0.01)
        running.remove(path)
        spans.append((start, asyncio.get_running_loop().time()))
        return "ok"

    monkeypatch.setattr(login, "_restore", restore)

    async def main():
        return await asyncio.gather(*(login.restore_worker(storage, path) for path in ("a", "b", "c")))

    assert asyncio.run(main()) == ["ok"] * 3
    # the pause between
    assert all(later[0] - earlier[1] >= 0.045 for earlier, later in zip(spans, spans[1:], strict=False))


def test_a_worker_restored_while_another_check_of_it_waited_is_not_signed_in_again(monkeypatch):
    account = ns(auth_key="DEAD")
    storage, calls = ns(jsessions_paths={"a": ns(account=account)}), []

    async def restore(storage, path, settings):
        calls.append(path)
        await asyncio.sleep(0.01)
        account.auth_key = "NEW"
        return "новая рабочая сессия выпущена через запасную"

    monkeypatch.setattr(login, "_restore", restore)

    async def main():
        return await asyncio.gather(login.restore_worker(storage, "a"), login.restore_worker(storage, "a"))

    assert asyncio.run(main())[1] == "новая рабочая сессия уже выпущена" and calls == ["a"]


def test_a_code_asked_for_in_vain_is_asked_again_only_after_restore_every(tmp_path, monkeypatch):
    async def no_new_code(client):
        return [("11111", None)]

    monkeypatch.setattr(login, "read_codes", no_new_code)
    reserve = _Client([_auth(0, T1)])
    new = _Client(seen_by=reserve)
    storage, path = _storage(tmp_path, {RESERVE: reserve, "": new}, reserve_auth_key=RESERVE, reserve_hash=77)
    with pytest.raises(ValueError, match="не пришёл"):
        asyncio.run(login.restore_worker(storage, path))
    assert login.next_restore(path) == f"повтор после {login._code_asked[path] + login.RESTORE_EVERY:%H:%M}"
    reserve.requests.clear()
    with pytest.raises(ValueError, match="недавно"):  # every check meanwhile: no code asked for again
        asyncio.run(login.restore_worker(storage, path))
    assert reserve.requests == [] and new.signed == []
    login._code_asked[path] -= login.RESTORE_EVERY  # its time come
    with pytest.raises(ValueError, match="не пришёл"):
        asyncio.run(login.restore_worker(storage, path))


def test_a_dead_proxy_asks_no_code_and_the_next_check_tries_at_once(tmp_path):
    class _Unreachable(_Client):
        async def connect(self):
            raise ConnectionError("proxy dead")

    storage, path = _storage(tmp_path, {RESERVE: _Unreachable(), "": _Client()}, reserve_auth_key=RESERVE,
                             reserve_hash=77)
    with pytest.raises(ConnectionError):
        asyncio.run(login.restore_worker(storage, path))
    assert login.next_restore(path) == "повтор при следующей проверке"


@pytest.mark.parametrize("reserve, alive, kept", [
    (_Client(), True, True),
    (_Client(dead=True), False, False),  # ended: no longer kept
])
def test_the_reserve_is_checked_by_one_request_of_its_own(tmp_path, reserve, alive, kept):
    storage, path = _storage(tmp_path, {RESERVE: reserve}, reserve_auth_key=RESERVE, reserve_hash=77)
    assert asyncio.run(login.check_reserve(storage, path)) is alive
    assert reserve.requests == ["GetStateRequest"] and not reserve.connected
    assert (_on_disk(path)["reserve_auth_key"] == RESERVE) is kept


# --- 📴 Выйти с устройств ---

def test_the_others_are_thrown_out_but_the_reserve(tmp_path):
    from functions.terminate_sessions import TerminateSessionsFunc

    storage, path = _storage(tmp_path, {}, reserve_auth_key=RESERVE, reserve_hash=77)
    client = _Client([_auth(0, T2), _auth(77, T1), _auth(55, T0)])
    storage.full_sessions[path] = client
    func = TerminateSessionsFunc(storage, ns(profile_pause=[0]))
    func.mark_done = lambda session: None
    lines, report = collect()
    asyncio.run(func.terminate_sessions(client, report))
    assert client.reset == [55]


def test_the_warmup_s_reset_leaves_the_reserve_too(tmp_path):
    from functions.warmup import WarmupFunc

    storage, path = _storage(tmp_path, {}, reserve_auth_key=RESERVE, reserve_hash=77)
    client = _Client([_auth(0, T2), _auth(77, T1), _auth(55, T0)])
    storage.full_sessions[path] = client
    func = WarmupFunc(storage, ns(delay=[0], profile_pause=[0]))
    func.mark_done = lambda session, classname=None: None
    asyncio.run(func._terminate(client, None, None, None))
    assert client.reset == [55] and "ResetAuthorizationsRequest" not in client.requests


# --- the status check ---

class _Dead:
    """A worker whose get_me() finds no account; what Telegram answers its own lookup."""

    def __init__(self, path, error):
        self.path, self.error = path, error
        self.session = ns(_entities=set())

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def get_me(self):
        return None

    async def __call__(self, request):
        raise self.error(request)


def _check(tmp_path, monkeypatch, error, restore):
    from functions.spamblock import SpamBlockFunc

    monkeypatch.chdir(tmp_path)
    (tmp_path / "sessions").mkdir()
    path = os.path.join("sessions", "d.jsession")
    storage = SessionsStorage("sessions", 1, "x", home=conftest.home())
    (tmp_path / path).write_text("x")
    storage.full_sessions[path] = _Dead(path, error)
    storage.jsessions_paths[path] = ns(account=ns(reserve_auth_key=RESERVE, account=ns(user_id=7)))
    tried = []

    async def restore_worker(storage, path):
        tried.append(path)
        if restore is not None:
            raise restore

    monkeypatch.setattr(login, "restore_worker", restore_worker)
    func = SpamBlockFunc(storage, ns(delay=[0]))
    func.sessions = storage.sessions
    lines, report = collect()
    asyncio.run(func.run(report))
    return lines, tried, os.path.exists(os.path.join("sessions", "inactive", "d.jsession"))


def test_a_session_telegram_ended_comes_back_through_the_reserve(tmp_path, monkeypatch):
    lines, tried, moved = _check(tmp_path, monkeypatch, errors.AuthKeyUnregisteredError, None)
    assert tried and not moved
    assert lines == ["♻️ d.jsession — сессию завершил Telegram, выпущена новая через запасную"]


def test_a_restore_not_now_is_tried_at_the_next_check(tmp_path, monkeypatch):
    lines, tried, moved = _check(tmp_path, monkeypatch, errors.SessionRevokedError, TimeoutError())
    assert tried and not moved
    assert lines == ["⚠️ d.jsession — сессию завершил Telegram, из запасной не восстановлена: TimeoutError — "
                     "повтор при следующей проверке"]


def test_a_restore_that_asked_for_a_code_in_vain_tells_when_it_is_tried_again(tmp_path, monkeypatch):
    path = os.path.join("sessions", "d.jsession")
    login._code_asked[path] = datetime.datetime(2026, 11, 20, 12, 15)
    lines, tried, moved = _check(tmp_path, monkeypatch, errors.AuthKeyUnregisteredError,
                                 ValueError("код не пришёл в приложение за 60 с"))
    assert not moved
    assert lines == ["⚠️ d.jsession — сессию завершил Telegram, из запасной не восстановлена: код не пришёл в "
                     "приложение за 60 с — повтор после 18:15"]


def test_a_reserve_lost_too_or_a_ban_is_a_dead_session(tmp_path, monkeypatch):
    lost = login.ReserveLost("страховочную сессию Telegram тоже завершил")
    lines, tried, moved = _check(tmp_path, monkeypatch, errors.AuthKeyUnregisteredError, lost)
    assert tried and moved
    assert lines == [f"💀 d.jsession — сессия мертва ({restricted_workers.CAUSE_TEXTS['logged_out']}; страховочную "
                     "сессию Telegram тоже завершил), перенесена в inactive/ папки проекта"]


def test_a_banned_account_is_not_restored(tmp_path, monkeypatch):
    lines, tried, moved = _check(tmp_path, monkeypatch, errors.UserDeactivatedBanError, None)
    assert not tried and moved


# --- 🛡's 🛟 button: asked first, then given ---

def _bot_pool(**accounts):
    """A project's pool of .jsession workers: name -> (reserve_auth_key, own_key)."""
    paths = {f"sessions/{name}.jsession": ns(account=ns(reserve_auth_key=reserve, own_key=own))
             for name, (reserve, own) in accounts.items()}
    return ns(storage=ns(jsessions_paths=paths))


def test_the_button_asks_who_gets_one_and_what_it_does_to_each():
    from bot.routers import profile
    from bot.callbacks import ReserveCB
    from fakes import Callback, button_texts, buttons

    pool = _bot_pool(a=(None, True), b=(RESERVE, True), c=(None, False))  # c: bought, its key a seller's too
    cb = Callback()
    asyncio.run(profile.reserve_ask(cb, ReserveCB(action="ask", project=3), pool))
    [(text, markup)] = cb.message.answers  # a message of its own: 🛡's stays as it was
    assert "воркерам: 1\n\na.jsession\n\n" in text and "b.jsession" not in text
    assert "все чужие сессии сбрасываются" in text
    assert "Не войдут — купленные, им сначала 🗝 Новая сессия: c.jsession" in text and text.endswith("Запустить?")
    assert button_texts(markup) == ["🛟 Да, сделать", "✖️ Отмена"]
    assert ReserveCB.unpack(buttons(markup)[0].callback_data) == ReserveCB(action="go", project=3)


@pytest.mark.parametrize("accounts, alert", [
    ({"a": (RESERVE, True)}, "уже есть"),
    ({"c": (None, False)}, "купленным (1) сначала нужна 🗝 Новая сессия"),
])
def test_the_button_with_no_one_to_give_one_says_why_in_a_pop_up(accounts, alert):
    from bot.routers import profile
    from bot.callbacks import ReserveCB
    from fakes import Callback

    cb = Callback()
    asyncio.run(profile.reserve_ask(cb, ReserveCB(action="ask", project=3), _bot_pool(**accounts)))
    assert alert in cb.alert and not cb.message.answers


def _go(monkeypatch, pool, active=False, age=datetime.timedelta(0)):
    from bot.routers import profile
    from fakes import Callback

    runs = []

    async def run(key, message, pool, functions, manager, only):
        runs.append((key, only))

    monkeypatch.setattr(profile, "_run", run)
    cb = Callback()
    cb.message.date -= age
    asyncio.run(profile.reserve_go(cb, pool, {}, ns(active=active, label="Рассылка")))
    return cb, runs


def test_yes_gives_a_reserve_to_the_ones_still_without_one(monkeypatch):
    pool = _bot_pool(a=(None, True), b=(None, True), c=(None, False))
    pool.storage.jsessions_paths["sessions/b.jsession"].account.reserve_auth_key = RESERVE  # by hand meanwhile
    cb, runs = _go(monkeypatch, pool)
    assert runs == [("reserve", ["sessions/a.jsession"])]
    assert cb.message.edits == [("✅ Запасные сессии запущены: воркеров 1.", None)]  # its buttons gone: no second tap


def test_an_old_confirmation_or_a_busy_slot_starts_nothing(monkeypatch):
    pool = _bot_pool(a=(None, True))
    cb, runs = _go(monkeypatch, pool, age=datetime.timedelta(hours=1))
    assert "устарело" in cb.alert and "🛟 Сделать запасную сессию" in cb.alert and runs == []
    cb, runs = _go(monkeypatch, pool, active=True)
    assert "Занято" in cb.alert and runs == [] and not cb.message.edits  # tapped again once the job is over


def test_the_question_of_a_whole_pool_fits_in_one_message():
    from bot.routers import profile
    from bot.callbacks import ReserveCB
    from fakes import Callback

    pool = _bot_pool(**{f"worker_with_a_rather_long_name_{index:03}": (None, index % 2 == 0) for index in range(300)})
    cb = Callback()
    asyncio.run(profile.reserve_ask(cb, ReserveCB(action="ask", project=3), pool))
    [(text, _)] = cb.message.answers
    assert len(text) < 4096 and "воркерам: 150" in text and text.count("…и ещё 140") == 2  # who gets one, who not
