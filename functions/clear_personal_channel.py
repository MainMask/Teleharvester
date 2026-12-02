
from telethon.tl.functions.account import UpdatePersonalChannelRequest, UpdateProfileRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.types import InputChannelEmpty, InputUserSelf

from functions.base import TelethonFunction
from functions.set_personal_channel import bio_without, channel_in_bio


class ClearPersonalChannelFunc(TelethonFunction):
    """Clear personal channel"""

    async def clear(self, session, report):
        async def act(me) -> str:
            try:  # its channel, before it goes — for the bio only: the channel goes all the same
                full, bio = await self.call(session, GetFullUserRequest(InputUserSelf())), ""
            except Exception as err:
                full, bio = None, f", bio не проверено: {err}"
            await self.call(session, UpdatePersonalChannelRequest(InputChannelEmpty()))
            # marked here, not in each_worker's keep: a ⏹ while the bio is cleaned must not lose it
            kept = ""
            try:
                self.mark_done(session)
            except Exception as err:
                kept = f" — ⚠️ но не сохранено: {err}"
            return f"канал убран из профиля{bio if full is None else await self.out_of_bio(session, full)}{kept}"

        await self.each_worker(session, report, act, "не удалось убрать канал")

    async def out_of_bio(self, session, full) -> str:
        """The channel's @username taken out of the bio (📺 Канал в профиль put it there); what was done, for the
        report — a failure only said: the channel is off the profile all the same."""
        if not (username := channel_in_bio(full)):
            return ""
        try:
            await self.call(session, UpdateProfileRequest(about=bio_without(full.full_user.about, username)))
        except Exception as err:
            return f", bio не обновлено: {err}"
        return f", @{username} убран из bio"

    async def run(self, report):
        await self.run_sequential(self.clear, report)
