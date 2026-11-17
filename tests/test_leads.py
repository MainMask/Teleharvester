"""📊 The leads' way after their answer: the stages marked (modules/outreach.py's log and 🧪's funnel), their ⏰
(modules/inbox.py, told by bot/services/inbox_remind.py), 🗂 Воронка and a lead's card (bot/routers/leads.py)."""
import asyncio
import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import LeadCB
from bot.routers import leads
from bot.services import inbox_remind
from bot.states import LeadReason
from modules import inbox, outreach

import conftest
from fakes import Callback, Message, State, button_texts

W = "w.jsession"
NOW = datetime.now()


def _at(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime(outreach.TIME_FORMAT)


def _log(home, name, entries):
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, name), "a", encoding="utf-8") as fileobj:
        fileobj.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))


@pytest.fixture
def home():
    """The worker wrote to 1 (@ann) … 4; 1, 2 and 3 answered."""
    home = conftest.home()
    _log(home, outreach.SENDS_NAME, [{"run": 1, "worker": W, "user": u, "username": "ann" if u == 1 else None,
                                      "at": _at(5), "msg": 10} for u in (1, 2, 3, 4)])
    _log(home, outreach.DIALOGS_NAME, [{"worker": W, "user": u, "at": _at(4), "text": f"ответ {u}"} for u in (1, 2, 3)])
    return home


def _pool(home):
    return ns(storage=ns(home=home, directory=os.path.join(home, "sessions"),
                         usernames={os.path.join(home, "sessions", W): "worker1"}))


def _cb(action, user=1, value="", origin="fn"):
    return LeadCB(project=7, worker=W, user=user, action=action, value=value, origin=origin)


# --- the stages and the funnel ----------------------------------------------------------------------------------

def test_the_funnel_counts_how_far_the_answered_went_a_payer_through_every_step(home):
    assert outreach.stats(home)[None]["funnel"] is None  # no stage marked yet: no funnel line
    outreach.log_stage(home, W, 1, outreach.INVOICE)
    outreach.log_stage(home, W, 2, outreach.QUALIFIED)
    outreach.log_stage(home, W, 2, outreach.LOST, "💸 дорого")  # lost after 🏅: counted at 🔥 and 🏅
    outreach.log_payment(home, W, 3, 500)  # paid with no stage marked: through every step
    numbers = outreach.stats(home)[None]
    assert numbers["funnel"] == {"answered": 3, "reached": [3, 3, 2], "paid": 1, "lost": 1,
                                 "reasons": {"💸 дорого": 1}}
    line = "ответили 3 → 💡 3 → 🏅 3 → 🧾 2 → 💰 1 · ❌ 1 (💸 дорого 1)"
    assert outreach.funnel_line(numbers["funnel"]) == line
    assert f"воронка: {line}" in outreach.summary(numbers)
    assert outreach.stage_moves(home, NOW.date().isoformat()) == {"invoice": 1, "qualified": 1, "lost": 1}


def test_a_typed_reason_in_the_funnel_is_escaped_on_the_hypotheses_screen(home):
    """A reason is typed by an admin: «<» or «&» in it must not break the screen's HTML (Telegram refuses it)."""
    from bot.routers import hypotheses

    outreach.log_stage(home, W, 1, outreach.LOST, "дорого <1000р & без скидки")
    text, _ = hypotheses._view(home, 3)
    assert "дорого &lt;1000р &amp; без скидки 1" in text and "<1000р" not in text


def test_the_leads_in_work_a_due_reminder_first_and_their_counts(home):
    outreach.log_stage(home, W, 1, outreach.INVOICE)
    outreach.log_stage(home, W, 2, outreach.LOST, "👻 пропал")
    outreach.log_stage(home, W, 3, outreach.INTEREST)
    outreach.log_payment(home, W, 3, 500)  # paid: no more in work
    outreach.log_stage(home, W, 4, outreach.INTEREST)
    inbox.remind(home, W, 4, 1, now=NOW - timedelta(days=2))  # due a day ago
    assert [(lead["user"], lead["stage"]) for lead in inbox.leads(home)] == [(4, outreach.INTEREST),
                                                                            (1, outreach.INVOICE)]
    assert inbox.counts(home) == {outreach.INTEREST: 1, outreach.QUALIFIED: 0, outreach.INVOICE: 1,
                                  outreach.LOST: 1, outreach.PAID_STAGE: 1}

    [due] = inbox.due_reminders(home, NOW)
    assert (due["user"], due["stage"], due["username"]) == (4, outreach.STAGES[outreach.INTEREST], None)
    inbox.reminded(home, W, 4, due["remind"])
    assert inbox.due_reminders(home, NOW) == [] and inbox.reminder(home, W, 4) is None


# --- the screens ------------------------------------------------------------------------------------------------

