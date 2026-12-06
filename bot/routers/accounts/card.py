"""Accounts' cards offered under a list — 🤖 Аккаунты' category, its personal accounts —, and each account's card:
its login codes, a worker's age by Telegram, a personal one's removal."""
import asyncio
import html
import os
import secrets
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.callbacks import ChoiceCB, NavCB
from bot.keyboards.common import PAGE_SIZE, choice_kb, page_of, paged_kb
from bot.keyboards.menu import back_kb
from bot.routers._common import PERSONAL_BUSY, any_message_of, confirm_late, message_of
from bot.services import login as logins
from bot.services import lists, screens
from bot.services.screens import head
from bot.services.delegation import Interrupted, WorkerPool, borrow
from modules import (account_age, account_limits, flood_quarantine, login as sign_in, outreach, paused_workers,
                     profile_done, restricted_workers, scraped_files)
from modules.registry import ACCOUNT_LIST, menu_path
from modules.scraper_creds import card_lines, find_account, scrape_accounts

router = Router()

STALE_LIST = f"Список устарел — откройте заново: {menu_path(ACCOUNT_LIST)}."


# a list of accounts: a tap opens its card (_card) — a worker's, a personal one's
CARDS_HINT = "👆 Нажмите на аккаунт — откроется его карточка: код входа, возраст, возврат в рассылку:"
PERSONAL_CARDS_HINT = "👆 Нажмите на аккаунт — откроется его карточка: код входа, удаление:"
PERSONAL_TITLE = "👤 Личные"  # the personal accounts' button (base.py) and their list's heading
CODES = "🔑 Код входа"
AGE = "🎂 Возраст"
DELETE = "🗑 Удалить"
RESUME = "▶️ Вернуть"  # a worker paused by its numbers back into the mailing (modules/paused_workers.py)
AGE_TIMEOUT = 60  # seconds for each of the two workers: a dead proxy must not hang the button
NO_RECEIVER = ("⚠️ Нет свободного рабочего воркера, которому написать: нужен ещё один воркер проекта — не занятый "
               "задачей, без ограничений по SpamBot и на связи.")


def back_to_list(project: int) -> list[list[tuple[str, str]]]:
    """offer_cards' `tail` of a list with no buttons of its own: ⬅️ Назад to `project`'s 📋 Все аккаунты, in its place
    — a menu opened in place goes back as a screen does; a report's ⬅️ names where it goes (keyboards.menu.back_kb)."""
    return [[("⬅️ Назад", NavCB(screen=ACCOUNT_LIST, project=project).pack())]]


async def offer_cards(message: Message, listed: list, text: str, tail: list, project: int, edit: bool = False):
    """`text` and under it a button for each of the `listed` accounts (scraper_creds.ScrapeAccount), a page of
    them, its card; under them `tail`, rows of (title, callback data): the list's own buttons. `edit`: in the
    message's place. A card opens in this message's place, its ⬅️ brings the list back (its text)."""
    # the buttons carry an index into its paths and this list's token: an older list's (or card's) must not act on
    # the account at its index now; kept out of the FSM (bot/services/lists.py): a form started meanwhile leaves it be
    token = secrets.token_hex(4)
    labels = [f"{'👤' if account.personal else '🤖'} {account.label}" for account in listed]
    lists.keep(message.chat.id, "acc", paths=[account.path for account in listed], labels=labels, token=token,
               text=text, tail=tail, project=project)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=_cards_kb(labels, token, 0, tail))


def personal_text(own: list) -> str:
    """The personal accounts, as stored (one is never connected just to be listed), numbered (HTML)."""
    lines = "\n".join(f"{i}. {html.escape(account.label)}" for i, account in enumerate(own, 1))
    return f"{head(PERSONAL_TITLE)} (только для парсинга, общие для всех проектов): <b>{len(own)}</b>\n\n{lines}"


def _cards_kb(labels: list[str], token: str, page: int, tail: list):
    """The list's buttons, a page of them (keyboards.paged_kb), each with the list's token; then `tail`."""
    markup = paged_kb("acc", [(label, f"{i}.{token}") for i, label in enumerate(labels)], page, f".{token}")
    markup.inline_keyboard.extend([InlineKeyboardButton(text=text, callback_data=data) for text, data in row]
                                  for row in tail)
    return markup


