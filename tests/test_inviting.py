"""Inviting (functions/inviting.py): a source's members into a destination chat."""

import asyncio
import types
from types import SimpleNamespace as ns

import pytest

from functions.inviting import InvitingFunc

from fakes import Storage, collect, no_sleep


class TestInvitingMissingInvitees:
    def test_privacy_restricted_not_counted(self):
        from functions.inviting import InvitingFunc

        users = [ns(id=1, bot=False, deleted=False, is_self=False),
                 ns(id=2, bot=False, deleted=False, is_self=False)]

        class _S:
            async def get_me(self):
                return ns(first_name="A")

            async def get_entity(self, dest):
                return dest

            async def iter_participants(self, source):
                for u in users:
                    yield u

            async def __call__(self, request):
                return ns(missing_invitees=[ns(user_id=1)] if request.users[0].id == 1 else [])

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        fn.gap = no_sleep
        fn._limits = ns(reached=lambda k: False, bump=lambda k: None, cap=0, cap_of=lambda k: 0)

        async def resolve_source(session, link):
            return "src"

        fn.resolve_source = resolve_source
        msgs, report = collect()
        asyncio.run(fn.invite(_S(), "src", "dest", [1, 2], report))

        invited = [m for m in msgs if "приглашён" in m]
        assert invited == ["[A] приглашён 🆔 2, всего: 1"]

    def test_delay_after_privacy_error(self):
        # the invite request was sent even when it errors: the delay must still apply
        from telethon.errors import UserPrivacyRestrictedError

        from functions.inviting import InvitingFunc

        users = [ns(id=1, bot=False, deleted=False, is_self=False),
                 ns(id=2, bot=False, deleted=False, is_self=False)]

        class _S:
            async def get_me(self):
                return ns(first_name="A")

            async def get_entity(self, dest):
                return dest

            async def iter_participants(self, source):
                for u in users:
                    yield u

            async def __call__(self, request):
                raise UserPrivacyRestrictedError(request=None)

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        fn._limits = ns(reached=lambda k: False, bump=lambda k: None, cap=0, cap_of=lambda k: 0)
        delays = []

        async def count_delay():
            delays.append(1)

        fn.gap = count_delay

        async def resolve_source(session, link):
            return "src"

        fn.resolve_source = resolve_source
        _msgs, report = collect()
        asyncio.run(fn.invite(_S(), "src", "dest", [1, 2], report))

        assert len(delays) == 1  # after the errored first; none after the last of the share

    def test_the_listing_stops_once_the_whole_share_is_seen(self):
        # each worker lists the source itself (access hashes are per account): not past its share
        from functions.inviting import InvitingFunc

        listed = []

        class _S:
            async def get_me(self):
                return ns(first_name="A")

            async def get_entity(self, dest):
                return dest

            async def iter_participants(self, source):
                for i in range(1, 7):
                    listed.append(i)
                    yield ns(id=i, bot=False, deleted=False, is_self=i == 2)  # itself: seen, not invited

            async def __call__(self, request):
                return ns(missing_invitees=[])

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        fn.gap = no_sleep
        fn._limits = ns(reached=lambda k: False, bump=lambda k: None, cap=0, cap_of=lambda k: 0)

        async def resolve_source(session, link):
            return "src"

        fn.resolve_source = resolve_source
        msgs, report = collect()
        asyncio.run(fn.invite(_S(), "src", "dest", [1, 2], report))

        assert listed == [1, 2] and [m for m in msgs if "приглашён" in m] == ["[A] приглашён 🆔 1, всего: 1"]


class TestInviteJoinResult:
    def test_inviting_reads_chat_from_wrapped_updates(self):
        from telethon.tl.functions.messages import ImportChatInviteRequest

        from functions.inviting import InvitingFunc

        chat = ns(id=3)

        class _S:
            async def __call__(self, request):
                assert isinstance(request, ImportChatInviteRequest)
                return ns(updates=ns(chats=[chat]))  # ChatInviteJoinResultOk

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        assert asyncio.run(fn.resolve_source(_S(), "https://t.me/+abcdef")) is chat

    def test_inviting_webview_join_is_refused(self):
        from telethon.tl.types.messages import ChatInviteJoinResultWebView

        from functions.inviting import InvitingFunc

        class _S:
            async def __call__(self, request):
                return ChatInviteJoinResultWebView(bot_id=1, query_id=2, users=[])

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        with pytest.raises(ValueError, match="web-app"):
            asyncio.run(fn.resolve_source(_S(), "https://t.me/+abcdef"))


