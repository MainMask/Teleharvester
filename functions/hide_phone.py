from functions.base import TelethonFunction
from modules.tdata_import import HIDE_PHONE


class HidePhoneFunc(TelethonFunction):
    """Hide phone number"""

    async def hide(self, session, report):
        if await self.request_each(
                session, report, lambda: HIDE_PHONE,
                "номер скрыт, найти по нему могут только контакты", "не удалось скрыть номер"):
            self.mark_done(session)

    async def run(self, report):
        await self.run_sequential(self.hide, report)
