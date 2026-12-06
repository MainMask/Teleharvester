"""The auto-reply screen (📮 Входящие → 📬 Автоответ, its view): the project's on/off, its text and its
workers' reply stats.

The loop itself is bot/services/autoreply.py; it reads each project's settings every round, so
what is changed here takes effect on its next round.
"""

import html
import os
from datetime import datetime

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import AutoreplyCB
from bot.keyboards.common import button
from bot.keyboards.menu import back_kb, screen_kb
from bot.routers._common import ask_again, message_of, require_text, send_chunked, start_form
from bot.services import autoreply, screens
from bot.services.screens import head
from bot.services.delegation import WorkerPool
from bot.services.workspaces import Workspace, Workspaces
from modules import projects
from modules.registry import AUTOREPLY, STOP_LIST, menu_path
from bot.states import SetAutoreplyText
from modules.settings import Settings

router = Router()

TOP_WORKERS = 10  # per-worker lines on the screen: a message holds 4096 characters
REPLIED = "💬 Ответы на рассылку (с отказами)"  # the stats' heading, on the screen and over the full list
MAX_SHOWN_TEXT = 500  # the auto-reply text's part on the screen (escaped it may grow fivefold)


def _stats(pool: WorkerPool) -> dict:
    """The project's workers' replies (autoreply.reply_stats)."""
    return autoreply.reply_stats(autoreply.load_replied(), datetime.now(), pool.storage.directory)


def _worker_lines(stats: dict, workspaces: Workspaces) -> list[str]:
    """• @worker — N for every worker with replies, most replies first."""
    lines = []
    for path, count in stats["per_worker"].most_common():
        label = workspaces.username(path)
        label = f"@{label}" if label else os.path.basename(path)
        lines.append(f"• {html.escape(label)} — {count}")
    return lines


def _minutes(interval: list[int]) -> str:
    """[sec] or [min, max] seconds as minutes: "15 мин", "10–20 мин"."""
    return "–".join(str(max(1, round(part / 60))) for part in sorted(set(interval))) + " мин"


# its own buttons, each with what it does (screens.screen_text's `own`): on/off (by whether it is on), the text, the
# full per-worker list
TOGGLE = {True: ("⏸ Выключить", "воркеры больше не отвечают текстом; что пишут люди, всё равно приходит сюда"),
          False: ("▶️ Включить", "тем, кто ответил на рассылку в ЛС, воркер проекта один раз отвечает этим текстом")}
EDIT_TEXT = ("✏️ Изменить текст", "новый текст автоответа, со следующей проверки")
ALL_WORKERS = ("📃 Все воркеры", "ответившие по каждому воркеру — полным списком")


def _view(settings: Settings, pool: WorkerPool, workspaces: Workspaces,
          project: int) -> tuple[str, InlineKeyboardMarkup]:
    own, stats = autoreply.project_settings(pool.storage.home, settings), _stats(pool)
    buttons = [TOGGLE[bool(own["enabled"])], EDIT_TEXT, *([ALL_WORKERS] if len(stats["per_worker"]) > TOP_WORKERS
                                                          else [])]
    return _screen(own, settings, stats, workspaces, project, buttons), _kb(buttons, project)


def _screen(own: dict, settings: Settings, stats: dict, workspaces: Workspaces, project: int,
            buttons: list[tuple[str, str]]) -> str:
    status = "✅ включён" if own["enabled"] and own["text"] else "⭕ выключен"
    if own["enabled"] and not own["text"]:
        status += " (нет текста)"
    shown = own["text"][:MAX_SHOWN_TEXT] + ("…" if len(own["text"]) > MAX_SHOWN_TEXT else "")
    text = own["text"] and f"<blockquote>{html.escape(shown)}</blockquote>"

    header = "\n".join([
        f"{screens.title_line(AUTOREPLY, screens.project_name(project))} — {status}",
        f"Проверка воркеров: каждого раз в {_minutes(settings.autoreply_interval)}, в случайный момент.",
        "",
        "<b>Текст:</b>",
        text or "— не задан",
    ])
    # the numbers seen; what the buttons do, who the stop list holds and the forwarding folded (screens.screen_text)
    lines = [header, "", f"{head(REPLIED)}: всего {stats['total']} · за сутки {stats['day']} · за 7 дней "
                         f"{stats['week']}"]
    lines += _worker_lines(stats, workspaces)[:TOP_WORKERS]
    rest = stats["per_worker"].most_common()[TOP_WORKERS:]  # the 📋 button lists them
    if rest:
        lines.append(f"…и ещё воркеров: {len(rest)}, ответов у них: {sum(count for _, count in rest)}")
    lines += ["", f"🚫 В стоп-листе: {len(projects.never_write())} (все проекты)"]
    notes = [f"🚫 Стоп-лист — кто попросил не писать, отказался, удалил чат с воркером или нажата «{autoreply.STOP}» "
             f"под ответом; рассылки и дожим их пропускают. Список — «{menu_path(STOP_LIST)}».",
             f"<i>Сообщения ответивших пересылаются сюда с кнопкой «{autoreply.ANSWER}» и при выключенном "
             "автоответе — после первой рассылки проекта воркеры проверяются всегда.</i>"]
    return screens.screen_text(AUTOREPLY, "\n".join(lines), own=buttons, notes=notes)


