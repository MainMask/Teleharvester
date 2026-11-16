import asyncio

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB
from bot.routers._common import (
    back_answer, busy_step, busy_tap, offer_bases, picked_base, require_text, resolve, stale_tap,
)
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
                      f"{head(title('addcontacts'))} — выберите базу ниже или пришлите путь к .parquet на сервере:",
                      project, whole, bases, DEFAULT_DB)


async def _launch(message: Message, source, pool: WorkerPool, functions: dict, manager: JobManager):
    """`source`: a base's path, or (📚) the project's: its people with an id, read when the run starts."""
    instance, bot_function = resolve(functions, "addcontacts")
    await manager.run(
        message.bot, message.chat.id, pool, instance, bot_function,
        lambda f, r: f.run(source, r),
        "Добавление в контакты…",
    )


@router.callback_query(AddContacts.path, ChoiceCB.filter(F.scope == "contacts_base"))
async def run_base(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool,
                   functions: dict, manager: JobManager):
    data = await state.get_data()
    path = picked_base(data, callback_data.value, DEFAULT_DB)
    if path is None:
        await stale_tap(callback)
        return
    if await busy_tap(callback, manager):
        return
    await callback.answer()
    await state.clear()
    await callback.message.edit_reply_markup(reply_markup=None)  # chosen once: one run
    if path == project_base.WHOLE:  # 📚: its people with an id, each once; off the event loop, as a file is read
        try:
            found = await asyncio.to_thread(project_base.merged, data["project"], project_base.worker_ids(pool.storage))
        except Exception as err:  # as the mailing's 📚
            await back_answer(callback.message, f"⚠️ База не прочитана: {err}", MAILING, manager.project_id)
            return
        path = [person for person in found if isinstance(person, dict)]
    await _launch(callback.message, path, pool, functions, manager)


@router.message(AddContacts.path)
async def run(message: Message, state: FSMContext, pool: WorkerPool, functions: dict, manager: JobManager):
    raw = await require_text(message)  # a file / photo must not fall back to the default base
    if raw is None:
        return
    if manager.active:
        await busy_step(message, manager, MAILING, "пришлите путь ещё раз")
        return
    await state.clear()
    path = DEFAULT_DB if raw == "-" else raw  # «-»: as before its button
    await _launch(message, path, pool, functions, manager)
