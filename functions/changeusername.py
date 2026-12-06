import random

from telethon.errors import UsernameInvalidError, UsernamePurchaseAvailableError
from telethon.tl.functions.account import UpdateUsernameRequest, CheckUsernameRequest

from functions.base import TelethonFunction

MAX_ATTEMPTS = 20  # candidates checked per account before giving up


async def first_free(session, candidates, used):
    """The first of `candidates` that is free (also the warmup's, functions/warmup.py); `used` is shared
    across accounts so they never pick the same one. None if none is."""
    for candidate in candidates:
        if candidate in used:
            continue
        used.add(candidate)  # before the answer: another account looking at once must not pick it too

        try:
            if await session(CheckUsernameRequest(candidate)):
                return candidate
        # this candidate only: on sale at Fragment, or invalid (e.g. a base under 5 characters
        # whose suffixed form is fine); an account's own error (a long flood wait) still ends the search
        except (UsernamePurchaseAvailableError, UsernameInvalidError):
            continue

    return None


def candidates(base):
    """base, then base + a random 2-4 digit suffix (e.g. CitadelCurator24) (and the suffixes aren't a tell-tale
    1,2,3,…): first_free's candidates, for a worker's username and its channel's (functions/set_personal_channel.py)."""
    return (base, *(f"{base}{random.randrange(10, 10000)}" for _ in range(MAX_ATTEMPTS)))


class ChangeUsernameFunc(TelethonFunction):
    """Change usernames"""

    # the step after the worker picker, bot/routers/profile.py
    PROMPT = ("Пришлите основу для username (если занята — добавится случайное число: base24, base3071, …) или "
              ".txt со списком username, по одному на строку: воркеры получат их по порядку.")

    async def generate_username(self, session, base, used):
        """The first free of candidates(base)."""
        return await first_free(session, candidates(base), used)

    async def change(self, session, report, username=None, base=None, used=None):
        async def act(me) -> str:
            nonlocal username
            if base is not None:
                username = await self.generate_username(session, base, used)
                if not username:
                    raise LookupError("свободный не найден")
            await self.call(session, UpdateUsernameRequest(username))
            return f"username установлен: @{username}"

        def keep():
            try:
                self.storage.remember_username(session, username)  # orders the pool
            finally:  # the mark even if the username is not kept
                self.mark_done(session)

        await self.each_worker(session, report, act, "username не изменён", keep)

    async def run(self, report, usernames=None, base=None):
        if usernames is not None:
            # a list sent again for new workers: the lines the old ones hold already would fail
            taken = {username.lower() for username in self.storage.usernames.values()}
            free = [username for username in usernames if username.lower() not in taken]
            if len(free) < len(usernames):
                await report(f"[i] пропущено username, уже занятых вашими воркерами: {len(usernames) - len(free)}")
            usernames = free

            if len(usernames) < len(self.sessions):
                await report(
                    f"[!] usernames в файле: {len(usernames)}, воркеров: {len(self.sessions)} — "
                    f"{len(self.sessions) - len(usernames)} воркер(ов) без имени будут пропущены"
                )
            pairs = dict(zip(self.sessions, usernames, strict=False))  # accounts beyond the file are skipped
            await self.run_sequential(
                lambda session, report: self.change(session, report, username=pairs[session]),
                report,
                sessions=list(pairs),
            )
        else:
            base = base.strip().lstrip("@")
            used = set()
            await self.run_sequential(
                lambda session, report: self.change(session, report, base=base, used=used),
                report,
            )
