"""🗂 Воронка (📮 Входящие' screen, its view) and a lead's card (🔖): the people who answered a mailing, by how
far they went — 💡 interest, 🏅 qualified, 🧾 a link or an invoice sent, 💰 paid (the payments'), ❌ lost with its
reason (modules/outreach.py's stages) — and ⏰ a reminder of one in 1, 3 or 7 days (modules/inbox.py, told by
bot/services/inbox_remind.py). A card opens from 📮 Входящие and from here (in their place, ⬅️ back there), and under a
forwarded reply (a new message, the notice stays)."""
import asyncio
import html
from datetime import datetime

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import LeadCB, ReplyCB
from bot.keyboards.common import button, cancel_kb
from bot.keyboards.menu import nav_button, screen_kb
from bot.routers._common import require_text, stale_tap
from bot.routers.inbox import worker_label
from bot.services import screens
from bot.services.autoreply import LEAD
from bot.services.delegation import WorkerPool
from bot.services.screens import head
from bot.services.workspaces import Workspace
from bot.states import LeadReason
from modules import inbox, outreach
from modules.registry import FUNNEL, HYPOTHESES, INBOX

router = Router()

SHOWN = 10  # leads on the screen: a due ⏰ first, then the longest at their stage
TEXT = 300  # of the person's last message, on the card
REMIND_DAYS = (1, 3, 7)
ORIGINS = {"ib": INBOX, "fn": FUNNEL}  # where a card opened in place goes back to
MAX_REASON = 100
NO_BUTTONS = "⚠️ Имя файла сессии воркера слишком длинное для кнопок стадий и напоминаний — переименуйте файл."
# its own buttons, each with what it does (screens.screen_text's `own`): a lead's, by its number in the list
OWN_BUTTONS = (("🔖 N", f"карточка лида: стадия, ⏰ напоминание в выбранный день, ответ — она же открывается из "
                        f"«{INBOX}» и под пересланным ответом"),)


def _who(home: str, worker: str, user: int) -> str:
    return outreach.who({"username": outreach.usernames(home).get((worker, user)), "user": user})


def _stage_text(home: str, worker: str, user: int) -> str:
    paid = outreach.paid_pairs(home).get((worker, user))
    if paid:
        return outreach.PAID_STAGE + (f" {outreach.money(paid['amount'])}" if paid.get("amount") else "")
    stage = outreach.lead_stages(home).get((worker, user))
    if not stage:
        return "не отмечена"
    reason = f" — {stage['reason']}" if stage.get("reason") else ""
    return f"{outreach.STAGES[stage['stage']]}{reason} (с {stage['at'][:16]})"


def card(pool: WorkerPool, project: int, worker: str, user: int, origin: str) -> tuple[str, InlineKeyboardMarkup]:
    """(text, keyboard) of the lead's card: who, its stage, its ⏰, what they wrote last; the stages' buttons (the
    current one ✅), ⏰ 1/3/7 days, ✍️ Ответить, ⬅️ to where it was opened."""
    home = pool.storage.home
    said = [m for m in outreach.dialogs(home) if m["worker"] == worker and m["user"] == user and m.get("dir") != "out"]
    remind = inbox.reminder(home, worker, user)
    who, label = html.escape(_who(home, worker, user)), html.escape(worker_label(pool, worker))
    lines = [f"{head(LEAD)} — {who} · воркер {label}", "",
             f"Стадия: <b>{html.escape(_stage_text(home, worker, user))}</b>"]
    if remind:
        lines.append(f"⏰ Напомню: {remind[:16]}")
    if said:
        lines.append(f"Последнее от него: <i>«{html.escape(outreach.short(said[-1]['text'], TEXT))}»</i>")

    def cb(action: str, value: str = "") -> LeadCB:
        return LeadCB(project=project, worker=worker, user=user, action=action, value=value, origin=origin)

    stage = outreach.lead_stages(home).get((worker, user), {}).get("stage")
    try:
        marks = [button(("✅ " if stage == key else "") + label, cb("lost" if key == outreach.LOST else "stage", key))
                 for key, label in outreach.STAGES.items()]
        rows = [marks[:2], marks[2:], [button(f"⏰ {days} дн.", cb("remind", str(days))) for days in REMIND_DAYS]]
    except ValueError:  # a hand-placed .session's long name: its 🔖 fits a button's 64 bytes, these not
        rows = []
        lines.append(NO_BUTTONS)
    rows.append([button("✍️ Ответить", ReplyCB(project=project, worker=worker, user=user))])
    if origin in ORIGINS:
        rows.append([nav_button("⬅️ Назад", ORIGINS[origin], project)])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def _view(pool: WorkerPool, project: int, leads: list[dict], counts: dict, now: datetime
          ) -> tuple[str, InlineKeyboardMarkup]:
    shown = [*outreach.STEPS, outreach.PAID_STAGE, outreach.LOST]
    header = "\n\n".join([
        screens.title_line(FUNNEL, screens.project_name(project)),
        " · ".join(f"{outreach.STAGES.get(key, key)} {counts[key]}" for key in shown),
        f"В работе: <b>{len(leads)}</b>" if leads else "Лидов в работе нет: отметьте стадию в карточке 🔖 того, кто "
                                                      "ответил."])
    lines = [screens.screen_text(FUNNEL, header, own=OWN_BUTTONS if leads else ()), *([""] if leads else [])]
    at = now.strftime(outreach.TIME_FORMAT)
    buttons = []
    for number, lead in enumerate(leads[:SHOWN], 1):
        remind = (" · ⏰ пора" if lead["remind"] <= at else f" · ⏰ {lead['remind'][:16]}") if lead["remind"] else ""
        lines.append(f"{number}. {html.escape(outreach.who(lead))} · "
                     f"{html.escape(worker_label(pool, lead['worker']))} · "
                     f"{outreach.STAGES[lead['stage']]} с {lead['at'][:10]}{remind}")
        try:
            buttons.append(button(f"🔖 {number}", LeadCB(project=project, worker=lead["worker"], user=lead["user"],
                                                       action="card", origin="fn")))
        except ValueError:  # a hand-placed .session's long name: past a button's 64 bytes, its line without one
            pass
    if len(leads) > SHOWN:
        lines.append(f"…и ещё {len(leads) - SHOWN}")
    lines += ["", f"<i>💰 — по оплатам (отметка или Toolsy). Конверсия по стадиям — в «{html.escape(HYPOTHESES)}».</i>"]
    own = [buttons[i:i + 5] for i in range(0, len(buttons), 5)]
    return "\n".join(lines), screen_kb(FUNNEL, project, own=own)


