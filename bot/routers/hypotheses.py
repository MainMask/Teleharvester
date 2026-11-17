"""🧪 Гипотезы (📈 Итоги → 🧪 Гипотезы, its view): the project's mailing hypotheses (modules/outreach.py) with
their numbers and A/B tests, each closed with its verdict and insight. The economy, the payments and the report:
📈 Итоги (bot/routers/results.py).

A hypothesis is made where it is acted on: the 📨 Рассылка's step (bot/routers/mailing.py)."""
import asyncio
import html

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import ExceptionTypeFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, InlineKeyboardMarkup, Message

from bot.callbacks import ChoiceCB, HypothesisCB
from bot.keyboards.common import button, cancel_kb, choice_kb
from bot.keyboards.menu import nav_button, screen_kb
from bot.routers._common import MAX_MESSAGE, confirm_expired, fit_lines, require_text, start_form
from bot.services import screens
from bot.services.screens import head
from bot.services.delegation import WorkerPool
from bot.services.workspaces import Workspace
from bot.states import Hypotheses
from modules import autopilot, outreach
from modules.registry import AUTOPILOT, HYPOTHESES, title

router = Router()

SHOWN_TEXT = 120  # of a hypothesis's text, on the screen
CARD_BUTTONS = 20  # the newest hypotheses get a button to their card on the screen
GONE = "Такой гипотезы больше нет."
CLOSED = "Гипотеза уже закрыта."
CLOSE, EDIT, DELETE = "🏁 Закрыть с итогом", "✏️ Изменить текст", "🗑 Удалить"  # a card's buttons
HAS_RUNS = "Под этой гипотезой уже шла рассылка — её цифры нужны в отчёте. Закройте её вместо удаления."
CARD_TESTS = 3  # the latest A/B tests on a card (~800 characters each: a message holds 4096); the rest in the report
KIND_KEYS = {autopilot.MAILING: "pmmailing", autopilot.FOLLOWUP: "followup"}  # how a kind is named: its button
NOTE_ROOM = 300  # of the screen's message, for the line on what was just done over it (noted)
CARD_TEXT = 800  # of a hypothesis's text and of its insight, on its card; whole in the 📄 report
EARLIER_ROOM = 60  # the card's line on the tests left out


def _cut(text: str) -> str:
    """A hypothesis's text or insight as its card shows it: CARD_TEXT at most."""
    return text if len(text) <= CARD_TEXT else text[:CARD_TEXT] + "… (целиком — в 📄 Отчёте)"


def _numbers_line(numbers: dict | None) -> str:
    """The numbers (HTML): escaped — a lost lead's reason in the funnel is an admin's own words."""
    if not numbers:
        return "отправок пока нет"
    return html.escape(outreach.with_flags(outreach.summary(numbers), numbers))


def _line(hypothesis: dict | None, numbers: dict | None) -> str:
    """A hypothesis on the screen (None: the runs under none): its text, numbers, status."""
    if hypothesis is None:
        return f"<b>{outreach.NO_HYPOTHESIS}</b>\n    {_numbers_line(numbers)}"
    text = hypothesis["text"]
    text = text[:SHOWN_TEXT] + ("…" if len(text) > SHOWN_TEXT else "")
    numbers_line = f"{_numbers_line(numbers)} · {outreach.status(hypothesis)}"
    return f"<b>#{hypothesis['id']}</b> {html.escape(text)}\n    {numbers_line}"


def _view(home: str, project: int):
    """The screen's text and buttons; reads the logs, so off the event loop."""
    state, numbers = outreach.load(home), outreach.stats(home)
    hypotheses = state["hypotheses"][::-1]  # the newest first
    lines = [_line(h, numbers.get(h["id"])) for h in hypotheses]
    if None in numbers:
        lines.append(_line(None, numbers[None]))
    hints = [("#N", "карточка гипотезы: закрыть с итогом и выводом, исправить, удалить")] if hypotheses else []
    top = screens.screen_text(HYPOTHESES, screens.title_line(HYPOTHESES, screens.project_name(project)), own=hints)
    note = (f"<i>Гипотеза задаётся на шаге «🧪» при запуске «{html.escape(title('pmmailing'))}»; там же «🆎» — "
            "A/B-тест двух текстов. Воронка: прочитали → ответили в течение "
            f"{outreach.REPLY_HOURS} ч → 💰 оплатили.</i>")
    # the hypotheses get what the rest leaves of a message, a line on what was just done (noted) too
    room = MAX_MESSAGE - len(top) - len(note) - NOTE_ROOM
    body = fit_lines(lines, limit=room) if lines else "Гипотез пока нет."
    text = f"{top}\n\n{body}\n\n{note}"

    shown = hypotheses[:CARD_BUTTONS]
    own = [[button(f"#{h['id']}", HypothesisCB(action="card", id=h["id"], project=project)) for h in shown[i:i + 4]]
           for i in range(0, len(shown), 4)]
    return text, screen_kb(HYPOTHESES, project, own=own)