class TestInvitingPublicSource:
    def test_join_result_unwrapped(self):
        from functions.inviting import InvitingFunc

        chat = ns(id=4)

        class _S:
            async def __call__(self, request):
                return ns(updates=ns(chats=[chat]))  # JoinChannel -> ChatInviteJoinResultOk

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        assert asyncio.run(fn.resolve_source(_S(), "@public_chat")) is chat

    def test_join_result_without_chats_falls_back_to_a_lookup(self):
        from telethon.tl.functions.messages import CheckChatInviteRequest
        from telethon.tl.types import UpdatesTooLong

        from functions.inviting import InvitingFunc

        public, private = ns(id=4), ns(id=5)

        class _S:  # joined, but the result is UpdatesTooLong: no chats in it (as the joiner handles)
            async def __call__(self, request):
                if isinstance(request, CheckChatInviteRequest):
                    return ns(chat=private)  # ChatInviteAlready
                return ns(updates=UpdatesTooLong())

            async def get_entity(self, ref):
                assert ref == "@public_chat"
                return public

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        assert asyncio.run(fn.resolve_source(_S(), "@public_chat")) is public
        assert asyncio.run(fn.resolve_source(_S(), "https://t.me/+abcdef")) is private

    def test_basic_group_destination_stops_once(self):
        from functions.inviting import InvitingFunc

        users = [ns(id=i, bot=False, deleted=False, is_self=False) for i in (1, 2, 3)]

        from telethon import types as tl

        calls = []

        class _S:
            async def get_me(self):
                return ns(first_name="A")

            async def get_entity(self, dest):
                return tl.Chat(id=1, title="basic", photo=None, participants_count=3, date=None, version=1)

            async def iter_participants(self, source):
                for u in users:
                    yield u

            async def __call__(self, request):
                calls.append(request)

        fn = InvitingFunc(Storage(), ns(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
        fn.gap = no_sleep

        async def resolve_source(session, link):
            return "src"

        fn.resolve_source = resolve_source
        msgs, report = collect()
        asyncio.run(fn.invite(_S(), "src", "dest", [1, 2, 3], report))
        assert msgs == ["[!] [A] чат назначения — не супергруппа и не канал"] and calls == []


@pytest.mark.parametrize("link, public, ref", [
    ("https://t.me/name/", True, "@name"),
    ("https://t.me/name?start=1", True, "@name"),
    ("t.me/name/123", True, "@name"),
    ("@name", True, "@name"),
    ("https://t.me/+AbC/", False, "AbC"),
    ("https://t.me/joinchat/AbC", False, "AbC"),
    ("+AbC", False, "AbC"),
])
def test_inviting_link_forms(link, public, ref):
    from functions.inviting import InvitingFunc

    assert InvitingFunc.is_public(link) is public
    assert (InvitingFunc.public_ref(link) if public else InvitingFunc.invite_hash(link)) == ref


class TestChunkify:
    def test_split(self):
        assert InvitingFunc.chunkify([1, 2, 3, 4, 5], 2) == [[1, 2, 3], [4, 5]]


class TestInviteLink:
    def test_is_public(self):
        assert InvitingFunc.is_public("@durov") and InvitingFunc.is_public("https://t.me/durov")
        assert not any(InvitingFunc.is_public(link) for link in (
            "https://t.me/+AbCdEf", "https://t.me/joinchat/AbCdEf", "+AbCdEf"))

    def test_invite_hash(self):
        assert InvitingFunc.invite_hash("https://t.me/+AbCdEf") == "AbCdEf"
        assert InvitingFunc.invite_hash("https://t.me/joinchat/AbCdEf") == "AbCdEf"

    def test_public_ref(self):
        assert [InvitingFunc.public_ref(link) for link in ("https://t.me/durov", "@durov", "durov")] == ["@durov"] * 3


def test_inviting_run_reports_when_no_targets():
    from functions.inviting import InvitingFunc

    fn = InvitingFunc(Storage(), types.SimpleNamespace(delay=[0], worker_gap=[0], invite_per_account_daily=[0]))
    fn.sessions = []  # nothing to parse with

    messages = []

    async def report(text):
        messages.append(text)

    asyncio.run(fn.run("@src", "@dst", report))

    assert any("исходного чата" in m for m in messages)


def test_a_source_read_with_no_one_to_invite_is_not_called_unread(monkeypatch):
    """Its members read, but only bots and the stop list's people: nobody to invite — not «not read»."""
    fn = InvitingFunc(Storage(), ns(delay=[0], invite_per_account_daily=[0]))
    fn.sessions = [object()]

    async def nobody(source_link, report):
        return []

    monkeypatch.setattr(fn, "parse_targets", nobody)
    lines, report = collect()
    asyncio.run(fn.run("@src", "@dst", report))
    assert any("Приглашать некого" in line for line in lines)
    assert not any("ни одним аккаунтом" in line for line in lines)
