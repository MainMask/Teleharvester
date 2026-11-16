"""SetPasswordFunc: change 2FA with the stored current password and persist the new one."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace as ns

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
    def __init__(self):
        self.called_with = None

    async def get_me(self):
        return _Me()

    async def edit_2fa(self, current_password=None, new_password=None):
        self.called_with = (current_password, new_password)


class _Storage:
    def __init__(self, path, js):
        self._path = path
        self.jsessions_paths = {path: js}
        self._session = None

    def get_session_path(self, session):
        return self._path

    remember_password = SessionsStorage.remember_password

    @asynccontextmanager
    async def ainitialize_session(self, session):
        yield


def test_edit_2fa_uses_stored_password_and_persists(tmp_path, monkeypatch):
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

    session = _Session()
    reports = []

    async def report(text):
        reports.append(text)

    asyncio.run(func.edit_2fa(session, "new_pw", report))

    assert session.called_with == ("old_pw", "new_pw")
    assert any("пароль изменён" in r for r in reports)
    # new password persisted to disk
    assert json.loads(Path.read_text())["password"] == "new_pw"
    # and next to the account's tdata
    assert written == [("1", "new_pw")]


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
