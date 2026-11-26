"""🩺 Ограничения's daily run: every project's workers checked against @SpamBot once a day by itself, from AT — before
the mailings' FIRST_HOUR, so a worker Telegram restricted overnight is out of the day's mailing before it starts, not
found by its PeerFlood midway — once the project's job slot is free (a busy one is tried again on the next round).
The same job as the button's (bot/routers/spamblock.check_and_offer): the restricted ones' lists, a restriction over
begins its ramp again (account_limits.restart), the dead moved out; its report and buttons go to the first admin. The
day it ran is kept in the project's folder (DONE_NAME): a restart doesn't run it twice."""
import datetime
import os

from bot.routers._common import resolve
from bot.routers.spamblock import check_and_offer
from bot.services import periodic

ROUND = 300  # seconds between checks
AT = datetime.time(9)  # an hour before outreach.FIRST_HOUR
DONE_NAME = "status_check.json"  # in the project's folder: the day it last ran (periodic.daily_due)


async def run_due(bot, workspaces, admins, now: datetime.datetime):
    """One round: today's check of every project not checked yet, its slot free, a worker in it."""
    for workspace in workspaces.all():
        done = os.path.join(workspace.pool.storage.home, DONE_NAME)
        if not periodic.daily_due(done, AT, now):
            continue
        if workspace.manager.active or workspace.pool.count() == 0:  # the next round tries again
            continue
        chat = min(admins)
        instance, bot_function = resolve(workspace.functions, "status")
        if await workspace.manager.run(bot, chat, workspace.pool, instance, bot_function,
                                       check_and_offer(bot, chat, workspace), "🗓 Ежедневная проверка SpamBot…"):
            periodic.daily_done(done, now)


_loop = periodic.Periodic("daily status check", ROUND)  # one bad round: the next goes on
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, admins, datetime.datetime.now()))
