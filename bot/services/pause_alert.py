"""⏸ The workers paused by their numbers (modules/paused_workers.py) told to every admin: the run that paused one says
so in its own chat only. Every ROUND, each project's new pauses in one message, once (kept in its paused_workers.json:
a restart doesn't tell them again). 🧊 The workers put on quarantine by FloodWaits (modules/flood_quarantine.py) alike,
in a message of their own."""
import asyncio
import html
import logging

from bot.keyboards.menu import open_kb
from bot.services import periodic
from bot.services.admins import tell
from bot.services.screens import fold, head, project_label
from modules import flood_quarantine, paused_workers, projects
from modules.registry import ACCOUNT_LIST

log = logging.getLogger(__name__)

ROUND = 300  # seconds between looks



async def _tell_quarantined(bot, workspace, admins, resting: dict):
    mine = workspace.pool.storage.full_sessions
    fresh = {path: entry for path, entry in resting.items() if path in mine and flood_quarantine.untold(entry)}
    if not fresh:
        return
    lines = [f"🧊 {head(project_label(workspace.project_id))}: на карантине по флуду — {flood_quarantine.COUNT} "
             f"FloodWait от {flood_quarantine.LONG} с за сутки, в задачи не берутся:",
             *(f"• {html.escape(projects.account_label(path))} — до {flood_quarantine.text(entry['until'])}"
               for path, entry in fresh.items())]
    if await tell(bot, admins, "\n".join(lines), parse_mode="HTML",
                  reply_markup=open_kb((ACCOUNT_LIST, workspace.project_id, ""))):
        flood_quarantine.mark_told(list(fresh))  # on the loop, not a thread: a job's record() writes the same file


async def run_due(bot, workspaces, admins):
    resting = flood_quarantine.active()
    for workspace in workspaces.all():
        await _tell_quarantined(bot, workspace, admins, resting)
        home = workspace.pool.storage.home
        try:
            fresh = await asyncio.to_thread(paused_workers.untold, home)
        except Exception as err:  # one project's broken file: the others are still told
            log.warning("pause alert: project %s: %s", workspace.project_id, err)
            continue
        if not fresh:
            continue
        lines = [f"⏸ {head(project_label(workspace.project_id))}: сняты с рассылки по своим цифрам — пишут только "
                 "тем, кто им ответил:",
                 *(f"• {html.escape(worker)} — {html.escape(entry['why'])}" for worker, entry in fresh.items()),
                 "", fold("Вернуть — «▶️ Вернуть» в карточке воркера: кнопка ниже, затем его категория.")]
        if await tell(bot, admins, "\n".join(lines), parse_mode="HTML",
                      reply_markup=open_kb((ACCOUNT_LIST, workspace.project_id, ""))):
            await asyncio.to_thread(paused_workers.mark_told, home, list(fresh))


_loop = periodic.Periodic("pause alerts", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, admins))
