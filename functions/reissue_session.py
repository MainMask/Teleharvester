from telethon import TelegramClient

from functions.base import TelethonFunction
from modules import login


class SessionStep(TelethonFunction):
    """A modules/login step on each worker's session in turn (`step`: its function's name there — looked up at the
    call, so tests may replace it), `failed`: what is said of a worker it failed on. No "Func": no function itself."""
    step = failed = ""

    async def one(self, session: TelegramClient, report):
        path = self.storage.get_session_path(session)  # before: the storage then holds the new client, not `session`
        async with self.storage.ainitialize_session(session):
            me = await self.poll_me(session, report)
            if me is None:
                return
            try:
                done = await getattr(login, self.step)(self.storage, session, path)
            except Exception as err:
                self.progress_failed()
                await report(f"[{me.first_name}] {self.failed}: {err}")
            else:
                self.mark_done(session, path=path)
                self.progress_ok()
                await report(f"[{me.first_name}] {done}")

    async def run(self, report):
        await self.run_sequential(self.one, report)


class ReissueSessionFunc(SessionStep):
    """Reissue the workers' sessions: a bought key's copy (a seller's) ends with the old one (modules/login.py)"""
    step, failed = "reissue_worker", "сессия не перевыпущена"
