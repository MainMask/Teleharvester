"""Offline tests for the bot upload of tdata ZIPs (bot/routers/accounts/upload.py)."""

import asyncio
import io
import types
import zipfile
from types import SimpleNamespace as ns

import pytest

from bot.routers import accounts
from modules.types.proxy import Proxy

import conftest
from fakes import Callback, Message, State


POOL_PROXY = Proxy("socks5", "9.9.9.9", 1080)


def _zip_bytes(with_tdata=True, extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in (extra or {}).items():
            z.writestr(name, content)
        if with_tdata:
            z.writestr("tdata/key_datas", b"x")
            z.writestr("tdata/D877F783D5D3EF8Cs", b"x")
        else:
            z.writestr("notes.txt", b"nothing here")
    return buf.getvalue()


class _Storage:
    directory = "sessions"  # the project's (projects.sessions_dir)
    home = property(lambda self: conftest.home())

    def __init__(self, phones=()):
        self.jsessions_paths = {}
        self.added = None
        self.phones = set(phones)

    def is_phone_exists(self, phone):
        return phone in self.phones

    def add_jsession(self, path):
        self.added = path
        # a new session, as loaded back from its file
        return ns(account=ns(proxy=Proxy("socks5", "10.0.0.7", 1080), password="from-file"))


class _Pool:
    def __init__(self, storage):
        self.storage = storage

    def count(self):
        return 1


class _Manager:
    project_id = 1

    def __init__(self, free=True):
        self._free = free
        self.active = not free
        self.label = "Рассылка"
        self.released = False

    def acquire(self, label, cancelable=True, timeout=600):
        return self._free

    def release(self):
        self.released = True


def test_archive_step_rejects_non_zip():
    msg = Message(document=ns(file_size=10, file_id="f", file_name="a.zip"), file=b"not a zip")
    state = State()
    asyncio.run(accounts.upload.files_sent(msg, state, _Pool(_Storage()), _Manager()))
    assert any("не ZIP" in r or "ZIP" in r for r in msg.texts)
    assert state.state != accounts.upload.ImportFiles.password  # nothing to ask a password for


def test_a_zip_broken_inside_is_said_not_left_unanswered():
    data = bytearray(_zip_bytes(extra={"acc.session": b"x" * 100}))
    at = data.find(b"x" * 100)
    data[at:at + 100] = b"y" * 100  # a bad CRC: still a ZIP by its header
    msg = Message(document=ns(file_size=len(data), file_id="f", file_name="a.zip"), file=bytes(data))
    state = State()
    asyncio.run(accounts.upload.files_sent(msg, state, _Pool(_Storage()), _Manager()))
    assert any("архив повреждён" in r for r in msg.texts) and not state.data.get("queue")


def test_archive_step_accepts_zip_and_asks_password():
    data = _zip_bytes()
    msg = Message(document=ns(file_size=len(data), file_id="f", file_name="a.zip"), file=data)
    state = State()
    asyncio.run(accounts.upload.files_sent(msg, state, _Pool(_Storage()), _Manager()))
    assert state.data.get("queue") == [data] and state.state == accounts.upload.ImportFiles.password
    assert any(r.startswith("<b>🔐 Пароль 2FA</b> — ") for r in msg.texts)  # a prompt's bold title


def test_a_2fa_txt_in_the_archive_is_its_password(monkeypatch):
    data = _zip_bytes(extra={"acc/2fa.txt": "2fa: from-txt\n"})
    msg = Message(document=ns(file_size=len(data), file_id="f", file_name="a.zip"), file=data)
    storage, manager, captured = _Storage(), _Manager(free=True), {}

    async def fake_convert(tdata_dir, proxy, password, sessions_dir, problems=None):
        captured["password"] = password
        problems.append("не удалось скрыть номер: boom")
        return "79990001122"

    monkeypatch.setattr(accounts.upload.tdata_import, "convert", fake_convert)
    monkeypatch.setattr(accounts.upload.tdata_import, "load_proxies", lambda path: [POOL_PROXY])
    asyncio.run(accounts.upload.files_sent(msg, State(), _Pool(storage), manager))
    assert captured["password"] == "from-txt" and storage.added == "sessions/79990001122.jsession"
    assert any("Воркер добавлен" in r and "⚠️ не удалось скрыть номер: boom" in r for r in msg.texts)
    assert any("из .txt" in r for r in msg.texts) and manager.released


def test_without_proxies_the_archive_is_refused(monkeypatch):
    """A worker's first login never from the server's IP: nothing connected, the operator sent to 🌐 Прокси."""
    data = _zip_bytes(extra={"2fa.txt": "pw"})
    msg = Message(document=ns(file_size=len(data), file_id="f", file_name="a.zip"), file=data)
    storage, manager = _Storage(), _Manager(free=True)
    monkeypatch.setattr(accounts.upload.tdata_import, "convert", lambda *a, **k: pytest.fail("connected"))
    monkeypatch.setattr(accounts.upload.tdata_import, "load_proxies", lambda path: [])
    asyncio.run(accounts.upload.files_sent(msg, State(), _Pool(storage), manager))
    assert storage.added is None and manager.released
    assert any(accounts.upload.tdata_import.NO_PROXIES in r for r in msg.texts)


def test_with_no_proxies_the_files_are_warned_of_and_imported_without_one_only_if_chosen(monkeypatch):
    upload = accounts.upload
    monkeypatch.setattr(upload.tdata_import, "load_proxies", lambda path: [])
    callback, state, pool = Callback(), State(), _Pool(_Storage())
    asyncio.run(upload.files_start(callback, state, _Manager(), pool))
    text, markup = callback.message.shown[-1]
    assert state.state == upload.ImportFiles.no_proxy and "нет прокси" in text
    assert [b.text for row in markup.inline_keyboard for b in row] == [
        "🌐 Загрузить прокси", "⚠️ Добавить без прокси", "✖️ Отмена"]
    asyncio.run(upload.no_proxy_chosen(Callback(), state))
    assert state.state == upload.ImportFiles.batch and state.data["no_proxy"] is True

    data = _zip_bytes(extra={"2fa.txt": "pw"})
    msg = Message(document=ns(file_size=len(data), file_id="f", file_name="a.zip"), file=data)
    proxies = []

    async def fake_convert(tdata_dir, proxy, password, sessions_dir, problems=None):
        proxies.append(proxy)
        return "79990001122"
    monkeypatch.setattr(upload.tdata_import, "convert", fake_convert)
    storage = _Storage()
    storage.add_jsession = lambda path: ns(account=ns(proxy=None, password=None))
    asyncio.run(upload.files_sent(msg, State({"no_proxy": True}), _Pool(storage), _Manager(free=True)))
    assert proxies == [None]
    assert any("Воркер добавлен" in r and upload.tdata_import.PROXYLESS in r for r in msg.texts)


def test_several_archives_at_once_go_in_turn_the_one_without_a_txt_asking_its_password(monkeypatch):
    with_txt, without = _zip_bytes(extra={"2fa.txt": "pw1"}), _zip_bytes()
    album = [Message(document=ns(file_size=1, file_id=str(n), file_name=f"{n}.zip"), file=data)
             for n, data in enumerate((with_txt, without, with_txt))]
    storage, manager, state, passwords = _Storage(), _Manager(free=True), State(), []

    async def fake_convert(tdata_dir, proxy, password, sessions_dir, problems=None):
        passwords.append(password)
        return f"7999000000{len(passwords)}"

    monkeypatch.setattr(accounts.upload.tdata_import, "convert", fake_convert)
    monkeypatch.setattr(accounts.upload.tdata_import, "load_proxies", lambda path: [POOL_PROXY])
    asyncio.run(accounts.upload.files_sent(album[0], state, _Pool(storage), manager, album=album))
    # the first in, the second waits for its password, the third after it
    assert passwords == ["pw1"] and state.state == accounts.upload.ImportFiles.password
    assert len(state.data["queue"]) == 2 and "в очереди: 2" in album[0].texts[-1]
    asyncio.run(accounts.upload.tdata_password(Message(text="typed"), state, _Pool(storage), manager))
    assert passwords == ["pw1", "typed", "pw1"] and state.state == accounts.upload.ImportFiles.files


def test_a_file_telegram_doesn_t_give_is_asked_for_again():
    from aiogram.exceptions import TelegramNetworkError

    msg = Message(document=ns(file_size=10, file_id="f", file_name="a.zip"),
               file=TelegramNetworkError(method=None, message="Request timeout error"))
    state = State()
    asyncio.run(accounts.upload.files_sent(msg, state, _Pool(_Storage()), _Manager()))
    assert "queue" not in state.data and any("Пришлите его ещё раз" in r for r in msg.texts)


def test_password_step_happy_path(monkeypatch):
    storage = _Storage()
    msg = Message(text="secret")
    state = State({"queue": [_zip_bytes()]})
    manager = _Manager(free=True)

    captured = {}

    async def fake_convert(tdata_dir, proxy, password, sessions_dir, problems=None):
        captured["password"] = password
        captured["tdata_dir"] = tdata_dir
        return "79990001122"

    monkeypatch.setattr(accounts.upload.tdata_import, "convert", fake_convert)
    monkeypatch.setattr(accounts.upload.tdata_import, "load_proxies", lambda path: [POOL_PROXY])

    asyncio.run(accounts.upload.tdata_password(msg, state, _Pool(storage), manager))

    assert captured["password"] == "secret" and msg.deleted  # not left in the chat
    assert storage.added == "sessions/79990001122.jsession"
    assert manager.released is True
    # ready for the next archive at once: no ➕ Добавить again
    assert state.state == accounts.upload.ImportFiles.files and state.data["queue"] == []
    assert "следующие файлы" in msg.texts[-1]
    assert any("воркер добавлен" in r.lower() for r in msg.texts)
    # the summary reports what the loaded file holds
    assert any("socks5://10.0.0.7:1080" in r and "2FA: да" in r for r in msg.texts)


def test_password_step_account_already_loaded(monkeypatch):
    storage = _Storage(phones=["79990001122"])  # loaded from a file not named after its phone
    msg = Message(text="-")
    manager = _Manager(free=True)

    async def fake_convert(tdata_dir, proxy, password, sessions_dir, problems=None):
        return "79990001122"

    monkeypatch.setattr(accounts.upload.tdata_import, "convert", fake_convert)
    monkeypatch.setattr(accounts.upload.tdata_import, "load_proxies", lambda path: [POOL_PROXY])

    asyncio.run(accounts.upload.tdata_password(msg, State({"queue": [_zip_bytes()]}), _Pool(storage), manager))

    assert storage.added is None
    assert any("уже есть" in r for r in msg.texts) and manager.released is True


def test_password_step_refuses_when_busy(monkeypatch):
    storage = _Storage()
    msg = Message(text="-")
    state = State({"queue": [_zip_bytes()]})
    manager = _Manager(free=False)

    asyncio.run(accounts.upload.tdata_password(msg, state, _Pool(storage), manager))

    assert storage.added is None
    assert any("Занят" in r for r in msg.texts)


def test_password_step_no_tdata_in_zip(monkeypatch):
    storage = _Storage()
    msg = Message(text="-")
    state = State({"queue": [_zip_bytes(with_tdata=False)]})
    manager = _Manager(free=True)

    asyncio.run(accounts.upload.tdata_password(msg, state, _Pool(storage), manager))

    assert storage.added is None
    assert any("не найдена папка tdata" in r for r in msg.texts)
    assert manager.released is True


def test_password_step_not_authorized(monkeypatch):
    storage = _Storage()
    msg = Message(text="-")
    state = State({"queue": [_zip_bytes()]})
    manager = _Manager(free=True)

    async def fake_convert(*a, **k):
        return None

    monkeypatch.setattr(accounts.upload.tdata_import, "convert", fake_convert)
    monkeypatch.setattr(accounts.upload.tdata_import, "load_proxies", lambda path: [POOL_PROXY])

    asyncio.run(accounts.upload.tdata_password(msg, state, _Pool(storage), manager))

    assert storage.added is None
    assert any("не авторизован" in r for r in msg.texts)


def test_password_step_rejects_non_text(monkeypatch):
    storage = _Storage()
    msg = Message(text=None)  # a sticker/photo: no text
    state = State({"queue": [_zip_bytes()]})
    manager = _Manager(free=True)

    async def fake_convert(*a, **k):
        raise AssertionError("must not import on a non-text reply")

    monkeypatch.setattr(accounts.upload.tdata_import, "convert", fake_convert)

    asyncio.run(accounts.upload.tdata_password(msg, state, _Pool(storage), manager))

    assert storage.added is None
    assert state.cleared is False  # still waiting for the password
    assert any("Нужен пароль текстом" in r for r in msg.texts)


def test_password_step_frees_the_slot_when_no_temp_dir(monkeypatch):
    # the slot is non-cancelable: a full disk at mkdtemp must not hold it until a restart
    def full_disk(prefix):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(accounts.upload.tempfile, "mkdtemp", full_disk)
    msg = Message(text="-")
    manager = _Manager(free=True)

    asyncio.run(accounts.upload.tdata_password(msg, State({"queue": [_zip_bytes()]}), _Pool(_Storage()), manager))

    assert manager.released is True
    assert any("Ошибка импорта" in r for r in msg.texts)


def test_password_step_refuses_an_archive_that_unpacks_too_big(monkeypatch):
    storage = _Storage()
    msg = Message(text="-")
    manager = _Manager(free=True)
    monkeypatch.setattr(accounts.upload.tdata_import, "MAX_UNZIPPED", 1)  # the test archive: two files, 2 bytes
    monkeypatch.setattr(accounts.upload.tdata_import.zipfile.ZipFile, "extractall",
                        lambda *a, **k: pytest.fail("unpacked"))

    asyncio.run(accounts.upload.tdata_password(msg, State({"queue": [_zip_bytes()]}), _Pool(storage), manager))

    assert storage.added is None and manager.released is True
    assert any("слишком велик" in r for r in msg.texts)


def test_password_with_spaces_is_kept_as_typed(monkeypatch):
    # as at the sign-in by phone: spaces may be part of a 2FA password, the stored one must match
    msg = Message(text=" secret ")
    captured = {}

    async def fake_convert(tdata_dir, proxy, password, sessions_dir, problems=None):
        captured["password"] = password
        return "79990001122"

    monkeypatch.setattr(accounts.upload.tdata_import, "convert", fake_convert)
    monkeypatch.setattr(accounts.upload.tdata_import, "load_proxies", lambda path: [POOL_PROXY])

    asyncio.run(accounts.upload.tdata_password(msg, State({"queue": [_zip_bytes()]}), _Pool(_Storage()),
                                        _Manager(free=True)))

    assert captured["password"] == " secret "


def test_a_tdata_import_without_a_password_by_button(monkeypatch):
    from bot.routers.accounts import upload

    passwords = []

    async def answered(message, state, pool, manager, password):
        passwords.append(password)

    monkeypatch.setattr(upload, "_answered", answered)
    asyncio.run(upload.tdata_no_password(Callback(), State(), None, types.SimpleNamespace(active=False)))
    asyncio.run(upload.tdata_password(Message("-"), State(), None, None))  # typed, as before the button
    assert passwords == [None, None]
