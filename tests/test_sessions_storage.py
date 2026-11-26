"""A project's workers loaded from their files (modules/storages/sessions_storage.py)."""

import asyncio
import dataclasses
import os
import tempfile
from types import SimpleNamespace as ns
from unittest import mock

import pytest
from telethon.sessions import StringSession

from modules.types.account_settings import AccountSettings

import conftest


class TestSessionsStorage:
    @pytest.mark.parametrize("name, content", [
        pytest.param("sqlite.session", b"SQLite format 3\x00\xff\xfe\x80", id="binary_session"),
        pytest.param("broken.jsession", b"{not json", id="broken_jsession"),
    ])
    def test_an_unreadable_session_file_is_skipped(self, tmp_path, name, content):
        from modules.storages.sessions_storage import SessionsStorage

        (tmp_path / name).write_bytes(content)
        storage = SessionsStorage(str(tmp_path), 1, "hash", home=conftest.home())
        assert storage.sessions == []


class TestSessionFiles:
    def test_ipv6_string_session_loaded_garbage_skipped(self, tmp_path):
        from modules.storages.sessions_storage import SessionsStorage

        ss = StringSession()
        ss.set_dc(2, "2001:67c:4e8:f002::a", 443)
        ss._auth_key = __import__("telethon.crypto", fromlist=["AuthKey"]).AuthKey(b"\x01" * 256)
        v6 = ss.save()
        assert len(v6) == 369
        (tmp_path / "v6.session").write_text(v6)
        (tmp_path / "junk.session").write_text("x" * 100)

        storage = SessionsStorage(str(tmp_path), 1, "hash", home=conftest.home())
        assert list(storage.full_sessions) == [str(tmp_path / "v6.session")]

    def test_string_session_has_entities_set(self):
        # the bot clears this private set after each job / autoreply round to bound memory;
        # a Telethon upgrade that renames it would silently turn that clearing into a no-op

        assert isinstance(StringSession()._entities, set)

class TestSessionRelease:
    def test_ainitialize_session_clears_entity_cache(self, tmp_path):
        # The shared release point for rotation/gather functions: on disconnect the worker's growing
        # _entities set is dropped too.
        from modules.storages.sessions_storage import SessionsStorage

        storage = SessionsStorage(str(tmp_path), 1, "hash")

        class S:
            def __init__(self):
                self.session = ns(_entities={("u", 1)})
                self.connected = False

            async def connect(self):
                self.connected = True

            async def disconnect(self):
                self.connected = False

        async def scenario():
            s = S()
            async with storage.ainitialize_session(s):
                s.session._entities.add(("u", 2))
            return s.session._entities, s.connected

        entities, connected = asyncio.run(scenario())
        assert entities == set() and connected is False


class TestAccountSettingsRoundTrip:
    def _base_dict(self, proxy):
        return {
            "auth_key": "KEY",
            "account": {
                "first_name": "John",
                "last_name": "Doe",
                "user_id": 123,
                "added_at": 1700000000.0,
                "phone_number": "123456789",
                "username": None,
            },
            "application": {
                "api_id": 6,
                "api_hash": "hash",
                "device_name": "PC 64bit",
                "app_version": "4.0.2",
                "sdk": "Linux",
                "lang_pack": "tdesktop",
                "system_lang_code": "en",
            },
            "proxy": proxy,
            "password": None,
            "registered_at": None,
            "registration_month": None,
            "old_auth_key": None,
            "own_key": False,
            "reserve_auth_key": None,
            "reserve_hash": None,
        }

    @pytest.mark.parametrize("proxy", [
        None, {"proxy_type": "socks5", "ip": "1.2.3.4", "port": 1080, "user": "u", "password": "p"}])
    def test_roundtrip(self, proxy):
        data = self._base_dict(proxy)
        assert dataclasses.asdict(AccountSettings.from_dict(data)) == data

    def test_failed_save_keeps_existing_file(self):
        # the .jsession holds the only copy of the auth key: a write that dies midway
        # must leave the previous file intact, not a truncated one
        settings = AccountSettings.from_dict(self._base_dict(None))

        def crash(fd):  # the new file is written, then the disk fails before it takes the old one's place
            raise OSError("disk full")

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "123456789.jsession")
            with open(path, "w") as fileobj:
                fileobj.write("ORIGINAL")

            with mock.patch("modules.atomic_file.os.fsync", crash):
                with pytest.raises(OSError):
                    settings.save(path)

            with open(path) as fileobj:
                assert fileobj.read() == "ORIGINAL"

    def test_save_keeps_file_mode(self):
        # a .jsession the operator locked down (it holds the auth key) must stay private
        settings = AccountSettings.from_dict(self._base_dict(None))

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "123456789.jsession")
            with open(path, "w") as fileobj:
                fileobj.write("{}")
            os.chmod(path, 0o600)

            settings.save(path)

            assert os.stat(path).st_mode & 0o777 == 0o600

    def test_new_file_is_private(self):
        settings = AccountSettings.from_dict(self._base_dict(None))

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "123456789.jsession")

            settings.save(path)

            assert os.stat(path).st_mode & 0o777 == 0o600


