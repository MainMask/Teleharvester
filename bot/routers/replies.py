"""✍️ Ответить under a forwarded mailing reply (bot/services/autoreply.py): the admin's answer, typed in the bot, sent
by the worker the person answered — on its own client (delegation.borrow), as the auto-reply is. 💰 Оплатил next to
it: the person's payment, with its amount or none, in the project's outreach log (modules/outreach.py). 🚫 Не писать
under them: the person on the stop list (modules/stop_list.py); ↩️ takes them off it. 🙋 Беру (with more than one
admin): the admin answers them (modules/inbox.claim), the others are told."""
import asyncio
import html
import os

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.callbacks import ChoiceCB, InboxCB, PayCB, RefuseCB, ReplyCB, StopCB
from bot.keyboards.common import cancel_kb, choice_kb
from bot.routers._common import back_answer, require_text
from bot.services.admins import tell
from bot.services.autoreply import ANSWER, DIALOGS_LIMIT, PAID, heat, log_dialog, refuse_button, stop_button
from bot.services.delegation import WorkerPool, borrow
from bot.services.screens import head
from bot.services.workspaces import Workspace
from bot.states import ManualReply, Payment
from modules import inbox, outreach, rich_message, stop_list
from modules.registry import AUTOREPLY, RESULTS

router = Router()

SEND_TIMEOUT = 60  # connect() and the send: a dead proxy must not hang the answer
WORKER_GONE = "Этого воркера больше нет в проекте — ответить от него нельзя."


def _worker(pool: WorkerPool, name: str):
    """(client, path, label) of the project's worker by its session file's name; None if it is gone."""
    path = os.path.join(pool.storage.directory, name)
    client = next((c for c in pool.workers if pool.storage.get_session_path(c) == path), None)
    if client is None:
        return None
    username = pool.storage.usernames.get(path)
    return client, path, f"@{username}" if username else name


async def _peer(client, user: int):
    """The person to write to: from the session's cache, else from the worker's recent chats (its cache is dropped
    between uses: release_client)."""
    try:
        return await client.get_input_entity(user)
    except ValueError:
        async for dialog in client.iter_dialogs(limit=DIALOGS_LIMIT):
            if dialog.entity.id == user:
                return dialog.entity
        raise ValueError("чат с этим человеком не найден среди последних диалогов воркера")


@router.callback_query(ReplyCB.filter())
async def reply_start(callback: CallbackQuery, callback_data: ReplyCB, state: FSMContext, pool: WorkerPool):
    found = _worker(pool, callback_data.worker)
    if found is None:
        await callback.answer(WORKER_GONE, show_alert=True)
        return
    await callback.answer()
    await state.clear()  # an abandoned flow's data must not reach this one
    await state.set_state(ManualReply.text)
    await state.update_data(reply_worker=callback_data.worker, reply_user=callback_data.user)
    # under the notification it answers: whose reply it is stays in sight
    await callback.message.reply(f"{head(ANSWER)} — от {html.escape(found[2])}: пришлите текст одним сообщением:",
                                 parse_mode="HTML", reply_markup=cancel_kb(ManualReply.text))


