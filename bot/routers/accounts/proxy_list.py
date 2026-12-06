"""🌐 Прокси' screen: the project's proxies as last checked — each one's country, state, term and accounts; the
countries' accounts against their proxies —, each one's card; 📶 (every one checked now: bot/services/proxy_daily.py)
and 📅 Срок (their terms typed in). Its 📤 upload of the list: proxies.py."""
import datetime
import html
import math
import secrets
from collections import Counter, defaultdict

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import ChoiceCB, MenuAction, MenuCB
from bot.keyboards.common import PAGE_SIZE, button, page_of, paged_kb
from bot.keyboards.menu import back_kb, screen_kb
from bot.routers._common import MAX_MESSAGE, any_message_of, ask_again, fit_lines, message_of, start_form
from bot.routers.accounts.proxies import rebalance_now
from bot.services import lists, proxy_daily, screens
from bot.services.delegation import WorkerPool
from bot.services.screens import head
from bot.services.workspaces import Workspace
from bot.states import SetProxy
from modules import phone_countries, projects, proxy6, proxy_geo, proxy_status, restricted_workers
from modules.registry import PROXIES, title
from modules.types.proxy import ACCOUNTS_PER_PROXY

router = Router()

# the proxies' own buttons (screens.screen_text's `own`), one per proxy
PROXY_BUTTON = ("Прокси", "карточка прокси: страна, провайдер и IP выхода, статус, срок, его воркеры")
STALE = f"Список прокси устарел — откройте «{PROXIES}» заново."
STATES = {proxy_status.OK: "✅ Telegram доступен", proxy_status.NO_TG: "⚠️ прокси отвечает, но Telegram недоступен",
          proxy_status.DEAD: "❌ не отвечает", None: "❔ ещё не проверялся"}
TERM_PROMPT = (
    f"{head(title('proxyterm'))} — до какого дня оплачены прокси. Пришлите:\n"
    "• число дней или дату — <code>30</code>, <code>15.12.2026</code> — для всех прокси, кроме прокси с proxy6.net;\n"
    "• или по строке на прокси: <code>1.2.3.4:1080 15.12.2026</code>."
)


def _when(at: str | None) -> str:
    """A check's time as "16.11 14:20"."""
    try:
        return datetime.datetime.fromisoformat(at or "").strftime("%d.%m %H:%M")
    except (TypeError, ValueError):
        return ""


def _number_country(js) -> str | None:
    return phone_countries.country_of(js.account.account.phone_number)


def _on(storage) -> dict:
    """{proxy.key(): [paths]}: the project's accounts on each proxy."""
    found = defaultdict(list)
    for path, js in storage.jsessions_paths.items():
        if js.account.proxy is not None:
            found[js.account.proxy.key()].append(path)
    return found


class _Known:
    """The project's proxies' checks, terms and countries, each file read once: a screen asks them of every proxy."""

    def __init__(self, home: str):
        self.home = home
        self.states, self.terms = proxy_status.statuses(home), proxy_status.expiry(home)
        self.countries = proxy_geo.known_countries(home) if home else {}

    def status(self, proxy) -> dict:
        return proxy_status.status(self.home, proxy, self.states)

    def until(self, proxy):
        return proxy_status.until(self.home, proxy, self.terms)[0]

    def country(self, proxy) -> str | None:
        return proxy_geo.cached(self.home, proxy, self.countries)


def _line(known: _Known, proxy, on: int, spare: bool, today: datetime.date) -> str:
    """A proxy in the list: "🇷🇺 ✅ socks5 1.2.3.4:1080 · 85 мс · ⏳ 12 дн. · 👥 2/5"."""
    state = known.status(proxy)
    parts = [f"{phone_countries.flag(known.country(proxy))} {proxy_status.ICONS[state.get('state')]} "
             f"{proxy.proxy_type} {html.escape(proxy.ip)}:{proxy.port}"]
    if state.get("ping") is not None:
        parts.append(f"{state['ping']} мс")
    if term := proxy_status.term(known.until(proxy), today):
        parts.append(term)
    parts.append(f"👥 {on}" + ("" if spare else f"/{ACCOUNTS_PER_PROXY}"))
    if spare:
        parts.append("🔒 для ограниченных")
    return " · ".join(parts)


