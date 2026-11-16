"""⏰ The reminders of 📮 Входящие (modules/inbox.py): every ROUND, each project's people waiting for an answer by a
person longer than REMIND_AFTER — one message a project, with the button to its 📮, to every admin; one an admin took
(🙋) only to that admin. A person is reminded of once for their messages since the last answer: again only once they
were answered and wrote again (kept in memory — after a restart, once more at most). And the leads whose ⏰ (their card,
bot/routers/leads.py) has come: a message each, with 🔖 its card — once (kept in the project's inbox.json)."""
import asyncio
import datetime
import html
import logging

from aiogram.types import InlineKeyboardMarkup

from bot.callbacks import LeadCB
from bot.keyboards.common import button
from bot.keyboards.menu import nav_button
from bot.services import periodic
from bot.services.admins import tell
from bot.services.autoreply import LEAD
from bot.services.screens import head, project_name
from modules import inbox, outreach
from modules.registry import INBOX

log = logging.getLogger(__name__)

ROUND = 300  # seconds between looks
REMIND_AFTER = datetime.timedelta(minutes=30)

_reminded: set[str] = set()  # "project:worker:user:since": reminded of


def _key(project: int, entry: dict) -> str:
    return f"{project}:{entry['worker']}:{entry['user']}:{entry['since']}"


def _whom(admins, claimed) -> list:
    """An admin's own (🙋) to that admin; anyone's (or a former admin's) to every admin."""
    return [claimed] if claimed in admins else sorted(admins)


async def _leads_due(bot, project: int, home: str, admins, now: datetime.datetime):
    """The leads whose ⏰ has come: a message each to its admins, with 🔖 its card; then not again."""
    for lead in await asyncio.to_thread(inbox.due_reminders, home, now):
        stage = f" — {lead['stage']}" if lead["stage"] else ""
        try:
            markup = InlineKeyboardMarkup(inline_keyboard=[[button(LEAD, LeadCB(
                project=project, worker=lead["worker"], user=lead["user"], action="card"))]])
        except ValueError:  # a hand-placed .session's long name: past a button's 64 bytes
            markup = None
        if await tell(bot, _whom(admins, lead["claimed"]),
                      f"⏰ {head('📁 ' + (project_name(project) or str(project)))}: напоминание о лиде "
                      f"{html.escape(outreach.who(lead))}{stage}", parse_mode="HTML", reply_markup=markup):
            await asyncio.to_thread(inbox.reminded, home, lead["worker"], lead["user"], lead["remind"])


async def run_due(bot, workspaces, admins, now: datetime.datetime):
    for workspace in workspaces.all():
        project = workspace.project_id
        try:
            await _leads_due(bot, project, workspace.pool.storage.home, admins, now)
        except Exception as err:  # one project's broken file: the others are still reminded of
            log.warning("lead reminder: project %s: %s", project, err)
        try:
            queue = await asyncio.to_thread(inbox.queue, workspace.pool.storage.home)
        except Exception as err:  # one project's broken file: the others are still reminded of
            log.warning("inbox reminder: project %s: %s", project, err)
            continue
        late = [e for e in queue
                if now - datetime.datetime.strptime(e["since"], outreach.TIME_FORMAT) >= REMIND_AFTER]
        new = [e for e in late if _key(project, e) not in _reminded]
        if not new:
            continue
        markup = InlineKeyboardMarkup(inline_keyboard=[[nav_button(f"{INBOX} ›", INBOX, project)]])
        told = False
        for admin in sorted(admins):
            def mine(entry) -> bool:
                return entry["claimed"] in (None, admin) or entry["claimed"] not in admins  # not a former admin's

            if not any(mine(e) for e in new):
                continue
            waiting = [e for e in late if mine(e)]
            told |= await tell(bot, [admin], f"⏰ {head('📁 ' + (project_name(project) or str(project)))}: ждут "
                                             f"ответа {len(waiting)} дольше {REMIND_AFTER.seconds // 60} мин, дольше "
                                             f"всех — {html.escape(outreach.who(waiting[0]))}, "
                                             f"{inbox.waiting(waiting[0], now)}",
                               parse_mode="HTML", reply_markup=markup)
        if told:  # no admin got it (the Bot API down): reminded of again on the next round
            _reminded.update(_key(project, e) for e in new)


_loop = periodic.Periodic("inbox reminders", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, admins, datetime.datetime.now()))