@router.message(ManualReply.text)
async def reply_send(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    text = await require_text(message)
    if text is None:
        return
    data = await state.get_data()
    found = _worker(pool, data.get("reply_worker", ""))
    if found is None:
        await state.clear()
        await back_answer(message, WORKER_GONE, AUTOREPLY, workspace.project_id)
        return
    client, path, label = found
    if pool.scraped(path):  # the scraper drives it from a client of its own: never two connections on one key
        await message.answer(f"⚠️ {label} сейчас занят скрапом — пришлите текст ещё раз, когда скрап закончится.")
        return

    async def send():
        await client.send_message(await _peer(client, data["reply_user"]), text, parse_mode=None)  # as typed

    try:
        await borrow(pool, client, path, send, SEND_TIMEOUT)
    except (Exception, asyncio.CancelledError) as err:  # blocked, privacy, a flood limit, a dead proxy: the step
        # stays for another try
        if isinstance(err, asyncio.CancelledError):
            if asyncio.current_task().cancelling():  # the bot is stopping
                raise
            reason = "соединение прервано"  # a job's end released the worker mid-send, as 🔑 Код входа's
        else:
            reason = rich_message.refusal_reason(err) or str(err) or type(err).__name__
        await message.answer(f"⚠️ Не отправлено от {label}: {reason}. Пришлите текст ещё раз или нажмите ✖️ Отмена.",
                             reply_markup=cancel_kb(ManualReply.text))
        return
    await state.clear()
    log_dialog(pool.storage.home, path, data["reply_user"], text, out=True)  # the report's dialog
    heat(path)  # their answer to it is likely soon: the worker checked every minute or two meanwhile
    await back_answer(message, f"✅ Отправлено от {label}.", AUTOREPLY, workspace.project_id)


async def ask_amount(answer, state: FSMContext, worker: str, user: int, who: str = ""):
    """The payment's amount asked (`answer`: how the prompt is sent), for the person `user` mailed by `worker`."""
    await state.clear()  # an abandoned flow's data must not reach this one
    await state.set_state(Payment.amount)
    await state.update_data(pay_worker=worker, pay_user=user)
    await answer(f"{head(PAID)}{f' — {html.escape(who)}' if who else ''} — сумма оплаты числом (0 — снять отметку). "
                 "Повторная отметка заменяет прежнюю:", parse_mode="HTML",
                 reply_markup=cancel_kb(Payment.amount, choice_kb("pay_skip", [("⏭ Без суммы", "skip")])))


@router.callback_query(PayCB.filter())
async def pay_start(callback: CallbackQuery, callback_data: PayCB, state: FSMContext):
    """💰: the amount asked under the notification (a worker gone since still has its sends in the report)."""
    await callback.answer()
    await ask_amount(callback.message.reply, state, callback_data.worker, callback_data.user)


async def _mark(message: Message, state: FSMContext, pool: WorkerPool, project: int, amount: float | None):
    data = await state.get_data()
    await state.clear()
    worker, user = data.get("pay_worker", ""), data.get("pay_user", 0)
    synced = await asyncio.to_thread(outreach.synced_payment, pool.storage.home, user)
    if synced is not None:  # not written: it would change nothing
        await back_answer(message, f"⚠️ Отметка не записана: по этому человеку есть оплата из Toolsy — "
                                   f"{outreach.money(synced)}{' (возврат)' if not synced else ''}, считается она.",
                          RESULTS, project)
        return
    try:
        await asyncio.to_thread(outreach.log_payment, pool.storage.home, worker, user, amount)
    except OSError as err:
        await back_answer(message, f"⚠️ Оплата не записана: {err}", RESULTS, project)
        return
    text = ("💰 Отметка оплаты снята." if amount == 0 else
            f"💰 Оплата отмечена{f': {outreach.money(amount)}' if amount else ''} — она в цифрах гипотезы.")
    await back_answer(message, text, RESULTS, project)


@router.callback_query(Payment.amount, ChoiceCB.filter(F.scope == "pay_skip"))
async def pay_without_amount(callback: CallbackQuery, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    await callback.answer()
    await _mark(callback.message, state, pool, workspace.project_id, None)


@router.message(Payment.amount)
async def pay_amount(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    text = await require_text(message)
    if text is None:
        return
    try:
        amount = float(text.replace(" ", "").replace(",", "."))
    except ValueError:
        amount = -1
    if not 0 <= amount < float("inf"):
        await message.answer("Нужно число, например 1500 или 9.99 (0 — снять отметку). Пришлите ещё раз:")
        return
    await _mark(message, state, pool, workspace.project_id, amount)


@router.callback_query(StopCB.filter())
async def stop_toggle(callback: CallbackQuery, callback_data: StopCB, pool: WorkerPool):
    """🚫: the person on the stop list — no mailing nor follow-up writes to them; ↩️: off it. The button turns into
    the other one in place."""
    user = callback_data.user
    if callback_data.on:
        await asyncio.to_thread(_stop, pool.storage.home, user)
    else:
        await asyncio.to_thread(stop_list.remove, user)
    await _swap_button(callback, StopCB, stop_button(callback_data.project, user, not callback_data.on))
    await callback.answer("🚫 В стоп-листе: рассылки и дожим ему больше не пишут." if callback_data.on else
                          "↩️ Убран из стоп-листа.", show_alert=True)


def _stop(home: str, user: int):
    """The person on the stop list with the @username the project's sends knew: a .txt list and ✉️ ЛС человеку name
    people by it alone (stop_list.drop)."""
    username = next((name for (_, who), name in outreach.usernames(home).items() if who == user), None)
    stop_list.add(user, username, stop_list.MANUAL)


async def _swap_button(callback: CallbackQuery, kind, new):
    """The notice's button of `kind` (a CallbackData class) turned into `new`, in place; an old notice Telegram won't
    edit any more is left as it is."""
    rows = [[new if isinstance(b.callback_data, str) and b.callback_data.startswith(f"{kind.__prefix__}:") else b
             for b in row] for row in callback.message.reply_markup.inline_keyboard]
    try:
        await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except TelegramBadRequest:
        pass


@router.callback_query(RefuseCB.filter())
async def refuse_toggle(callback: CallbackQuery, callback_data: RefuseCB, pool: WorkerPool):
    """🙅: the person's answer to the worker a refusal — no lead in 🧪 (modules/outreach.py); ↩️: a lead again."""
    try:
        await asyncio.to_thread(outreach.log_refusal, pool.storage.home, callback_data.worker, callback_data.user,
                                callback_data.on)
    except OSError as err:
        await callback.answer(f"⚠️ Не записано: {err}"[:200], show_alert=True)
        return
    await _swap_button(callback, RefuseCB, refuse_button(callback_data.project, callback_data.worker,
                                                         callback_data.user, not callback_data.on))
    await callback.answer("🙅 Отмечен отказ: в 🧪 это не лид." if callback_data.on else "↩️ Отказ снят: снова лид.")


@router.callback_query(InboxCB.filter(F.action == "claim"))
async def claim(callback: CallbackQuery, callback_data: InboxCB, pool: WorkerPool, admins):
    """🙋: the admin answers this person — 📮 Входящие shows it, the reminders go to them alone, the other admins are
    told; the button says who took it."""
    me = callback.from_user
    name = me.full_name or (f"@{me.username}" if me.username else str(me.id))
    home, worker, user = pool.storage.home, callback_data.worker, callback_data.user
    await asyncio.to_thread(inbox.claim, home, worker, user, me.id, name)
    queue = await asyncio.to_thread(inbox.queue, home)
    entry = next((e for e in queue if (e["worker"], e["user"]) == (worker, user)), {"user": user})
    taken = InlineKeyboardButton(text=f"🙋 {name[:20]}", callback_data=callback_data.pack())
    await _swap_button(callback, InboxCB, taken)
    await tell(callback.bot, set(admins) - {me.id}, f"🙋 {html.escape(name)} отвечает: "
                                                    f"{html.escape(outreach.who(entry))}", parse_mode="HTML")
    await callback.answer("🙋 Лид ваш: напоминания о нём — только вам.")