class TestAppUpdate:
    """An account stored with an app version of another MTProto layer than Telethon's: its app "updated" once, its
    device kept (modules/generators/update.py)."""

    @pytest.mark.parametrize("stored, now", [
        ((2040, "7.2.9 x64", "Windows 10"), ("7.4.4 x64", "Windows 10 x64")),  # opentele's tdata profile
        ((2040, "3.7.3 x64", "Linux dwm X11 glibc 2.32"), ("7.4.4", "Linux dwm X11 glibc 2.32")),  # no x64 on Linux
        ((6, "8.8.5", "11 R? (30)"), ("13.2.2 (7303)", "SDK 30")),  # the old generator's
        ((6, "10.14.5 (5000)", "SDK 33"), ("13.2.2 (7303)", "SDK 33")),  # a seller's
        ((6, "13.2.1 (7291)", "SDK 36"), ("13.2.1 (7291)", "SDK 36")),  # current: as it is
        ((2040, "7.4.0 x64", "Windows 11 x64"), ("7.4.0 x64", "Windows 11 x64")),
        ((21724, "0.26.1", "SDK 33"), ("0.26.1", "SDK 33")),  # an app not known here: as it is
    ])
    def test_updated(self, stored, now):
        from modules.generators.update import updated
        assert updated(*stored) == now

    def test_the_storage_saves_it_once_and_keeps_the_device(self, tmp_path):
        import json
        from modules.storages.sessions_storage import SessionsStorage

        data = TestAccountSettingsRoundTrip()._base_dict(None)
        data["auth_key"] = StringSession.save(_string_session())
        data["application"].update(api_id=2040, device_name="Desktop", app_version="7.2.9 x64", sdk="Windows 10",
                                   system_lang_code="en-US")
        path = tmp_path / "123456789.jsession"
        path.write_text(json.dumps(data))

        storage = SessionsStorage(str(tmp_path), 1, "hash", home=conftest.home())
        saved = json.loads(path.read_text())["application"]
        assert (saved["device_name"], saved["app_version"], saved["sdk"]) == ("Desktop", "7.4.4 x64", "Windows 10 x64")
        client = storage.full_sessions[str(path)]
        init = client._init_request
        assert (init.app_version, init.system_version) == ("7.4.4 x64", "Windows 10 x64")
        # as TDesktop sends them: its lang_pack (Telethon's own is empty), the app's language apart from the system's
        assert (init.lang_pack, init.lang_code, init.system_lang_code) == ("tdesktop", "en", "en-US")
        before = path.stat().st_mtime_ns
        SessionsStorage(str(tmp_path), 1, "hash", home=conftest.home())
        assert path.stat().st_mtime_ns == before  # current now: not written again


def _string_session():
    from telethon.crypto import AuthKey
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(b"k" * 256)
    return session