def _summary(storage, pool: list, spare: list, today: datetime.date, known: _Known | None = None) -> list[str]:
    """The screen's lines over the list: the proxies' states, the countries' accounts against their proxies, the
    accounts not on their country's, the proxies sharing an exit IP, the ones ending, the last check."""
    home, every = storage.home, pool + spare
    known = known or _Known(home)
    states = Counter(known.status(proxy).get("state") for proxy in every)
    with_proxy = sum(1 for js in storage.jsessions_paths.values() if js.account.proxy)
    lines = [f"Прокси: <b>{len(pool)}</b>" + (f" (+{len(spare)} для ограниченных)" if spare else "") + " · "
             + " · ".join(f"{icon} {states[state]}" for state, icon in proxy_status.ICONS.items() if states[state])
             + f" · с прокси {with_proxy} из {len(storage.jsessions_paths)} воркеров"]

    # the pool's countries: the accounts on it (the restricted ones have their own) against its proxies
    aside = restricted_workers.load() if spare else set()
    need = Counter(code for path, js in storage.jsessions_paths.items()
                   if path not in aside and (code := _number_country(js)))
    # the live ones count (a dead one carries no account), the dead ones told beside them
    dead = proxy_status.dead(home, pool)
    have = Counter(known.country(proxy) for proxy in pool if proxy.key() not in dead)
    gone = Counter(known.country(proxy) for proxy in pool if proxy.key() in dead)
    for code in sorted({c for c in (*need, *have, *gone) if c is not None},
                       key=lambda code: (-need[code], -have[code], code)):
        line = f"{phone_countries.label(code)}: прокси {have[code]}" + (f" (+❌ {gone[code]})" if gone[code] else "") \
            + f" · воркеров {need[code]}"
        if (short := math.ceil(need[code] / ACCOUNTS_PER_PROXY) - have[code]) > 0:
            line += f" → не хватает {short} прокси {phone_countries.flag(code)}"
        lines.append(line)
    if have[None] or gone[None]:
        lines.append(f"❔ Страна не известна: прокси {have[None]}" + (f" (+❌ {gone[None]})" if gone[None] else ""))

    # the ones rebalance moves only (proxy_geo.moves_by_country): on the pool, not the restricted kept aside
    keys = {proxy.key() for proxy in pool}
    apart = sum(1 for path, js in storage.jsessions_paths.items() if path not in aside and js.account.proxy is not None
                and js.account.proxy.key() in keys and (number := _number_country(js))
                and (exit_ := known.country(js.account.proxy)) and number != exit_)
    if apart:
        lines.append(f"⚠️ Не на прокси своей страны воркеров: {apart} — пересядут, когда будет свободный прокси их "
                     "страны.")
    by_ip = defaultdict(list)
    for proxy in every:
        if ip := known.status(proxy).get("ip"):
            by_ip[ip].append(f"{proxy.ip}:{proxy.port}")
    for ip, addresses in by_ip.items():
        if len(addresses) > 1:
            lines.append(f"⚠️ Один IP выхода {html.escape(ip)} у прокси: {html.escape(', '.join(addresses))} — "
                         "Telegram видит их воркеров как с одного адреса.")
    if ending := sum(proxy_status.ending(known.until(proxy), today) for proxy in every):
        lines.append(f"⏳ Истекают за ≤{proxy_status.SOON} дн. или истекли: {ending}")
    checked = [at for proxy in every if (at := known.status(proxy).get("at"))]
    lines.append(f"Проверено: {_when(max(checked))}" if checked else
                 f"Ещё не проверялись — нажмите «{title('proxycheck')}».")
    return lines


