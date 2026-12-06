import datetime

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from bot.callbacks import ChoiceCB, FunctionCB, ReleaseCB
from bot.keyboards.common import button
from bot.keyboards.menu import back_kb
from bot.routers._common import any_message_of, busy_tap, confirm_expired, ensure_workers, message_of, resolve
from bot.routers.accounts.proxies import rehome_now
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.workspaces import Workspace, Workspaces
from functions.spamblock import rehome, worker_name
from modules import proxy_geo, restricted_workers
from modules.registry import ACCOUNT_LIST, menu_path, title

router = Router()

# a decision rests on the @SpamBot reply shown with the button: an older one may be out of date
# (the worker clean again since, then restricted anew), so the admin checks again
BUTTON_TTL = datetime.timedelta(hours=24)


async def offer_release(bot, chat_id, func):
    """After a status check: a message with the button for each permanently restricted
    worker whose contacts wait for the admin's decision."""
    status = restricted_workers.load_status()
    for path, user_id, name, people in func.waiting():
        mark, state = restricted_workers.classify(path, {path}, status)[1].split(" ", 1)
        when = "Если апелляцию не подавать или её отклонят" if restricted_workers.frozen(path, status) else \
            "Если ограничение точно бессрочное (ответ @SpamBot выше)"
        await bot.send_message(
            chat_id,
            f"{mark} {name} — {state}\n"
            f"Его контакты ({people}) ждут решения: пока им никто не пишет.\n"
            f"{when}, передайте их другим воркерам. Это не отменить. Кнопка действует сутки.",
            reply_markup=_release_kb(user_id, people),
        )


def _release_kb(user_id: int, people: int) -> InlineKeyboardMarkup:
    """📤 under its offer: a tap asks first (release)."""
    return InlineKeyboardMarkup(inline_keyboard=[[button(f"📤 Передать контакты ({people})",
                                                         ReleaseCB(user_id=user_id, people=people))]])


async def rehome_after_check(bot, chat_id, workspace):
    """After a status check, by itself: the project's permanently restricted and frozen workers onto its proxies for
    them (and the ones clean again back), the place each frees in the pool another account's — rehome_now, but the
    ones in use outside the job slot (the next check moves them). Frozen ones with no such list keep their proxies:
    told, never left with none (they would connect from the server's own IP)."""
    storage = workspace.pool.storage

    async def say(text):
        await bot.send_message(chat_id, text, reply_markup=back_kb(ACCOUNT_LIST, workspace.project_id))

    try:
        pending = rehome(storage, dry_run=True)
    except ValueError as err:  # a list edited by hand
        await say(f"⚠️ Пересадка ограниченных невозможна: {err}. Исправьте: {menu_path('proxy')}.")
        return
    if (frozen := frozen_count(storage)) and not proxy_geo.lists(storage.home)[1]:  # as rehome_restricted tells it
        await say(f"🥶 Замороженных: {frozen} — их прокси не освобождены: задайте прокси для ограниченных "
                  f"({menu_path('proxy')}).")
    if (pending["out"] or pending["back"]) and (report := await rehome_now(say, workspace.pool)):
        await say(report)


def frozen_count(storage) -> int:
    """How many of the project's workers the last status check found frozen."""
    return len(restricted_workers.frozen_paths() & set(storage.jsessions_paths))


def check_and_offer(bot, chat_id, workspace):
    """The status check's job (JobManager.run's): every worker against @SpamBot, then the buttons for its permanently
    restricted ones in `chat_id` and their move onto their proxies — the button's, and the daily one's
    (bot/services/status_daily.py)."""
    async def status(func, report):
        await func.run(report, replies=True)
        await offer_release(bot, chat_id, func)
        # every check let go of its worker by now (ainitialize_session): the job holds no client the move rebuilds
        workspace.pool.in_job = []
        await rehome_after_check(bot, chat_id, workspace)
    return status


@router.callback_query(FunctionCB.filter(F.key == "status"))
async def run_status(callback: CallbackQuery, pool: WorkerPool, functions: dict, manager: JobManager,
                     workspace: Workspace):
    if await busy_tap(callback, manager) or not await ensure_workers(callback, pool):
        return

    instance, bot_function = resolve(functions, "status")
    await manager.run(
        callback.bot, any_message_of(callback).chat.id, pool, instance, bot_function,
        check_and_offer(callback.bot, any_message_of(callback).chat.id, workspace), "Проверка SpamBot…",
    )


STALE_CHECK = f"Кнопка устарела: запустите «{title('status')}» заново — бот пришлёт новую."


# «🌐 Пересадить» under a check from before the move went by itself after it: no spinner left on it
@router.callback_query(ChoiceCB.filter(F.scope == "rehome"), flags={"any_project": True})
async def stale_rehome(callback: CallbackQuery):
    await callback.answer(STALE_CHECK, show_alert=True)


# the worker's project, whichever the chat is in now (or none, after a restart): the button is 24 h old at most
@router.callback_query(ReleaseCB.filter(), flags={"any_project": True})
async def release(callback: CallbackQuery, callback_data: ReleaseCB, workspaces: Workspaces):
    # the offer: a day from its check, however often its ✖️ was tapped; its «Да»: CONFIRM_TTL from being asked
    if confirm_expired(callback.message, BUTTON_TTL, sent=True) or \
            (callback_data.step == "ok" and confirm_expired(callback.message)):
        await callback.answer(STALE_CHECK, show_alert=True)
        return
    if callback_data.step != "ok":  # it can't be undone: asked first, in the button's place; ✖️: the offer back
        await callback.answer()
        user, people = callback_data.user_id, callback_data.people
        await message_of(callback).edit_reply_markup(reply_markup=_release_kb(user, people) if callback_data.step else
                                                     InlineKeyboardMarkup(inline_keyboard=[[
                                                     button("📤 Да, передать", ReleaseCB(user_id=user, people=people,
                                                                                        step="ok")),
                                                     button("✖️ Отмена", ReleaseCB(user_id=user, people=people,
                                                                                  step="no"))]]))
        return

    storage, path, project = next(((workspace.pool.storage, path, workspace.project_id)
                                   for workspace in workspaces.all()
                                   for path, js in workspace.pool.storage.jsessions_paths.items()
                                   if js.account.account.user_id == callback_data.user_id), (None, None, 0))
    back = back_kb(ACCOUNT_LIST, project, fresh=False)
    # checked again since the message: clean now, or the session is gone
    if path is None or path not in restricted_workers.load():
        await message_of(callback).edit_text("Воркер уже не ограничен бессрочно — передавать нечего.",
                                             reply_markup=back)
    else:
        restricted_workers.release(path)
        await message_of(callback).edit_text(
            f"✅ Контакты {worker_name(storage, path)} переданы: со следующего запуска им "
            f"напишут другие воркеры, а «{title('addcontacts')}» добавит их заново.", reply_markup=back
        )
    await callback.answer()
