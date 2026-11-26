"""🌐 Прокси: the project's proxies for its accounts, and the optional ones for its permanently restricted
workers."""
import html
import logging
import os

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB, MenuAction, MenuCB
from bot.keyboards.common import cancel_kb, choice_kb
from bot.keyboards.menu import back_kb
from bot.routers._common import ask_again, back_answer, busy_step, busy_tap, download, start_form
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.screens import fold, head
from bot.states import SetProxy
from functions.spamblock import rehome, rehome_report, set_restricted_proxies
from modules import projects, proxy_geo, restricted_workers, tdata_import
from modules.registry import PROXIES, menu_path, title
from modules.types.proxy import ACCOUNTS_PER_PROXY, overlap, parse_proxies

router = Router()
log = logging.getLogger(__name__)

MAX_PROXY_FILE_SIZE = 256 * 1024       # a proxy list is tiny; reject anything clearly wrong

SPARE_PROMPT = (
    "Ещё, по желанию: отдельные прокси для <b>бессрочно ограниченных</b> воркеров — они освободят места на "
    "основных и продолжат отвечать на входящие. Хватит одного-двух: пришлите их так же или нажмите «⏭ Пропустить»."
)

PROXY_PROMPT = (
    f"{head(title('proxy'))} — пришлите список прокси <b>.txt файлом</b> или текстом, по одному на строку:\n"
    "<code>scheme://user:pass@ip:port</code> (socks5/socks4/http)."
)
PROXY_HOW = fold(f"Они распределятся по воркерам проекта: один прокси на {ACCOUNTS_PER_PROXY} воркеров. Новые воркеры "
                 "проекта тоже получат прокси из этого списка.")


def proxy_state(storage) -> str:
    """🌐 Прокси' first line: the project's lists and how many of its accounts have a proxy."""
    with_proxy = sum(1 for js in storage.jsessions_paths.values() if js.account.proxy)
    accounts = f"с прокси {with_proxy} из {len(storage.jsessions_paths)} воркеров"
    try:
        pool = tdata_import.load_proxies(projects.proxies_path(storage.home))
        spare = tdata_import.load_proxies(projects.restricted_proxies_path(storage.home))
    except ValueError:  # edited by hand
        return f"Сейчас: ⚠️ список прокси испорчен — пришлите новый · {accounts}."
    lists = f"в списке {len(pool)} прокси" if pool else "списка прокси нет"
    if pool and (countries := proxy_geo.summary(storage.home, pool)):
        lists += f" (по странам: {countries})"
    if spare:
        lists += f" (+{len(spare)} для ограниченных)"
    return f"Сейчас: {lists} · {accounts}."


POLLING = "⛔ Идёт проверка автоответа. Повторите через минуту."


async def proxies_busy(message, pool, manager) -> bool:
    """A list sent while a proxy change would rebuild clients in use (a job, the autoreply poll): told, the step
    stays (the list is sent again), True."""
    if manager.active:  # a job may have started since the prompt
        await busy_step(message, manager, PROXIES, "пришлите список ещё раз")
        return True
    if pool.polling is not None:  # its old client is connected through the old proxy until the poll ends
        await back_answer(message, POLLING, PROXIES, manager.project_id)
        return True
    return False


async def proxies_busy_tap(callback, pool, manager) -> bool:
    """proxies_busy for a button: in a pop-up over it (busy_tap), which stays to be tapped again; True."""
    if await busy_tap(callback, manager):
        return True
    if pool.polling is not None:
        await callback.answer(POLLING, show_alert=True)
        return True
    return False


def in_use(pool) -> set:
    """The project's accounts in use outside the job slot (a scrape, 🔑 Код входа, the autoreply poll): their clients
    must not change under them."""
    return {path for path in pool.storage.jsessions_paths if pool.busy(path) or pool.scraped(path)}


