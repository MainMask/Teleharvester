"""🔁 Дожим, from a project's 📣 Рассылки (bot/routers/projects/card.py): one more message to the people the
mailing wrote to who never answered — after how many days, to whom (read and silent, not read, both), under which 🧪
hypothesis, 🗓 every day by itself or only now, then the message. Each from the worker that wrote to them, in that chat
(functions/followup.py); its replies count for its run (modules/outreach.py), so 🧪 shows what the follow-up adds."""
import asyncio
import html
import os

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB
from bot.keyboards.common import cancel_kb, choice_kb
from bot.routers._common import (SEND_MESSAGE_PROMPT, STALE_STEP, back_answer, build_content, busy_step,
                                 require_text, resolve, stale_tap)
from bot.routers.mailing import daily_kb, hypothesis_step, message_source, picked_hypothesis, start_run
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.screens import head
from bot.states import FollowUp
from modules import autopilot, outreach, stop_list
from modules.registry import AUTOPILOT, MAILING, title

router = Router()

DAYS = ("2", "3", "5", "7")
WHO = {outreach.FOLLOW_READ: "👁 Прочитали и молчат", outreach.FOLLOW_UNREAD: "🙈 Не прочитали",
       outreach.FOLLOW_ALL: "📭 Все без ответа"}
WHO_SHORT = {outreach.FOLLOW_READ: "прочитали", outreach.FOLLOW_UNREAD: "не прочитали",
             outreach.FOLLOW_ALL: "все без ответа"}
DAYS_ASK = (" — одно повторное сообщение тем, кто не ответил на рассылку, от того же воркера в тот же чат. "
            "Через сколько дней после рассылки? Выберите или пришлите число:")
WHO_ASK = ("Кому? Число — сколько людей подходит сейчас (кто в стоп-листе, уже ответил или уже получил дожим — "
           "не в счёте). «Прочитали» — по двум галочкам, замеченным при проверке ответов.")
DAILY_ASK = ("<b>🗓 Каждый день?</b> Дожим будет сам раз в день с 10 до 21 (в час, когда лучше отвечают), писать "
             "тем, у кого подошёл срок, — по мере того как рассылка пишет новым людям. Выключить — "
             f"«{AUTOPILOT}».")
NONE_DUE = "Сейчас дожимать некого: никто не подходит под эти условия."
NONE_TODAY = "🗓 Автопилот дожима включён. Сегодня дожимать некого — проверит завтра."


def worker_files(pool: WorkerPool) -> set[str]:
    """The project's workers by their session files' names (a .session worker too). On the event loop: a thread
    reading the pool while a worker is added or removed would fail."""
    return {os.path.basename(path) for path in pool.storage.full_sessions}


def candidates(home: str, workers: set[str], days: float) -> list[dict]:
    """Whom a follow-up may write to (outreach.followup_candidates), only those of a worker still in the project
    (`workers`: worker_files) and not on the stop list."""
    people = [p for p in outreach.followup_candidates(home, days) if p["worker"] in workers]
    return stop_list.drop(people, stop_list.load())[0]


def due(home: str, workers: set[str], days: float, who: str) -> tuple[list[dict], dict]:
    """(whom the follow-up writes to: candidates picked by `who`; {"<user_id>": the session file of the worker that
    mailed them} — FollowupFunc's `assigned`)."""
    people = outreach.pick(candidates(home, workers, days), who)
    return people, {str(p["user_id"]): p["worker"] for p in people}


def segment(days: float, who: str) -> str:
    """The follow-up's run, as the report names whom it was for."""
    return f"🔁 Дожим: {WHO_SHORT[who]}, через {days:g} дн."


async def ask(message: Message, state: FSMContext):
    """The flow's first step (the card's 🔁 Дожим): after how many days."""
    await state.clear()  # an abandoned flow's data must not reach this one
    await state.set_state(FollowUp.days)
    await message.answer(head(title("followup")) + DAYS_ASK, parse_mode="HTML", reply_markup=cancel_kb(
        FollowUp.days, choice_kb("fu_days", [(f"{d} дн.", d) for d in DAYS], widths=(4,))))


async def _ask_who(say, state: FSMContext, pool: WorkerPool, days: float):
    await state.update_data(days=days)
    await state.set_state(FollowUp.who)
    found = await asyncio.to_thread(candidates, pool.storage.home, worker_files(pool), days)  # read once for the three
    counts = {who: len(outreach.pick(found, who)) for who in WHO}
    await say(WHO_ASK, reply_markup=cancel_kb(FollowUp.who, choice_kb(
        "fu_who", [(f"{label} · {counts[who]}", who) for who, label in WHO.items()])))


@router.callback_query(FollowUp.days, ChoiceCB.filter(F.scope == "fu_days"))
async def followup_days(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool):
    if callback_data.value not in DAYS:  # a button of another version's message
        await stale_tap(callback)
        return
    await callback.answer()
    await _ask_who(callback.message.edit_text, state, pool, float(callback_data.value))


@router.message(FollowUp.days)
async def followup_days_typed(message: Message, state: FSMContext, pool: WorkerPool):
    raw = await require_text(message)
    if raw is None:  # asked for text already
        return
    try:
        days = float(raw.replace(",", "."))
    except ValueError:
        days = 0
    if not 1 <= days <= 365:
        await message.answer("Нужно число дней от 1 до 365, например 3. Пришлите ещё раз:")
        return
    await _ask_who(message.answer, state, pool, days)