async def _show(message: Message, edit: bool, storage, project: int, page: int = 0,
                note: str = ""):
    """The screen: its summary and list, a button for each proxy (its card) — a page of them —, `note` on top."""
    header = screens.title_line(PROXIES, screens.project_name(project))
    if note:
        header += f"\n\n{html.escape(note)}"
    today, known = datetime.date.today(), _Known(storage.home)
    try:
        pool, spare = proxy_geo.lists(storage.home)
    except ValueError as err:  # edited by hand
        pool = spare = []
        header += f"\n\n⚠️ Список прокси испорчен ({html.escape(str(err))}) — пришлите новый: «{title('proxy')}»."
    else:
        header += "\n\n" + ("\n".join(_summary(storage, pool, spare, today, known)) if pool or spare else
                             f"Списка прокси нет — пришлите его: «{title('proxy')}».")
    every = [(proxy, False) for proxy in pool] + [(proxy, True) for proxy in spare]
    own_hints = [PROXY_BUTTON] if every else ()
    on = _on(storage)
    if every:  # the list in what the rest leaves of a message, what the buttons do folded under it
        lines = [_line(known, proxy, len(on[proxy.key()]), aside, today) for proxy, aside in every]
        rest = len(screens.screen_text(PROXIES, header, own=own_hints))
        header += "\n\n" + fit_lines(lines, MAX_MESSAGE - rest - 2)
    text = screens.screen_text(PROXIES, header, own=own_hints)

    # the buttons carry an index into its names and this screen's token: an older screen's must not open the proxy
    # at its index now; kept out of the FSM (bot/services/lists.py): a form started meanwhile leaves it be
    token = secrets.token_hex(4)
    lists.keep(message.chat.id, "pxy", names=[proxy_status.name(proxy) for proxy, _ in every], token=token)
    options = [(f"{phone_countries.flag(known.country(proxy))} "
                f"{proxy_status.ICONS[known.status(proxy).get('state')]} {proxy.ip}:{proxy.port}"
                f" · {len(on[proxy.key()])}" + ("🔒" if aside else f"/{ACCOUNTS_PER_PROXY}"), f"{i}.{token}")
               for i, (proxy, aside) in enumerate(every)]
    rows = paged_kb("pxy", options, page, f".{token}").inline_keyboard if options else []
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=screen_kb(PROXIES, project, own=rows))


@screens.view(PROXIES)
async def proxies_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace,
                         **_):
    await _show(message, edit, pool.storage, workspace.project_id)


def _card(storage, proxy, spare: bool, today: datetime.date) -> str:
    """A proxy's card (HTML): its country, provider and exit IP, its state, its term, its accounts."""
    home, esc = storage.home, html.escape
    state = proxy_status.status(home, proxy)
    exit_ = proxy_geo.cached(home, proxy)
    lines = [f"<b>🌐 {esc(proxy.label())}</b>" + (" · 🔒 для ограниченных" if spare else "")]
    place = [phone_countries.label(exit_) if exit_ else "❔ страна не известна"]
    if state.get("org"):
        place.append(esc(state["org"]))
    if state.get("ip"):
        place.append(f"IP выхода <code>{esc(state['ip'])}</code>")
    lines.append(" · ".join(place))
    status = STATES[state.get("state")] + (f", {state['ping']} мс" if state.get("ping") is not None else "")
    lines.append(status + (f" · проверено {_when(state.get('at'))}" if state.get("at") else ""))
    day, source = proxy_status.until(home, proxy)
    lines.append(f"{proxy_status.term(day, today)} · до {day:%d.%m.%Y}" + (" · proxy6" if source == proxy_status.PROXY6
                                                                           else "")
                 if day else f"📅 Срок не задан — «{title('proxyterm')}»")
    paths = _on(storage)[proxy.key()]
    lines.append(f"\n👥 Воркеры: {len(paths)}" + ("" if spare else f"/{ACCOUNTS_PER_PROXY}"))
    for path in sorted(paths):
        number = _number_country(storage.jsessions_paths[path])
        line = f"• {phone_countries.flag(number)} {esc(projects.account_label(path))}"
        if number and exit_ and number != exit_:
            line += f" ⚠️ номер {phone_countries.flag(number)}, прокси {phone_countries.flag(exit_)}"
        lines.append(line)
    return "\n".join(lines)


