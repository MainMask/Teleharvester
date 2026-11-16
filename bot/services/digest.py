"""📋 Итоги дня: once a day, at AT, every project's day in one message to every admin — the mailing's sends, the
answers and the refusals, the payments, the ROI so far (with expenses entered), the autopilot's runs (and the ones
its guard switched off that day, with why), the workers that died or were restricted for good or paused by their
numbers (modules/paused_workers.py), the proxies dead or ending, the people waiting for an answer (📮 Входящие), the
leads' stages marked and their ⏰ due today (🗂 Воронка). A project with nothing of these is left out; a day with
nothing at all is one line. The day it was sent is kept (stats/digest.json): a restart doesn't send it twice, and a
bot started after AT sends that day's at once.
"""
import asyncio
import datetime
import html
import logging
import os

from bot.routers._common import MAX_MESSAGE
from bot.services import periodic
from bot.services.admins import tell
from bot.services.proxy_daily import alert, proxies_of
from bot.services.screens import head, project_name
from modules import autopilot, batches, inbox, outreach, paused_workers
from modules.registry import AUTOPILOT

log = logging.getLogger(__name__)

PATH = os.path.join("stats", "digest.json")
AT = datetime.time(21, 30)  # after the autopilot's and the warmup's day (their runs start by 21:00)
ROUND = 300  # seconds between looks
KINDS = {autopilot.FOLLOWUP: "дожим", autopilot.MAILING: "рассылка"}


def project_lines(home: str, directory: str, now: datetime.datetime) -> list[str]:
    """The project's day (HTML), a line each; [] if nothing happened in it."""
    day = now.date().isoformat()
    numbers = outreach.stats(home, now)
    n = outreach.day_numbers([s for group in numbers.values() for s in group["sends"]], day)
    lines = []
    if n["sent"] or n["replied"] or n["refused"] or n["paid"]:
        lines.append(f"📨 отправлено {n['sent']} · 💬 ответили {n['replied']} · 🙅 отказов {n['refused']}"
                     + (f" · 💰 оплат {n['paid']} на {outreach.money(n['revenue'])}" if n["paid"] else ""))
    state = autopilot.load(home)
    if runs := [f"{name} {'✅' if state[kind].get('auto_day') == day else '⚠️ сегодня не было'}"
                for kind, name in KINDS.items() if kind in state]:
        lines.append(f"{AUTOPILOT}: " + " · ".join(runs))
    for kind, why in autopilot.stopped_on(home, day).items():  # by its guard: it shows no more above
        lines.append(f"🛑 Автопилот: {KINDS[kind]} выключен — {html.escape(why)}")
    died, restricted = batches.fallen(directory, day)
    if died or restricted:
        lines.append(f"🤖 Воркеры за день: 💀 умерли {died} · ⛔ ограничены бессрочно {restricted}")
    for name, entry in paused_workers.paused(home).items():
        if entry["at"].startswith(day):
            lines.append(f"⏸ На паузе рассылки: {html.escape(name)} — {html.escape(entry['why'])}")
    try:
        pool, spare = proxies_of(home)
    except ValueError:  # told in 🌐 Прокси
        pool, spare = [], []
    if problems := alert(home, pool + spare, now.date()):
        lines.append(f"🌐 Прокси: {problems}")
    if moves := outreach.stage_moves(home, day):
        lines.append("🔖 Лиды за день: " + " · ".join(f"{outreach.STAGES[stage]} {n}" for stage, n in moves.items()))
    if reminders := inbox.due_reminders(home, now.replace(hour=23, minute=59, second=59)):
        lines.append(f"⏰ Напоминаний о лидах на сегодня: {len(reminders)}")
    if waiting := inbox.queue(home):
        lines.append(f"📮 Ждут ответа: {len(waiting)}, дольше всех — {html.escape(outreach.who(waiting[0]))}, "
                     f"{inbox.waiting(waiting[0], now)}")
    if lines:  # with something to tell: the money so far beside it
        eco, _ = outreach.project_economy(home, numbers, now)
        if eco and eco["roi"] is not None:
            lines.append(f"💸 За всё время: потрачено {outreach.money(eco['spent'])} · выручка "
                         f"{outreach.money(eco['revenue'])} · ROI {eco['roi']:+.0f}%")
    return lines


def text_blocks(workspaces, now: datetime.datetime) -> list[str]:
    """The summary's messages (HTML), each within a message's size."""
    blocks = []
    for workspace in workspaces.all():
        storage = workspace.pool.storage
        try:
            lines = project_lines(storage.home, storage.directory, now)
        except Exception as err:  # one project's broken file: the others are still told
            log.warning("digest: %s: %s", storage.home, err)
            lines = [f"⚠️ не прочитано: {html.escape(str(err))}"]
        if lines:
            blocks.append("\n".join([head(f"📁 {project_name(workspace.project_id) or workspace.project_id}"), *lines]))
    title = head(f"📋 Итоги дня — {now:%d.%m.%Y}")
    if not blocks:
        return [f"{title}\nЗа день ничего: ни отправок, ни ответов, ни выбывших воркеров, ни проблем с прокси."]
    messages, current = [], title
    for block in blocks:
        if len(current) + len(block) + 2 > MAX_MESSAGE:
            messages.append(current)
            current = ""
        current += ("\n\n" if current else "") + block
    return messages + [current]


async def run_due(bot, workspaces, admins, now: datetime.datetime):
    if not periodic.daily_due(PATH, AT, now):
        return
    messages = await asyncio.to_thread(text_blocks, workspaces, now)  # the logs read off the event loop
    for message in messages:
        if not await tell(bot, admins, message, parse_mode="HTML"):
            return  # no admin got it (the Bot API down): the summary again on the next round
    periodic.daily_done(PATH, now)


_loop = periodic.Periodic("daily digest", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, admins, datetime.datetime.now()))
