"""🤖 Аккаунты → ➕ Добавить by phone (a worker or a personal account)
(the logic: modules/login.py; the bot's own side: bot/services/login.py)."""

import asyncio
import secrets
from datetime import datetime

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from telethon import errors
from telethon.tl.types.auth import SentCodeTypeApp

from bot.callbacks import ChoiceCB, MenuAction, MenuCB
from bot.keyboards.common import cancel_kb, choice_kb
from bot.keyboards.menu import back_kb
from bot.routers._common import (NO_PROXY_ASK, TWO_FA, any_message_of, ask_again, batch_label, delete_quietly,
                                 message_of, no_proxy_kb, stale_tap, start_form, typed_batch)
from bot.routers.accounts.proxies import rebalance_now
from bot.services import login as logins
from bot.services.delegation import WorkerPool
from bot.services.screens import fold, head, send
from bot.services.workspaces import Workspace
from modules.registry import ADD, RESULTS, menu_path, title
from bot.states import AddByPhone
from modules import login as sign_in
from modules import batches, outreach, proxy_geo

router = Router()

CODE_PROMPT = (
    "Пришлите код <b>через пробелы или дефисы</b>, например <code>1 2 3 4 5</code>: код, "
    "отправленный в Telegram целиком, Telegram аннулирует."
)
RESEND_KB = choice_kb("phone_resend", [("📨 Отправить код заново", "resend")])


def _code_kb():
    """The code step's buttons, under every message of it: a new code, ✖️ Отмена — the way out never scrolled away."""
    return cancel_kb(AddByPhone.code, RESEND_KB)


# =============================== add by phone ===============================

async def _end_login(message: Message, state: FSMContext, text: str):
    """The sign-in is over (added, refused or failed): ⬅️ back to its project's ➕ Добавить."""
    project = (await state.get_data()).get("project", 0)
    await logins.close(message.chat.id)
    await state.clear()
    await message.answer(text, reply_markup=back_kb(ADD, project))


# a worker joins the pool; a personal account goes to personal_sessions/ (scrapes only)
ROLES = {MenuAction.BY_PHONE: "worker", MenuAction.PERSONAL: sign_in.PERSONAL}


def _checking_countries(count: int) -> str:
    """While the pool's proxies' countries are checked before a worker's proxy is picked (once: then they are
    known)."""
    return (f"🌍 Проверяю страны прокси ({count}), чтобы вход шёл с IP страны номера… "
            f"до ~{proxy_geo.wait_minutes(count)} мин.")


PHONE_ASK = ("— пришлите номер телефона аккаунта в международном формате, например, <code>+79991234567</code>.\n"
             "Аккаунт должен быть уже зарегистрирован в Telegram.")


BATCH_ASK = (f"{head(title(MenuAction.BY_PHONE.value))} — 🏷 партия: у кого куплен этот номер и за сколько.\n\n"
             f"Пришлите одним сообщением цену в рублях и продавца, каждое с новой строки:\n"
             f"<pre>50\nSeller</pre>\n"
             f"Можно прислать только продавца, без цены.\n\n"
             + fold(f"💸 Цена попадёт в Расходы ({RESULTS}) после успешного входа. "
                    f"В «{menu_path('batches')}» будет видно, сколько аккаунтов партии живы "
                    f"и во сколько обходятся одна отправка и один лид."))
BATCH_KB = choice_kb("login_batch_none", [("⏭ Без партии", "go")])


@router.callback_query(MenuCB.filter(F.action.in_(ROLES)))
async def phone_role(callback: CallbackQuery, callback_data: MenuCB, state: FSMContext, workspace: Workspace,
                     pool: WorkerPool):
    """➕ Добавить's 🤖 Воркер по номеру (with no proxy list, its risk said first; then its batch) or 👤 Личный
    по номеру."""
    role = ROLES[callback_data.action]
    data = {"role": role, "project": workspace.project_id}  # project: its ⬅️ at the end
    if role == sign_in.PERSONAL:
        await start_form(  # in ➕ Добавить's place, as every form's first prompt
            callback, state, AddByPhone.phone, f"{head(title(callback_data.action.value))} {PHONE_ASK}", data=data)
        return
    if sign_in.no_pool(pool.storage.home):
        await start_form(callback, state, AddByPhone.no_proxy,
                         f"{head(title(callback_data.action.value))} {NO_PROXY_ASK}",
                         markup=no_proxy_kb("login_no_proxy", workspace.project_id), data=data)
        return
    await start_form(callback, state, AddByPhone.batch, BATCH_ASK, markup=BATCH_KB, data=data)


@router.callback_query(AddByPhone.no_proxy, ChoiceCB.filter(F.scope == "login_no_proxy"))
async def no_proxy_chosen(callback: CallbackQuery, state: FSMContext):
    """⚠️ Добавить без прокси: the batch asked in the warning's place; the sign-in then goes from the server's IP."""
    await callback.answer()
    await state.update_data(no_proxy=True)
    await state.set_state(AddByPhone.batch)
    await message_of(callback).edit_text(BATCH_ASK, parse_mode="HTML",
                                         reply_markup=cancel_kb(AddByPhone.batch, BATCH_KB))


