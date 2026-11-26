"""Offline tests for the rate-limit / account-rotation core in functions/base.

These pin the behaviour the deep refactor must preserve: short flood-waits are
waited out, and exhausted accounts raise AccountLimited.
"""

import asyncio
import contextlib
import types
from types import SimpleNamespace as ns
from unittest.mock import patch

import pytest
from telethon.errors import (
    FloodWaitError,
    PeerFloodError,
    SlowModeWaitError,
    UserBannedInChannelError,
    UserDeactivatedBanError,
    UserRestrictedError,
)

from telethon.tl.functions.account import UpdateUsernameRequest
from telethon.tl.functions.channels import CreateChannelRequest, InviteToChannelRequest, JoinChannelRequest
from telethon.tl.functions.messages import SendMessageRequest
from telethon.tl.functions.photos import UploadProfilePhotoRequest

from functions.base.base import AccountLimited, pick_seconds
from functions.base.telethon import TelethonFunction
from modules import flood_quarantine

from fakes import Session, Storage, collect


def _fn(sessions, delay=(0,)):
    """A TelethonFunction with fake storage/settings; ainitialize_session is a no-op CM."""
    @contextlib.asynccontextmanager
    async def ainitialize_session(session):
        yield session

    storage = types.SimpleNamespace(
        sessions=list(sessions),
        ainitialize_session=ainitialize_session,
    )
    settings = types.SimpleNamespace(delay=list(delay))
    return TelethonFunction(storage, settings)


class TestSafeCall:
    def test_short_wait_is_retried_then_succeeds(self):
        calls = []

        async def make():
            calls.append(1)
            if len(calls) == 1:
                raise FloodWaitError(request=None, capture=5)  # <= rate_wait_limit
            return "ok"

        fn = _fn(["a"])
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()):
            result = asyncio.run(fn.safe_call(make))

        assert result == "ok"
        assert len(calls) == 2

    @pytest.mark.parametrize("wait", [
        pytest.param(10_000, id="long_wait"),  # > rate_wait_limit
        pytest.param(1, id="max_retries"),  # short, but never-ending
    ])
    def test_a_flood_wait_ends_in_account_limited(self, wait):
        async def make():
            raise FloodWaitError(request=None, capture=wait)

        fn = _fn(["a"])
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()), pytest.raises(AccountLimited):
            asyncio.run(fn.safe_call(make))

    def test_the_third_wait_of_500_s_or_more_starts_a_quarantine(self):
        async def make():
            raise FloodWaitError(request=None, capture=500)

        fn = _fn(["a"])
        fn.storage.get_session_path = lambda session: f"sessions/{session}.jsession"
        reasons = []
        for hour in range(flood_quarantine.COUNT):  # each after the last one's rest
            with pytest.raises(AccountLimited) as err, \
                    patch("modules.flood_quarantine.time.time", return_value=hour * 3600):
                asyncio.run(fn.safe_call(make, "a"))
            reasons.append(str(err.value))

        assert reasons[:-1] == ["флуд-лимит 500 с"] * (flood_quarantine.COUNT - 1)
        assert "🧊 карантин до" in reasons[-1]
        assert flood_quarantine.until("sessions/a.jsession", now=hour * 3600) is not None

    def test_a_longer_wait_rests_the_worker_and_counts_once(self):
        async def make():
            raise FloodWaitError(request=None, capture=3000)

        fn = _fn(["a"])
        fn.storage.get_session_path = lambda session: f"sessions/{session}.jsession"
        for _ in range(flood_quarantine.COUNT):  # the same wait, met by runs that had the worker before its rest
            with pytest.raises(AccountLimited):
                asyncio.run(fn.safe_call(make, "a"))

        assert flood_quarantine.resting("sessions/a.jsession") is not None
        assert flood_quarantine.until("sessions/a.jsession") is None

    @pytest.mark.parametrize("request_, benched", [
        (UpdateUsernameRequest("name"), False),  # the warmup's username: that method's wait alone
        (UploadProfilePhotoRequest(), False),
        (CreateChannelRequest("t", "a"), False),  # 📺
        (SendMessageRequest("me", "hi"), True),  # a PM: the worker rests
        (JoinChannelRequest("chat"), True),
        (InviteToChannelRequest("chat", []), True),
    ], ids=lambda value: type(value).__name__ if not isinstance(value, bool) else str(value))
    def test_a_profile_s_long_wait_leaves_the_run_but_rests_the_worker_from_no_job(self, request_, benched):
        async def make():
            raise FloodWaitError(request=request_, capture=36000)

        fn = _fn(["a"])
        fn.storage.get_session_path = lambda session: f"sessions/{session}.jsession"
        for _ in range(flood_quarantine.COUNT):
            with pytest.raises(AccountLimited, match="флуд-лимит 36000 с"):
                asyncio.run(fn.safe_call(make, "a"))

        assert (flood_quarantine.resting("sessions/a.jsession") is not None) is benched
        assert flood_quarantine.until("sessions/a.jsession") is None

    def test_a_wait_waited_out_is_no_rest(self):
        async def make():
            raise FloodWaitError(request=None, capture=1)  # short, but never-ending

        fn = _fn(["a"])
        fn.storage.get_session_path = lambda session: f"sessions/{session}.jsession"
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()), pytest.raises(AccountLimited):
            asyncio.run(fn.safe_call(make, "a"))

        assert flood_quarantine.resting("sessions/a.jsession") is None

    @pytest.mark.parametrize("error", [
        FloodWaitError(request=None, capture=499),  # long enough to leave the run, not to count
        SlowModeWaitError(request=None, capture=10_000),  # the chat's, not the account's
    ], ids=lambda error: type(error).__name__)
    def test_a_shorter_wait_or_a_slow_mode_does_not_count(self, error):
        async def make():
            raise error

        fn = _fn(["a"])
        fn.storage.get_session_path = lambda session: f"sessions/{session}.jsession"
        for _ in range(flood_quarantine.COUNT):
            with pytest.raises(AccountLimited):
                asyncio.run(fn.safe_call(make, "a"))

        assert flood_quarantine.until("sessions/a.jsession") is None

    @pytest.mark.parametrize("error", [
        PeerFloodError(request=None), UserDeactivatedBanError(request=None), UserRestrictedError(request=None),
        SlowModeWaitError(request=None, capture=10_000),  # a slow mode too long to wait out
        UserBannedInChannelError(request=None),  # the account's ban there, not the chat's: no leave
    ], ids=lambda error: type(error).__name__)
    def test_an_account_s_limit_raises_account_limited(self, error):
        async def make():
            raise error

        with pytest.raises(AccountLimited):
            asyncio.run(_fn(["a"]).safe_call(make))

    def test_short_slow_mode_is_waited_out(self):
        calls = []

        async def make():
            calls.append(1)
            if len(calls) == 1:
                raise SlowModeWaitError(request=None, capture=5)
            return "ok"

        fn = _fn(["a"])
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()):
            assert asyncio.run(fn.safe_call(make)) == "ok"

        assert len(calls) == 2

    def test_import_phone_contact_waits_out_flood(self):
        calls = []

        async def session(request):
            calls.append(1)
            if len(calls) == 1:
                raise FloodWaitError(request=None, capture=5)
            return types.SimpleNamespace(users=["u"], retry_contacts=[])

        fn = _fn([session])
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()):
            assert asyncio.run(fn.import_phone_contact(session, "+100")) == ["u"]

        assert len(calls) == 2

    def test_import_phone_contact_out_of_imports_is_account_limited(self):
        async def session(request):  # Telegram's answer at the import limit: no error, the number to retry
            return types.SimpleNamespace(users=[], retry_contacts=[request.contacts[0].client_id])

        fn = _fn([session])
        try:
            asyncio.run(fn.import_phone_contact(session, "+100"))
        except AccountLimited as err:
            assert "лимит импорта контактов" in str(err)
        else:
            raise AssertionError("no AccountLimited")


