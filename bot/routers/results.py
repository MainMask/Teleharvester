"""📈 Итоги (a project's card's screen, its view): what the project's mailings brought (modules/outreach.py) — the
economy against 💸 Расходы, the best sources and hours —, and its 🧪 Гипотезы (bot/routers/hypotheses.py).
💰 Отметить оплату: a payment of someone mailed who never answered (paid by a link); 🚪 Вступления: the joins by the
mailing texts' invite links, asked by the main account (bot/services/joins.py); 💳 Сверить Toolsy (with its key in
.env): the payments taken by Toolsy bots, at once (bot/services/toolsy_sync.py, hourly by itself); 🔗 Проекты Toolsy:
whose payments are the project's; 📄 Отчёт файлом: the whole, for a person or an AI to read."""
import asyncio
import html
import os
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import ResultsCB
from bot.keyboards.common import button, cancel_kb
from bot.keyboards.menu import nav_button, screen_kb
from bot.routers._common import PERSONAL_BUSY, back_answer, require_text, start_form
from bot.routers.hypotheses import noted
from bot.routers.replies import ask_amount
from bot.services import joins, screens, toolsy_sync
from bot.services.screens import head
from bot.services.delegation import WorkerPool, borrow
from bot.services.workspaces import Workspace, Workspaces
from bot.states import Costs, Payment
from modules import costs, outreach, projects, toolsy
from modules.scraper_creds import scrape_accounts
from modules.registry import RESULTS, menu_path

router = Router()

PAY, JOINS, TOOLSY = "💰 Отметить оплату", "🚪 Вступления", "💳 Сверить Toolsy"  # the screen's buttons
COSTS = "💸 Расходы"
REPORT = "📄 Отчёт файлом"
COST_ASK = (f"{head(COSTS)} — сколько потрачено на проект и на что, одним сообщением: <code>3000 20 аккаунтов</code>, "
            "<code>1500 прокси на месяц</code>, в рублях:\n\n" + screens.fold(
            "Минус — исправление: <code>-3000 ошибка</code>. CPM, CPL, CAC и ROI считаются по всем расходам против "
            "отправок, лидов и оплат."))
PERIODS = ((7, "7 дн"), (30, "30 дн"), (0, "Всё время"))  # the numbers' period: the sends and the costs since
JOINS_TIMEOUT = 120  # the main account's requests for every link: a dead proxy must not hang the button
NO_KEY = "Нет TOOLSY_API_KEY в .env."