async def _account_at(chat_id: int, pool: WorkerPool, personal, key: str):
    """The account of a button's key ("index.token"); None for a stale one (another list since)."""
    index, token = key.split(".")
    data = lists.get(chat_id, "acc")
    paths, position = data.get("paths", []), int(index)
    if token != data.get("token") or not 0 <= position < len(paths):
        return None
    return find_account(scrape_accounts(pool.storage, personal), paths[position])


def _card(pool: WorkerPool, personal, account, key: str):
    """(text, keyboard) of an account's card: from what is stored, at once — never connected for it."""
    storage = personal if account.personal else pool.storage
    lines = card_lines(storage, account)
    lines[0] = f"<b>{lines[0]}</b>"
    if pool.scraped(account.path):
        lines.append("⏳ занят парсингом")
    actions = [(CODES, f"codes.{key}")]
    json_session = None if account.personal else storage.jsessions_paths.get(account.path)
    if json_session is not None:  # its id known: a .jsession
        actions.append((AGE, f"age.{key}"))
        lines.append("🛟 запасная сессия есть" if json_session.account.reserve_auth_key
                     else "🛟 без запасной сессии")
    pause = None if account.personal else paused_workers.paused(storage.home).get(os.path.basename(account.path))
    if pause:
        lines.append(f"⏸ на паузе рассылки с {outreach.shown_time(pause['at'])}: {html.escape(pause['why'])} — "
                     f"{RESUME}: снова пишет, цифры считаются заново")
        actions.append((RESUME, f"resume.{key}"))
    if not account.personal and (end := flood_quarantine.until(account.path)):
        lines.append(f"🧊 карантин по флуду до {flood_quarantine.text(end)}: в задачи не берётся")
    elif not account.personal and (end := flood_quarantine.resting(account.path)):
        lines.append(f"⏸ отдых после флуда до {flood_quarantine.text(end)}: в задачи не берётся")
    if account.personal:
        actions.append((DELETE, f"rm.{key}"))
    actions.append(("⬅️ Назад", f"list.{key}"))  # to the list it was opened from, in its place
    shown = len(actions) - 1  # two a row at most, a phone's width; ⬅️ alone
    return "\n".join(lines), choice_kb("acc_act", actions, widths=(2,) * (shown // 2) + (1,) * (shown % 2) + (1,))


def _codes_text(account, codes, now: datetime) -> str:
    lines = [f"{head(CODES)} — {html.escape(account.label)}", ""]
    if not codes:
        lines.append(f"{sign_in.NO_CODES} и нажмите 🔄 Обновить.")
    for code, sent_at in codes:
        lines.append(f"<code>{sign_in.spaced(code)}</code> · {sign_in.ago(sent_at, now)}")
    return "\n".join(lines)


async def _codes(pool: WorkerPool, account, key: str) -> tuple[str, InlineKeyboardMarkup]:
    """(text, keyboard) of an account's (a worker's or a personal one's) recent login codes, in its card's place."""
    keyboard = choice_kb("acc_act", [("🔄 Обновить", f"codes.{key}"), ("⬅️ Назад", f"card.{key}")], widths=(2,))
    if pool.scraped(account.path):
        # its key is in use by the scrape's own client: a second connection risks AUTH_KEY_DUPLICATED
        return f"⏳ {html.escape(account.label)} занят парсингом — коды после его окончания.", keyboard
    try:
        codes = await logins.fetch_codes(pool, account.client, account.path)
    except Interrupted:  # a job's end released this account mid-read
        return f"⚠️ {html.escape(account.label)}: соединение прервано — нажмите 🔄.", keyboard
    except Exception as err:  # a dead proxy, a logged-out session: a timeout has no text
        why = html.escape(str(err) or type(err).__name__)
        return f"⚠️ {html.escape(account.label)}: не удалось подключиться ({why}).", keyboard
    return _codes_text(account, codes, datetime.now(timezone.utc)), keyboard


def _receivers(pool: WorkerPool, path: str) -> list:
    """The workers that may get the age check's message: free (no job, auto-reply, code read or scrape uses them),
    working by the last @SpamBot check, not the account checked."""
    forever, status = restricted_workers.load(), restricted_workers.load_status()
    return [client for client in pool.workers if (other := pool.storage.get_session_path(client)) != path
            and not pool.busy(other) and not pool.scraped(other)
            and restricted_workers.classify(other, forever, status)[0] == 0]


async def _ask_month(pool: WorkerPool, account, user_id: int) -> str | None:
    """Telegram's registration month of a worker (account_age.ask_month), through the first free worker that
    answers (_receivers); LookupError if none does. Both stay connected if a job uses them (borrow)."""
    for receiver in _receivers(pool, account.path):
        path = pool.storage.get_session_path(receiver)
        try:
            me = await borrow(pool, receiver, path, receiver.get_me, sign_in.FETCH_TIMEOUT)  # one dead: the next soon
        except Interrupted:  # a job's end released it: the check is cut, as the account's own release
            raise
        except Exception:  # a dead proxy, a dropped key: the next one
            continue
        if me is None:  # banned or logged out (Telethon's None)
            continue
        return await borrow(pool, account.client, account.path, lambda: borrow(
            pool, receiver, path, lambda: account_age.ask_month(account.client, user_id, receiver, me), AGE_TIMEOUT),  # noqa: B023 - run in this iteration
            2 * AGE_TIMEOUT)
    raise LookupError(NO_RECEIVER)


async def _age(pool: WorkerPool, account, key: str) -> tuple[str, InlineKeyboardMarkup]:
    """(text, keyboard) of a worker's age by Telegram, asked now and kept in its file, in its card's place."""
    keyboard = choice_kb("acc_act", [("⬅️ Назад", f"card.{key}")])
    label = html.escape(account.label)
    if pool.scraped(account.path):  # its key is in use by the scrape's own client (see _codes)
        return f"⏳ {label} занят парсингом — возраст после его окончания.", keyboard
    try:
        month = await _ask_month(pool, account, pool.storage.jsessions_paths[account.path].account.account.user_id)
    except LookupError as err:
        return str(err), keyboard
    except Interrupted:
        return f"⚠️ {label}: соединение прервано — попробуйте ещё раз.", keyboard
    except Exception as err:  # a dead proxy, a restricted sender (PEER_FLOOD): a timeout has no text
        why = html.escape(str(err) or type(err).__name__)
        return f"⚠️ {label}: не удалось узнать возраст ({why}).", keyboard
    if month is None or account_age.month_date(month) is None:
        return f"⚠️ {label}: Telegram не показал месяц регистрации.", keyboard
    pool.storage.remember_registration_month(account.client, month)
    return (f"{head(AGE)} — {label}: {html.escape(account_age.label(None, None, month=month))} "
            f"(зарегистрирован в {html.escape(month)}, по данным Telegram). Сохранено в карточке."), keyboard


@router.callback_query(ChoiceCB.filter(F.scope == "acc"))
async def account_card(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool,
                       personal):
    if (page := page_of(callback_data.value)) is not None:  # ◀️ · 📄 · ▶️: another page of the list's buttons
        token = callback_data.value.rpartition(".")[2]
        data = lists.get(any_message_of(callback).chat.id, "acc")
        if token != data.get("token"):
            await callback.answer(STALE_LIST, show_alert=True)
            return
        await callback.answer()
        await message_of(callback).edit_reply_markup(reply_markup=_cards_kb(data["labels"], token, page, data["tail"]))
        return
    account = await _account_at(any_message_of(callback).chat.id, pool, personal, callback_data.value)
    if account is None:
        await callback.answer(STALE_LIST, show_alert=True)
        return
    await callback.answer()
    text, markup = _card(pool, personal, account, callback_data.value)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)  # in the list's place


@router.callback_query(ChoiceCB.filter(F.scope == "acc_act"))
async def account_action(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool,
                         personal):
    """A card's button, in the card's place: 🔑 (and its 🔄, its ⬅️), 🎂, 🗑 asks first, ⬅️ the list."""
    action, key = callback_data.value.split(".", 1)
    account = await _account_at(any_message_of(callback).chat.id, pool, personal, key)
    if account is None or (action == "rm" and not account.personal) or (action == "age" and (
            account.personal or account.path not in pool.storage.jsessions_paths)):
        await callback.answer(STALE_LIST, show_alert=True)
        return
    await callback.answer()
    if action == "rm":
        await _confirm_removal(message_of(callback), state, account, key)
        return
    if action == "resume":
        if not account.personal:
            await asyncio.to_thread(paused_workers.resume, pool.storage.home, os.path.basename(account.path))
            # back after its pause: writes slowly at first
            await asyncio.to_thread(account_limits.restart, profile_done.worker_key(pool.storage, account.path))
        text, markup = _card(pool, personal, account, key)
        await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
        return
    if action == "list":  # on the page the account is on: where it was opened from
        data = lists.get(any_message_of(callback).chat.id, "acc")
        page = int(key.split(".")[0]) // PAGE_SIZE
        await message_of(callback).edit_text(data["text"], parse_mode="HTML",
                                             reply_markup=_cards_kb(data["labels"], data["token"], page, data["tail"]))
        return
    if action == "age":
        await message_of(callback).edit_text(f"⏳ {account.label}: пишу другому воркеру, чтобы узнать "
                                             "возраст у Telegram…", reply_markup=None)
        text, markup = await _age(pool, account, key)
        await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
        return
    text, markup = _card(pool, personal, account, key) if action == "card" else await _codes(pool, account, key)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)  # 🔄 with nothing new: SafeEdit


