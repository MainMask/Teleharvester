"""🚪 Вступления (📈 Итоги): who joined by the invite links of a project's mailing texts, asked by the main account
(personal_sessions/) — an admin of the channel or group the links lead to — and logged in the project's outreach
(modules/outreach.py), where each join meets the send to that person. Read-only requests only."""
import asyncio

from telethon import types, utils
from telethon.errors import ChatAdminRequiredError
from telethon.tl.functions.messages import CheckChatInviteRequest, GetChatInviteImportersRequest

from modules import outreach

PAGE = 100  # importers per request


async def _importers(client, peer, link: str) -> list[tuple]:
    """(user id, when) of everyone who joined by `link`, newest first, page by page."""
    joined, offset_date, offset_user = [], None, types.InputUserEmpty()
    while True:
        result = await client(GetChatInviteImportersRequest(peer=peer, offset_date=offset_date,
                                                            offset_user=offset_user, limit=PAGE, link=link))
        joined += [(importer.user_id, importer.date) for importer in result.importers]
        if len(result.importers) < PAGE:
            return joined
        last = result.importers[-1]
        user = next(u for u in result.users if u.id == last.user_id)
        offset_date, offset_user = last.date, utils.get_input_user(user)


async def gather(client, home: str, links: list[str]) -> list[str]:
    """Each link's joins into the outreach log; a line per link: how many joined, how many are new, or why not."""
    lines = []
    for link in links:
        try:
            invite = await client(CheckChatInviteRequest(link.rsplit("+", 1)[-1]))
            if not isinstance(invite, types.ChatInviteAlready):
                lines.append(f"{link}: основной аккаунт не состоит в этом чате")
                continue
            joined = await _importers(client, invite.chat, link)
        except ChatAdminRequiredError:
            lines.append(f"{link}: основной аккаунт не админ этого чата")
            continue
        except (ConnectionError, asyncio.CancelledError):
            raise
        except Exception as err:  # expired, revoked, another admin's link it can't see: the others still go
            lines.append(f"{link}: {err}")
            continue
        new = await asyncio.to_thread(outreach.log_joins, home, link, joined)
        lines.append(f"{link}: вступили {len(joined)}, новых {new}")
    return lines
