"""A worker's session reissued (modules/login.reissue_worker; 🔐 Безопасность's 🗝 Новая сессия): a new sign-in, its
code read through the old session, the new key kept, then the old one logged out — the worker left as it was if
it can't be."""
import asyncio
import json
from types import SimpleNamespace as ns

import pytest
from telethon import errors
from telethon.tl.types.auth import SentCodeTypeApp, SentCodeTypeSms

from telethon.crypto import AuthKey
from telethon.sessions import StringSession

from modules import login, profile_done
from modules.storages.sessions_storage import SessionsStorage
from modules.types.account_settings import AccountSettings

PATH = "sessions/79990001122.jsession"


class _Old:
    """The worker's current client: its password state, the account's authorizations it lists (its own first), the
    ones it confirmed; logged out or not."""

    def __init__(self, has_password=True, logs_out=True):
        self.has_password, self.logs_out, self.logged_out = has_password, logs_out, False
        self.authorizations, self.confirmed = [ns(hash=0, api_id=1, date_created=1, unconfirmed=None)], []

    async def __call__(self, request):
        if type(request).__name__ == "GetAuthorizationsRequest":
            return ns(authorizations=list(self.authorizations))
        if type(request).__name__ == "ChangeAuthorizationSettingsRequest":
            assert request.confirmed
            self.confirmed.append(request.hash)
            return True
        return ns(has_password=self.has_password)  # GetPasswordRequest

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def log_out(self):
        if not self.logs_out:
            raise ConnectionError("connection lost")
        self.logged_out = True
        return True


class _New:
    """The client of no key the reissue signs in with."""

    def __init__(self, code_type=None, user_id=1, password_needed=True, unconfirmed=True, listed=True):
        self.code_type = code_type or SentCodeTypeApp(length=5)
        self.user_id, self.password_needed = user_id, password_needed
        self.signed, self.requests, self.logged_out = [], [], False
        self.session = ns(save=lambda: "NEWKEY")
        # its authorization, as the old client lists it once signed in (`listed`); Telegram may hold it unconfirmed
        self.authorization = ns(hash=88, api_id=1, date_created=2, unconfirmed=unconfirmed) if listed else None
        self.seen_by = None  # the old client: set by _reissue

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def send_code_request(self, phone):
        return ns(type=self.code_type, phone_code_hash="hash")

    async def __call__(self, request):
        self.requests.append(type(request).__name__)

    async def sign_in(self, phone=None, code=None, password=None):
        self.signed.append((code, password))
        if password is None and self.password_needed:
            raise errors.SessionPasswordNeededError(request=None)
        if self.authorization is not None:
            self.seen_by.authorizations.append(self.authorization)
        return ns(id=self.user_id)

    async def log_out(self):
        self.logged_out = True
        return True


class _Storage:
    """A worker's .jsession (its kept password `known`); the new key it gets."""

    def __init__(self, new, known="2401", jsession=True, own_key=False, application=None, reserve=None):
        account = ns(account=ns(phone_number="79990001122", user_id=1), password=known, auth_key="OLDKEY",
                     own_key=own_key, application=application or ns(api_id=1), reserve_auth_key=reserve)
        self.jsessions_paths = {PATH: ns(account=account)} if jsession else {}
        self.new, self.keys, self.forgot, self.signed_with = new, [], [], []

    def build_jsession_client(self, session):
        assert session.account.auth_key == ""  # a new sign-in: no key yet
        self.signed_with.append(session.account.application)
        return self.new

    def set_auth_key(self, path, key, application=None):
        self.keys.append((path, key, application))

    def forget_old_key(self, path):
        self.forgot.append(path)


@pytest.fixture(autouse=True)
def _codes(monkeypatch):
    """The service chat: a code from before the reissue, then the one it asked for."""
    monkeypatch.setattr(login, "CODE_WAIT", 0.03)
    monkeypatch.setattr(login, "CODE_POLL", 0.01)
    monkeypatch.setattr(login.dataclasses, "replace", lambda settings, **changes: ns(**{**vars(settings), **changes}))
    reads = iter([[("11111", None)], [("11111", None)], [("22222", None), ("11111", None)]])

    async def read_codes(client):
        return next(reads, [("22222", None), ("11111", None)])

    monkeypatch.setattr(login, "read_codes", read_codes)


def _reissue(storage, old):
    if isinstance(storage.new, _New):
        storage.new.seen_by = old
    return asyncio.run(login.reissue_worker(storage, old, PATH))


def test_the_new_key_is_kept_first_then_the_old_session_logged_out():
    new, old = _New(), _Old()
    storage = _Storage(new)
    done = _reissue(storage, old)
    assert new.signed == [("22222", None), (None, "2401")]  # the code that came after the request, not an older one
    assert storage.keys == [(PATH, "NEWKEY", None)] and old.logged_out and not new.logged_out
    assert storage.forgot == [PATH]  # the old key logged out: no longer kept
    assert old.confirmed == [88]  # held unconfirmed by Telegram: confirmed by the old session before it goes
    assert done == "новая сессия; старая, общая с продавцом, закрыта"


