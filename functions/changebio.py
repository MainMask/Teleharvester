from telethon.tl.functions.account import UpdateProfileRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.types import InputUserSelf
from modules import profile_done
from functions.base import TelethonFunction
from functions.set_personal_channel import bio_limit, bio_with, channel_in_bio, cut_note


class ChangeBioFunc(TelethonFunction):
    """Change bio"""

    # the step after the worker picker, bot/routers/profile.py
    PROMPT = ("Пришлите новый текст bio для выбранных воркеров или .txt со списком вариантов, по одному на строку: "
              "каждый воркер получит случайный.")

    async def change_bio(self, session, report, bio=None, bios=None, taken=None):
        async def act(me) -> str:
            nonlocal bio
            # 📺's channel's @username kept at its end (📺 Убрать канал takes it out), as the warmup's bio step does
            profile = await self.call(session, GetFullUserRequest(InputUserSelf()))
            if bios is not None:  # picked once it is read: a worker skipped takes no bio from the others
                bio = profile_done.pick_fresh(bios, taken)  # one no other worker has, while there is one
                taken.append(bio)
            username, limit = channel_in_bio(profile), bio_limit(profile.users[0])
            await self.call(session, UpdateProfileRequest(about=bio_with(bio, username, None, limit) if username
                                                          else bio))
            return "bio изменено" + (cut_note(bio, username, limit) if username else "")

        if await self.each_worker(session, report, act, "bio не изменено"):
            self.mark_done(session, bio)

    async def run(self, report, bio=None, bios=None):
        taken = profile_done.used(type(self).__name__)
        await self.run_sequential(
            lambda session, report: self.change_bio(session, report, bio=bio, bios=bios, taken=taken),
            report,
        )