def noted(note: str, text: str) -> str:
    """The screen's text under a line on what was just done, if any."""
    return f"{html.escape(note)}\n\n{text}" if note else text


async def _show(message: Message, edit: bool, pool: WorkerPool, project: int, note: str = ""):
    try:
        text, markup = await asyncio.to_thread(_view, pool.storage.home, project)
    except ValueError as err:  # edited by hand: said, never rewritten (its hypotheses would be lost)
        text = (f"{screens.title_line(HYPOTHESES, screens.project_name(project))}\n\n⚠️ {outreach.STATE_NAME} не "
                f"читается ({html.escape(str(err))}) — исправьте или удалите его.")
        markup = screen_kb(HYPOTHESES, project)
    await screens.send(message, edit)(noted(note, text), parse_mode="HTML", reply_markup=markup)


@screens.view(HYPOTHESES)
async def hypotheses_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace,
                            **_):
    await _show(message, edit, pool, workspace.project_id)


def _card_view(home: str, number: int, project: int):
    """A hypothesis's card: its text, numbers, verdict and insight; 🏁 while open, ✏️, 🗑 while no mailing ran under
    it, ⬅️ to the screen. None if it is gone. Reads the logs, so off the event loop."""
    hypothesis = outreach.find_hypothesis(home, number)
    if hypothesis is None:
        return None
    numbers = outreach.stats(home).get(number)
    lines = [f"{head(f'🧪 Гипотеза #{number}')} — {outreach.status(hypothesis)}",
             f"<blockquote>{html.escape(_cut(hypothesis['text']))}</blockquote>",
             _numbers_line(numbers)]
    insight = [f"<b>Вывод:</b> {html.escape(_cut(hypothesis['insight']))}"] if hypothesis.get("insight") else []
    tests = list(enumerate(numbers.get("ab", []) if numbers else [], 1))
    blocks = [f"<b>{html.escape(outreach.test_title(test_number, test))}</b>\n"
              + "\n".join(html.escape(line) for line in outreach.ab_lines(test))
              for test_number, test in tests[-CARD_TESTS:]]
    # the latest tests the message holds (a line on what was just done over it too: noted), the older ones dropped
    room = MAX_MESSAGE - NOTE_ROOM - EARLIER_ROOM - len("\n\n".join(lines + insight))
    while blocks and sum(len(block) + 2 for block in blocks) > room:
        blocks.pop(0)
    if len(tests) > len(blocks):
        lines.append(f"…и ещё тестов раньше: {len(tests) - len(blocks)} — в 📄 Отчёте.")
    lines += blocks + insight

    def act(label: str, action: str):
        return [button(label, HypothesisCB(action=action, id=number, project=project))]

    rows = [*([act(CLOSE, "close")] if not hypothesis.get("closed") else []),
            act(EDIT, "edit"),
            *([act(DELETE, "delete")] if not outreach.has_runs(home, number) else []),
            [nav_button("⬅️ Назад", HYPOTHESES, project)]]  # in the screen's place: back as a screen
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_card(message: Message, edit: bool, pool: WorkerPool, number: int, project: int,
                     note: str = "") -> bool:
    """The card in place of the message (`edit`) or as a new one; False if the hypothesis is gone."""
    view = await asyncio.to_thread(_card_view, pool.storage.home, number, project)
    if view is None:
        return False
    text, markup = view
    await screens.send(message, edit)(noted(note, text), parse_mode="HTML", reply_markup=markup)
    return True


def _back_to_card(number: int, project: int) -> list:
    return [button("✖️ Отмена", HypothesisCB(action="card", id=number, project=project))]


@router.callback_query(HypothesisCB.filter(F.action == "card"))
async def card(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool,
               workspace: Workspace):
    await state.clear()  # a ✏️ or a 🏁 left half-way: its step must not take the next message
    if not await _show_card(callback.message, True, pool, callback_data.id, workspace.project_id):
        await callback.answer(GONE, show_alert=True)
        return
    await callback.answer()