def test_a_new_session_confirmed_already_is_left_as_it_is():
    new, old = _New(unconfirmed=False), _Old()
    storage = _Storage(new)
    _reissue(storage, old)
    assert old.confirmed == [] and storage.keys == [(PATH, "NEWKEY", None)]


def test_a_new_session_not_found_to_confirm_is_logged_out_and_the_worker_kept():
    new, old = _New(listed=False), _Old()
    storage = _Storage(new)
    with pytest.raises(ValueError, match="не нашлась"):
        _reissue(storage, old)
    assert new.logged_out and storage.keys == [] and not old.logged_out


def test_a_code_sent_by_sms_is_cancelled_and_nothing_changes():
    new, old = _New(code_type=SentCodeTypeSms(length=5)), _Old()
    storage = _Storage(new)
    with pytest.raises(ValueError, match="не в приложение"):
        _reissue(storage, old)
    assert new.requests == ["CancelCodeRequest"] and not new.signed
    assert storage.keys == [] and not old.logged_out


def test_an_unknown_password_a_session_worker_or_the_bot_s_own_key_is_refused_before_any_code():
    for storage in (_Storage(_New(), known=None), _Storage(_New(), jsession=False), _Storage(_New(), own_key=True)):
        with pytest.raises(login.NotReissuable):
            _reissue(storage, _Old())
        assert storage.keys == [] and storage.new.signed == []


def test_another_account_signed_in_is_logged_out_and_the_worker_kept():
    new, old = _New(user_id=2, password_needed=False), _Old()
    storage = _Storage(new)
    with pytest.raises(ValueError, match="другой аккаунт"):
        _reissue(storage, old)
    assert new.logged_out and storage.keys == [] and not old.logged_out


def test_a_code_that_never_comes_leaves_the_worker_as_it_was(monkeypatch):
    async def no_new_code(client):
        return [("11111", None)]

    monkeypatch.setattr(login, "read_codes", no_new_code)
    new, old = _New(), _Old()
    storage = _Storage(new)
    with pytest.raises(ValueError, match="не пришёл"):
        _reissue(storage, old)
    assert storage.keys == [] and not old.logged_out


def test_a_reissue_stopped_while_waiting_for_its_code_logs_the_new_session_out(monkeypatch):
    """⏹ (the job's task cancelled) while the code is waited for: the new authorization ended, the worker kept."""
    async def cancelled(client):
        raise asyncio.CancelledError

    monkeypatch.setattr(login, "read_codes", cancelled)
    new, old = _New(), _Old()
    storage = _Storage(new)
    with pytest.raises(asyncio.CancelledError):
        _reissue(storage, old)
    assert new.logged_out and storage.keys == [] and not old.logged_out

def test_an_old_session_not_logged_out_is_told():
    storage = _Storage(_New())
    done = _reissue(storage, _Old(logs_out=False))
    assert storage.keys == [(PATH, "NEWKEY", None)] and storage.forgot == []  # kept for the daily check to log out
    assert done.startswith("⚠️") and "ежедневной проверкой" in done


def _key(byte: int) -> str:
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(bytes([byte]) * 256)
    return session.save()


def test_the_storage_keeps_the_new_key_and_its_new_client(tmp_path):
    directory = tmp_path / "sessions"
    directory.mkdir()
    path = directory / "79990001122.jsession"
    path.write_text(json.dumps({
        "auth_key": _key(1),
        "account": {"first_name": "A", "last_name": None, "user_id": 1, "added_at": 0, "phone_number": "79990001122"},
        "application": {"api_id": 1, "api_hash": "h", "device_name": "d", "app_version": "v", "sdk": "s",
                        "lang_pack": "tdesktop", "system_lang_code": "en"},
        "proxy": None, "password": "2401",
    }))
    storage = SessionsStorage(str(directory), 1, "h")
    old = storage.full_sessions[str(path)]
    storage.set_auth_key(str(path), _key(2))
    on_disk = json.loads(path.read_text())
    assert on_disk["auth_key"] == _key(2) and on_disk["old_auth_key"] == _key(1)  # in one write
    assert on_disk["own_key"] is True  # the bot's own now: no second reissue needed
    assert storage.full_sessions[str(path)] is not old  # the pool's next use is the new key's client
    assert AccountSettings.from_dict(on_disk).password == "2401"  # the rest kept
    # a second reissue before the first's old key is logged out: the seller's stays, not ours between
    storage.set_auth_key(str(path), _key(3))
    assert json.loads(path.read_text())["old_auth_key"] == _key(1)
    storage.forget_old_key(str(path))
    assert json.loads(path.read_text())["old_auth_key"] is None
    assert SessionsStorage(str(directory), 1, "h").jsessions_paths[str(path)].account.auth_key == _key(3)


