"""🔄 Вступления (bot/services/joins.py): who joined by a run's invite link, asked by the main account, into the
project's outreach log."""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace as ns

from telethon import types
from telethon.errors import ChatAdminRequiredError
from telethon.tl.functions.messages import CheckChatInviteRequest, GetChatInviteImportersRequest

from bot.services import joins
from modules import outreach

WHEN = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)


class _Client:
    """The main account: `invites` hash -> CheckChatInvite's answer (an exception raised), `joined` the importers."""

    def __init__(self, invites, joined=(), admin=True):
        self.invites, self.joined, self.admin, self.pages = invites, list(joined), admin, []

    async def __call__(self, request):
        if isinstance(request, CheckChatInviteRequest):
            answer = self.invites[request.hash]
            if isinstance(answer, Exception):
                raise answer
            return answer
        assert isinstance(request, GetChatInviteImportersRequest)
        if not self.admin:
            raise ChatAdminRequiredError(request=None)
        self.pages.append(request.offset_date)
        start = 0 if request.offset_date is None else next(
            i for i, user in enumerate(self.joined) if user == request.offset_user.user_id) + 1
        page = self.joined[start:start + request.limit]
        return ns(importers=[ns(user_id=user, date=WHEN) for user in page],
                  users=[types.User(id=user, access_hash=user * 10) for user in page])


def _already():
    return types.ChatInviteAlready(chat=types.Channel(id=1, title="c", photo=types.ChatPhotoEmpty(), date=WHEN,
                                                      access_hash=2))


def test_every_page_of_joins_is_logged_once(tmp_path, monkeypatch):
    monkeypatch.setattr(joins, "PAGE", 2)
    client = _Client({"abc": _already()}, joined=[5, 6, 7])
    lines = asyncio.run(joins.gather(client, str(tmp_path), ["https://t.me/+abc"]))
    assert lines == ["https://t.me/+abc: вступили 3, новых 3"] and len(client.pages) == 2
    lines = asyncio.run(joins.gather(client, str(tmp_path), ["https://t.me/+abc"]))
    assert lines == ["https://t.me/+abc: вступили 3, новых 0"]  # logged already
    logged = [json.loads(line) for line in (tmp_path / outreach.JOINS_NAME).read_text().splitlines()]
    assert [(e["link"], e["user"]) for e in logged] == [("https://t.me/+abc", u) for u in (5, 6, 7)]


def test_a_link_it_can_t_see_is_said_and_the_others_still_go(tmp_path):
    client = _Client({"gone": ValueError("INVITE_HASH_EXPIRED"), "stranger": types.ChatInvite(
        title="x", photo=types.PhotoEmpty(id=0), participants_count=1, color=0), "ok": _already()}, joined=[5])
    lines = asyncio.run(joins.gather(client, str(tmp_path), ["https://t.me/+gone", "https://t.me/+stranger",
                                                             "https://t.me/+ok"]))
    assert lines == ["https://t.me/+gone: INVITE_HASH_EXPIRED",
                     "https://t.me/+stranger: основной аккаунт не состоит в этом чате",
                     "https://t.me/+ok: вступили 1, новых 1"]
    client = _Client({"ok": _already()}, admin=False)
    assert asyncio.run(joins.gather(client, str(tmp_path), ["https://t.me/+ok"])) == [
        "https://t.me/+ok: основной аккаунт не админ этого чата"]
