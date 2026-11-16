"""⏸ The workers paused by their numbers (modules/paused_workers.py) told to every admin: the run that paused one says
so in its own chat only. Every ROUND, each project's new pauses in one message, once (kept in its paused_workers.json:
a restart doesn't tell them again)."""
import asyncio
import html
import logging

from bot.services import periodic
from bot.services.admins import tell
from bot.services.screens import head, project_name
from modules import paused_workers
from modules.registry import ACCOUNT_LIST, menu_path

log = logging.getLogger(__name__)

ROUND = 300  # seconds between looks



async def run_due(bot, workspaces, admins):
    for workspace in workspaces.all():
        home = workspace.pool.storage.home
        try:
            fresh = await asyncio.to_thread(paused_workers.untold, home)
        except Exception as err:  # one project's broken file: the others are still told
            log.warning("pause alert: project %s: %s", workspace.project_id, err)
            continue
        if not fresh:
            continue
        name = project_name(workspace.project_id) or str(workspace.project_id)
        lines = [f"⏸ {head('📁 ' + name)}: сняты с рассылки по своим цифрам — пишут только тем, кто им ответил:",
                 *(f"• {html.escape(worker)} — {html.escape(entry['why'])}" for worker, entry in fresh.items()),
                 f"Вернуть — ▶️ в карточке воркера: {html.escape(menu_path(ACCOUNT_LIST))}."]
        if await tell(bot, admins, "\n".join(lines), parse_mode="HTML"):
            await asyncio.to_thread(paused_workers.mark_told, home, list(fresh))


_loop = periodic.Periodic("pause alerts", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, admins))
