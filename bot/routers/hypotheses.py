"""🧪 Гипотезы (📈 Итоги → 🧪 Гипотезы, its view): the project's mailing hypotheses (modules/outreach.py) as HADI
cycles, each letter a stage of it (outreach.stage) and a block of its card: H · Hypothesis — its text and 🎯 its target
(a metric and the % it is to reach, set before it runs); A · Action — the mailings under it; D · Data — its numbers,
the metric against the target, its A/B tests: enough to judge it once the metric's CI is wholly above or below the
target; I · Insights — 🏁 its result and insight, then 🔁 the next hypothesis. The economy, the payments and the
report: 📈 Итоги (bot/routers/results.py).

A hypothesis is made here (➕, with its target) or where it is acted on: the 📨 Рассылка's step
(bot/routers/mailing.py: its text alone, its target set on its card)."""
import asyncio
import html

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import ExceptionTypeFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.callbacks import HypothesisCB
from bot.keyboards.common import button, cancel_kb
from bot.keyboards.menu import nav_button, screen_kb
from bot.routers._common import (MAX_MESSAGE, ask_again, confirm_late, fit_lines, message_of, require_text, stale_tap,
                                 start_form)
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
NEW, NEXT = "➕ Новая гипотеза", "🔁 Следующая гипотеза"
TARGET, CLOSE, EDIT, DELETE = "🎯 Цель", "🏁 Итог", "✏️ Изменить текст", "🗑 Удалить"  # a card's buttons
HAS_RUNS = "Под этой гипотезой уже шла рассылка — её цифры нужны в отчёте. Закройте её (🏁 Итог) вместо удаления."
TARGET_LOCKED = ("Под гипотезой уже шла рассылка — цель не меняют, когда видны данные: иначе она подгоняется под "
                 "результат. Подведите итог и сформулируйте следующую гипотезу.")
NO_TARGET = "🎯 Цель не задана — задайте её (🎯 Цель): без цели итог не с чем сравнить."
NEW_ASK = (f"H · Hypothesis одним сообщением, по формуле {html.escape(outreach.FORMULA)}. Например: "
           f"{html.escape(outreach.EXAMPLE)}.")
METRIC_ASK = "Метрика цели — по ней итог будет Confirmed или Rejected."
METRIC_HOW = screens.fold(f"RR — ответы-лиды, OR — прочтения (итог по ним — через {outreach.REPLY_HOURS} ч после "
                          f"отправок), CR — оплаты (через {outreach.ATTRIBUTION_DAYS} дн.: столько засчитываются "
                          "оплаты).")  # each metric: folded under METRIC_ASK
TEXT_LOCKED = ("Под гипотезой уже шла рассылка — её текст не меняют: цифры относятся к тому, что было написано. "
               "Подведите итог и сформулируйте следующую гипотезу.")
TARGET_AGAIN = "Нужно число процентов больше 0 и не больше 100, например 5 или 2.5. Пришлите ещё раз:"
SUGGESTED = " · по цели"  # the result its numbers show against its target, on its button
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


def _goal(hypothesis: dict, numbers: dict | None) -> str:
    """Its target against its numbers, short (the screen's): «🎯 RR 4.1% / ≥ 5% · »; "" without a target."""
    target = hypothesis.get("target")
    if not target:
        return ""
    measured = outreach.measure(numbers, target["metric"])
    now = f"{measured[0]:.1f}%" if measured else "—"
    return f"🎯 {target['metric']} {now} / ≥ {target['value']:g}% · "


def _line(hypothesis: dict | None, numbers: dict | None, ran: bool = False) -> str:
    """A hypothesis on the screen (None: the runs under none): its stage, text, target against its numbers."""
    if hypothesis is None:
        return f"<b>{outreach.NO_HYPOTHESIS}</b>\n    {_numbers_line(numbers)}"
    text = hypothesis["text"]
    text = text[:SHOWN_TEXT] + ("…" if len(text) > SHOWN_TEXT else "")
    return (f"<b>#{hypothesis['id']}</b> {outreach.status(hypothesis, ran, numbers)} — {html.escape(text)}\n"
            f"    {html.escape(_goal(hypothesis, numbers))}{_numbers_line(numbers)}")