def _numbers(home: str) -> tuple[list[dict], dict]:
    return inbox.leads(home), inbox.counts(home)


@screens.view(FUNNEL)
async def funnel_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace, **_):
    leads, counts = await asyncio.to_thread(_numbers, pool.storage.home)  # the logs read off the event loop
    text, markup = _view(pool, workspace.project_id, leads, counts, datetime.now())
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


async def _show(callback: CallbackQuery, data: LeadCB, pool: WorkerPool, new: bool = False):
    text, markup = await asyncio.to_thread(card, pool, data.project, data.worker, data.user, data.origin)
    send = callback.message.answer if new else callback.message.edit_text
    await send(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(LeadCB.filter(F.action == "card"))
async def lead_card(callback: CallbackQuery, callback_data: LeadCB, pool: WorkerPool):
    """🔖: in the screen's place (📮, 🗂), or a new message under a forwarded reply."""
    await callback.answer()
    await _show(callback, callback_data, pool, new=callback_data.origin not in ORIGINS)


@router.callback_query(LeadCB.filter(F.action == "stage"))
async def lead_stage(callback: CallbackQuery, callback_data: LeadCB, pool: WorkerPool):
    if callback_data.value not in outreach.STEPS:  # a button of another version's message
        await stale_tap(callback)
        return
    await asyncio.to_thread(outreach.log_stage, pool.storage.home, callback_data.worker, callback_data.user,
                            callback_data.value)
    await callback.answer(f"{outreach.STAGES[callback_data.value]} ✅")
    await _show(callback, callback_data, pool)


@router.callback_query(LeadCB.filter(F.action == "lost"))
async def lead_lost(callback: CallbackQuery, callback_data: LeadCB):
    """❌: why, in the card's place — a reason of LOST_REASONS, or ✏️ one typed; ⬅️ the card."""
    await callback.answer()

    def cb(action: str, value: str = "") -> LeadCB:
        return LeadCB(project=callback_data.project, worker=callback_data.worker, user=callback_data.user,
                      action=action, value=value, origin=callback_data.origin)

    rows = [[button(reason, cb("why", str(i))) for i, reason in enumerate(outreach.LOST_REASONS)],
            [button("✏️ Своя причина", cb("why", "custom"))], [button("✖️ Отмена", cb("card"))]]
    await callback.message.edit_text(f"{head(outreach.STAGES[outreach.LOST])} — почему?", parse_mode="HTML",
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(LeadCB.filter(F.action == "why"))
async def lead_why(callback: CallbackQuery, callback_data: LeadCB, state: FSMContext, pool: WorkerPool):
    if callback_data.value == "custom":  # typed, as a new message: the reasons stay
        await callback.answer()
        await state.clear()  # an abandoned flow's data must not reach this one
        await state.set_state(LeadReason.text)
        await state.update_data(lead=callback_data.pack())
        await callback.message.answer(f"{head(outreach.STAGES[outreach.LOST])} — причина одним сообщением:",
                                      parse_mode="HTML", reply_markup=cancel_kb(LeadReason.text))
        return
    if not callback_data.value.isdigit() or int(callback_data.value) >= len(outreach.LOST_REASONS):
        await stale_tap(callback)
        return
    reason = outreach.LOST_REASONS[int(callback_data.value)]
    await asyncio.to_thread(outreach.log_stage, pool.storage.home, callback_data.worker, callback_data.user,
                            outreach.LOST, reason)
    await callback.answer(f"{outreach.STAGES[outreach.LOST]}: {reason}")
    await _show(callback, callback_data, pool)


@router.message(LeadReason.text)
async def lead_reason_typed(message: Message, state: FSMContext, pool: WorkerPool):
    reason = await require_text(message)
    if reason is None:
        return
    lead = LeadCB.unpack((await state.get_data())["lead"])
    await state.clear()
    await asyncio.to_thread(outreach.log_stage, pool.storage.home, lead.worker, lead.user, outreach.LOST,
                            " ".join(reason.split())[:MAX_REASON])
    text, markup = await asyncio.to_thread(card, pool, lead.project, lead.worker, lead.user, "")
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(LeadCB.filter(F.action == "remind"))
async def lead_remind(callback: CallbackQuery, callback_data: LeadCB, pool: WorkerPool):
    if not callback_data.value.isdigit():
        await stale_tap(callback)
        return
    at = await asyncio.to_thread(inbox.remind, pool.storage.home, callback_data.worker, callback_data.user,
                                 int(callback_data.value))
    await callback.answer(f"⏰ Напомню {at[:16]}")
    await _show(callback, callback_data, pool)
