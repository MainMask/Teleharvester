
from functions.base import TelethonFunction
from modules.tdata_import import HIDE_LAST_SEEN as HIDE  # the warmup's too


class HideLastSeenFunc(TelethonFunction):
    """Hide last seen"""

    async def hide(self, session, report):
        if await self.request_each(
                session, report, lambda: HIDE,
                "последний визит скрыт", "не удалось скрыть"):
            self.mark_done(session)

    async def run(self, report):
        await self.run_sequential(self.hide, report)
