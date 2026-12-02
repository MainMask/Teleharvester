"""SetPasswordFunc: change 2FA with the stored current password and persist the new one."""

import asyncio
import contextlib
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace as ns

import pytest

from modules.storages.sessions_storage import SessionsStorage

from fakes import Bot


def _load_func():
    import importlib

    module = importlib.import_module("functions.2fa")
    return module.SetPasswordFunc


@dataclass
class _Me:
    first_name = "Denis"


class _Session:
    """A worker: its password and recovery email as Telegram keeps them (`email_stays`: one that never goes)."""

    def __init__(self, has_password=True, has_recovery=True, email_stays=False):
        self.calls, self.has_password, self.has_recovery = [], has_password, has_recovery
        self.email_stays = email_stays

    async def get_me(self):
        return _Me()

    async def __call__(self, request):  # GetPasswordRequest
        return ns(has_password=self.has_password, has_recovery=self.has_recovery)

    async def edit_2fa(self, current_password=None, new_password=None):
        self.calls.append((current_password, new_password))
        self.has_password = new_password is not None
        self.has_recovery = self.has_recovery and (self.has_password or self.email_stays)


class _Storage:
    def __init__(self, path, js):
        self._path = path
        self.jsessions_paths = {path: js}
        self._session = None

    def get_session_path(self, session):
        return self._path

    _remember = SessionsStorage._remember
    remember_password = SessionsStorage.remember_password

    @asynccontextmanager
    async def ainitialize_session(self, session):
        yield


def _change(tmp_path, monkeypatch, session, stopped=False):
    """🔐 2FA's change to "new_pw" of a worker whose stored password is "old_pw": (the reports, the .jsession, the
    passwords written next to its tdata). `stopped`: ⏹ while the change is being reported."""
    SetPasswordFunc = _load_func()
    from modules import tdata_import

    written = []
    monkeypatch.setattr(tdata_import, "write_2fa_password", lambda phone, pw: written.append((phone, pw)))

    path = str(tmp_path / "acc.jsession")
    # a full jsession on disk, so the rewrite round-trips through AccountSettings.asdict
    on_disk = {
        "auth_key": "a",
        "account": {"first_name": "Denis", "last_name": "A", "user_id": 1, "added_at": 0, "phone_number": "1"},
        "application": {"api_id": 1, "api_hash": "h", "device_name": "d", "app_version": "v", "sdk": "s",
                        "lang_pack": "tdesktop", "system_lang_code": "en"},
        "proxy": None,
        "password": "old_pw",
    }
    Path = tmp_path / "acc.jsession"
    Path.write_text(json.dumps(on_disk))

    from modules.types.account_settings import AccountSettings
    js = type("J", (), {"account": AccountSettings.from_dict(on_disk)})()

    storage = _Storage(path, js)

    func = SetPasswordFunc.__new__(SetPasswordFunc)
    func.storage = storage
    func.settings = None
    func.sessions = []

    reports = []

    async def report(text):
        reports.append(text)
        if stopped:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError) if stopped else contextlib.nullcontext():
        asyncio.run(func.edit_2fa(session, "new_pw", report))
    return reports, json.loads(Path.read_text()), written


def test_the_old_password_goes_with_its_recovery_email_and_the_new_one_is_kept(tmp_path, monkeypatch):
    session = _Session()
    reports, on_disk, written = _change(tmp_path, monkeypatch, session)
    assert session.calls == [("old_pw", None), (None, "new_pw")] and not session.has_recovery
    assert any(r.endswith("пароль изменён") for r in reports)
    assert on_disk["password"] == "new_pw"  # persisted to disk
    assert written == [("1", "new_pw")]  # and next to the account's tdata


def test_a_stop_while_the_change_is_reported_still_keeps_the_new_password(tmp_path, monkeypatch):
    _, on_disk, written = _change(tmp_path, monkeypatch, _Session(), stopped=True)
    assert on_disk["password"] == "new_pw" and written == [("1", "new_pw")]  # Telegram has it already


