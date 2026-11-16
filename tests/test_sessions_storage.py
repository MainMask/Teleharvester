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
