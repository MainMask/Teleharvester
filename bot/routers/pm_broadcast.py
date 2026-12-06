from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import FunctionCB
from bot.keyboards.common import cancel_kb
from bot.routers._common import SEND_MESSAGE_PROMPT, build_content, busy_step, require_text, resolve, start_form
from bot.services.autoreply import UNSTOP
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.screens import head
from bot.states import PmBroadcast
from functions.pmbroadcast import is_phone
from modules import login as sign_in
from modules import stop_list
from modules.projects import as_username
from modules.registry import STOP_LIST, WRITE, menu_path, title

router = Router()

STOPPED = (f"🚫 Этот человек в стоп-листе: просил не писать. Чтобы всё же написать, уберите его оттуда — кнопкой "
           f"«{UNSTOP}» под его ответом или в «{menu_path(STOP_LIST)}». Пришлите другого получателя:")


@router.callback_query(FunctionCB.filter(F.key == "pm"))
async def start(callback: CallbackQuery, state: FSMContext, pool: WorkerPool):
    await start_form(callback, state, PmBroadcast.peer, f"{head(title('pm'))} — кому пишут все воркеры? Пришлите "
                     "@username, ссылку t.me или номер телефона:", pool)


@router.message(PmBroadcast.peer)
async def got_peer(message: Message, state: FSMContext):
    peer = await require_text(message)
    if peer is None:
        return
    by_phone = is_phone(peer)
    if not by_phone and stop_list.drop([as_username(peer) or peer], stop_list.load())[1]:
        await message.answer(STOPPED, reply_markup=cancel_kb(PmBroadcast.peer))  # the step stays
        return
    if by_phone:  # digits only, as the mailing's list keeps a number: no spaces, brackets or dashes for Telegram
        digits = sign_in.normalize_phone(peer)
        assert digits is not None  # is_phone checked it
        peer = "+" + digits
    await state.update_data(peer=peer, by_phone=by_phone)
    await state.set_state(PmBroadcast.message)
    await message.answer(SEND_MESSAGE_PROMPT, reply_markup=cancel_kb(PmBroadcast.message))


@router.message(PmBroadcast.message)
async def got_message(
    message: Message,
    state: FSMContext,
    album,
    pool: WorkerPool,
    functions: dict,
    manager: JobManager,
):
    content = await build_content(message, album)
    if content is None:  # the step stays: another message is asked for
        return
    if await busy_step(message, manager, WRITE):  # taken while the message was read: the step stays
        content.cleanup()
        return
    data = await state.get_data()
    await state.clear()

    instance, bot_function = resolve(functions, "pm")

    await manager.run(
        message.bot, message.chat.id, pool, instance, bot_function,
        lambda f, r: f.run(data["peer"], content, data.get("by_phone", False), r),
        "Сообщения человеку…", cleanup=content.cleanup,
    )
