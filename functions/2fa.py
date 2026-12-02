
from modules import tdata_import, two_step

from telethon import TelegramClient, functions
from functions.base import TelethonFunction


class SetPasswordFunc(TelethonFunction):
    """Set two-step verification password to accounts"""

    async def edit_2fa(self, session: TelegramClient, password: str, report):
        async def act(me) -> str:
            json_session = self.json_session(session)
            current_password = json_session.account.password if json_session else None
            has_password = (await self.call(session, functions.account.GetPasswordRequest())).has_password
            email_left = await two_step.set_password(session, current_password, password, has_password)
            return "пароль изменён" + (" — ⚠️ но почта восстановления осталась" if email_left else "")

        def keep():
            # first: a later change needs the current one, and a re-import of its tdata too; the mark even if it fails
            try:
                tdata_import.remember_password(self.storage, session, password)
            finally:
                self.mark_done(session)

        await self.each_worker(session, report, act, "пароль не изменён", keep)

    async def run(self, password: str, report):
        await self.run_sequential(
            lambda session, report: self.edit_2fa(session, password, report),
            report,
        )

