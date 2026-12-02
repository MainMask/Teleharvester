

from telethon.tl.functions.account import GetAuthorizationsRequest, ResetAuthorizationRequest
from telethon import TelegramClient

from functions.base import TelethonFunction


class TerminateSessionsFunc(TelethonFunction):
    """Terminate other authorized sessions; the worker's reserve (🛟) stays"""

    async def terminate_sessions(self, session: TelegramClient, report):
        async with self.storage.ainitialize_session(session):
            try:
                authorizations = await self.call(session, GetAuthorizationsRequest())
            except Exception as error:
                await self.report_failed(report, f"[!] не удалось получить список сессий: {error}")
                return

            json_session = self.json_session(session)
            reserve = json_session.account.reserve_hash if json_session is not None else None
            failed = False
            for authorization in authorizations.authorizations:
                if authorization.hash not in (0, reserve):
                    try:
                        await self.call(session, ResetAuthorizationRequest(hash=authorization.hash))
                    except Exception as error:
                        failed = True
                        await self.report_failed(report, f"[!] ошибка: {error}")
                    else:
                        self.progress_ok()
                        await report(f"Сессия сброшена: {authorization.ip} "
                                     f"({authorization.device_model}, {authorization.platform})")
            if not failed:
                self.mark_done(session)

    async def run(self, report):
        await self.gather_in_order(self.terminate_sessions, report)
