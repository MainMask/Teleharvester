"""The bot's admin whitelist (bot/middlewares/auth.py)."""

import asyncio
from types import SimpleNamespace as ns

import pytest

from bot.middlewares.auth import AuthMiddleware


@pytest.mark.parametrize("data, passes", [
    ({"event_from_user": ns(id=42)}, True),
    ({"event_from_user": ns(id=7)}, False),
    ({}, False),  # an update with no user
], ids=["admin", "non-admin", "no-user"])
def test_only_an_admin_s_update_reaches_the_handler(data, passes):
    called = []

    async def handler(event, data):
        called.append(True)
        return "ok"

    result = asyncio.run(AuthMiddleware({42})(handler, object(), data))
    assert (result, called) == (("ok", [True]) if passes else (None, []))