@router.callback_query(ChoiceCB.filter(F.scope == "pxy"))
async def proxy_card(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool,
                     workspace: Workspace):
    """A proxy's button: its card in the screen's place; ◀️ · 📄 · ▶️: another page of the buttons."""
    data = lists.get(any_message_of(callback).chat.id, "pxy")
    value = callback_data.value
    if value.rpartition(".")[2] != data.get("token"):
        await callback.answer(STALE, show_alert=True)
        return
    if (page := page_of(value)) is not None:
        await callback.answer()
        await _show(message_of(callback), True, pool.storage, workspace.project_id, page)
        return
    index, names = int(value.split(".")[0]), data.get("names", [])
    try:
        pool_list, spare = proxy_geo.lists(pool.storage.home)
    except ValueError:
        pool_list = spare = []
    found = [(proxy, aside) for proxy, aside in [(p, False) for p in pool_list] + [(p, True) for p in spare]
             if 0 <= index < len(names) and proxy_status.name(proxy) == names[index]]
    if not found:  # the list replaced since
        await callback.answer(STALE, show_alert=True)
        return
    await callback.answer()
    proxy, aside = found[0]
    await message_of(callback).edit_text(
        _card(pool.storage, proxy, aside, datetime.date.today()), parse_mode="HTML",
        # ⬅️: the screen on the page the proxy is on, as its ◀️ · ▶️ would show it
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button(
            "⬅️ Назад", ChoiceCB(scope="pxy", value=f"pg.{index // PAGE_SIZE}.{data['token']}"))]]))


@router.callback_query(MenuCB.filter(F.action == MenuAction.PROXY_CHECK))
async def proxy_check(callback: CallbackQuery, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    """📶: every proxy checked now (and proxy6.net's terms), the accounts on the dead ones moved onto live ones of
    their countries (rebalance_now), then the screen anew in its place, what was done on top."""
    home = pool.storage.home
    try:
        every = sum(proxy_geo.lists(home), [])
    except ValueError as err:
        await callback.answer(f"⚠️ Список прокси испорчен: {err}", show_alert=True)
        return
    if not every:
        await callback.answer(f"Списка прокси нет — пришлите его: «{title('proxy')}».", show_alert=True)
        return
    if proxy_daily.running(home):
        await callback.answer("⏳ Прокси уже проверяются — откройте экран через минуту.", show_alert=True)
        return
    await callback.answer()
    await message_of(callback).edit_text(f"📶 Проверяю прокси ({len(every)})… до ~{proxy_geo.wait_minutes(len(every))} "
                                         "мин.", reply_markup=None)
    try:
        note = await proxy_daily.refresh(home, every)
    except Exception as err:  # a file not written, an answer not understood: said, the screen back
        note = f"⚠️ Проверка прокси не удалась: {str(err) or type(err).__name__}"
    geo = await rebalance_now(pool)
    await _show(message_of(callback), True, pool.storage, workspace.project_id,
                note="\n".join(part for part in (note, geo) if part))


@router.callback_query(MenuCB.filter(F.action == MenuAction.PROXY_TERM))
async def term_start(callback: CallbackQuery, state: FSMContext):
    own = f"\n\nСроки прокси с proxy6.net бот берёт сам при «{title('proxycheck')}»." if proxy6.key() else ""
    prompt = TERM_PROMPT + own
    await start_form(callback, state, SetProxy.term, prompt)


@router.message(SetProxy.term)
async def term_apply(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    """📅 Срок's answer: the terms kept, as typed in (MANUAL); a bad one told, the step stays."""
    home = pool.storage.home
    try:
        every = sum(proxy_geo.lists(home), [])
        dates, everyone = proxy_status.parse_term(message.text or "", every, datetime.date.today())
    except ValueError as err:
        await ask_again(message, f"⚠️ {err}. Пришлите ещё раз:")
        return
    if everyone:  # proxy6.net's own terms are its: not written over
        known = proxy_status.expiry(home)
        dates = {key: day for key, day in dates.items() if known.get(key, {}).get("source") != proxy_status.PROXY6}
    if not dates:
        await ask_again(message, "Нет прокси, которым задать срок. Пришлите ещё раз:")
        return
    proxy_status.set_until(home, dates, proxy_status.MANUAL)
    await state.clear()
    await message.answer(f"✅ Срок задан: прокси {len(dates)}.", reply_markup=back_kb(PROXIES, workspace.project_id))