class _OldKey:
    """A client of the old key alone (close_old_session's): what its log-out gets."""

    def __init__(self, error=None):
        self.error, self.requests, self.connected = error, [], False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def __call__(self, request):
        self.requests.append(type(request).__name__)
        if self.error:
            raise self.error


@pytest.mark.parametrize("error, gone", [
    (None, True),
    (errors.AuthKeyUnregisteredError(request=None), True),  # dead already: gone all the same
    (ConnectionError("proxy dead"), False),  # tried again the next day
])
def test_the_old_key_is_logged_out_with_a_client_of_its_own(error, gone):
    client = _OldKey(error)
    storage = _Storage(client)
    storage.jsessions_paths[PATH].account.old_auth_key = "OLDKEY"

    def build(session):
        assert session.account.auth_key == "OLDKEY"  # the old key's client, not the worker's
        return client

    storage.build_jsession_client = build
    assert asyncio.run(login.close_old_session(storage, PATH)) is gone
    assert client.requests == ["LogOutRequest"] and not client.connected
    assert storage.forgot == ([PATH] if gone else [])


@pytest.mark.parametrize("ledger_fails", [False, True])
def test_the_button_marks_the_worker_by_its_user_id(monkeypatch, ledger_fails):
    """…and a ledger not written is told, not taken for a reissue failed: the new key is there all the same."""
    from functions.reissue_session import ReissueSessionFunc

    async def reissue_worker(storage, client, path):
        return "новая сессия; старая, общая с продавцом, закрыта"

    monkeypatch.setattr(login, "reissue_worker", reissue_worker)
    client, reports = object(), []
    storage = ns(get_session_path=lambda session: PATH,
                 jsessions_paths={PATH: ns(account=ns(account=ns(user_id=7)))})

    class _Context:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return False

    storage.ainitialize_session = lambda session: _Context()
    func = ReissueSessionFunc.__new__(ReissueSessionFunc)
    func.storage, func.settings, func.sessions = storage, ns(profile_pause=[0]), [client]

    async def poll_me(session, report):
        return ns(first_name="Ann")

    async def report(text):
        reports.append(text)

    func.poll_me = poll_me
    if ledger_fails:
        monkeypatch.setattr(profile_done, "mark", lambda *args: (_ for _ in ()).throw(PermissionError("denied")))
    asyncio.run(func.run(report))
    if ledger_fails:
        assert reports[-1] == "[Ann] новая сессия; старая, общая с продавцом, закрыта — ⚠️ но не сохранено: denied"
    else:
        assert reports[-1] == "[Ann] новая сессия; старая, общая с продавцом, закрыта"
        assert "ReissueSessionFunc" in profile_done.load()["done"]["7"]


IMPOSSIBLE = {"api_id": 6, "api_hash": "h", "device_name": "Samsung GT-I5510M", "sdk": "11 R? (30)",
                  "app_version": "13.2.2 (7303)", "lang_pack": "android", "system_lang_code": "zh-hans"}


@pytest.mark.parametrize("own_key, told", [(False, "старая, общая с продавцом, закрыта"), (True, "старая закрыта")])
def test_an_impossible_device_signs_in_anew_on_a_real_one(own_key, told):
    """A phone of 2010 on Android 11: the new sign-in is its app installed anew on a real device, kept with the new
    key in one write — the bot's own key too (reissued only for it)."""
    from modules.generators.telegram_android import TelegramAppAPI
    new, old = _New(), _Old()
    new.authorization.api_id = 6  # Telegram Android's: the new session as the old one lists it
    storage = _Storage(new, own_key=own_key, application=ns(**IMPOSSIBLE))
    done = _reissue(storage, old)
    [(path, key, app)] = storage.keys
    assert storage.signed_with == [app] and TelegramAppAPI.fits(app.device_name, app.sdk)
    assert (app.api_id, app.lang_pack, app.system_lang_code) == (6, "android", "ru-ru")  # a Russian number
    assert done == f"новая сессия (новое устройство: {app.device_name}); {told}"


def test_a_real_device_or_a_reserve_keeps_its_device():
    """The bot's own key on a real device: nothing to reissue for; one with a reserve (signed in from the old
    device) keeps it."""
    real = ns(**{**IMPOSSIBLE, "device_name": "samsungSM-A566B", "sdk": "SDK 37"})
    with pytest.raises(login.NotReissuable, match="создал сам бот"):
        _reissue(_Storage(_New(), own_key=True, application=real), _Old())
    with pytest.raises(login.NotReissuable, match="создал сам бот"):
        _reissue(_Storage(_New(), own_key=True, application=ns(**IMPOSSIBLE), reserve="RESERVE"), _Old())
    new = _New()
    new.authorization.api_id = 6
    storage = _Storage(new, application=real)
    _reissue(storage, _Old())
    assert storage.keys[0][2] is None and storage.signed_with[0] is real
