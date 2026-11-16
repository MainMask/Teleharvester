"""Offline tests for the rate-limit / account-rotation core in functions/base.

These pin the behaviour the deep refactor must preserve: short flood-waits are
waited out, exhausted accounts raise AccountLimited, and run_with_rotation retries
the same item on the next account.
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

from functions.base.base import AccountLimited, pick_seconds
from functions.base.telethon import TelethonFunction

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


class TestRunWithRotation:
    def test_rotates_to_next_account_on_limit(self):
        # first account limits on the 2nd item; the 2nd account picks it up
        attempts = []
        limited_once = {"a"}

        async def action(session, item):
            attempts.append((session, item))
            if session in limited_once and item == 2:
                limited_once.discard(session)  # only limit once, on this item
                raise AccountLimited("cap")

        fn = _fn(["a", "b"])
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()):
            asyncio.run(fn.run_with_rotation([1, 2, 3], action))

        # item 2 is retried on "b" after "a" is limited; nothing is skipped
        assert attempts == [("a", 1), ("a", 2), ("b", 2), ("b", 3)]

    def test_stops_when_items_exhausted(self):
        processed = []

        async def action(session, item):
            processed.append(item)

        fn = _fn(["a", "b", "c"])
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()):
            asyncio.run(fn.run_with_rotation([1, 2], action))

        assert processed == [1, 2]  # finishes on "a", never touches "b"/"c"

    @pytest.mark.parametrize("accounts, limited_on, processed", [
        (["a", "b"], {1, 2, 3}, 0),  # every account limits at once: nothing through, the caller reports the rest
        (["a", "b"], {2}, 1),        # "a" sends item 1, then both limit on item 2
        (["a"], set(), 3),
    ], ids=["exhausted", "partly", "all"])
    def test_returns_how_many_items_went_through(self, accounts, limited_on, processed):
        async def action(session, item):
            if item in limited_on:
                raise AccountLimited("cap")

        fn = _fn(accounts)
        with patch("functions.base.base.asyncio.sleep", new=_noop_sleep()):
            assert asyncio.run(fn.run_with_rotation([1, 2, 3], action)) == processed

    def test_delay_runs_between_items_but_not_after_the_last(self):
        sleeps = []

        async def sleep(seconds):
            sleeps.append(seconds)

        async def action(session, item):
            pass

        fn = _fn(["a"], delay=[5])
        with patch("functions.base.base.asyncio.sleep", new=sleep):
            asyncio.run(fn.run_with_rotation([1, 2, 3], action))

        assert sleeps == [5, 5]  # 3 items -> 2 delays, none after the final item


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
        settings = ns(delay=[7])

        async def sleep(seconds):
            slept.append(seconds)
            settings.delay = [3]  # changed in ⚙️ during the first pause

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
