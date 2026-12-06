"""📮 Входящие (a project's card's screen, its view): the people who answered a mailing and wait for an answer by a
person (modules/inbox.py), the longest waiting first — ✍️ answers from the worker they wrote to
(bot/routers/replies.py), ✅ takes them off the queue till they write again. 🙋 Беру under a forwarded reply:
bot/routers/replies.py."""
import asyncio
import html
import os
from datetime import datetime

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import InboxCB, LeadCB, ReplyCB
from bot.keyboards.common import button
from bot.keyboards.menu import screen_kb
from bot.services import screens
from bot.services.delegation import WorkerPool
from bot.services.workspaces import Workspace
from functions.spamblock import worker_name
from modules import inbox, outreach
from modules.registry import FUNNEL, INBOX
from bot.routers._common import message_of

router = Router()

SHOWN = 10  # people on the screen: the longest waiting
TEXT = 80  # of their last message, shown
# its own buttons, each with what it does (screens.screen_text's `own`): a person's, by their number in the list
OWN_BUTTONS = (("✍️ N", "ответить от воркера, которому написал человек"),
               ("☑️ N", "ответ не нужен — убрать из очереди (ответили из приложения или отвечать нечего); вернётся, "
                       "когда напишет снова"),
               ("🔖 N", f"карточка лида: стадия, напоминание ({FUNNEL})"))


def worker_label(pool: WorkerPool, worker: str) -> str:
    return worker_name(pool.storage, os.path.join(pool.storage.directory, worker))


def _view(pool: WorkerPool, project: int, queue: list[dict]) -> tuple[str, InlineKeyboardMarkup]:
    now = datetime.now()
    header = "\n\n".join([screens.title_line(INBOX, screens.project_name(project)),
                           f"Ждут ответа: <b>{len(queue)}</b> — написали после последнего ответа человека (автоответ "
                           "не в счёт)." if queue else "Сейчас никто не ждёт ответа."])
    lines, own = [header], []  # the queue, then what its buttons do (folded: screens.screen_text)
    for number, entry in enumerate(queue[:SHOWN], 1):
        taken = f" · 🙋 {html.escape(entry['name'])}" if entry.get("name") else ""
        worker = html.escape(worker_label(pool, entry["worker"]))
        lines += ["", f"{number}. {html.escape(outreach.who(entry))} · {worker} · "
                      f"ждёт {inbox.waiting(entry, now)}{taken}",
                  f"<i>«{html.escape(outreach.short(entry['text'], TEXT))}»</i>"]
        try:
            own.append([button(f"✍️ {number}", ReplyCB(project=project, worker=entry["worker"], user=entry["user"],
                                                          edit=True)),
                        button(f"☑️ {number}", InboxCB(project=project, worker=entry["worker"], user=entry["user"],
                                                      action="close")),
                        button(f"🔖 {number}", LeadCB(project=project, worker=entry["worker"], user=entry["user"],
                                                     action="card", origin="ib"))])
        except ValueError:  # a hand-placed .session's long name: past a button's 64 bytes, its line without them
            pass
    if len(queue) > SHOWN:
        lines += ["", f"…и ещё {len(queue) - SHOWN}: ответьте первым — появятся здесь."]
    text = screens.screen_text(INBOX, "\n".join(lines), own=OWN_BUTTONS if queue else ())
    return text, screen_kb(INBOX, project, own=own)


async def _render(pool: WorkerPool, project: int) -> tuple[str, InlineKeyboardMarkup]:
    queue = await asyncio.to_thread(inbox.queue, pool.storage.home)  # the logs read off the event loop
    return _view(pool, project, queue)


@screens.view(INBOX)
async def inbox_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace, **_):
    text, markup = await _render(pool, workspace.project_id)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(InboxCB.filter(F.action == "close"))
async def close(callback: CallbackQuery, callback_data: InboxCB, pool: WorkerPool, workspace: Workspace):
    await asyncio.to_thread(inbox.close, pool.storage.home, callback_data.worker, callback_data.user)
    text, markup = await _render(pool, workspace.project_id)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer("☑️ Убран из очереди — вернётся, когда напишет снова.")
