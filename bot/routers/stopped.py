"""🚫 Стоп-лист (📮 Входящие → 🚫 Стоп-лист, its view): the people no mailing nor follow-up of any project writes to
(modules/stop_list.py), the latest first — ↩️ takes one off. Put on it by the replies' check or by 🚫 Не писать under a
forwarded reply (bot/routers/replies.py)."""
import asyncio
import html

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import StopListCB
from bot.keyboards.common import button
from bot.keyboards.menu import screen_kb
from bot.services import screens
from bot.services.autoreply import STOP
from bot.services.workspaces import Workspace
from modules import outreach, stop_list
from modules.registry import STOP_LIST

router = Router()

SHOWN = 20  # people a page, each with its ↩️
REASONS = {stop_list.AUTO: "сам попросил", stop_list.MANUAL: f"«{STOP}»"}
# its own buttons, each with what it does (screens.screen_text's `own`): a person's, by their number in the list
OWN_BUTTONS = (("↩️ N", "убрать из стоп-листа: рассылки и дожим снова могут ему писать"),)


def _view(project: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    """A `page` of the list (the last one past its end: one taken off may have emptied it), ◀️ · 📄 · ▶️ with more than
    one."""
    stopped = sorted(stop_list.load().items(), key=lambda item: item[1].get("at", ""), reverse=True)
    pages = max(1, -(-len(stopped) // SHOWN))
    page = min(page, pages - 1)
    count = (f"В стоп-листе: <b>{len(stopped)}</b> — общий для всех проектов." if stopped else
             "Стоп-лист пуст.")
    header = f"{screens.title_line(STOP_LIST, screens.project_name(project))}\n\n{count}"
    lines, buttons = [screens.screen_text(STOP_LIST, header, own=OWN_BUTTONS if stopped else ())], []
    if stopped:
        lines.append("")
    for number, (user, entry) in enumerate(stopped[page * SHOWN:(page + 1) * SHOWN], page * SHOWN + 1):
        who = outreach.who({"username": entry.get("username"), "user": user})
        reason = REASONS.get(entry.get("reason"), "")
        lines.append(f"{number}. {html.escape(who)} · с {entry.get('at', '—')[:10]}"
                     + (f" · {reason}" if reason else ""))
        buttons.append(button(f"↩️ {number}", StopListCB(user=int(user), page=page, project=project)))
    own = [buttons[i:i + 5] for i in range(0, len(buttons), 5)]
    if pages > 1:  # as keyboards.common.paged_kb: round, 📄 this page anew
        own.append([button(label, StopListCB(page=to % pages, project=project))
                    for label, to in (("◀️", page - 1), (f"📄 стр. {page + 1}/{pages}", page), ("▶️", page + 1))])
    return "\n".join(lines), screen_kb(STOP_LIST, project, own=own)


@screens.view(STOP_LIST)
async def stop_list_screen(message: Message, state: FSMContext, edit: bool, workspace: Workspace, **_):
    text, markup = await asyncio.to_thread(_view, workspace.project_id)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(StopListCB.filter())
async def take_off(callback: CallbackQuery, callback_data: StopListCB, workspace: Workspace):
    """↩️ N: the person off the list, the page anew in place; ◀️ · 📄 · ▶️: another page (📄, the page shown: SafeEdit)."""
    if callback_data.user:
        await asyncio.to_thread(stop_list.remove, callback_data.user)
    text, markup = await asyncio.to_thread(_view, workspace.project_id, callback_data.page)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer("↩️ Убран из стоп-листа." if callback_data.user else None)