@router.callback_query(FollowUp.who, ChoiceCB.filter(F.scope == "fu_who"))
async def followup_who(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, pool: WorkerPool):
    if callback_data.value not in WHO:  # a button of another version's message
        await stale_tap(callback)
        return
    await callback.answer()
    await state.update_data(who=callback_data.value)
    await state.set_state(FollowUp.hypothesis)
    text, markup = hypothesis_step(pool, FollowUp.hypothesis, "fu_hyp")
    await callback.message.edit_text(text, reply_markup=markup)


async def _ask_daily(say, state: FSMContext, before: str = ""):
    await state.set_state(FollowUp.daily)
    await say(before + DAILY_ASK, parse_mode="HTML", reply_markup=daily_kb(FollowUp.daily, "fu_daily"))


@router.callback_query(FollowUp.hypothesis, ChoiceCB.filter(F.scope == "fu_hyp"))
async def followup_hypothesis(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    await callback.answer()
    await state.update_data(hypothesis=picked_hypothesis(callback_data.value), hypothesis_text=None)
    await _ask_daily(callback.message.edit_text, state)


@router.message(FollowUp.hypothesis)
async def followup_new_hypothesis(message: Message, state: FSMContext):
    """A new hypothesis typed: made when the run starts (a flow left before it makes none)."""
    text = await require_text(message)
    if text is None:
        return
    await state.update_data(hypothesis=None, hypothesis_text=text)
    await _ask_daily(message.answer, state, f"🧪 Новая гипотеза: «{html.escape(text)}».\n\n")


@router.callback_query(FollowUp.daily, ChoiceCB.filter(F.scope == "fu_daily"))
async def followup_daily(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    await callback.answer()
    await state.update_data(daily=callback_data.value == "yes")
    await state.set_state(FollowUp.message)
    await callback.message.edit_text(SEND_MESSAGE_PROMPT, reply_markup=cancel_kb(FollowUp.message))


def _autopilot_on(pool: WorkerPool, data: dict, chat: int, source: dict, run_id: int | None):
    """🗓: the follow-up on by itself from tomorrow, under the hypothesis its run went under (one typed and no run
    today: made now)."""
    home = pool.storage.home
    if run_id:
        hypothesis = outreach.run_hypothesis(home, run_id)
    elif data.get("hypothesis_text"):
        hypothesis = outreach.add_hypothesis(home, data["hypothesis_text"])
    else:
        hypothesis = data.get("hypothesis")
    autopilot.turn_on(home, autopilot.FOLLOWUP, {"chat": chat, "sources": [source], "hypothesis": hypothesis,
                                                 "days": data["days"], "who": data["who"]})


@router.message(FollowUp.message)
async def followup_run(message: Message, state: FSMContext, album, pool: WorkerPool, functions: dict,
                       manager: JobManager):
    if manager.active:  # it couldn't start anyway; the step stays
        await busy_step(message, manager, MAILING)
        return
    data = await state.get_data()
    if "who" not in data:  # a step whose flow is gone
        await state.clear()
        await back_answer(message, STALE_STEP, MAILING, manager.project_id)
        return
    people, assigned = await asyncio.to_thread(due, pool.storage.home, worker_files(pool), data["days"], data["who"])
    if not people and not data.get("daily"):
        await state.clear()
        await back_answer(message, NONE_DUE, MAILING, manager.project_id)
        return

    content = await build_content(message, album)
    if content is None or manager.active:  # the step stays: the message is read again with the next one
        if content is not None:
            content.cleanup()
            await busy_step(message, manager, MAILING)
        return
    await state.clear()
    source = message_source(message, album)
    if not people:  # on by itself from tomorrow: nobody due today
        content.cleanup()
        await asyncio.to_thread(_autopilot_on, pool, data, message.chat.id, source, None)
        await back_answer(message, NONE_TODAY, MAILING, manager.project_id)
        return

    started = (lambda run_id: _autopilot_on(pool, data, message.chat.id, source, run_id)) if data.get("daily") else None
    await launch(message.bot, message.chat.id, pool, manager, functions, data, people, assigned, content, started)


async def launch(bot, chat: int, pool: WorkerPool, manager: JobManager, functions: dict, data: dict, people: list,
                 assigned: dict, content, started=None) -> bool:
    """The follow-up's job in the project's slot (its flow's last step, or ✈️ Автопилот's day): its run in the analytics
    once it starts (kind FOLLOWUP: never followed up again), `started(run_id)` then; False if it didn't start."""
    instance, bot_function = resolve(functions, "followup")
    run_data = {**data, "segment": segment(data["days"], data["who"])}

    async def job(f, report):
        try:
            run_id = await asyncio.to_thread(start_run, pool, run_data, content, len(people), None, None,
                                             outreach.FOLLOWUP)
        except Exception as err:
            run_id = None
            await report(f"⚠️ Аналитика этого дожима не записывается: {err}")
        if started is not None:
            try:
                await asyncio.to_thread(started, run_id)
            except Exception as err:  # the autopilot not kept: said, the follow-up goes on
                await report(f"⚠️ Автопилот не включён: {err}")
        await f.run(people, content, report, run_id, assigned=assigned, who=data["who"])

    return await manager.run(bot, chat, pool, instance, bot_function, job, f"🔁 Дожим ({len(people)})…",
                             cleanup=content.cleanup)