def _view(home: str, project: int, days: int = 0):
    """The screen's text and buttons; reads the logs, so off the event loop. `days`: the numbers of the sends of the
    last so many days and what they brought against the costs entered in them (0: all the time); the best sources and
    hours are of all the time, as the mailing ranks by them."""
    numbers, now = outreach.stats(home), datetime.now()
    since = now - timedelta(days=days) if days else None
    total = outreach.overall(numbers, now, since)
    eco, _ = outreach.project_economy(home, numbers, now, since, total)
    # the sends stats read already: the logs not read again
    sends = [s for group in numbers.values() for s in group["sends"]]
    scores, _, by = outreach.source_scores(home, sends=sends)
    best = outreach.sources_line(scores, by)
    hours, _, _ = outreach.hour_scores(home, sends=sends)  # by the same measure as the sources
    best_hours = outreach.sources_line({f"{hour:02d}:00": value for hour, value in hours.items()}, by)
    money_line = outreach.economy_line(eco) if eco else f"💸 Spend не внесён — «{COSTS}»: тогда видны CPL, CAC и ROI."
    if best:  # the mailing takes these sources' people first (bot/routers/mailing.pick_recipients)
        money_line += (f"\n🏆 Лучшие источники (в скобках — отправок): "
                       f"{html.escape(best)} — рассылка пишет их людям первыми; их стоит дособрать.")
    if best_hours:  # ✈️ Автопилот runs at these more often (bot/services/autopilot_daily._plan)
        money_line += f"\n⏰ Лучшие часы отправки: {best_hours} — автопилот чаще запускается в них."
    if premium := outreach.premium_line(numbers, now, since):  # the mailing writes to the Premium people first
        money_line += f"\n{html.escape(premium)} (рассылка пишет Premium первыми)"
    what = f"За {days} дн. (отправки и расходы с {since:%d.%m})" if since else "Все рассылки"
    if total["sent"]:
        sent = f"{what}: {html.escape(outreach.with_flags(outreach.summary(total), total))}"
    else:
        sent = f"{what}: отправок нет." if since else "Отправок пока нет — цифры появятся после первой рассылки."
    # the period's runs' restrictions against the period's sends, not all the time's
    runs = outreach.period_runs(outreach.load(home)["runs"], sends, since)
    if blocked := outreach.blocked_line(runs, total["sent"]):
        sent += f"\n{blocked}"
    header = f"{screens.title_line(RESULTS, screens.project_name(project))}\n\n{sent}\n{money_line}"
    # every abbreviation the numbers show, named (folded, with what the buttons do); the formulas in the 📄 report
    legend = f"<i>{html.escape(outreach.legend(header))}; формулы — в {REPORT}.</i>" if total["sent"] else ""
    synced = toolsy_sync.last(home)
    hints = [("📅", "период: отправки за 7 или 30 дней и что они принесли против расходов, внесённых за те же дни"),
             (PAY, "оплата того, кому писали, но кто не ответил (оплатил по ссылке)"),
             (JOINS, "кто вступил по ссылке t.me/+… из текста рассылки — спросит личный аккаунт, админ этого чата"),
             *([(TOOLSY, f"оплаты Toolsy сейчас (сами — раз в час{f', последний раз {synced}' if synced else ''}): "
                         f"засчитываются последней отправке человеку, если поступили в течение "
                         f"{outreach.ATTRIBUTION_DAYS} дней после неё, и заменяют ручную отметку"),
                (toolsy_sync.PROJECTS, "чьи оплаты Toolsy считать оплатами этого проекта")] if toolsy.key() else []),
             (COSTS, "расход на проект: сумма и на что — даёт CPL, CAC, ROI"),
             (REPORT, "все гипотезы с диалогами за выбранный период — для разбора, в том числе с AI")]
    text = screens.screen_text(RESULTS, header, own=hints, notes=[legend])

    def act(label: str, action: str, value: str = ""):
        return button(label, ResultsCB(action=action, value=value, project=project))

    own = [[act(f"{'✅' if span == days else '📅'} {label}", "period", str(span)) for span, label in PERIODS],
           [act(PAY, "pay"), act(JOINS, "joins")],
           *([[act(TOOLSY, "toolsy"), act(toolsy_sync.PROJECTS, "tp")]] if toolsy.key() else []),
           [act(COSTS, "cost"), act(REPORT, "report", str(days))]]  # the report of the period shown
    return text, screen_kb(RESULTS, project, own=own)


# the period 📅 picked, by (chat, project): 🔄 and the screen after 💸 / 🚪 / 💳 keep it (in memory: all the time after
# a restart)
_PERIOD: dict[tuple[int, int], int] = {}


async def _show(message: Message, edit: bool, pool: WorkerPool, project: int, note: str = "", days: int | None = None):
    """The screen; `days`: the period picked (📅), kept for the chat's next showing; None: the one picked before."""
    key = (message.chat.id, project)
    if days is None:
        days = _PERIOD.get(key, 0)
    _PERIOD[key] = days
    try:
        text, markup = await asyncio.to_thread(_view, pool.storage.home, project, days)
    except ValueError as err:  # edited by hand: said, never rewritten (its hypotheses would be lost)
        text = (f"{screens.title_line(RESULTS, screens.project_name(project))}\n\n⚠️ {outreach.STATE_NAME} не "
                f"читается ({html.escape(str(err))}) — исправьте или удалите его.")
        markup = screen_kb(RESULTS, project)
    await screens.send(message, edit)(noted(note, text), parse_mode="HTML", reply_markup=markup)


@screens.view(RESULTS)
async def results_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace,
                         **_):
    await _show(message, edit, pool, workspace.project_id)


@router.callback_query(ResultsCB.filter(F.action == "period"))
async def period(callback: CallbackQuery, callback_data: ResultsCB, pool: WorkerPool, workspace: Workspace):
    """📅: the numbers of the last 7 or 30 days, or of all the time (value: the days, 0)."""
    await callback.answer()
    await _show(callback.message, True, pool, workspace.project_id, days=int(callback_data.value or 0))


def _earlier(home: str) -> int:
    """How many people the mailing wrote to before the project's first outreach run: not in the logs."""
    first = min((run["started"] for run in outreach.load(home)["runs"]), default=None)
    return projects.mailed(home, first)