def test_with_no_password_there_the_new_one_is_just_set(tmp_path, monkeypatch):
    session = _Session(has_password=False, has_recovery=False)  # the stored "old_pw" is stale
    reports, on_disk, _ = _change(tmp_path, monkeypatch, session)
    assert session.calls == [(None, "new_pw")] and on_disk["password"] == "new_pw"


def test_a_recovery_email_still_there_is_told(tmp_path, monkeypatch):
    session = _Session(email_stays=True)
    reports, on_disk, _ = _change(tmp_path, monkeypatch, session)
    assert any("почта восстановления осталась" in r for r in reports) and on_disk["password"] == "new_pw"


class TestTwoFaDeletesPassword:
    class _State:
        def __init__(self):
            self.data, self.step = {"workers": ["sessions/a.jsession"]}, None

        async def get_data(self):
            return dict(self.data)

        async def update_data(self, **kwargs):
            self.data.update(kwargs)

        async def set_state(self, step):
            self.step = step

        async def clear(self):
            self.data, self.step = {}, None

    class _Msg:
        chat = ns(id=1)
        bot = Bot()

        def __init__(self, text):
            self.text, self.deleted, self.replies = text, False, []

        async def delete(self):
            self.deleted = True

        async def answer(self, text, **kwargs):
            self.replies.append(text)

    class _Manager:
        active = False

        def __init__(self):
            self.runs = []

        async def run(self, *args, **kwargs):
            self.runs.append((args, kwargs))
            return True

    def _type(self, state, manager, *texts):
        from bot.routers import profile
        from bot.states import SetPassword

        messages = []
        for text in texts:
            m = self._Msg(text)
            handler = profile.twofa_confirm if state.step == SetPassword.confirm else profile.twofa_run
            if handler is profile.twofa_run:
                asyncio.run(handler(m, state))
            else:
                asyncio.run(handler(m, state, ns(), {"SetPasswordFunc": object}, manager))
            messages.append(m)
        return messages

    def test_password_typed_twice_both_deleted_then_job_started(self):
        state, manager = self._State(), self._Manager()
        first, second = self._type(state, manager, "s3cret", "s3cret")
        assert first.deleted and second.deleted
        assert len(manager.runs) == 1 and manager.runs[0][1]["only"] == ["sessions/a.jsession"]

    def test_a_mismatch_asks_again_and_starts_nothing(self):
        from bot.states import SetPassword

        state, manager = self._State(), self._Manager()
        _, second = self._type(state, manager, "s3cret", "s3cert")
        assert not manager.runs and second.deleted
        assert any("не совпадают" in r for r in second.replies)
        assert state.step == SetPassword.password

    def test_an_empty_password_is_refused(self):
        state, manager = self._State(), self._Manager()
        (m,) = self._type(state, manager, "   ")
        assert any("пустым" in r for r in m.replies)
        assert state.step is None and not manager.runs  # still at the password step


def test_a_new_password_failing_after_the_old_one_went_says_the_account_has_none(tmp_path, monkeypatch):
    """The old password taken off, the new one's call fails (a FloodWait): not a plain «не изменён» — it has none."""
    session = _Session()
    edit = session.edit_2fa

    async def failing(current_password=None, new_password=None):
        if new_password is not None:
            raise ConnectionError("flood")
        await edit(current_password, new_password)

    session.edit_2fa = failing
    reports, on_disk, written = _change(tmp_path, monkeypatch, session)
    assert not session.has_password
    assert any("старый пароль снят, новый не поставлен" in r and "flood" in r for r in reports)
    assert written == []


def test_a_password_the_bot_doesn_t_know_is_refused_before_anything():
    """Telethon would take nothing off without it: said plainly, not «аккаунт сейчас без 2FA»."""
    from modules import two_step

    session = _Session()
    with pytest.raises(ValueError, match="боту он неизвестен"):
        asyncio.run(two_step.set_password(session, None, "new_pw", has_password=True))
    assert session.calls == [] and session.has_password