async def rebalance_now(pool, before=None) -> str:
    """The project's accounts onto proxies of their numbers' countries (modules/proxy_geo.rebalance), but the ones
    in use: after a proxy list, after accounts are added. The report, "" without a proxy list; a failure is told in
    it, not raised — the accounts were added all the same."""
    try:
        return await proxy_geo.rebalance(pool.storage, lambda: in_use(pool), before=before)
    except Exception as err:  # a file not written (set_proxy), …
        log.exception("rebalance by country")
        return f"⚠️ Пересадка по странам не удалась: {str(err) or type(err).__name__}"


async def rehome_now(message, pool) -> str | None:
    """Move the restricted workers onto their proxies and the others off the pool back into it now
    (functions.spamblock.rehome), but the ones in use (in_use): the next status check offers them; then the pool's
    accounts onto their countries' proxies (rebalance_now: the ones back took any place free). The report, or None
    once a bad proxy list is told."""
    try:
        report = rehome_report(rehome(pool.storage, busy=in_use(pool)))
    except ValueError as err:  # a list edited by hand
        await message.answer(f"⚠️ Пересадка невозможна: {err}. Исправьте: {menu_path('proxy')}.")
        return None
    # the countries not known yet are checked first, which may take minutes: said, not waited in silence
    if geo := await rebalance_now(pool, lambda count: message.answer(
            f"🌍 Проверяю страны прокси ({count}) перед пересадкой… до ~{proxy_geo.wait_minutes(count)} мин.")):
        report += f"\n{geo}"
    return report


@router.callback_query(MenuCB.filter(F.action == MenuAction.PROXY))
async def proxy_start(callback: CallbackQuery, state: FSMContext, pool: WorkerPool, manager: JobManager):
    if await busy_tap(callback, manager):
        return
    # no worker needed: a project's list goes to its accounts added later too (proxy_state)
    await start_form(callback, state, SetProxy.input, f"{PROXY_PROMPT}\n\n{proxy_state(pool.storage)}\n\n{PROXY_HOW}")


async def _proxy_list(message: Message):
    """The proxies a message holds (a .txt or text) and its raw text; None once the problem is told."""
    if message.document is not None:
        if (message.document.file_size or 0) > MAX_PROXY_FILE_SIZE:
            await ask_again(message, "Файл слишком большой для списка прокси. Пришлите .txt поменьше:")
            return None
        if (data := await download(message, message.document)) is None:
            return None
        raw = data.decode("utf-8-sig", "replace")
    else:
        raw = message.text or ""

    try:
        proxies = parse_proxies(raw)
    except ValueError as err:
        await ask_again(message, f"Не удалось разобрать прокси: {err}. Исправьте и пришлите ещё раз:")
        return None

    if not proxies:
        await ask_again(message, "Пустой список. Пришлите ещё раз:")
        return None
    return proxies, raw