async def _confirm_removal(message: Message, state: FSMContext, account, key: str):
    # the button carries the card's key; prm_confirm, this account: it removes this account only
    await state.update_data(prm_confirm=account.path)
    await message.edit_text(  # in the card's place: ✖️ brings it back
        f"{head(DELETE)} личный аккаунт {html.escape(account.label)}?\n\n"
        f"Бот завершит авторизацию из этого файла и удалит его: <code>{html.escape(account.path)}</code>. "
        "Вход на телефоне не затрагивается; но если файл получен из tdata Telegram Desktop, "
        "тот Desktop тоже выйдет из аккаунта.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[  # on one row, as every confirmation
            *choice_kb("prm_ok", [("🗑 Да, удалить", key)]).inline_keyboard[0],
            *choice_kb("acc_act", [("✖️ Отмена", f"card.{key}")]).inline_keyboard[0]]]),
    )


def _removal_blocked(pool: WorkerPool, path: str) -> str | None:
    """Why the personal account can't be removed now, or None."""
    if pool.scraped(path):
        return "⛔ На этом аккаунте идёт парсинг — уберите его после окончания."
    if pool.busy(path):
        return PERSONAL_BUSY
    if scraped_files.unfinished_scrape(path):
        return "⛔ На этом аккаунте есть незавершённый парсинг — продолжить его можно только на нём."
    return None


@router.callback_query(ChoiceCB.filter(F.scope == "prm_ok"))
async def personal_remove(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext,
                          pool: WorkerPool, personal):
    data = await state.get_data()
    account = await _account_at(any_message_of(callback).chat.id, pool, personal, callback_data.value)
    if account is None or not account.personal or account.path != data.get("prm_confirm"):
        await callback.answer(STALE_LIST, show_alert=True)
        return
    if await confirm_late(callback, DELETE):
        return
    if reason := _removal_blocked(pool, account.path):  # over the confirmation, which stays to tap again
        await callback.answer(reason, show_alert=True)
        return
    await callback.answer()

    await state.clear()
    logged_out = await sign_in.remove_personal(personal, account)
    label = html.escape(account.label)
    await message_of(callback).edit_text(
        f"✅ Личный аккаунт {label} удалён: сессия бота завершена, файл стёрт." if logged_out else
        f"⚠️ Файл личного аккаунта {label} удалён, но завершить сессию бота не удалось — "
        "завершите её вручную: Telegram → Настройки → Устройства.", parse_mode="HTML",
        reply_markup=back_kb(ACCOUNT_LIST, lists.get(any_message_of(callback).chat.id, "acc").get("project", 0),
                             fresh=False),
    )
