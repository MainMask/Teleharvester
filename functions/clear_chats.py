
from telethon import functions, types, TelegramClient

from functions.base import TelethonFunction
from functions.base.base import AccountLimited


class ClearDialogsFunc(TelethonFunction):
    """Clear all dialogs"""

    async def _wipe(self, session: TelegramClient, entity):
        """A chat's history deleted, or a channel / group left."""
        if isinstance(entity, (types.Channel, types.ChannelForbidden)):
            # the (freshly iterated) Channel entity, not the marked id: the InputChannel is built directly instead of
            # via a cache lookup
            await self.call(session, functions.channels.LeaveChannelRequest(entity))
            return
        # Telegram deletes in chunks: offset > 0 means more history is left; safe_call waits out short FloodWaits (a
        # mass wipe trips rate limits)
        while (await self.call(session, functions.messages.DeleteHistoryRequest(
                peer=entity, max_id=0, just_clear=True, revoke=True))).offset > 0:
            pass

    async def clear(self, session: TelegramClient, report):
        async with self.storage.ainitialize_session(session):
            # a worker that can't connect is skipped here, the others still run
            if await self.poll_me(session, report) is None:
                return

            try:
                async for dialog in session.iter_dialogs():
                    try:
                        await self._wipe(session, dialog.entity)
                    except AccountLimited as err:
                        # a long FloodWait: stop clearing this account, leave the others to run
                        await self.report_failed(report, f"[!] лимит, остановка. {err}")
                        return
                    except Exception as err:
                        await self.report_failed(report, f"[!] 🆔 {dialog.id}: {err}")
                        continue

                    await self.report_ok(report, f"Диалог 🆔 {dialog.id} | {dialog.title} удалён")
            except Exception as err:  # the listing itself (a long flood wait, a dropped connection): this worker only
                await self.report_failed(report, f"[!] не удалось получить список диалогов: {err}")

    async def run(self, report):
        await self.gather_in_order(self.clear, report)