def _report(home: str, name: str, workers: dict[str, str], days: int) -> bytes:
    """The report of all the time, or of the last `days` (the screen's 📅): the sends of them, the costs in them."""
    now = datetime.now()
    since = now - timedelta(days=days) if days else None
    return outreach.report_md(home, name, 0 if days else _earlier(home), workers, now, since).encode("utf-8")


@router.callback_query(ResultsCB.filter(F.action == "report"))
async def report(callback: CallbackQuery, callback_data: ResultsCB, pool: WorkerPool, workspace: Workspace):
    """📄: the report of the period on the screen (value: its days, 0 — all the time) as a document under the screen
    (it stays, as 📦 Скачать базу's)."""
    await callback.answer()
    days = int(callback_data.value or 0)
    name = screens.project_name(workspace.project_id) or str(workspace.project_id)
    # the workers named on the event loop: a thread reading the pool while a worker is added would fail
    workers = {os.path.basename(path): f"@{username}" for path, username in pool.storage.usernames.items()
               if username}
    try:
        data = await asyncio.to_thread(_report, pool.storage.home, name, workers, days)
    except ValueError as err:  # a file of the project's edited by hand: said, not a tap that does nothing
        await back_answer(callback.message, f"⚠️ Отчёт не собран: {projects.MAILING_STATS} или "
                                            f"{outreach.STATE_NAME} не читается ({err}).",
                          RESULTS, workspace.project_id)
        return
    period = f" за {days} дн." if days else ""
    await callback.message.answer_document(
        BufferedInputFile(data, filename=f"{name}_outreach_{datetime.now():%Y-%m-%d}{f'_{days}d' if days else ''}.md"),
        caption=f"📄 Отчёт по гипотезам проекта «{name}»{period}: таблица, тексты, цифры по воркерам, ответы людей.")


@router.callback_query(ResultsCB.filter(F.action == "cost"))
async def cost_ask(callback: CallbackQuery, state: FSMContext):
    """💸 Расходы: an expense, typed (modules/costs.py)."""
    await start_form(callback, state, Costs.entry, COST_ASK)