@router.callback_query(HypothesisCB.filter(F.action == "close"))
async def close_ask(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool,
                    workspace: Workspace):
    """🏁: its verdict asked in place, then its insight (typed, or none)."""
    hypothesis = outreach.find_hypothesis(pool.storage.home, callback_data.id)
    if hypothesis is None or hypothesis.get("closed"):
        await callback.answer(GONE if hypothesis is None else CLOSED, show_alert=True)
        return
    await callback.answer()
    project = workspace.project_id
    if not callback_data.value:
        rows = [[button(label, HypothesisCB(action="close", id=hypothesis["id"], value=key, project=project))]
                for key, label in outreach.VERDICTS.items()]
        rows.append(_back_to_card(hypothesis["id"], project))
        await callback.message.edit_text(
            f"{head(CLOSE)} — гипотеза #{hypothesis['id']}:\n<blockquote>{html.escape(hypothesis['text'])}"
            "</blockquote>", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return
    await state.clear()
    await state.set_state(Hypotheses.insight)
    await state.update_data(hypothesis=hypothesis["id"], verdict=callback_data.value)
    await callback.message.edit_text(
        f"{outreach.VERDICTS[callback_data.value]}. Вывод одной строкой — что узнали и что проверить дальше? "
        "Он попадёт в отчёт.",
        reply_markup=cancel_kb(Hypotheses.insight, choice_kb("hyp_skip", [("⏭ Без вывода", "skip")])))


async def _close(message: Message, state: FSMContext, pool: WorkerPool, project: int, insight: str, edit: bool):
    data = await state.get_data()
    await state.clear()
    number = data.get("hypothesis")
    closed = await asyncio.to_thread(outreach.close_hypothesis, pool.storage.home, number, data.get("verdict"),
                                     insight)
    note = (f"🏁 Гипотеза #{number} закрыта." if closed else
            GONE if outreach.find_hypothesis(pool.storage.home, number) is None else CLOSED)
    if closed and (kinds := await asyncio.to_thread(autopilot.turn_off_hypothesis, pool.storage.home, number)):
        note += f" {AUTOPILOT} выключен: {', '.join(title(KIND_KEYS[kind]) for kind in kinds)}."
    await _show(message, edit, pool, project, note)


@router.callback_query(Hypotheses.insight, ChoiceCB.filter(F.scope == "hyp_skip"))
async def close_without_insight(callback: CallbackQuery, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    await callback.answer()
    await _close(callback.message, state, pool, workspace.project_id, "", edit=True)


@router.message(Hypotheses.insight)
async def close_with_insight(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    insight = await require_text(message)
    if insight is None:
        return
    await _close(message, state, pool, workspace.project_id, insight, edit=False)


@router.callback_query(HypothesisCB.filter(F.action == "edit"))
async def edit_ask(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool):
    """✏️: the new text typed (its verdict and numbers stay)."""
    if outreach.find_hypothesis(pool.storage.home, callback_data.id) is None:
        await callback.answer(GONE, show_alert=True)
        return
    await start_form(callback, state, Hypotheses.text,  # a prompt for text: a new message, the card stays
                     f"{head(EDIT)} — гипотеза #{callback_data.id}: пришлите новый текст одним сообщением:",
                     data=dict(hypothesis=callback_data.id))


@router.message(Hypotheses.text)
async def edit_apply(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    text = await require_text(message)
    if text is None:
        return
    number = (await state.get_data()).get("hypothesis")
    await state.clear()
    if not await asyncio.to_thread(outreach.edit_hypothesis, pool.storage.home, number, text):
        await _show(message, False, pool, workspace.project_id, GONE)
        return
    await _show_card(message, False, pool, number, workspace.project_id, "✅ Текст гипотезы изменён.")


@router.callback_query(HypothesisCB.filter(F.action == "delete"))
async def delete(callback: CallbackQuery, callback_data: HypothesisCB, pool: WorkerPool, workspace: Workspace):
    """🗑: asked first; only a hypothesis no mailing ran under (outreach.delete_hypothesis)."""
    home, number, project = pool.storage.home, callback_data.id, workspace.project_id
    if outreach.find_hypothesis(home, number) is None:
        await callback.answer(GONE, show_alert=True)
        return
    if outreach.has_runs(home, number):
        await callback.answer(HAS_RUNS, show_alert=True)
        return
    if callback_data.value != "yes":
        await callback.answer()
        rows = [[button("🗑 Да, удалить", HypothesisCB(action="delete", id=number, value="yes", project=project)),
                 *_back_to_card(number, project)]]  # on one row, as every confirmation
        await callback.message.edit_text(f"{head(DELETE)} гипотезу #{number}?", parse_mode="HTML",
                                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return
    if confirm_expired(callback.message):
        await callback.answer("Подтверждение устарело — откройте гипотезу заново.", show_alert=True)
        return
    deleted = await asyncio.to_thread(outreach.delete_hypothesis, home, number)
    await callback.answer()
    await _show(callback.message, True, pool, project, f"🗑 Гипотеза #{number} удалена." if deleted else GONE)


@router.error(ExceptionTypeFilter(outreach.Unreadable))
async def unreadable(event: ErrorEvent):
    """A card's button or a step (🏁, ✏️, 🗑; 📈 Итоги' too: the errors go through every router) on the project's
    outreach file edited by hand: said, as on the screen (_show), not a tap left unanswered; the file is never
    rewritten."""
    text = f"⚠️ {outreach.STATE_NAME} не читается ({event.exception}) — исправьте или удалите его."
    message = event.update.message
    if (callback := event.update.callback_query) is not None:
        try:
            await callback.answer(text[:200], show_alert=True)  # a pop-up's limit
            return
        except TelegramAPIError:  # answered before the file was read (🏁 Без вывода): a message then
            message = callback.message
    if message is not None:
        await message.answer(text)