async def _ask_phone(message: Message, state: FSMContext, batch: tuple[str, float | None] | None,
                     edit: bool = False):
    """The number asked; `edit`: in the batch's question's place (its ⏭), else a new message."""
    await state.set_state(AddByPhone.phone)
    await state.update_data(batch=list(batch) if batch else None)
    label = batch_label(*batch) if batch else ""
    await send(message, edit)(
        f"{head(title(MenuAction.BY_PHONE.value))}{label} {PHONE_ASK}", parse_mode="HTML",
        reply_markup=cancel_kb(AddByPhone.phone))


@router.callback_query(AddByPhone.batch, ChoiceCB.filter(F.scope == "login_batch_none"))
async def batch_none(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await _ask_phone(message_of(callback), state, None, edit=True)


@router.message(AddByPhone.batch)
async def batch_typed(message: Message, state: FSMContext):
    if (parsed := await typed_batch(message)) is None:
        return
    await _ask_phone(message, state, parsed)  # recorded once the account is in: a failed login costs nothing


@router.message(AddByPhone.phone)
async def phone_input(message: Message, state: FSMContext, pool: WorkerPool, personal):
    phone = sign_in.normalize_phone(message.text)
    if phone is None:
        await ask_again(message, "Не похоже на номер. Пришлите его в формате +79991234567:")
        return
    data = await state.get_data()
    role = data.get("role")
    if refused := sign_in.refusal(role, phone, pool.storage, personal):
        await _end_login(message, state, refused)
        return
    if role != sign_in.PERSONAL:  # the pool's countries known first: its first login from its own country's IP
        # this number's check: ✖️ (the state cleared) or another number sent meanwhile drops it
        checking = secrets.token_hex(4)
        await state.update_data(checking=checking)
        await proxy_geo.ensure(pool.storage.home, lambda count: message.answer(_checking_countries(count)))
        if (await state.get_data()).get("checking") != checking:
            return  # no code asked for: the flow was left, or the newer number goes on
    try:
        proxy = sign_in.role_proxy(role, pool.storage, phone, bool(data.get("no_proxy")))
    except ValueError as err:
        await _end_login(message, state, f"⚠️ {err}.")
        return

    await logins.close(message.chat.id)  # a sign-in started before in this chat
    client, generator = sign_in.new_client(proxy, phone)
    try:
        sent = await sign_in.request_code(client, phone)
    except Exception as err:
        try:
            await client.disconnect()
        except Exception:
            pass
        await _end_login(message, state, f"⚠️ Код не отправлен: {sign_in.send_error(err)}.")
        return

    logins.open_login(message.chat.id, sign_in.Login(client, phone, proxy, generator))
    await state.set_state(AddByPhone.code)
    where = "в Telegram на другом устройстве аккаунта" if isinstance(
        getattr(sent, "type", None), SentCodeTypeApp) else "по SMS или звонком"
    await message.answer(f"📨 Код отправлен {where}.\n{CODE_PROMPT}", parse_mode="HTML",
                         reply_markup=_code_kb())


@router.callback_query(ChoiceCB.filter(F.scope == "phone_resend"))
async def phone_resend(callback: CallbackQuery, state: FSMContext):
    if await state.get_state() == AddByPhone.password.state:  # the code is taken: a new one would undo it
        await stale_tap(callback)
        return
    await callback.answer()
    login = logins.get(any_message_of(callback).chat.id)
    # a menu button cleared the flow meanwhile: without its role a personal account would be saved as a worker
    if login is None or "role" not in await state.get_data():
        await _end_login(message_of(callback), state, f"Вход устарел — начните заново: {menu_path(ADD)}.")
        return
    try:  # as the first request: a dead proxy must not hang the button
        await sign_in.request_code(login.client, login.phone)
    except errors.FloodWaitError as err:
        await message_of(callback).answer(f"⚠️ Слишком много попыток, подождите {err.seconds} с.",
                                          reply_markup=_code_kb())
        return
    except Exception as err:  # a timeout has no text
        await message_of(callback).answer(f"⚠️ Код не отправлен: {sign_in.send_error(err)}.",
                                          reply_markup=_code_kb())
        return
    # in the prompt's place: the code asked once, however many times it is sent anew
    await message_of(callback).edit_text(f"📨 Новый код отправлен ({datetime.now():%H:%M:%S}).\n{CODE_PROMPT}",
                                         parse_mode="HTML", reply_markup=_code_kb())


@router.message(AddByPhone.code)
async def code_input(message: Message, state: FSMContext, pool: WorkerPool, personal):
    login = logins.get(message.chat.id)
    if login is None:
        await _end_login(message, state, f"Вход устарел — начните заново: {menu_path(ADD)}.")
        return
    code = sign_in.code_digits(message.text)
    await delete_quietly(message)
    if code is None:
        await message.answer(CODE_PROMPT, parse_mode="HTML", reply_markup=_code_kb())  # the way out under it
        return

    try:
        # as the code's request: a dead proxy must not leave the step unanswered
        me = await asyncio.wait_for(login.client.sign_in(login.phone, code), sign_in.FETCH_TIMEOUT * 2)
    except errors.SessionPasswordNeededError:
        await state.set_state(AddByPhone.password)
        await message.answer(f"{head(TWO_FA)} — у аккаунта включён облачный пароль. Пришлите его (сообщение удалю):",
                             parse_mode="HTML", reply_markup=cancel_kb(AddByPhone.password))
        return
    except errors.PhoneCodeInvalidError:
        await message.answer(f"Неверный код. {CODE_PROMPT}", parse_mode="HTML", reply_markup=_code_kb())
        return
    except errors.PhoneCodeExpiredError:
        await message.answer("⌛ Код истёк (или Telegram аннулировал его, увидев целиком в сообщении). "
                             "Запросите новый и пришлите через пробелы.",
                             reply_markup=_code_kb())
        return
    except errors.PhoneNumberUnoccupiedError:
        await _end_login(message, state,
                         "⚠️ Номер не зарегистрирован в Telegram: бот добавляет только существующие аккаунты.")
        return
    except errors.FloodWaitError as err:
        await message.answer(f"⚠️ Слишком много попыток, подождите {err.seconds} с и пришлите код снова.",
                             reply_markup=_code_kb())
        return
    except Exception as err:
        await _end_login(message, state, f"⚠️ Вход не удался: {str(err) or 'Telegram не ответил вовремя'}")
        return
    await _finish(message, state, pool, personal, login, me)


@router.message(AddByPhone.password)
async def password_input(message: Message, state: FSMContext, pool: WorkerPool, personal):
    login = logins.get(message.chat.id)
    if login is None:
        await _end_login(message, state, f"Вход устарел — начните заново: {menu_path(ADD)}.")
        return
    password = message.text  # as typed: spaces may be part of it
    await delete_quietly(message)
    if not password:
        await ask_again(message, "Нужен пароль текстом. Пришлите ещё раз:")
        return

    try:
        me = await asyncio.wait_for(login.client.sign_in(password=password), sign_in.FETCH_TIMEOUT * 2)
    except errors.PasswordHashInvalidError:
        await ask_again(message, "Неверный пароль. Пришлите ещё раз:")
        return
    except errors.FloodWaitError as err:
        await ask_again(message, f"⚠️ Слишком много попыток, подождите {err.seconds} с и пришлите пароль снова.")
        return
    except Exception as err:
        await _end_login(message, state, f"⚠️ Вход не удался: {str(err) or 'Telegram не ответил вовремя'}")
        return
    login.password = password  # kept in the .jsession, as the tdata import does
    await _finish(message, state, pool, personal, login, me)


async def _finish(message: Message, state: FSMContext, pool: WorkerPool, personal, login, me):
    """Signed in: save the account and add it to the pool (a personal one: to personal_sessions/)
    — unless it's one already known."""
    if sign_in.already_known(me, pool.storage, personal):
        await sign_in.log_out(login.client)  # the authorization just made is not needed
        await _end_login(message, state, f"ℹ️ +{me.phone} уже есть среди воркеров или личных аккаунтов — вход отменён.")
        return

    role = (await state.get_data()).get("role")
    try:
        path = sign_in.store(login, me, role, pool.storage, personal)
    except Exception as err:
        await sign_in.log_out(login.client)  # without its saved key the new authorization is of no use
        await _end_login(message, state, f"⚠️ Аккаунт не сохранён: {err}")
        return
    geo, problems = "", []
    if role != sign_in.PERSONAL:
        problems = await sign_in.set_up_worker(login, me)
        geo = await rebalance_now(pool)  # its proxy was one of its country's first: it rarely moves, others may
        if (stored := pool.storage.jsessions_paths.get(path)) is not None:
            login.proxy = stored.account.proxy  # the summary's proxy: where it is now
    text = sign_in.added_text(login, me, role, pool.count()) + "".join(f"\n⚠️ {problem}" for problem in problems)
    if role != sign_in.PERSONAL and (batch := (await state.get_data()).get("batch")):
        text += "\n" + await _batched(pool.storage.home, me.id, *batch)
    await _end_login(message, state, text + (f"\n{geo}" if geo else ""))


async def _batched(home: str, user_id: int, name: str, price: float | None) -> str:
    """The new worker is its batch's (modules/batches.py), its price in the project's expenses; what was done, said."""
    try:
        await asyncio.to_thread(batches.record, home, name, price)
        await asyncio.to_thread(batches.tag, user_id, name)
    except OSError as err:
        return f"⚠️ Партия не записана: {err}"
    return f"🏷 Партия: {name}" + (f" · 💸 {outreach.money(price)} в расходах проекта" if price else "")