@router.message(Costs.entry)
async def cost_add(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    text = await require_text(message)
    if text is None:
        return
    entry = costs.parse(text)
    if entry is None:
        await message.answer("Нужна сумма в рублях числом в начале, например «3000 20 аккаунтов». Пришлите ещё раз:",
                             reply_markup=cancel_kb(Costs.entry))
        return
    await state.clear()
    try:
        await asyncio.to_thread(costs.add, pool.storage.home, *entry)
    except OSError as err:
        await _show(message, False, pool, workspace.project_id, f"⚠️ Не записано: {err}")
        return
    amount, note = entry
    await _show(message, False, pool, workspace.project_id,
                f"💸 Записано: {outreach.money(amount)}{f' — {note}' if note else ''}.")


@router.callback_query(ResultsCB.filter(F.action == "pay"))
async def pay_ask(callback: CallbackQuery, state: FSMContext):
    """💰 Отметить оплату: whose, typed; then the amount, as 💰 Оплата's (replies.ask_amount)."""
    await start_form(callback, state, Payment.who,
                     f"{head(PAY)} — пришлите @username или ID того, кто оплатил (из получателей рассылки):")


@router.message(Payment.who)
async def pay_who(message: Message, state: FSMContext, pool: WorkerPool):
    who = await require_text(message)
    if who is None:
        return
    found = await asyncio.to_thread(outreach.find_mailed, pool.storage.home, who)
    if found is None:
        await message.answer(f"Среди отправок рассылки нет «{html.escape(who)}». Пришлите @username или ID ещё раз:",
                             reply_markup=cancel_kb(Payment.who))
        return
    await ask_amount(message.answer, state, *found, who=who, origin=RESULTS)


@router.callback_query(ResultsCB.filter(F.action == "joins"))
async def joins_update(callback: CallbackQuery, pool: WorkerPool, personal, workspace: Workspace):
    """🚪 Вступления: the main account asks who joined by the runs' invite links; the screen anew under what it
    found."""
    project, home = workspace.project_id, pool.storage.home
    links = await asyncio.to_thread(outreach.run_links, home)
    account = next((a for a in scrape_accounts(None, personal) if a.personal), None)
    if not links or account is None:
        await callback.answer("В текстах рассылок нет пригласительных ссылок t.me/+…" if not links else
                              f"Нет личного аккаунта: добавьте его — {menu_path('personal')}.", show_alert=True)
        return
    if pool.busy(account.path) or pool.scraped(account.path):
        await callback.answer(PERSONAL_BUSY, show_alert=True)
        return
    await callback.answer("🚪 Собираю вступления…")
    try:
        lines = await borrow(pool, account.client, account.path, lambda: joins.gather(account.client, home, links),
                             JOINS_TIMEOUT)
    except (Exception, SystemExit, asyncio.CancelledError) as err:  # SystemExit: a logged-out session
        if isinstance(err, asyncio.CancelledError) and asyncio.current_task().cancelling():
            raise  # the bot is stopping
        reason = "соединение прервано" if isinstance(err, asyncio.CancelledError) else str(err)
        lines = [f"⚠️ не собрано: {reason or 'Telegram не ответил вовремя'}"]
    await _show(callback.message, True, pool, project, "🚪 Вступления:\n" + "\n".join(lines))


@router.callback_query(ResultsCB.filter(F.action == "toolsy"))
async def toolsy_update(callback: CallbackQuery, pool: WorkerPool, workspace: Workspace, workspaces: Workspaces,
                        admins):
    """💳 Сверить Toolsy: every project's payments synced now, as hourly (a person two would take goes to one); this
    one's under its screen anew, the others' told an admin, as the hourly sync's."""
    if not toolsy.key():
        await callback.answer(NO_KEY, show_alert=True)
        return
    await callback.answer("💳 Сверяю оплаты…")
    home = pool.storage.home
    try:
        results = await toolsy_sync.sync([w.pool.storage.home for w in workspaces.all()])
    except Exception as err:  # Toolsy down, a wrong key: said, the screen as it was
        await _show(callback.message, True, pool, workspace.project_id,
                    f"⚠️ Оплаты из Toolsy не получены: {str(err) or type(err).__name__}")
        return
    await _show(callback.message, True, pool, workspace.project_id,
                toolsy_sync.summary(*results[home]) if home in results else f"⚠️ {toolsy_sync.last(home)}")
    await toolsy_sync.notify(callback.bot, admins, workspaces, results, skip=home)


def _projects_view(seen: list[dict], chosen: list[str], project: int) -> tuple[str, InlineKeyboardMarkup]:
    """🔗 Проекты Toolsy: the account's, ✅ the project's, each a button choosing it or no longer."""
    def label(item: dict) -> str:
        return (f"{'✅' if item['id'] in chosen else '⬜'} {item['name'] or item['id']}"
                + (f" (@{item['bot']})" if item["bot"] else ""))

    rows = [[button(label(item), ResultsCB(action="tp", value=item["id"], project=project))] for item in seen]
    rows.append([nav_button("⬅️ Назад", RESULTS, project)])
    if chosen:
        state = ""
    elif len(seen) == 1:
        state = " Ничего не отмечено — берётся единственный проект Toolsy."
    else:
        state = " Ничего не отмечено — оплаты этого проекта не сверяются."
    text = (f"{head(toolsy_sync.PROJECTS)}: оплаты в отмеченных засчитываются рассылкам этого проекта (нажатие — "
            f"отметить или снять).{state}" if seen else
            f"{head(toolsy_sync.PROJECTS)}: ключ не видит ни одного проекта.")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(ResultsCB.filter(F.action == "tp"))
async def toolsy_projects(callback: CallbackQuery, callback_data: ResultsCB, pool: WorkerPool,
                          workspace: Workspace):
    """🔗 Проекты Toolsy: the account's projects, asked anew; a tap on one (value: its id) chooses it or no longer."""
    if not toolsy.key():
        await callback.answer(NO_KEY, show_alert=True)
        return
    await callback.answer()
    home = pool.storage.home
    chosen = (await asyncio.to_thread(toolsy.toggle, home, callback_data.value) if callback_data.value
              else toolsy.chosen(home))
    try:
        seen = await toolsy.fetch_projects(toolsy.key())
    except Exception as err:  # Toolsy down, a wrong key
        why = html.escape(str(err) or type(err).__name__)
        await back_answer(callback.message, f"⚠️ Проекты Toolsy не получены: {why}", RESULTS, workspace.project_id,
                          parse_mode="HTML")
        return
    text, markup = _projects_view(seen, chosen, workspace.project_id)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
