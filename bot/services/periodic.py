"""What the bot does by itself in the background, a round every few minutes until it stops — the daily runs (✈️
Автопилот, 📋 Итоги дня, 🌐 прокси, 🛡 2FA), the weekly 💾 бэкап, the reminders, the syncs: each a Periodic."""
import asyncio
import datetime
import logging

from modules import json_file

log = logging.getLogger(__name__)


class Periodic:
    """`round_()` (a coroutine function) every `every` seconds, the first at once, from start() until stop(); a round
    that fails is logged, the next one goes on."""

    def __init__(self, name: str, every: int):
        self.name, self.every, self._task = name, every, None

    def start(self, round_):
        self._task = asyncio.create_task(self._loop(round_))  # kept referenced: GC would drop it

    async def stop(self):
        if self._task is not None:
            self._task.cancel()

    async def _loop(self, round_):
        while True:
            try:
                await round_()
            except Exception:  # one bad round must not end them
                log.exception(self.name)
            await asyncio.sleep(self.every)


def daily_due(path: str, at: datetime.time, now: datetime.datetime) -> bool:
    """A once-a-day thing is due: past `at` today, and today's not done yet (`path` keeps the day it was: daily_done)
    — a restart doesn't do it twice, a bot started after `at` does that day's at once."""
    return now.time() >= at and json_file.load_or(path, {}).get("day") != now.date().isoformat()


def daily_done(path: str, now: datetime.datetime):
    json_file.save(path, {"day": now.date().isoformat()})


def told(path: str) -> set[str]:
    """The problems a daily check last told the admins of (`path` keeps them: tell_done): only a new one is told."""
    return set(json_file.load_or(path, []))


def tell_done(path: str, problems: set[str]):
    json_file.save(path, sorted(problems))
