"""📨 Рассылка, from a project's 📣 Рассылки (bot/routers/projects/card.py): personal messages to a
base's people or a list, with its stats (who was mailed already, who is gone)."""
import asyncio
import html
import os

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB
from bot.keyboards.common import cancel_kb, choice_kb, yes_no_kb
from bot.routers._common import (MAX_RECIPIENTS_FILE_SIZE, SEND_MESSAGE_PROMPT, STALE_STEP, back_answer,
                                 build_content, busy_step, download, left_flow, offer_bases, picked_base,
                                 refetch, require_text, resolve, stale_tap)
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.screens import head
from bot.states import PmMailing
from functions.pmmailing import GONE_SKIPPED, SKIP_ASK, PmMailingFunc
from modules import autopilot, outreach, project_base, projects, stop_list
from modules.registry import AUTOPILOT, HYPOTHESES, MAILING, title
from modules.settings import Settings

router = Router()

DEFAULT_TARGETS = "assets/targets.txt"
LIMIT_ASK = "Сколько получателей? Пришлите число или нажмите «♾ Все»:"
HYPOTHESIS_ASK = ("🧪 К какой гипотезе относится эта рассылка? Выберите ниже или пришлите новую одним сообщением, "
                  "например: «Если начать с вопроса о канале, ответят 8% вместо 5%, потому что это не похоже на "
                  f"спам». Цифры по гипотезам — в «{HYPOTHESES}».")
NO_HYPOTHESIS_VALUE = "none"  # «Без гипотезы»'s button
SHOWN_HYPOTHESIS = 50  # of a hypothesis's text, on its button
HYPOTHESIS_BUTTONS = 20  # the newest open ones: the older ones are closed in 🧪 Гипотезы
AB_BUTTON = "🆎 Два варианта (A/B)"
AB_A_ASK = ("🆎 A/B-тест: каждому получателю случайно достанется вариант A или B, каждый воркер шлёт оба — разница "
            "будет в тексте, а не в базе или времени. Пришлите вариант A (контроль — текущий текст):")
AB_B_ASK = ("✅ Вариант A сохранён. Пришлите вариант B — меняйте одну вещь (первую строку, длину, медиа или призыв), "
            "иначе не будет понятно, что сработало:")
AB_LOST = "⚠️ Вариант A потерян (бот перезапускался) — запустите рассылку заново."
DAILY_YES, DAILY_NO = "🗓 Да, каждый день", "▶️ Только сейчас"
DAILY_ASK = ("<b>🗓 Каждый день?</b> Рассылка будет сама продолжаться по этой базе раз в день с 10 до 21 (в час, "
             "когда лучше отвечают), — новым людям (кому уже писали, пропускаются), сколько указано выше, но не больше "
             f"дневного лимита воркеров, пока база не кончится. Выключить — «{AUTOPILOT}».")
DAILY_NO_CAP = ("Без числа получателей и без дневного лимита на аккаунт (⚙️ Настройки) автопилот разослал бы всю базу "
                "за день. Начните заново и укажите, сколько получателей в день.")
STOPPED_SKIPPED = "🚫 Пропущено из стоп-листа (просили не писать)"
ELSEWHERE_SKIPPED = "🔀 Пропущено — им писал другой проект за {days} дн."
SOURCES_ORDER = {outreach.LEADS: "🏆 Сначала люди из источников, где чаще отвечают",
                 outreach.REVENUE: "🏆 Сначала люди из источников, где больше выручка на отправку"}
WINNER_GONE = "Сообщение-победитель недоступно (удалено из чата?) — пришлите вариант A сами."
WINNER_RETRY = "Telegram не ответил — нажмите «🏆» ещё раз."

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
                      "одному @username, ссылке t.me или номеру на строку (или путь к .parquet/.txt на сервере):",
                      project, whole, bases, DEFAULT_TARGETS)


