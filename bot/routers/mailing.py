"""📨 Рассылка, from a project's 📣 Рассылки (bot/routers/projects/card.py): personal messages to a
base's people or a list, with its stats (who was mailed already, who is gone)."""
import asyncio
import functools
import html
import math
import os
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB
from bot.keyboards.common import cancel_kb, choice_kb
from bot.keyboards.menu import back_kb
from bot.routers import hypotheses
from bot.routers._common import (MAX_RECIPIENTS_FILE_SIZE, SEND_PM_PROMPT, STALE_STEP, any_message_of, ask_again,
                                 ask_go, back_answer, build_content, busy_step, busy_tap, confirm_expired, download,
                                 drop_go, left_flow, message_of, offer_bases, picked_base, refetch, require_text,
                                 resolve, stale_tap, take_go)
from bot.services.admins import tell
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.screens import fold, head, project_label
from bot.states import PmMailing
from functions.pmmailing import GONE_SKIPPED, SKIP_ASK, PmMailingFunc, daytime, night_line
from modules import autopilot, outreach, project_base, projects, rich_message, stop_list
from modules.registry import AUTOPILOT, HYPOTHESES, MAILING, title
from modules.settings import Settings

router = Router()

DEFAULT_TARGETS = "assets/targets.txt"
LIMIT_ASK = "Сколько получателей? Пришлите число или нажмите «♾ Все»:"
HYPOTHESIS_ASK = "🧪 К какой гипотезе относится {what}? Выберите ниже или пришлите новую одним сообщением."
HYPOTHESIS_HOW = fold(f"Формула: {html.escape(outreach.FORMULA)}, например: {html.escape(outreach.EXAMPLE)}. "
                      f"Следующим шагом — её 🎯 цель. Цифры и итог по гипотезам — в «{HYPOTHESES}».")
GOAL_ASK = "🎯 Цель новой гипотезы. {metrics} Без цели итог будет не с чем сравнить."
NO_GOAL, NO_GOAL_VALUE = "⏭ Без цели", "none"
NO_HYPOTHESIS_VALUE = "none"  # «Без гипотезы»'s button
SHOWN_HYPOTHESIS = 30  # of a hypothesis's text, on its button: a phone shows about this much of a row
HYPOTHESIS_BUTTONS = 20  # the newest open ones: the older ones are closed in 🧪 Гипотезы
AB_BUTTON = "🆎 Два варианта (A/B)"
AB_A_ASK = ("🆎 A/B-тест. Пришлите вариант A (контроль — текущий текст):\n\n" + fold(
            "Каждому получателю случайно достанется вариант A или B, каждый воркер шлёт оба — разница будет в тексте, "
            "а не в базе или времени."))
AB_B_ASK = ("✅ Вариант A сохранён. Пришлите вариант B — меняйте одну вещь (первую строку, длину, медиа или призыв), "
            "иначе не будет понятно, что сработало:")
AB_LOST = "⚠️ Вариант A потерян (бот перезапускался) — запустите рассылку заново."
DAILY_YES, DAILY_NO = "🗓 Да, каждый день", "1️⃣ Один раз"  # a choice, not a start: no ▶️
DAILY_ASK = ("<b>🗓 Каждый день?</b>\n\n" + fold(
             f"Рассылка будет сама продолжаться по этой базе раз в день с {outreach.FIRST_HOUR} до "
             f"{outreach.LAST_HOUR} (в час, когда лучше отвечают), — "
             "новым людям (кому уже писали, пропускаются), сколько указано выше, но не больше дневного лимита "
             f"воркеров, пока база не кончится. Выключить — «{AUTOPILOT}»."))
DAILY_NO_CAP = ("Без числа получателей и без дневного лимита на воркера (⚙️ Настройки) автопилот разослал бы всю базу "
                "за день. Начните заново и укажите, сколько получателей в день.")
STOPPED_SKIPPED = "🚫 Пропущено из стоп-листа (просили не писать)"
REFUSED_SKIPPED = "🙅 Пропущено — раньше отказались («не интересно»)"
ELSEWHERE_SKIPPED = "🔀 Пропущено — им писал другой проект за {days} дн."
INACTIVE_SKIPPED = "💤 Пропущено — не были в сети дольше {days} дн."
SOURCES_ORDER = {outreach.LEADS: "🏆 Сначала люди из источников, где выше RR",
                 outreach.REVENUE: "🏆 Сначала люди из источников, где выше RPS"}
PREMIUM_FIRST = "⭐ Сначала — люди с Telegram Premium"
WINNER_GONE = "Сообщение-победитель недоступно (удалено из чата?) — пришлите вариант A сами."
WINNER_RETRY = "Telegram не ответил — нажмите «🏆» ещё раз."
PILOT_NOTE = (f"🧪 Рассылка по гипотезе — пробная, пока не наберётся {outreach.PILOT_MIN} отправок: не больше "
              f"{outreach.PILOT_SIZE} получателей. Остальным — не раньше чем через {outreach.PILOT_HOURS} ч и если "
              f"отказов будет немного.\n\n")