ORDER = "DAHI"  # the screen's: D first (its data judge it: its result is due), then A, H, the concluded last


def _view(home: str, project: int):
    """The screen's text and buttons; reads the logs, so off the event loop."""
    state, numbers = outreach.load(home), outreach.stats(home)
    ran = {run.get("hypothesis") for run in state["runs"]}
    # by stage (ORDER), the newest first in each
    # the reversal is the point: sorted() is stable, so it keeps the newest first within a stage
    hypotheses = sorted(state["hypotheses"][::-1], key=lambda h: ORDER.index(  # noqa: C415
        outreach.stage(h, h["id"] in ran, numbers.get(h["id"]))))
    lines = [_line(h, numbers.get(h["id"]), h["id"] in ran) for h in hypotheses]
    if None in numbers:
        lines.append(_line(None, numbers[None]))
    hints = [(NEW, "H: гипотеза по формуле и 🎯 цель — до запуска")]
    if hypotheses:
        hints.append(("#N", "карточка: H, A, D, I по порядку; 🎯 цель, 🏁 итог, 🔁 следующая гипотеза"))
    top = screens.title_line(HYPOTHESES, screens.project_name(project))
    legend = outreach.legend("\n".join(lines))  # the abbreviations the lines show, named
    note = ("<i>HADI — каждая буква этап: H · Hypothesis (сформулирована, с 🎯 целью) → A · Action (идут рассылки "
            "под ней) → D · Data (данных хватает для итога: метрика уверенно выше или ниже цели) → I · Insights "
            f"(🏁 итог: {' / '.join(outreach.VERDICTS.values())} и вывод; 🔁 — следующая гипотеза). "
            f"К рассылке гипотезу ставят на шаге «🧪» при запуске «{html.escape(title('pmmailing'))}»; там же «🆎» — "
            "A/B-тест двух текстов. Воронка: OR → RR (лиды за "
            f"{outreach.REPLY_HOURS} ч) → 💰 CR; формулы — в 📄 Отчёте (📈 Итоги)."
            + (f"\n{html.escape(legend)}" if legend else "") + "</i>")
    # the hypotheses get what the rest leaves of a message, a line on what was just done (noted) too; what the
    # buttons do and HADI folded under them (screens.screen_text)
    room = MAX_MESSAGE - len(screens.screen_text(HYPOTHESES, top, own=hints, notes=[note])) - 2 - NOTE_ROOM
    body = fit_lines(lines, limit=room) if lines else "Гипотез пока нет."
    text = screens.screen_text(HYPOTHESES, f"{top}\n\n{body}", own=hints, notes=[note])

    shown = hypotheses[:CARD_BUTTONS]
    own = [[button(NEW, HypothesisCB(action="new", project=project))],
           *([button(f"#{h['id']}", HypothesisCB(action="card", id=h["id"], project=project)) for h in shown[i:i + 4]]
             for i in range(0, len(shown), 4))]
    return text, screen_kb(HYPOTHESES, project, own=own)


def noted(note: str, text: str) -> str:
    """The screen's text under a line on what was just done, if any."""
    return f"{html.escape(note)}\n\n{text}" if note else text


async def show_state(message: Message, edit: bool, screen: str, project: int, view, note: str = ""):
    """A screen of the outreach state (`view()`: its (text, markup), read off the loop) under `note`; the state's file
    edited by hand: said, never rewritten (its hypotheses would be lost)."""
    try:
        text, markup = await asyncio.to_thread(view)
    except ValueError as err:
        text = (f"{screens.title_line(screen, screens.project_name(project))}\n\n⚠️ {outreach.STATE_NAME} не "
                f"читается ({html.escape(str(err))}) — исправьте или удалите его.")
        markup = screen_kb(screen, project)
    await screens.send(message, edit)(noted(note, text), parse_mode="HTML", reply_markup=markup)


