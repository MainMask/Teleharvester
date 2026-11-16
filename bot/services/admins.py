"""What the bot tells the admins by itself — its start, the evening's summary, the proxies' daily check, Toolsy's
payments — goes to every admin alike (the replies to a mailing too: bot/services/autoreply.make_notify)."""
import logging

log = logging.getLogger(__name__)


async def tell(bot, admins, text: str, **kwargs) -> bool:
    """`text` (send_message's `kwargs` with it) to every admin, each on its own: one who can't be written to (blocked
    the bot, never opened it) is logged, the others still told. True if at least one was."""
    return await _each(admins, lambda admin: bot.send_message(admin, text, **kwargs))


async def tell_document(bot, admins, document, caption: str) -> bool:
    """`document` (an InputFile) to every admin, as tell does a text. True if at least one got it."""
    return await _each(admins, lambda admin: bot.send_document(admin, document, caption=caption))


async def _each(admins, send) -> bool:
    told = False
    for admin in sorted(admins):
        try:
            await send(admin)
            told = True
        except Exception as err:
            log.warning("admin %s not told: %s", admin, err)
    return told