PILOT_WAITS = ("🧪 По этой гипотезе идёт пробная рассылка: продолжить можно через {hours} ч. Выберите другую или "
               "пришлите новую.")
PILOT_FAILED = ("🛑 {why}. Лучше сменить текст — прислать новую гипотезу. Можно и продолжить эту: рассылка пойдёт уже "
                "не пробной, дальше её проверяет предохранитель Автопилота.\n\n")
GUARD_NOTE = "⚠️ Предохранитель Автопилота остановил бы эту гипотезу: {why}. Смените текст или базу.\n\n"
BURNT_LAST = ("⬇️ В конец очереди — источники, где много отказов, «не пишите», непрочитанных или ограничений "
              "Telegram: {sources}")
LINK_WARNING = ("⚠️ В сообщении ссылка или @упоминание — холодное сообщение с ними чаще отправляют в «Спам». "
                "Лучше начать с вопроса, а ссылку прислать после ответа. Пришлите другой текст или это "
                "же сообщение ещё раз, чтобы отправить как есть.")
SPIN_WARNING = ("⚠️ В тексте нет вариантов {a|b} — всем уйдёт один и тот же текст, а такие Telegram видит как "
                "рассылку и ограничивает аккаунты быстрее. Напишите, например, <code>{Добрый день|Здравствуйте}</code> "
                "— каждому достанется свой вариант. Пришлите другой текст или это же сообщение ещё раз, чтобы "
                "отправить как есть.")
ALERT_MAX = 200  # characters of a callback's alert, Telegram's cap
LINK_TYPES = {"url", "text_link", "mention", "text_mention"}

# a chat's A/B variant A, captured while it sends B (a RichContent can't sit in the FSM data); replaced by its next
# A, taken by its run; one left behind sits in tmp/broadcast until the bot restarts (capture.py clears it)
_pending_a: dict = {}


def _keep_a(chat: int, content):
    _drop_a(chat)
    _pending_a[chat] = content


def _drop_a(chat: int):
    if (content := _pending_a.pop(chat, None)) is not None:
        content.cleanup()


def _message_kb():
    """The message step's: 🆎 for an A/B run; a message sent right away is a run with one text."""
    return cancel_kb(PmMailing.message, choice_kb("mail_ab", [(AB_BUTTON, "ab")]))


async def ask_recipients(message: Message, state: FSMContext, project: str, whole: int, bases: list[tuple[str, str]]):
    """The mailing's first step (`whole`: the project's people), a .txt, a pasted list or a path. An abandoned run's
    `recipients` would otherwise override a new path: offer_bases clears them."""
    await offer_bases(message, state, PmMailing.path, "mail_base",
                      f"{head(title('pmmailing'))} — выберите базу ниже, пришлите .txt файлом или вставьте список — по "
                      "одному @username, ссылке t.me или номеру на строку:",
                      project, whole, bases, DEFAULT_TARGETS)


def _skip_kb():
    """Whom to write to, each answer saying what it does (a «❌ Нет» would hide «write to them again»)."""
    return cancel_kb(PmMailing.path, choice_kb("mail_skip", [("🆕 Только новым", "yes"),
                                                             ("👥 Всем, и прежним тоже", "no")]))


