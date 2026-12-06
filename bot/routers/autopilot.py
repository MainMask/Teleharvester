"""✈️ Автопилот (📣 Рассылки' screen, its view): the project's mailing and follow-up that run by themselves
once a day (modules/autopilot.py, bot/services/autopilot_daily.py) — what each does, today's time, ⏸ to switch it
off. Each is switched on at the end of its own flow (🗓 Каждый день)."""
import datetime
import html
import os

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import AutopilotCB
from bot.keyboards.common import button
from bot.keyboards.menu import nav_button, screen_kb
from bot.routers.followup import WHO_SHORT
from bot.routers.mailing import DAILY_YES
from bot.services import autopilot_daily, screens
from bot.services.delegation import WorkerPool
from bot.services.workspaces import Workspace
from modules import autopilot, outreach, project_base
from modules.registry import AUTOPILOT, title
from bot.routers._common import message_of

router = Router()

NAMES = {autopilot.MAILING: title("pmmailing"), autopilot.FOLLOWUP: title("followup")}
# its own button (screens.screen_text's `own`), one for each run switched on
OFF = ("⏸ Выключить", f"ежедневный запуск остановится; включить снова — запустить рассылку или дожим и нажать "
                     f"«{DAILY_YES}»")


def _hypothesis(home: str, number: int | None) -> str:
    if number is None:
        return outreach.NO_HYPOTHESIS
    try:
        found = outreach.find_hypothesis(home, number)
    except ValueError:  # its file broken by hand: the number alone
        found = None
    return f"#{number} {html.escape(outreach.short(found['text'], 50))}" if found else f"#{number}"


def _today(project: int, kind: str, entry: dict, now: datetime.datetime) -> str:
    if entry.get("auto_day") == now.date().isoformat():
        return "сегодня уже был"
    if now.hour >= autopilot_daily.LAST_HOUR:
        return "сегодня уже поздно — завтра"
    time = autopilot_daily.planned(project, kind, now)
    if time is None:  # picked on the next round (every few minutes)
        return "время на сегодня выбирается — 🔄 Обновить через несколько минут"
    return f"сегодня в {time:%H:%M} (когда проект свободен)"


def _entry_lines(home: str, project: int, kind: str, entry: dict | None, now: datetime.datetime) -> list[str]:
    name = screens.head(NAMES[kind])
    if not entry:
        return [f"{name} — автопилот ⭕ выключен. Включить: запустите «{NAMES[kind]}» и на шаге «🗓 Каждый день?» "
                f"нажмите «{DAILY_YES}»."]
    if kind == autopilot.MAILING:
        base = "📚 Вся база" if entry["path"] == project_base.WHOLE else os.path.basename(entry["path"])
        what = (f"База: {html.escape(base)} · в день: {entry.get('per_day') or 'по дневному лимиту воркеров'}"
                + (" · 🆎" if len(entry["sources"]) > 1 else ""))
    else:
        what = f"Кому: {WHO_SHORT[entry['who']]}, через {entry['days']:g} дн. после рассылки"
    return [f"{name} — автопилот ✅ включён с {outreach.shown_time(entry.get('since', '—'))}", what,
            f"🧪 {_hypothesis(home, entry.get('hypothesis'))}", f"⏰ {_today(project, kind, entry, now)}"]


def _view(pool: WorkerPool, project: int) -> tuple[str, InlineKeyboardMarkup]:
    home, now = pool.storage.home, datetime.datetime.now()
    entries = autopilot.load(home)
    header = "\n\n".join([screens.title_line(AUTOPILOT, screens.project_name(project)),
                           *("\n".join(_entry_lines(home, project, kind, entries.get(kind), now))
                             for kind in autopilot.KINDS)])
    on = [kind for kind in autopilot.KINDS if kind in entries]
    note = (f"<i>Раз в день, с {autopilot_daily.FIRST_HOUR} до {autopilot_daily.LAST_HOUR}, сначала дожим, потом "
            "рассылка; сообщение пересылается в чат, отчёт — туда же. Час — чаще тот, в который проекту лучше "
            "отвечали (пока данных мало — случайный), минута — случайная. Перед запуском — проверка последних "
            "отправок: много стоп-листа, отказов или непрочитанных — автопилот выключается и пишет почему.</i>")
    own = [[button(f"{OFF[0]}: {NAMES[kind]}", AutopilotCB(project=project, kind=kind))] for kind in on]
    text = screens.screen_text(AUTOPILOT, header, own=[OFF] if on else (), notes=[note])
    return text, screen_kb(AUTOPILOT, project, own=own)


@screens.view(AUTOPILOT)
async def autopilot_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace,
                           **_):
    text, markup = _view(pool, workspace.project_id)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(AutopilotCB.filter(F.kind.in_(autopilot.KINDS)))
async def autopilot_off(callback: CallbackQuery, callback_data: AutopilotCB, pool: WorkerPool, workspace: Workspace):
    """⏸: asked first in the screen's place — it is turned on again only by a whole run —, then off; ✖️: the screen."""
    name = NAMES[callback_data.kind]
    if not callback_data.ok:
        await callback.answer()
        yes = AutopilotCB(project=callback_data.project, kind=callback_data.kind, ok=True)
        await message_of(callback).edit_text(
            f"{screens.head(OFF[0])} автопилот «{html.escape(name)}»? Включить снова можно только в конце "
            f"«{html.escape(name)}» — «{DAILY_YES}».", parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                button("⏸ Да, выключить", yes), nav_button("✖️ Отмена", AUTOPILOT, workspace.project_id)]]))
        return
    autopilot.turn_off(pool.storage.home, callback_data.kind)
    text, markup = _view(pool, workspace.project_id)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer(f"⏸ {name}: автопилот выключен")