ACTIONS = {TOGGLE[True][0]: "toggle", TOGGLE[False][0]: "toggle", EDIT_TEXT[0]: "text", ALL_WORKERS[0]: "workers"}


def _kb(buttons: list[tuple[str, str]], project: int) -> InlineKeyboardMarkup:
    """Its own buttons (screen_kb's `own`): on/off and the text in a row, the full per-worker list when the screen
    shows only the top; its 🔄 (the stats grow as people answer): the registry's (Screen.refresh)."""
    own = [button(label, AutoreplyCB(action=ACTIONS[label], project=project)) for label, _ in buttons]
    return screen_kb(AUTOREPLY, project, own=[own[:2], *([own[2:]] if own[2:] else [])])


@screens.view(AUTOREPLY)
async def autoreply_screen(message: Message, state: FSMContext, edit: bool, settings: Settings, pool: WorkerPool,
                           workspace: Workspace, workspaces: Workspaces, **_):
    text, markup = _view(settings, pool, workspaces, workspace.project_id)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(AutoreplyCB.filter(F.action == "toggle"))
async def autoreply_toggle(callback: CallbackQuery, settings: Settings, pool: WorkerPool, workspace: Workspace,
                           workspaces: Workspaces):
    home = pool.storage.home
    own = autoreply.project_settings(home, settings)
    enabled = not own["enabled"]
    if enabled and not own["text"]:
        await callback.answer("Сначала задайте текст автоответа.", show_alert=True)
        return

    try:
        autoreply.save_project_settings(home, enabled, own["text"])
    except OSError as err:
        await callback.answer(f"⚠️ Не удалось сохранить: {err}"[:200], show_alert=True)  # Telegram's cap
        return
    text, markup = _view(settings, pool, workspaces, workspace.project_id)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer("Включён" if enabled else "Выключен")


@router.callback_query(AutoreplyCB.filter(F.action == "workers"))
async def autoreply_workers(callback: CallbackQuery, pool: WorkerPool, workspace: Workspace,
                            workspaces: Workspaces):
    """The full per-worker list (the screen shows the top TOP_WORKERS), in message-sized chunks."""
    await callback.answer()
    await send_chunked(callback.message, f"{head(REPLIED)} — по воркерам",
                       _worker_lines(_stats(pool), workspaces), sep="\n",
                       reply_markup=back_kb(AUTOREPLY, workspace.project_id, fresh=False))


@router.callback_query(AutoreplyCB.filter(F.action == "text"))
async def autoreply_text_start(callback: CallbackQuery, state: FSMContext):
    await start_form(callback, state, SetAutoreplyText.input,
                     f"{head(AUTOREPLY)} — пришлите новый текст одним сообщением, например:\n"
                     "<code>Спасибо за ответ! Для дальнейшей связи напишите @your_manager</code>")


@router.message(SetAutoreplyText.input)
async def autoreply_text_apply(message: Message, state: FSMContext, settings: Settings, pool: WorkerPool,
                               workspace: Workspace, workspaces: Workspaces):
    text = await require_text(message)
    if text is None:
        return

    home = pool.storage.home
    try:
        autoreply.save_project_settings(home, autoreply.project_settings(home, settings)["enabled"], text)
    except OSError as err:
        await ask_again(message, f"⚠️ Не удалось сохранить: {err}")
        return
    await state.clear()
    # the screen again, with the new text and its ▶️ Включить if it is off
    text, markup = _view(settings, pool, workspaces, workspace.project_id)
    await message.answer(f"✅ Текст автоответа сохранён, действует со следующей проверки.\n\n{text}",
                         parse_mode="HTML", reply_markup=markup)
