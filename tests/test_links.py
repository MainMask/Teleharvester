"""Post and chat links (functions/base): a t.me link read as a post, a comment or a chat, and resolved."""

import asyncio
from types import SimpleNamespace as ns

import pytest

from functions.base.base import BaseFunction

from fakes import Storage


@pytest.mark.parametrize("link", [
    "https://t.me/durov/123", "https://t.me/durov/123?single",
    "https://t.me/durov/5/123",  # a topic's post
    "https://telegram.dog/durov/5/123", "HTTPS://T.ME/durov/5/123",  # any host it accepts (_TME_LINK), in any case
])
def test_a_public_post_link_is_its_channel_and_post(link):
    assert BaseFunction.is_message_link(link)
    assert BaseFunction.parse_message_link(link) == ("durov", 123)


@pytest.mark.parametrize("link", ["https://t.me/c/1234567890/89", "https://t.me/c/1234567890/5/89?comment=1"])
def test_a_private_post_link_is_its_channel_id_and_post(link):
    peer, message_id = BaseFunction.parse_message_link(link)
    assert (peer.channel_id, message_id) == (1234567890, 89)


@pytest.mark.parametrize("link, is_post", [
    *((link, True) for link in ("t.me/chan/5", "https://t.me/chan/5?comment=7", "https://t.me/c/123/456",
                                "t.me/forum/3/40", "https://telegram.me/chan/5")),
    # a private chat's own link and an invite: chats, not posts
    *((link, False) for link in ("@chan", "t.me/chan", "https://t.me/chan/abc", "5", "просто текст",
                                 "https://t.me/c/1234567890", "t.me/+AbCdEf/5", "hello/5")),
])
def test_a_post_link_is_told_from_a_chat_s(link, is_post):
    assert BaseFunction.is_message_link(link) is is_post


class _Resolver:
    def __init__(self, cached):
        self.cached, self.dialogs_loaded = cached, 0

    async def get_input_entity(self, peer):
        if not self.cached:
            raise ValueError("Could not find the input entity")
        return ("input", peer.channel_id)

    async def get_dialogs(self):
        self.dialogs_loaded += 1
        self.cached = True


def _resolve(session, peer):
    from functions.base import TelethonFunction

    return asyncio.run(TelethonFunction(Storage(), ns()).resolve_chat(session, peer))


@pytest.mark.parametrize("cached, loaded", [
    pytest.param(False, 1, id="cache_miss_loads_the_dialogs_once"),
    pytest.param(True, 0, id="cached_needs_no_dialogs"),
])
def test_a_private_link_chat_s_dialogs(cached, loaded):
    from telethon.tl.types import PeerChannel

    session = _Resolver(cached=cached)
    assert _resolve(session, PeerChannel(5)) == ("input", 5) and session.dialogs_loaded == loaded


def test_a_public_peer_is_passed_as_is():
    session = _Resolver(cached=False)
    assert _resolve(session, "durov") == "durov" and session.dialogs_loaded == 0