@router.message(SetProxy.input)
async def proxy_apply(message: Message, state: FSMContext, pool: WorkerPool, manager: JobManager):
    if (got := await _proxy_list(message)) is None:
        return
    proxies, raw = got
    try:  # the restricted workers' own proxies, set before: they stay off this list (see SPARE_PROMPT)
        spare = tdata_import.load_proxies(projects.restricted_proxies_path(pool.storage.home))
    except ValueError as err:  # edited badly: that list first (its step), or the pool's could fall short
        await state.set_state(SetProxy.spare)
        await message.answer(
            f"⚠️ Список прокси для ограниченных испорчен ({err}). Сначала пришлите его заново или нажмите "
            f"«↩️ Не отделять», затем снова «{title('proxy')}» с основным списком.",
            reply_markup=cancel_kb(SetProxy.spare, choice_kb("proxy_spare", [("↩️ Не отделять", "clear")])))
        return
    if overlap(proxies, spare):
        await ask_again(message, "⚠️ В списке есть прокси для бессрочно ограниченных. Уберите их и пришлите "
                                 f"список ещё раз — или сначала отключите отделение: «{title('proxy')}» без них, затем "
                                 "«↩️ Не отделять».")
        return
    if await proxies_busy(message, pool, manager):
        return

    try:
        summary = pool.storage.apply_proxies(proxies, spare, set(restricted_workers.load()))
    except ValueError as err:
        await ask_again(message, f"⚠️ {err}. Пришлите больше прокси:")
        return

    tdata_import.save_proxies(raw, projects.proxies_path(pool.storage.home))

    await state.set_state(SetProxy.spare)
    progress = await message.answer("🌍 Узнаю страны прокси и пересаживаю воркеров по странам…")
    geo = await rebalance_now(pool)  # before any of them connects: Telegram sees their final IPs only

    text = (
        f"✅ Прокси применены, воркеров: <b>{summary['accounts']}</b> "
        f"(использовано прокси: {summary['proxies_used']})."
    )
    if geo:
        text += f"\n{html.escape(geo)}"
    if summary["restricted"]:
        text += f"\nБессрочно ограниченных на своих прокси: {summary['restricted']}."
    if summary["string_sessions_skipped"]:
        text += f"\n⚠️ Пропущено воркеров из .session (у них не хранится прокси): {summary['string_sessions_skipped']}."

    # the result in the progress line's place, the optional next step below it: its ⏭ / ↩️ / ✖️ answer in the
    # question's place, the result stays; ↩️ for a list there, readable or not: a broken one can be dropped too
    await progress.edit_text(text, parse_mode="HTML")
    aside = os.path.exists(projects.restricted_proxies_path(pool.storage.home))
    buttons = [("⏭ Пропустить", "skip")] + ([("↩️ Не отделять", "clear")] if aside else [])
    now = f" Сейчас задано: {len(spare)}." if spare else ""
    await message.answer(f"{SPARE_PROMPT}{now}", parse_mode="HTML",
                         reply_markup=cancel_kb(SetProxy.spare, choice_kb("proxy_spare", buttons)))


@router.callback_query(SetProxy.spare, ChoiceCB.filter(F.scope == "proxy_spare"))
async def proxy_spare_choice(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext,
                             pool: WorkerPool, manager: JobManager):
    if callback_data.value == "skip":
        await callback.answer()
        await state.clear()
        await callback.message.edit_text("✅ Прокси для ограниченных — без изменений.",  # in the question's place
                                         reply_markup=back_kb(PROXIES, manager.project_id, fresh=False))
        return

    # ↩️ Не отделять: the list goes, the ones on it back into the pool
    if await proxies_busy_tap(callback, pool, manager):
        return
    await callback.answer()
    set_restricted_proxies(pool.storage, None)
    await state.clear()
    report = await rehome_now(callback.message, pool)
    await callback.message.edit_text("🗑 Ограниченные больше не отделяются." + (f"\n{report}" if report else ""),
                                     reply_markup=back_kb(PROXIES, manager.project_id, fresh=False))


@router.message(SetProxy.spare)
async def proxy_spare_apply(message: Message, state: FSMContext, pool: WorkerPool, manager: JobManager):
    if (got := await _proxy_list(message)) is None:
        return
    spare, raw = got
    try:
        main = tdata_import.load_proxies(projects.proxies_path(pool.storage.home))
    except ValueError as err:
        await state.clear()  # the main list first: this step can't go on
        await back_answer(message, f"⚠️ Основной список прокси испорчен ({err}): пришлите его заново — "
                                   f"«{title('proxy')}».", PROXIES, manager.project_id)
        return
    if overlap(spare, main):
        await ask_again(message, "⚠️ Эти прокси уже в основном списке: для ограниченных нужны другие. Пришлите их:")
        return
    if await proxies_busy(message, pool, manager):
        return
    set_restricted_proxies(pool.storage, raw)
    await state.clear()
    report = await rehome_now(message, pool)
    await message.answer("✅ Прокси для ограниченных сохранены." + (f"\n{report}" if report else ""),
                         reply_markup=back_kb(PROXIES, manager.project_id))