def _noop_sleep():
    async def sleep(_seconds):
        return None

    return sleep


class TestLiveDelay:
    def test_broadcast_reads_the_delay_at_each_pause(self, monkeypatch):
        from functions import base
        from functions.broadcast import Broadcast

        slept = []

        async def sleep(seconds):
            slept.append(seconds)

        monkeypatch.setattr(base.base.asyncio, "sleep", sleep)
        settings = ns(delay=[7], messages_count=0)
        fn = Broadcast(Storage(), settings)
        fn.configure(0)
        asyncio.run(fn.delay())
        settings.delay = [3]  # what Settings.set_delay does: a new list
        asyncio.run(fn.delay())
        assert slept == [7, 3]

    def test_sequential_pause_read_before_each_account(self, monkeypatch):
        from functions import base
        from functions.reactions import ReactionsFunc

        slept = []
        settings = ns(worker_gap=[7])

        async def sleep(seconds):
            slept.append(seconds)
            settings.worker_gap = [3]  # changed in ⚙️ during the first pause

        monkeypatch.setattr(base.base.asyncio, "sleep", sleep)
        fn = ReactionsFunc(Storage(), settings)
        fn.sessions = [Session("A"), Session("B"), Session("C")]
        msgs, report = collect()
        asyncio.run(fn.run("t.me/chan/5", "🔥", report))
        assert slept == [7, 3]


class TestPickSeconds:
    def test_single(self):
        assert pick_seconds([7]) == 7

    def test_range_and_reversed_range(self):
        for pause in ([3, 5], [5, 3]):
            assert pick_seconds(pause) in (3, 4, 5)