async def _show(message: Message, edit: bool, pool: WorkerPool, project: int, note: str = ""):
    await show_state(message, edit, HYPOTHESES, project, lambda: _view(pool.storage.home, project), note)


@screens.view(HYPOTHESES)
async def hypotheses_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace,
                            **_):
    await _show(message, edit, pool, workspace.project_id)


def _card_view(home: str, number: int, project: int):
    """A hypothesis's card: its stage, then a block a letter — H its text and target, A its mailings, D the metric
    against the target, its numbers and A/B tests, I its result and insight; while open 🎯 (while it has no target,
    or no mailing ran under it yet) and 🏁, once concluded 🔁 the next one; ✏️, 🗑 while no mailing ran under it, ⬅️
    to the screen. None if it is gone. Reads the logs, so off the event loop."""
    hypothesis = outreach.find_hypothesis(home, number)
    if hypothesis is None:
        return None
    numbers = outreach.stats(home).get(number)
    runs = [run for run in outreach.load(home)["runs"] if run.get("hypothesis") == number]
    is_open, stage = not hypothesis.get("closed"), outreach.stage(hypothesis, bool(runs), numbers)
    lines = [f"{head(f'🧪 Гипотеза #{number}')} — {outreach.status(hypothesis, bool(runs), numbers)}"
             + (f"\n↳ из #{hypothesis['parent']}" if hypothesis.get("parent") else ""),
             f"<b>{outreach.HADI['H']}</b>\n<blockquote>{html.escape(_cut(hypothesis['text']))}</blockquote>\n"
             + (html.escape(goal) if (goal := outreach.goal_line(hypothesis)) else NO_TARGET if is_open else "—")]
    action = (f"рассылок: {len(runs)}" if runs else "рассылок не было" if not is_open else
              f"рассылок ещё не было — поставьте гипотезу на шаге «🧪» при запуске «{html.escape(title('pmmailing'))}»")
    if blocked := outreach.blocked_line(runs, numbers["sent"] if numbers else 0):
        action += f"\n{blocked}"
    lines.append(f"<b>{outreach.HADI['A']}</b>\n{action}")
    result = outreach.result_line(hypothesis, numbers)
    lines.append(f"<b>{outreach.HADI['D']}</b>\n" + (f"<b>{html.escape(result)}</b>\n" if result else "")
                 + _numbers_line(numbers))
    if not is_open:
        verdict = outreach.VERDICTS.get(hypothesis.get("verdict") or "", "")
        insight = verdict + (f"\n{html.escape(_cut(hypothesis['insight']))}" if hypothesis.get("insight") else "")
    else:
        insight = f"данных хватает — подведите итог: {CLOSE}" if stage == "D" else "—"
    insight_block = [f"<b>{outreach.HADI['I']}</b>\n{insight}"]
    tests = list(enumerate(numbers.get("ab", []) if numbers else [], 1))
    blocks = [f"<b>{html.escape(outreach.test_title(test_number, test))}</b>\n"
              + "\n".join(html.escape(line) for line in outreach.ab_lines(test))
              for test_number, test in tests[-CARD_TESTS:]]
    # the abbreviations the card shows, named under it (Uplift, p…)
    legend = outreach.legend("\n".join(lines + blocks))
    legend = f"<i>{html.escape(legend)}</i>" if legend else ""
    # the latest tests the message holds (a line on what was just done over it too: noted), the older ones dropped
    room = MAX_MESSAGE - NOTE_ROOM - EARLIER_ROOM - len("\n\n".join(lines + insight_block)) - len(legend) - 2
    while blocks and sum(len(block) + 2 for block in blocks) > room:
        blocks.pop(0)
    if len(tests) > len(blocks):
        lines.append(f"…и ещё тестов раньше: {len(tests) - len(blocks)} — в 📄 Отчёте.")
    lines += blocks + insight_block + ([legend] if legend else [])

    def act(label: str, action: str):
        return [button(label, HypothesisCB(action=action, id=number, project=project))]

    rows = [*([act(TARGET, "target")] if is_open and not (hypothesis.get("target") and runs) else []),
            act(CLOSE, "close") if is_open else act(NEXT, "new"),
            *([act(EDIT, "edit"), act(DELETE, "delete")] if not runs else []),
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


TO_CARD = "⬅️ К гипотезе"  # under a card's own prompt (its insight, its text): back to it, the form left


def _back_to_card(number: int, project: int, label: str = "✖️ Отмена") -> list:
    """The card again in place: a confirmation's ✖️ Отмена, or a choice's ⬅️ Назад (`label`)."""
    return [button(label, HypothesisCB(action="card", id=number, project=project))]


@router.callback_query(HypothesisCB.filter(F.action == "card"))
async def card(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool,
               workspace: Workspace):
    await state.clear()  # a ✏️ or a 🏁 left half-way: its step must not take the next message
    if not await _show_card(message_of(callback), True, pool, callback_data.id, workspace.project_id):
        await callback.answer(GONE, show_alert=True)
        return
    await callback.answer()


# --- ➕ a new hypothesis, 🎯 its target: Hypothesis — its text, then its metric and the value it is to reach ---

def _metric_rows(project: int) -> list:
    return [[button(metric, HypothesisCB(action="metric", value=metric, project=project))
             for metric in outreach.METRICS]]


@router.callback_query(HypothesisCB.filter(F.action == "new"))
async def new_ask(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext):
    """➕: its text typed, then its target; 🔁 on a concluded card too (`id`: the hypothesis it goes on from)."""
    parent = callback_data.id or None
    title_ = f"{head(NEXT)} после #{parent}" if parent else head(NEW)
    await start_form(callback, state, Hypotheses.new, f"{title_}. {NEW_ASK}", data={"parent": parent})


@router.message(Hypotheses.new)
async def new_text(message: Message, state: FSMContext, workspace: Workspace):
    text = await require_text(message)
    if text is None:
        return
    await state.update_data(text=text)
    await state.set_state(Hypotheses.metric)
    markup = InlineKeyboardMarkup(inline_keyboard=_metric_rows(workspace.project_id))
    await message.answer(f"{head(TARGET)}. {METRIC_ASK}\n\n{METRIC_HOW}", parse_mode="HTML",
                         reply_markup=cancel_kb(Hypotheses.metric, markup))


@router.callback_query(HypothesisCB.filter(F.action == "target"))
async def target_ask(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool):
    """🎯 on a card: its target anew — only while it has none, or no mailing ran under it (outreach.set_target)."""
    home, number = pool.storage.home, callback_data.id
    hypothesis = outreach.find_hypothesis(home, number)
    if hypothesis is None or hypothesis.get("closed"):
        await callback.answer(GONE if hypothesis is None else CLOSED, show_alert=True)
        return
    if hypothesis.get("target") and outreach.has_runs(home, number):
        await callback.answer(TARGET_LOCKED, show_alert=True)
        return
    rows = [*_metric_rows(callback_data.project), _back_to_card(number, callback_data.project, TO_CARD)]
    await start_form(callback, state, Hypotheses.metric,
                     f"{head(TARGET)} — гипотеза #{number}. {METRIC_ASK}\n\n{METRIC_HOW}",
                     markup=InlineKeyboardMarkup(inline_keyboard=rows), data={"hypothesis": number})


@router.callback_query(HypothesisCB.filter(F.action == "metric"))
async def metric_chosen(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool):
    """Its metric: its value asked, the project's now (outreach.baseline) beside it."""
    if await state.get_state() != Hypotheses.metric.state or callback_data.value not in outreach.METRICS:
        await stale_tap(callback)
        return
    baseline = await asyncio.to_thread(outreach.baseline, pool.storage.home, callback_data.value)
    await callback.answer()
    await state.update_data(metric=callback_data.value, baseline=baseline)
    await state.set_state(Hypotheses.target)
    number = (await state.get_data()).get("hypothesis")
    back = InlineKeyboardMarkup(inline_keyboard=[_back_to_card(number, callback_data.project, TO_CARD)]) \
        if number else None
    await message_of(callback).edit_text(target_prompt(callback_data.value, baseline),
                                         reply_markup=cancel_kb(Hypotheses.target, back))


def target_prompt(metric: str, baseline: float | None) -> str:
    """The question of a target's % (here and at the mailing's and the follow-up's 🧪 step), its baseline beside it."""
    now = f"сейчас по проекту {baseline:g}%" if baseline is not None else "по проекту данных для итога ещё нет"
    return f"🎯 Цель по {metric}, в % ({now}). Пришлите число, например 5:"


def percent(raw: str) -> float | None:
    """A target typed: «5», «5%», «2,5» — above 0, at most 100; None otherwise."""
    try:
        value = float(raw.strip().rstrip("%").strip().replace(",", "."))
    except ValueError:
        return None
    return value if 0 < value <= 100 else None


@router.message(Hypotheses.target)
async def target_typed(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    """The target: a new hypothesis made with it (💡 Idea), or an existing one's set; its card then."""
    value = percent(message.text or "")
    if value is None:
        await ask_again(message, TARGET_AGAIN)
        return
    data = await state.get_data()
    await state.clear()
    home, project = pool.storage.home, workspace.project_id
    target = {"metric": data["metric"], "value": value, "baseline": data.get("baseline")}
    if number := data.get("hypothesis"):
        if await asyncio.to_thread(outreach.set_target, home, number, target):
            note = "🎯 Цель задана."
        else:  # concluded, or a mailing ran under it, meanwhile
            found = await asyncio.to_thread(outreach.find_hypothesis, home, number)
            note = CLOSED if found and found.get("closed") else TARGET_LOCKED
    else:
        number = await asyncio.to_thread(outreach.add_hypothesis, home, data["text"], target, data.get("parent"))
        note = (f"✅ Гипотеза #{number} — {outreach.HADI['H']}. Дальше {outreach.HADI['A']}: поставьте её на шаге "
                f"«🧪» при запуске «{title('pmmailing')}».")
    assert number is not None  # the hypothesis set, or the one just added
    if not await _show_card(message, False, pool, number, project, note):
        await _show(message, False, pool, project, GONE)


# --- 🏁 Итог: I · Insights — its result, then its insight ---

@router.callback_query(HypothesisCB.filter(F.action == "close"))
async def close_ask(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool,
                    workspace: Workspace):
    """🏁: its result asked in place — the one its numbers show against its target first, marked —, then its
    insight typed."""
    home = pool.storage.home
    hypothesis = outreach.find_hypothesis(home, callback_data.id)
    if hypothesis is None or hypothesis.get("closed"):
        await callback.answer(GONE if hypothesis is None else CLOSED, show_alert=True)
        return
    project, number = workspace.project_id, hypothesis["id"]
    if not callback_data.value:
        numbers = (await asyncio.to_thread(outreach.stats, home)).get(number)
        suggested = outreach.suggested(hypothesis, numbers)
        await callback.answer()
        keys = sorted(outreach.VERDICTS, key=lambda key: key != suggested)  # the suggested one first
        rows = [[button(outreach.VERDICTS[key] + (SUGGESTED if key == suggested else ""),
                        HypothesisCB(action="close", id=number, value=key, project=project))] for key in keys]
        rows.append(_back_to_card(number, project, "⬅️ Назад"))
        goal, result = outreach.goal_line(hypothesis), outreach.result_line(hypothesis, numbers)
        await message_of(callback).edit_text(
            f"{head(CLOSE)} — гипотеза #{number}:\n<blockquote>{html.escape(_cut(hypothesis['text']))}</blockquote>\n"
            + (f"{html.escape(goal)}\n{html.escape(result or '')}\n\n" if goal else f"{NO_TARGET}\n\n")
            + f"{outreach.HADI['I']} — итог проверки:",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return
    await callback.answer()
    await state.clear()
    await state.set_state(Hypotheses.insight)
    await state.update_data(hypothesis=number, verdict=callback_data.value)
    back = InlineKeyboardMarkup(inline_keyboard=[_back_to_card(number, project, TO_CARD)])  # its card, the form left
    await message_of(callback).edit_text(
        f"{head(CLOSE)} — гипотеза #{number}: {html.escape(outreach.VERDICTS[callback_data.value])}. "
        "Вывод одним сообщением — что узнали и что проверить дальше? Попадёт в отчёт.", parse_mode="HTML",
        reply_markup=cancel_kb(Hypotheses.insight, back))


@router.message(Hypotheses.insight)
async def close_with_insight(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    """Its insight: concluded (the autopilot running under it switched off: its sends would count under none), its
    card then, with 🔁 the next hypothesis."""
    insight = await require_text(message)
    if insight is None:
        return
    data = await state.get_data()
    await state.clear()
    home, number, project = pool.storage.home, data["hypothesis"], workspace.project_id
    closed = await asyncio.to_thread(outreach.close_hypothesis, home, number, data["verdict"], insight)
    note = (f"🏁 Гипотеза #{number}: {outreach.VERDICTS[data['verdict']]}." if closed else
            GONE if outreach.find_hypothesis(home, number) is None else CLOSED)
    if closed and (kinds := await asyncio.to_thread(autopilot.turn_off_hypothesis, home, number)):
        note += f" {AUTOPILOT} выключен: {', '.join(title(KIND_KEYS[kind]) for kind in kinds)}."
    if not await _show_card(message, False, pool, number, project, note):
        await _show(message, False, pool, project, note)


@router.callback_query(HypothesisCB.filter(F.action == "edit"))
async def edit_ask(callback: CallbackQuery, callback_data: HypothesisCB, state: FSMContext, pool: WorkerPool):
    """✏️: the new text typed — only while no mailing ran under it (outreach.edit_hypothesis)."""
    if outreach.find_hypothesis(pool.storage.home, callback_data.id) is None:
        await callback.answer(GONE, show_alert=True)
        return
    if outreach.has_runs(pool.storage.home, callback_data.id):
        await callback.answer(TEXT_LOCKED, show_alert=True)
        return
    await start_form(callback, state, Hypotheses.text,  # in the card's place: the new card comes once it is typed
                     f"{head(EDIT)} — гипотеза #{callback_data.id}: пришлите новый текст одним сообщением:",
                     markup=InlineKeyboardMarkup(inline_keyboard=[  # ⬅️ its card, the form left
                         _back_to_card(callback_data.id, callback_data.project, TO_CARD)]),
                     data={"hypothesis": callback_data.id})


@router.message(Hypotheses.text)
async def edit_apply(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    text = await require_text(message)
    if text is None:
        return
    number = (await state.get_data())["hypothesis"]
    await state.clear()
    if not await asyncio.to_thread(outreach.edit_hypothesis, pool.storage.home, number, text):
        # a mailing ran under it meanwhile: its card says so; gone: the screen
        if not await _show_card(message, False, pool, number, workspace.project_id, TEXT_LOCKED):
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
        await message_of(callback).edit_text(f"{head(DELETE)} гипотезу #{number}?", parse_mode="HTML",
                                             reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return
    if await confirm_late(callback, DELETE):
        return
    deleted = await asyncio.to_thread(outreach.delete_hypothesis, home, number)
    await callback.answer()
    await _show(message_of(callback), True, pool, project, f"🗑 Гипотеза #{number} удалена." if deleted else GONE)


@router.error(ExceptionTypeFilter(outreach.Unreadable))
async def unreadable(event: ErrorEvent):
    """A card's button or a step (🏁, ✏️, 🗑; 📈 Итоги' too: the errors go through every router) on the project's
    outreach file edited by hand: said, as on the screen (_show), not a tap left unanswered; the file is never
    rewritten."""
    text = f"⚠️ {outreach.STATE_NAME} не читается ({event.exception}) — исправьте или удалите его."
    message: Message | InaccessibleMessage | None = event.update.message
    if (callback := event.update.callback_query) is not None:
        try:
            await callback.answer(text[:200], show_alert=True)  # a pop-up's limit
            return
        except TelegramAPIError:  # answered before the file was read: a message then
            message = callback.message
    if message is not None:
        await message.answer(text)