@router.callback_query(PmMailing.path, ChoiceCB.filter(F.scope == "mail_base"))
async def mail_base(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    path = picked_base(await state.get_data(), callback_data.value, DEFAULT_TARGETS)  # 📚: read when the run starts
    if path is None:
        await stale_tap(callback)
        return
    await callback.answer()
    await state.update_data(path=path, recipients=None)  # the last choice wins: a list sent before
    await message_of(callback).edit_text(SKIP_ASK, reply_markup=_skip_kb())


@router.message(PmMailing.path)
async def mail_path(message: Message, state: FSMContext):
    if message.document is not None:
        name = (message.document.file_name or "").lower()
        if name.endswith(".parquet"):
            await ask_again(message, "Для .parquet нужен путь к файлу на сервере, не загрузка. Пришлите ещё раз:")
            return
        if (message.document.file_size or 0) > MAX_RECIPIENTS_FILE_SIZE:
            await ask_again(message, "Файл слишком большой. Пришлите .txt поменьше или путь к нему:")
            return
        if (data := await download(message, message.document)) is None:
            return
        recipients = PmMailingFunc.parse_list(data.decode("utf-8-sig", "replace").splitlines())
        if not recipients:
            await ask_again(message, "В файле нет получателей. Пришлите ещё раз:")
            return
        await state.update_data(recipients=recipients, path=None)
    else:
        raw = await require_text(message)  # a photo / sticker must not fall back to the default list
        if raw is None:
            return
        if raw == "-":
            await state.update_data(path=DEFAULT_TARGETS, recipients=None)
        elif "\n" not in raw and (os.path.exists(raw) or raw.endswith((".txt", ".parquet"))):
            await state.update_data(path=raw, recipients=None)  # a file path on the server
        else:
            recipients = PmMailingFunc.parse_list(raw.splitlines())
            if not recipients:
                await ask_again(message, "Пустой список. Пришлите ещё раз:")
                return
            await state.update_data(recipients=recipients, path=None)

    await message.answer(SKIP_ASK, reply_markup=_skip_kb())


@router.callback_query(ChoiceCB.filter(F.scope == "mail_skip"))
async def mail_skip(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    if await left_flow(callback, state, PmMailing.path):
        return
    await state.update_data(skip=callback_data.value == "yes")
    await state.set_state(PmMailing.limit)
    await message_of(callback).edit_text(LIMIT_ASK, reply_markup=cancel_kb(PmMailing.limit, choice_kb(
        "mail_all", [("♾ Все", "all")])))
    await callback.answer()


def hypothesis_step(pool: WorkerPool, step=PmMailing.hypothesis, scope: str = "mail_hyp", what: str = "эта рассылка"):
    """The 🧪 step's question and buttons (`scope`'s, at `step`: the mailing's, or the follow-up's): the project's open
    hypotheses (modules/outreach.py), newest first, then «Без гипотезы» — that alone with its file broken by hand
    (never rewritten then: its hypotheses would be lost)."""
    try:
        hypotheses, note = outreach.open_hypotheses(pool.storage.home)[::-1][:HYPOTHESIS_BUTTONS], ""
    except ValueError as err:
        hypotheses = []
        note = f"\n\n⚠️ {outreach.STATE_NAME} не читается ({html.escape(str(err))}): {what} пойдёт без гипотезы."
    options = [(f"#{h['id']} {outreach.short(h['text'], SHOWN_HYPOTHESIS)}", str(h["id"])) for h in hypotheses]
    options.append((outreach.NO_HYPOTHESIS, NO_HYPOTHESIS_VALUE))
    return f"{HYPOTHESIS_ASK.format(what=what)}{note}\n\n{HYPOTHESIS_HOW}", cancel_kb(step, choice_kb(scope, options))


def goal_step(step, scope: str, text: str):
    """🎯 a new hypothesis's target after the 🧪 step (`scope`'s, at `step`; `text`: the hypothesis): its metric, or
    none."""
    options = [(metric, metric) for metric in outreach.METRICS] + [(NO_GOAL, NO_GOAL_VALUE)]
    question = GOAL_ASK.format(metrics=hypotheses.METRIC_ASK)
    return (f"🧪 Новая гипотеза: «{html.escape(text)}».\n\n{question}\n\n{hypotheses.METRIC_HOW}",
            cancel_kb(step, choice_kb(scope, options, (3, 1))))


async def goal_metric(callback: CallbackQuery, value: str, state: FSMContext, pool: WorkerPool, step) -> bool:
    """A metric picked at 🎯: its % asked at `step` (True); «Без цели»: False, the flow goes on without one."""
    if value not in outreach.METRICS:
        return False
    baseline = await asyncio.to_thread(outreach.baseline, pool.storage.home, value)
    await state.update_data(goal_metric=value, goal_baseline=baseline)
    await state.set_state(step)
    await message_of(callback).edit_text(hypotheses.target_prompt(value, baseline), reply_markup=cancel_kb(step))
    return True


async def goal_value(message: Message, state: FSMContext) -> str | None:
    """The % typed at 🎯: the new hypothesis's target kept for its run, its line returned; None: asked again."""
    value = hypotheses.percent(message.text or "")
    if value is None:
        await ask_again(message, hypotheses.TARGET_AGAIN)
        return None
    data = await state.get_data()
    target = {"metric": data["goal_metric"], "value": value, "baseline": data.get("goal_baseline")}
    await state.update_data(hypothesis_target=target)
    return outreach.goal_line({"target": target})


def picked_hypothesis(value: str) -> int | None:
    """The hypothesis a hypothesis_step button names; None for «Без гипотезы»."""
    return None if value == NO_HYPOTHESIS_VALUE else int(value)


def daily_kb(step, scope: str):
    """🗓 Каждый день (`scope`'s "yes") or only now ("no"), at `step`."""
    return cancel_kb(step, choice_kb(scope, [(DAILY_YES, "yes"), (DAILY_NO, "no")]))


@router.callback_query(PmMailing.limit, ChoiceCB.filter(F.scope == "mail_all"))
async def mail_all(callback: CallbackQuery, state: FSMContext, pool: WorkerPool):
    await callback.answer()
    await state.update_data(limit=None)
    await state.set_state(PmMailing.hypothesis)
    text, markup = hypothesis_step(pool)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.message(PmMailing.limit)
async def mail_limit(message: Message, state: FSMContext, pool: WorkerPool):
    raw = (message.text or "").strip()
    # only «♾ Все» (or an explicit "-", as before it) means "everyone": a typo must not turn into a mass mailing
    if raw != "-" and not (raw.isdecimal() and int(raw) > 0):
        await ask_again(message, "Нужно положительное число — или «♾ Все» выше. Пришлите ещё раз:")
        return
    await state.update_data(limit=None if raw == "-" else int(raw))
    await state.set_state(PmMailing.hypothesis)
    text, markup = hypothesis_step(pool)
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


async def _after_hypothesis(say, state: FSMContext, before: str = ""):
    """The step after 🧪: for a base (its people go on to the next ones day by day), 🗓 Каждый день first; for a list,
    the message. `say`: how the step is shown (edit or a new message); `before`: a line above it."""
    if (await state.get_data()).get("path"):
        await state.set_state(PmMailing.daily)
        await say(html.escape(before) + DAILY_ASK, parse_mode="HTML",
                  reply_markup=daily_kb(PmMailing.daily, "mail_daily"))
        return
    await state.set_state(PmMailing.message)
    await say(html.escape(before) + SEND_PM_PROMPT, parse_mode="HTML", reply_markup=_message_kb())


def _hypothesis_check(home: str, number: int | None) -> tuple[bool, str | None, str]:
    """(the run is the hypothesis's pilot (outreach.pilot), why it can't go under it — its pilot still waits —, the
    lines above the next step: the pilot's, its failed pilot's and the Автопилот guard's warnings — warnings only: the
    base may be what is changed, and a run after a failed pilot is no pilot, the guard judges it)."""
    first, wait, why = outreach.pilot(home, number)
    if wait is not None:
        return False, PILOT_WAITS.format(hours=math.ceil(wait.total_seconds() / 3600)), ""
    notes = PILOT_NOTE if first else PILOT_FAILED.format(why=why[:1].upper() + why[1:]) if why else ""
    if guarded := outreach.guard(home, False, number, ""):
        notes += GUARD_NOTE.format(why=guarded)
    return first, None, notes


@router.callback_query(PmMailing.hypothesis, ChoiceCB.filter(F.scope == "mail_hyp"))
async def mail_hypothesis(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool):
    """An open hypothesis, or none: the run's sends are counted under it — one whose pilot waits refused,
    the step stays."""
    number = picked_hypothesis(callback_data.value)
    try:
        first, refused, notes = await asyncio.to_thread(_hypothesis_check, pool.storage.home, number)
    except ValueError:  # the file broken by hand: no pilot nor guard to tell (hypothesis_step said it)
        first, refused, notes = False, None, ""
    if refused:
        await callback.answer(refused[:ALERT_MAX], show_alert=True)
        return
    await callback.answer()
    await state.update_data(hypothesis=number, hypothesis_text=None, hypothesis_target=None, pilot=first)
    await _after_hypothesis(message_of(callback).edit_text, state, notes)


@router.message(PmMailing.hypothesis)
async def mail_new_hypothesis(message: Message, state: FSMContext):
    """A new hypothesis typed: made when the run starts (a mailing left before it makes none); its first run is its
    pilot. Its 🎯 target asked next."""
    text = await require_text(message)
    if text is None:
        return
    await state.update_data(hypothesis=None, hypothesis_text=text, hypothesis_target=None, pilot=True)
    await state.set_state(PmMailing.goal)
    question, markup = goal_step(PmMailing.goal, "mail_goal", text)
    await message.answer(question, parse_mode="HTML", reply_markup=markup)


@router.callback_query(PmMailing.goal, ChoiceCB.filter(F.scope == "mail_goal"))
async def mail_goal(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool):
    await callback.answer()
    if not await goal_metric(callback, callback_data.value, state, pool, PmMailing.target):
        await _after_hypothesis(message_of(callback).edit_text, state, PILOT_NOTE)


@router.message(PmMailing.target)
async def mail_target(message: Message, state: FSMContext):
    if (goal := await goal_value(message, state)) is not None:
        await _after_hypothesis(message.answer, state, f"{goal}.\n\n{PILOT_NOTE}")


@router.callback_query(PmMailing.daily, ChoiceCB.filter(F.scope == "mail_daily"))
async def mail_daily(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, settings: Settings):
    """🗓: the run goes on by itself every day (modules/autopilot.py) — never the whole base in a day: «♾ Все» with
    no daily cap per worker is refused."""
    daily = callback_data.value == "yes"
    if daily and not (await state.get_data()).get("limit") and not max(settings.per_account_daily):
        await callback.answer(DAILY_NO_CAP, show_alert=True)
        return
    await callback.answer()
    await state.update_data(daily=daily)
    await state.set_state(PmMailing.message)
    await message_of(callback).edit_text(SEND_PM_PROMPT, parse_mode="HTML", reply_markup=_message_kb())


def message_source(message: Message, album) -> dict:
    """Where a variant was sent to the bot (its album's every message): the winner's to forward again."""
    return {"chat": message.chat.id, "ids": [m.message_id for m in album] if album else [message.message_id]}


def _winner(home: str):
    """The project's latest A/B winner with its message (outreach.last_winner), or None; a file broken by hand: none."""
    try:
        found = outreach.last_winner(home)
    except ValueError:
        return None
    return found if found and found[1] else None


@router.callback_query(ChoiceCB.filter(F.scope == "mail_ab"))
async def mail_ab(callback: CallbackQuery, state: FSMContext, pool: WorkerPool):
    """🆎: the next message is variant A, the one after it B (mail_run); 🏆: the latest test's winner as A."""
    if await left_flow(callback, state, PmMailing.message):
        return
    await callback.answer()
    await state.update_data(ab="A")
    winner = await asyncio.to_thread(_winner, pool.storage.home)
    own = choice_kb("mail_winner", [(f"🏆 A = победитель: «{outreach.short(winner[2], 20)}»", "go")]) \
        if winner else None
    await message_of(callback).edit_text(AB_A_ASK, parse_mode="HTML", reply_markup=cancel_kb(PmMailing.message, own))


async def _take_a(message: Message, state: FSMContext, content, source: dict):
    """Variant A kept (its source too: if it wins, it is forwarded again), B asked; the step stays. B's link is
    checked anew: A's let through is not B's."""
    _keep_a(message.chat.id, content)
    await state.update_data(ab="B", a_source=source, link_ok=False, spin_ok=False)
    await message.answer(AB_B_ASK, reply_markup=cancel_kb(PmMailing.message))


@router.callback_query(ChoiceCB.filter(F.scope == "mail_winner"))
async def mail_winner(callback: CallbackQuery, state: FSMContext, pool: WorkerPool):
    """🏆: the winner's message forwarded into the chat — it is seen — and taken as A, as if sent."""
    if await left_flow(callback, state, PmMailing.message):
        return
    if (await state.get_data()).get("ab") != "A":  # A was taken since: a 🏆 left behind
        await stale_tap(callback)
        return
    winner = await asyncio.to_thread(_winner, pool.storage.home)
    if winner is None:
        await callback.answer(WINNER_GONE, show_alert=True)
        return
    try:
        sent, content = await refetch(callback.bot, any_message_of(callback).chat.id, winner[1])
    except TelegramAPIError:  # a network error, a flood wait: the message is there still (refetch)
        await callback.answer(WINNER_RETRY, show_alert=True)
        return
    if sent is None:
        await callback.answer(WINNER_GONE, show_alert=True)
        return
    await callback.answer()
    if content is not None:
        await _take_a(sent[0], state, content, message_source(sent[0], sent if len(sent) > 1 else None))


def _segment(data: dict) -> str:
    """Whom the run was for, as the report names it (a follow-up's: its own `segment`)."""
    if data.get("segment"):
        return data["segment"]
    if data.get("recipients"):
        return f"список ({len(data['recipients'])})"
    return "📚 Вся база" if data["path"] == project_base.WHOLE else os.path.basename(data["path"])


def _has_link(message: Message, album) -> bool:
    """The message (its album's every one) carries a link or an @mention: Telegram marks them in what it delivers."""
    return any(entity.type in LINK_TYPES for m in (album or [message])
               for entity in (*(m.entities or ()), *(m.caption_entities or ())))


async def link_warned(message: Message, album, state: FSMContext, reply_markup=None) -> bool:
    """A link in the mailing's (or the follow-up's: its `reply_markup`) message, not warned of yet: warned now (the
    same message again goes as it is), the step stays."""
    data = await state.get_data()
    if data.get("link_ok") or not _has_link(message, album):
        return False
    await state.update_data(link_ok=True)
    await message.answer(LINK_WARNING, reply_markup=reply_markup or _warned_kb(data))
    return True


def _warned_kb(data: dict):
    """Under a warning of the mailing's message step: its own buttons — but 🆎 while an A/B run's variant is awaited,
    a tap on it would start A anew."""
    return cancel_kb(PmMailing.message) if data.get("ab") else _message_kb()


def _same_text(message: Message, album) -> bool:
    """The message (its album's) has text, none of it in {a|b} variants (rich_message.spin): every recipient gets it
    alike. One of no text (a bare photo) has none to vary."""
    texts = [text for m in (album or [message]) if (text := m.text or getattr(m, "caption", None))]
    return bool(texts) and not any(rich_message.SPIN.search(text) for text in texts)


async def spin_warned(message: Message, album, state: FSMContext, reply_markup=None) -> bool:
    """The mailing's (or the follow-up's: its `reply_markup`) text of no {a|b} variants, not warned of yet: warned now
    (the same message again goes as it is), the step stays."""
    data = await state.get_data()
    if data.get("spin_ok") or not _same_text(message, album):
        return False
    await state.update_data(spin_ok=True)
    await message.answer(SPIN_WARNING, reply_markup=reply_markup or _warned_kb(data), parse_mode="HTML")
    return True


async def night_refused(message, project_id: int, drop) -> bool:
    """▶️ at night (pmmailing.daytime): no run — it would stop at its first send, its analytics' run left behind
    locking its hypothesis (outreach.has_runs) with nothing sent; said, what it holds let go (`drop`). The autopilot
    never starts one at night."""
    if daytime():
        return False
    drop()
    await back_answer(message, f"{night_line()}. Запустите с {outreach.FIRST_HOUR}:00.", MAILING, project_id)
    return True


async def tell_stopped(bot, chat: int, admins, project_id: int, f):
    """A run stopped by its workers' restrictions (`f.stopped`, its function's): the other admins told too, the
    project named — its own chat was told by the run."""
    if f.stopped:
        await tell(bot, set(admins) - {chat}, f"{head(project_label(project_id))}: {html.escape(f.stopped)}",
                   parse_mode="HTML")


def _links(content) -> list[str]:
    """The content's invite links: in its text and under its words (text_link)."""
    return outreach.invite_links(content.text, [getattr(e, "url", None) or "" for e in content.entities or ()])


def start_run(pool: WorkerPool, data: dict, content, planned: int, content_b=None, source: dict | None = None,
               kind: str | None = None) -> int:
    """The run in the project's outreach (its new hypothesis made first): its number. A hypothesis picked but deleted
    since (🧪 Гипотезы): the run is under none, or its sends would be in no part of the report; closed since: under
    none too, its verdict was drawn without them. `content_b`: an A/B run's variant B; `source`: where this message
    (B's) was sent, A's is in `data`. `kind`: outreach.FOLLOWUP for a follow-up's run."""
    home = pool.storage.home
    number = data.get("hypothesis")
    hypothesis = outreach.find_hypothesis(home, number) if number is not None else None
    if hypothesis is None or hypothesis.get("closed"):
        number = None
    if data.get("hypothesis_text"):
        number = outreach.add_hypothesis(home, data["hypothesis_text"], data.get("hypothesis_target"))
    variants = [{"text": c.text or "", "media": len(c.media or ()), "links": _links(c), "source": where}
                for c, where in ((content, data.get("a_source")), (content_b, source))] if content_b else None
    return outreach.add_run(home, number, _segment(data), content.text or "", len(content.media or ()), planned,
                            variants, None if content_b else _links(content), kind)


@router.message(PmMailing.message)
async def mail_run(
    message: Message, state: FSMContext, album, pool: WorkerPool, functions: dict,
    manager: JobManager, settings: Settings, admins=(),
):
    # bail before reading the recipients if a job is running: it couldn't start anyway; the step stays
    if await busy_step(message, manager, MAILING):
        return

    if await link_warned(message, album, state) or await spin_warned(message, album, state):
        return
    data = await state.get_data()
    if data.get("ab") == "A":  # an A/B run's variant A: kept, B asked; the step stays
        content = await build_content(message, album)
        if content is not None:
            await _take_a(message, state, content, message_source(message, album))
        return
    await state.clear()

    async def end(text):  # the run won't start: ⬅️ to where it was started
        if data.get("ab"):
            _drop_a(message.chat.id)
        await back_answer(message, text, MAILING, manager.project_id)

    if not data.get("recipients") and not data.get("path"):  # a stale «Пропускать?» button after a state clear
        await end(STALE_STEP)
        return

    instance, bot_function = resolve(functions, "pmmailing")
    notes = []  # who was left out, the order: in the summary, not a message each

    async def note(text):
        notes.append(text)

    recipients, why = await pick_recipients(data, instance, pool, note)
    if why:
        await end("\n".join([*notes, why]))
        return

    content = await build_content(message, album)
    if content is None or manager.active:  # the run's data is read again with the next message: the step comes back
        await state.set_state(PmMailing.message)
        await state.update_data(**data)
        if content is not None:  # another job took the slot while the message was being read
            content.cleanup()
            await busy_step(message, manager, MAILING)
        return
    content_b = None
    if data.get("ab") == "B":  # this message is B; A was kept (_keep_a)
        content_b, content = content, _pending_a.pop(message.chat.id, None)
        if content is None:
            content_b.cleanup()
            await end(AB_LOST)
            return

    source = message_source(message, album) if content_b or data.get("daily") else None

    def started(run_id):  # 🗓: on by itself from tomorrow, under the hypothesis this run went under (a typed one:
        # made now)
        home = pool.storage.home
        hypothesis = outreach.run_hypothesis(home, run_id) if run_id else data.get("hypothesis")
        autopilot.turn_on(home, autopilot.MAILING, {
            "chat": message.chat.id, "sources": [data["a_source"], source] if content_b else [source],
            "hypothesis": hypothesis, "path": data["path"], "per_day": data.get("limit")})

    drop = functools.partial(_drop, content, content_b)

    async def start():
        if await night_refused(message, manager.project_id, drop):
            return
        await launch(message.bot, message.chat.id, pool, manager, instance, bot_function, data, recipients, content,
                     content_b, source if content_b else None, started if data.get("daily") else None, admins)

    hypothesis = await asyncio.to_thread(hypothesis_line, pool.storage.home, data)
    lines = [f"👥 Кому: {html.escape(_segment(data))} — получателей <b>{len(recipients)}</b>", hypothesis,
             DAILY_LINE if data.get("daily") else DAILY_NO]
    if content_b is not None:
        lines.append("🆎 Два варианта, A и B, — поровну между получателями")
    lines.append(text_line(content) if content_b is None else
                 f"{text_line(content, 'A')}\n{text_line(content_b, 'B')}")
    await ask_go(message, state, PmMailing.confirm, summary(title("pmmailing"), lines, notes), start, drop)


SUMMARY_STALE = "Сводка устарела: получатели могли измениться (стоп-лист, ответы) — запустите заново."
DAILY_LINE = f"🗓 Каждый день — дальше сам, выключить в «{AUTOPILOT}»"


def _drop(content, content_b):
    """The run's message (an A/B run's two) dropped: its downloaded media deleted."""
    content.cleanup()
    if content_b is not None:
        content_b.cleanup()


def summary(name: str, lines: list[str], notes=()) -> str:
    """A run's summary before its ▶️ (_common.ask_go): its title, what it will do (`lines`, HTML), then `notes`
    (plain): who was left out, the order."""
    return "\n".join([f"{head(name)} — проверьте и запустите:", "", *lines,
                      *(["", *(html.escape(n) for n in notes)] if notes else [])])


def hypothesis_line(home: str, data: dict) -> str:
    """The run's hypothesis as its summary names it: a new one typed, an open one picked, or none. Reads the
    outreach file: off the event loop."""
    if data.get("hypothesis_text"):
        goal = outreach.goal_line({"target": data["hypothesis_target"]}) if data.get("hypothesis_target") else None
        return (f"🧪 Гипотеза: новая — «{html.escape(outreach.short(data['hypothesis_text']))}»"
                + (f" · {html.escape(goal)}" if goal else ""))
    found = outreach.find_hypothesis(home, data["hypothesis"]) if data.get("hypothesis") is not None else None
    if found is None:
        return "🧪 Без гипотезы"
    return f"🧪 Гипотеза: #{found['id']} «{html.escape(outreach.short(found['text']))}»"


def text_line(content, variant: str = "") -> str:
    """The message as a run's summary shows it: its text in one line, its media counted."""
    media = f" + медиа: {len(content.media)}" if content.media else ""
    return f"✉️ {variant + ': ' if variant else ''}«{html.escape(outreach.short(content.text))}»{media}"


@router.callback_query(ChoiceCB.filter(F.scope == "run_go"))
async def run_go(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, manager: JobManager):
    """▶️ Запустить under a run's summary (_common.ask_go: 📨, 🔁 followup.py, 📇 audience.py): only at its own step,
    the project's slot free (else said, the summary stays to be tapped again); then the run, once. A summary left
    too long runs nothing: its people were counted when it was shown — the stop list, the answers moved on since."""
    if await state.get_state() != callback_data.value.replace(".", ":"):
        await stale_tap(callback)
        return
    if confirm_expired(callback.message):
        drop_go(any_message_of(callback).chat.id)
        await state.clear()
        await callback.answer(SUMMARY_STALE, show_alert=True)
        await message_of(callback).edit_reply_markup(reply_markup=back_kb(MAILING, manager.project_id))
        return
    if await busy_tap(callback, manager):
        return
    start = take_go(any_message_of(callback).chat.id)
    if start is None:  # the bot restarted since: nothing kept to run
        await state.clear()
        await stale_tap(callback)
        return
    await state.clear()
    await callback.answer()
    await message_of(callback).edit_reply_markup(reply_markup=None)  # one run: the summary stays, as what was started
    await start()


async def pick_recipients(data: dict, instance, pool: WorkerPool, say) -> tuple[list, str | None]:
    """The run's people (`data`: its flow's — a list's `recipients`, or a base's `path` and the `project`'s name; its
    `skip` and `limit`): the gone and the stopped out first, so they take no place in the limit (each said with
    `say`), then the mailed if asked. ([], why) when it won't start: the base unread, no one left."""
    if data.get("recipients"):  # list supplied inline or via an uploaded .txt
        recipients = list(data["recipients"])
    elif data["path"] == project_base.WHOLE:  # 📚: the project's files glued, each person once
        try:
            recipients = await asyncio.to_thread(project_base.merged, data["project"],
                                                 project_base.worker_ids(pool.storage))
        except Exception as err:
            return [], f"⚠️ База не прочитана: {err}"
    else:
        try:
            # off the event loop: a .parquet recipients DB can be large and load_recipients
            # is blocking (pq.read_table), which would otherwise stall the bot's polling loop
            recipients = await asyncio.to_thread(instance.load_recipients, data["path"])
        except Exception as err:
            return [], f"⚠️ Файл не прочитан: {err}"

    def by_stats(rows):  # the gone and the stopped out before the limit: they take no place in it; then the mailed,
        # if asked
        instance.load_stats()
        alive = instance.drop_gone(rows)
        gone = len(rows) - len(alive)
        alive, stopped = stop_list.drop(alive, stop_list.load())
        alive, refused = stop_list.drop(alive, projects.refused_anywhere())  # any project's: no one writes again
        days = instance.settings.cross_project_days
        alive, elsewhere = stop_list.drop(alive, projects.written_elsewhere(pool.storage.home, days))
        alive, inactive = project_base.drop_inactive(alive, instance.settings.inactive_days)
        return (gone, stopped, refused, elsewhere, inactive,
                instance.filter_unsent(alive) if data.get("skip") else alive)

    before = len(recipients)
    try:  # off the event loop, as the base: the stats grow with every recipient ever mailed
        gone, stopped, refused, elsewhere, inactive, recipients = await asyncio.to_thread(by_stats, recipients)
    except Exception as err:
        return [], f"⚠️ Статистика не прочитана: {err}"
    for skipped, label in ((gone, GONE_SKIPPED), (stopped, STOPPED_SKIPPED), (refused, REFUSED_SKIPPED),
                           (elsewhere, ELSEWHERE_SKIPPED.format(days=instance.settings.cross_project_days)),
                           (inactive, INACTIVE_SKIPPED.format(days=instance.settings.inactive_days))):
        if skipped:
            await say(f"{label}: {skipped}")

    def ordering(home):  # the logs read once for both
        sends = outreach.all_sends(home)
        return outreach.source_scores(home, sends=sends), outreach.source_verdicts(sends, datetime.now())

    # Premium first, then the sources whose people answer more, those past guard's bars last: the limit and the caps
    # take them
    scores, p0, burnt = {}, 0.0, {}
    try:
        (scores, p0, by), burnt = await asyncio.to_thread(ordering, pool.storage.home)
    except Exception as err:
        await say(f"⚠️ Порядок по источникам не применён — аналитика не прочитана: {err}")
    else:
        if best := outreach.sources_line(scores, by):
            await say(f"{SOURCES_ORDER[by]} — {best}")
        if burnt:
            await say(BURNT_LAST.format(sources="; ".join(f"{source} — {why}" for source, why in burnt.items())))
    recipients = outreach.rank(recipients, scores, p0, burnt)

    limit = data.get("limit")
    if data.get("pilot"):  # a hypothesis's first run: its pilot (outreach.pilot)
        limit = min(limit or outreach.PILOT_SIZE, outreach.PILOT_SIZE)
    if limit:
        recipients = recipients[:limit]
    if premium := sum(1 for person in recipients if outreach.is_premium(person)):
        await say(f"{PREMIUM_FIRST}: {premium}")

    if not recipients:  # none at all, or none left once the gone, the mailed and the limit are out
        return [], ("Список получателей пуст." if not before else
                    "Некому писать: все уже получали рассылку или недоступны.")
    return recipients, None


async def open_run(report, what: str, started, start, *args) -> int | None:
    """A job's run in the analytics once it starts (`start(*args)`: one that doesn't — no workers — leaves nothing
    there), `started(run_id)` then (the autopilot kept); their failures are said (`what`: whose analytics), never the
    job's."""
    try:
        run_id = await asyncio.to_thread(start, *args)
    except Exception as err:
        run_id = None
        await report(f"⚠️ Аналитика {what} не записывается: {err}")
    if started is not None:
        try:
            await asyncio.to_thread(started, run_id)
        except Exception as err:  # the autopilot not kept: said, the job goes on
            await report(f"⚠️ Автопилот не включён: {err}")
    return run_id


async def launch(bot, chat: int, pool: WorkerPool, manager: JobManager, instance, bot_function, data: dict,
                 recipients: list, content, content_b=None, source_b: dict | None = None, started=None,
                 admins=()) -> bool:
    """The mailing's job in the project's slot (its flow's last step, or ✈️ Автопилот's day): its run in the analytics
    once it starts (`source_b`: where B was sent, an A/B run's), `started(run_id)` then; False if it didn't start.
    Stopped by its workers' restrictions: `admins` told (tell_stopped)."""
    cleanup = functools.partial(_drop, content, content_b)

    async def job(f, report):
        run_id = await open_run(report, "этой рассылки", started, start_run, pool, data, content, len(recipients),
                                content_b, source_b)
        await f.run(recipients, content, report, run_id, content_b)
        await tell_stopped(bot, chat, admins, manager.project_id, f)

    return await manager.run(
        bot, chat, pool, instance, bot_function, job,
        f"Рассылка в ЛС ({len(recipients)}){' 🆎' if content_b else ''}…", cleanup=cleanup,
    )