def test_a_lead_s_card_marks_its_stage_its_loss_and_its_reminder(home):
    pool, callback = _pool(home), Callback()
    asyncio.run(leads.lead_card(callback, _cb("card"), pool))
    text, markup = callback.message.edits[-1]  # 🗂's: in its place
    assert "@ann · воркер @worker1" in text and "Стадия: <b>не отмечена</b>" in text and "«ответ 1»" in text
    assert button_texts(markup) == ["💡 Интерес", "🏅 Квалифицирован", "🧾 Ссылка/счёт", "❌ Потерян", "⏰ 1 дн.",
                                    "⏰ 3 дн.", "⏰ 7 дн.", "✍️ Ответить", "⬅️ Назад"]

    asyncio.run(leads.lead_stage(callback, _cb("stage", value=outreach.QUALIFIED), pool))
    assert outreach.lead_stages(home)[(W, 1)]["stage"] == outreach.QUALIFIED
    assert "✅ 🏅 Квалифицирован" in button_texts(callback.message.edits[-1][1])

    asyncio.run(leads.lead_lost(callback, _cb("lost")))
    assert button_texts(callback.message.edits[-1][1]) == [*outreach.LOST_REASONS, "✏️ Своя причина", "✖️ Отмена"]
    asyncio.run(leads.lead_why(callback, _cb("why", value="1"), State(), pool))
    assert outreach.lead_stages(home)[(W, 1)]["reason"] == "⏳ не сейчас"
    assert "❌ Потерян — ⏳ не сейчас" in callback.message.edits[-1][0]

    asyncio.run(leads.lead_remind(callback, _cb("remind", value="3"), pool))
    assert inbox.reminder(home, W, 1) and callback.answers[-1][0].startswith("⏰ Напомню")
    assert "⏰ Напомню:" in callback.message.edits[-1][0]


def test_a_long_session_name_opens_the_card_without_the_buttons_that_don_t_fit():
    """A hand-placed .session's long name: its 🔖 fits Telegram's 64 bytes, its stages' buttons not — the card opens
    all the same, said why they are missing."""
    long = "x" * 40 + ".session"
    LeadCB(project=7, worker=long, user=1, action="card", origin="fn").pack()  # its 🔖 fits
    text, markup = leads.card(_pool(conftest.home()), 7, long, 1, "fn")
    assert leads.NO_BUTTONS in text and "💡 Интерес" not in button_texts(markup)
    assert button_texts(markup)[-1] == "⬅️ Назад"


def test_a_reason_typed_and_a_card_under_a_notice_comes_as_a_new_message(home):
    pool, callback, state = _pool(home), Callback(), State()
    asyncio.run(leads.lead_why(callback, _cb("why", value="custom", origin=""), state, pool))
    assert state.state == LeadReason.text and callback.message.answers  # the prompt: a new message
    typed = Message("нет бюджета")
    asyncio.run(leads.lead_reason_typed(typed, state, pool))
    assert outreach.lead_stages(home)[(W, 1)] | {"at": ""} == {"stage": outreach.LOST, "reason": "нет бюджета",
                                                               "reached": 0, "at": ""}
    assert "❌ Потерян — нет бюджета" in typed.answers[-1][0] and state.state is None

    under_notice = Callback()
    asyncio.run(leads.lead_card(under_notice, _cb("card", origin=""), pool))
    assert under_notice.message.answers and not under_notice.message.edits  # the notice stays
    assert "⬅️" not in " ".join(button_texts(under_notice.message.answers[-1][1]))


def test_the_funnel_screen_counts_the_stages_and_lists_the_leads_in_work(home):
    outreach.log_stage(home, W, 1, outreach.QUALIFIED)
    outreach.log_payment(home, W, 3, 500)
    outreach.log_stage(home, W, 3, outreach.INVOICE)
    message = Message()
    asyncio.run(leads.funnel_screen(message, State(), False, _pool(home), ns(project_id=7)))
    text, markup = message.answers[-1]
    assert "💡 Интерес 0 · 🏅 Квалифицирован 1 · 🧾 Ссылка/счёт 0 · 💰 Оплатил 1 · ❌ Потерян 0" in text
    assert "В работе: <b>1</b>" in text and "1. @ann · @worker1 · 🏅 Квалифицирован с" in text
    assert button_texts(markup)[0] == "🔖 1"


# --- the reminders ----------------------------------------------------------------------------------------------

class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text, kwargs.get("reply_markup")))


def test_a_lead_s_reminder_comes_once_with_its_card_to_its_admin(home, monkeypatch):
    monkeypatch.setattr(inbox_remind, "_reminded", set())
    monkeypatch.setattr(inbox, "queue", lambda home: [])  # 📮's own reminders: tests/test_inbox.py
    outreach.log_stage(home, W, 1, outreach.INTEREST)
    inbox.remind(home, W, 1, 1, now=NOW - timedelta(days=2))
    inbox.claim(home, W, 1, 8, "Петя")
    workspaces, bot = ns(all=lambda: [ns(project_id=3, pool=_pool(home))]), _Bot()
    asyncio.run(inbox_remind.run_due(bot, workspaces, {7, 8}, NOW))
    [(chat, text, markup)] = bot.sent
    assert chat == 8 and "напоминание о лиде @ann — 💡 Интерес" in text and button_texts(markup) == ["🔖 Лид"]
    asyncio.run(inbox_remind.run_due(bot, workspaces, {7, 8}, NOW))
    assert len(bot.sent) == 1  # once


def test_a_reminder_of_a_lead_paid_or_lost_is_off_till_it_is_back_on_the_way(home):
    for user in (1, 2):
        outreach.log_stage(home, W, user, outreach.INTEREST)
        inbox.remind(home, W, user, 1, now=NOW - timedelta(days=2))
    outreach.log_payment(home, W, 1, 500)
    outreach.log_stage(home, W, 2, outreach.LOST, "💸 дорого")
    assert inbox.due_reminders(home, NOW) == [] and inbox.reminder(home, W, 2) is None
    outreach.log_stage(home, W, 2, outreach.QUALIFIED)  # back on the way: its ⏰ with it
    assert [lead["user"] for lead in inbox.due_reminders(home, NOW)] == [2] and inbox.reminder(home, W, 2)
    inbox.remind(home, W, 1, 0)  # set after the payment: «remind me later» stays
    assert inbox.reminder(home, W, 1)