@router.callback_query(PmMailing.path, ChoiceCB.filter(F.scope == "mail_base"))
async def mail_base(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    path = picked_base(await state.get_data(), callback_data.value, DEFAULT_TARGETS)  # 📚: read when the run starts
    if path is None:
        await stale_tap(callback)
        return
    await callback.answer()
    await state.update_data(path=path, recipients=None)  # the last choice wins: a list sent before
    await callback.message.edit_text(SKIP_ASK, reply_markup=cancel_kb(PmMailing.path, yes_no_kb("mail_skip")))


@router.message(PmMailing.path)
async def mail_path(message: Message, state: FSMContext):
    if message.document is not None:
        name = (message.document.file_name or "").lower()
        if name.endswith(".parquet"):
            await message.answer("Для .parquet нужен путь к файлу на сервере, не загрузка. Пришлите ещё раз:")
            return
        if (message.document.file_size or 0) > MAX_RECIPIENTS_FILE_SIZE:
            await message.answer("Файл слишком большой. Пришлите .txt поменьше или путь к нему:")
            return
        if (data := await download(message, message.document)) is None:
            return
        recipients = PmMailingFunc.parse_list(data.decode("utf-8-sig", "replace").splitlines())
        if not recipients:
            await message.answer("В файле нет получателей. Пришлите ещё раз:")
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
                await message.answer("Пустой список. Пришлите ещё раз:")
                return
            await state.update_data(recipients=recipients, path=None)

    await message.answer(SKIP_ASK, reply_markup=cancel_kb(PmMailing.path, yes_no_kb("mail_skip")))


@router.callback_query(ChoiceCB.filter(F.scope == "mail_skip"))
async def mail_skip(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    if await left_flow(callback, state, PmMailing.path):
        return
    await state.update_data(skip=callback_data.value == "yes")
    await state.set_state(PmMailing.limit)
    await callback.message.edit_text(LIMIT_ASK, reply_markup=cancel_kb(PmMailing.limit, choice_kb(
        "mail_all", [("♾ Все", "all")])))
    await callback.answer()


def hypothesis_step(pool: WorkerPool, step=PmMailing.hypothesis, scope: str = "mail_hyp"):
    """The 🧪 step's question and buttons (`scope`'s, at `step`: the mailing's, or the follow-up's): the project's open
    hypotheses (modules/outreach.py), newest first, then «Без гипотезы» — that alone with its file broken by hand
    (never rewritten then: its hypotheses would be lost)."""
    try:
        hypotheses, note = outreach.open_hypotheses(pool.storage.home)[::-1][:HYPOTHESIS_BUTTONS], ""
    except ValueError as err:
        hypotheses, note = [], f"\n\n⚠️ {outreach.STATE_NAME} не читается ({err}): рассылка пойдёт без гипотезы."
    options = [(f"#{h['id']} {h['text'][:SHOWN_HYPOTHESIS]}", str(h["id"])) for h in hypotheses]
    options.append((outreach.NO_HYPOTHESIS, NO_HYPOTHESIS_VALUE))
    return HYPOTHESIS_ASK + note, cancel_kb(step, choice_kb(scope, options))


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
    await callback.message.edit_text(text, reply_markup=markup)


@router.message(PmMailing.limit)
async def mail_limit(message: Message, state: FSMContext, pool: WorkerPool):
    raw = (message.text or "").strip()
    # only «♾ Все» (or an explicit "-", as before it) means "everyone": a typo must not turn into a mass mailing
    if raw != "-" and not (raw.isdecimal() and int(raw) > 0):
        await message.answer("Нужно положительное число — или «♾ Все» выше. Пришлите ещё раз:")
        return
    await state.update_data(limit=None if raw == "-" else int(raw))
    await state.set_state(PmMailing.hypothesis)
    text, markup = hypothesis_step(pool)
    await message.answer(text, reply_markup=markup)


async def _after_hypothesis(say, state: FSMContext, before: str = ""):
    """The step after 🧪: for a base (its people go on to the next ones day by day), 🗓 Каждый день first; for a list,
    the message. `say`: how the step is shown (edit or a new message); `before`: a line above it."""
    if (await state.get_data()).get("path"):
        await state.set_state(PmMailing.daily)
        await say(html.escape(before) + DAILY_ASK, parse_mode="HTML",
                  reply_markup=daily_kb(PmMailing.daily, "mail_daily"))
        return
    await state.set_state(PmMailing.message)
    await say(before + SEND_MESSAGE_PROMPT, reply_markup=_message_kb())


@router.callback_query(PmMailing.hypothesis, ChoiceCB.filter(F.scope == "mail_hyp"))
async def mail_hypothesis(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    """An open hypothesis, or none: the run's sends are counted under it."""
    await callback.answer()
    await state.update_data(hypothesis=picked_hypothesis(callback_data.value), hypothesis_text=None)
    await _after_hypothesis(callback.message.edit_text, state)


@router.message(PmMailing.hypothesis)
async def mail_new_hypothesis(message: Message, state: FSMContext):
    """A new hypothesis typed: made when the run starts (a mailing left before it makes none)."""
    text = await require_text(message)
    if text is None:
        return
    await state.update_data(hypothesis=None, hypothesis_text=text)
    await _after_hypothesis(message.answer, state, f"🧪 Новая гипотеза: «{text}».\n\n")


@router.callback_query(PmMailing.daily, ChoiceCB.filter(F.scope == "mail_daily"))
async def mail_daily(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, settings: Settings):
    """🗓: the run goes on by itself every day (modules/autopilot.py) — never the whole base in a day: «♾ Все» with
    no daily cap per worker is refused."""
    daily = callback_data.value == "yes"
    if daily and not (await state.get_data()).get("limit") and not settings.per_account_daily:
        await callback.answer(DAILY_NO_CAP, show_alert=True)
        return
    await callback.answer()
    await state.update_data(daily=daily)
    await state.set_state(PmMailing.message)
    await callback.message.edit_text(SEND_MESSAGE_PROMPT, reply_markup=_message_kb())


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
    own = choice_kb("mail_winner", [(f"🏆 A = победитель: «{outreach.short(winner[2])}»", "go")]) if winner else None
    await callback.message.edit_text(AB_A_ASK, reply_markup=cancel_kb(PmMailing.message, own))


async def _take_a(message: Message, state: FSMContext, content, source: dict):
    """Variant A kept (its source too: if it wins, it is forwarded again), B asked; the step stays."""
    _keep_a(message.chat.id, content)
    await state.update_data(ab="B", a_source=source)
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
        sent, content = await refetch(callback.bot, callback.message.chat.id, winner[1])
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
        number = outreach.add_hypothesis(home, data["hypothesis_text"])
    variants = [{"text": c.text or "", "media": len(c.media or ()), "links": _links(c), "source": where}
                for c, where in ((content, data.get("a_source")), (content_b, source))] if content_b else None
    return outreach.add_run(home, number, _segment(data), content.text or "", len(content.media or ()), planned,
                            variants, None if content_b else _links(content), kind)


@router.message(PmMailing.message)
async def mail_run(
    message: Message, state: FSMContext, album, pool: WorkerPool, functions: dict,
    manager: JobManager, settings: Settings,
):
    # bail before reading the recipients if a job is running: it couldn't start anyway; the step stays
    if manager.active:
        await busy_step(message, manager, MAILING)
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
    recipients, why = await pick_recipients(data, instance, pool, message.answer)
    if why:
        await end(why)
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

    await launch(message.bot, message.chat.id, pool, manager, instance, bot_function, data, recipients, content,
                 content_b, source if content_b else None, started if data.get("daily") else None)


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
        days = instance.settings.cross_project_days
        alive, elsewhere = stop_list.drop(alive, projects.written_elsewhere(pool.storage.home, days))
        return gone, stopped, elsewhere, instance.filter_unsent(alive) if data.get("skip") else alive

    before = len(recipients)
    try:  # off the event loop, as the base: the stats grow with every recipient ever mailed
        gone, stopped, elsewhere, recipients = await asyncio.to_thread(by_stats, recipients)
    except Exception as err:
        return [], f"⚠️ Статистика не прочитана: {err}"
    if gone:
        await say(f"{GONE_SKIPPED}: {gone}")
    if stopped:
        await say(f"{STOPPED_SKIPPED}: {stopped}")
    if elsewhere:
        await say(f"{ELSEWHERE_SKIPPED.format(days=instance.settings.cross_project_days)}: {elsewhere}")

    try:  # the sources whose people answer more first: the limit and the daily caps take them
        scores, p0, by = await asyncio.to_thread(outreach.source_scores, pool.storage.home)
    except Exception as err:
        await say(f"⚠️ Порядок по источникам не применён — аналитика не прочитана: {err}")
    else:
        if scores:
            recipients = outreach.rank(recipients, scores, p0)
            if best := outreach.sources_line(scores, by):
                await say(f"{SOURCES_ORDER[by]} — {best}")

    if data.get("limit"):
        recipients = recipients[: data["limit"]]

    if not recipients:  # none at all, or none left once the gone, the mailed and the limit are out
        return [], ("Список получателей пуст." if not before else
                    "Некому писать: все уже получали рассылку или недоступны.")
    return recipients, None


async def launch(bot, chat: int, pool: WorkerPool, manager: JobManager, instance, bot_function, data: dict,
                 recipients: list, content, content_b=None, source_b: dict | None = None, started=None) -> bool:
    """The mailing's job in the project's slot (its flow's last step, or ✈️ Автопилот's day): its run in the analytics
    once it starts (`source_b`: where B was sent, an A/B run's), `started(run_id)` then; False if it didn't start."""
    def cleanup():
        content.cleanup()
        if content_b is not None:
            content_b.cleanup()

    async def job(f, report):
        """The run in the analytics once it starts (one that doesn't — no workers — leaves nothing there): its
        failure is said, never the mailing's."""
        try:
            run_id = await asyncio.to_thread(start_run, pool, data, content, len(recipients), content_b, source_b)
        except Exception as err:
            run_id = None
            await report(f"⚠️ Аналитика этой рассылки не записывается: {err}")
        if started is not None:
            try:
                await asyncio.to_thread(started, run_id)
            except Exception as err:  # the autopilot not kept: said, the mailing goes on
                await report(f"⚠️ Автопилот не включён: {err}")
        await f.run(recipients, content, report, run_id, content_b)

    return await manager.run(
        bot, chat, pool, instance, bot_function, job,
        f"Рассылка в ЛС ({len(recipients)}){' 🆎' if content_b else ''}…", cleanup=cleanup,
    )
