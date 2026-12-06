import asyncio
import html
import os

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB
from bot.routers._common import (ask_go, back_answer, busy_step, busy_tap, message_of, offer_bases, picked_base,
                                 require_text, resolve, stale_tap)
from bot.routers.mailing import summary
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.screens import head
from bot.states import AddContacts
from modules import project_base
from modules.registry import MAILING, title

router = Router()

DEFAULT_DB = "assets/contacts.parquet"


async def ask_base(message: Message, state: FSMContext, project: str, whole: int, bases: list[tuple[str, str]]):
    """The base to add to contacts (`whole`: the project's people with an id), or a path."""
    await offer_bases(message, state, AddContacts.path, "contacts_base",
                      f"{head(title('addcontacts'))} — выберите базу ниже:",
                      project, whole, bases, DEFAULT_DB)


async def _confirm(message: Message, state: FSMContext, source, pool: WorkerPool, functions: dict,
                   manager: JobManager, edit: bool = False):
    """The run's summary, then (▶️) the run. `source`: a base's path, read when the run starts, or (📚) the project's
    people with an id; `edit`: in the bases' place (a button's)."""
    instance, bot_function = resolve(functions, "addcontacts")

    async def start():
        await manager.run(message.bot, message.chat.id, pool, instance, bot_function,
                          lambda f, r: f.run(source, r), "Добавление в контакты…")

    base = f"📚 Вся база — людей <b>{len(source)}</b>" if isinstance(source, list) else \
        html.escape(os.path.basename(source))
    lines = [f"👥 База: {base}", f"🤖 Воркеров: <b>{pool.count()}</b> — каждый добавит свою часть"]
    await ask_go(message, state, AddContacts.confirm, summary(title("addcontacts"), lines), start, edit=edit)


@router.callback_query(AddContacts.path, ChoiceCB.filter(F.scope == "contacts_base"))
async def run_base(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool,
                   functions: dict, manager: JobManager):
    data = await state.get_data()
    path: str | list[dict] | None = picked_base(data, callback_data.value, DEFAULT_DB)
    if path is None:
        await stale_tap(callback)
        return
    if await busy_tap(callback, manager):
        return
    await callback.answer()
    await state.clear()
    if path == project_base.WHOLE:  # 📚: its people with an id, each once; off the event loop, as a file is read
        try:
            found = await asyncio.to_thread(project_base.merged, data["project"], project_base.worker_ids(pool.storage))
        except Exception as err:  # as the mailing's 📚
            await back_answer(callback.message, f"⚠️ База не прочитана: {err}", MAILING, manager.project_id)
            return
        path = [person for person in found if isinstance(person, dict)]
    await _confirm(message_of(callback), state, path, pool, functions, manager, edit=True)


@router.message(AddContacts.path)
async def run(message: Message, state: FSMContext, pool: WorkerPool, functions: dict, manager: JobManager):
    raw = await require_text(message)  # a file / photo must not fall back to the default base
    if raw is None:
        return
    if await busy_step(message, manager, MAILING, "пришлите путь ещё раз"):
        return
    await state.clear()
    path = DEFAULT_DB if raw == "-" else raw  # «-»: as before its button
    await _confirm(message, state, path, pool, functions, manager)
