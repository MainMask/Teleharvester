"""📮 Входящие: the people who answered a mailing and wait for an answer by a person (modules/inbox.py,
outreach.unanswered), its screen (bot/routers/inbox.py), 🙋 Беру (bot/routers/replies.claim) and the reminders
(bot/services/inbox_remind.py)."""
import asyncio
import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import InboxCB, NavCB, ReplyCB
from bot.routers import inbox as screen
from bot.routers import replies
from bot.services import autoreply, inbox_remind
from modules import inbox, outreach, stop_list
from modules.registry import INBOX

import conftest
from fakes import Callback, Message, button_texts

NOW = datetime(2026, 11, 16, 12, 0)
W = "w.jsession"


def _at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime(outreach.TIME_FORMAT)


def _log(home, name, entries):
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, name), "a", encoding="utf-8") as fileobj:
        fileobj.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))


def _said(home, user, minutes_ago, text="а сколько?", out=False, auto=False):
    entry = {"worker": W, "user": user, "at": _at(minutes_ago), "text": text}
    if out:
        entry.update(dir="out", auto=auto)
    _log(home, outreach.DIALOGS_NAME, [entry])


@pytest.fixture
def home():
    home = conftest.home()
    _log(home, outreach.SENDS_NAME, [{"run": 1, "worker": W, "user": u, "username": f"u{u}", "at": _at(600)}
                                     for u in (1, 2, 3, 4, 5)])
    return home


def _waiting(home) -> list:
    return [entry["user"] for entry in inbox.queue(home)]


def test_who_waits_for_an_answer_by_a_person(home):
    _said(home, 1, 90)  # wrote, nothing since: waits — the longest
    _said(home, 2, 60)
    _said(home, 2, 59, "Добрый день! …", out=True, auto=True)  # the auto-reply is no answer
    _said(home, 3, 50)
    _said(home, 3, 40, "1500", out=True)  # an admin's ✍️: answered
    _said(home, 4, 30, "не интересно")
    outreach.log_refusal(home, W, 4)  # a refusal: no one to answer
    _said(home, 5, 20, "не пишите мне")
    stop_list.add(5, "u5", stop_list.AUTO)

    queue = inbox.queue(home)

    assert [e["user"] for e in queue] == [1, 2]
    assert queue[0]["username"] == "u1" and queue[0]["since"] == _at(90) and queue[0]["text"] == "а сколько?"


def test_an_answered_person_who_writes_again_waits_again_since_their_new_message(home):
    _said(home, 1, 90)
    _said(home, 1, 80, "1500", out=True)
    _said(home, 1, 10, "а скидка?")
    _said(home, 1, 5, "алло")
    entry, = inbox.queue(home)
    assert (entry["since"], entry["text"]) == (_at(10), "алло")


def test_closed_is_off_the_queue_till_they_write_again(home):
    _said(home, 1, 90)
    inbox.close(home, W, 1)
    assert _waiting(home) == []
    later = (datetime.now() + timedelta(minutes=1)).strftime(outreach.TIME_FORMAT)  # the close is stamped now
    _log(home, outreach.DIALOGS_NAME, [{"worker": W, "user": 1, "at": later, "text": "ну так что?"}])
    assert _waiting(home) == [1]


def test_claimed_shows_who_took_them(home):
    _said(home, 1, 90)
    inbox.claim(home, W, 1, 42, "Аня")
    entry, = inbox.queue(home)
    assert (entry["claimed"], entry["name"]) == (42, "Аня")


def test_waiting_is_said_in_minutes_hours_or_days():
    assert inbox.waiting({"since": _at(40)}, NOW) == "40 мин"
    assert inbox.waiting({"since": _at(150)}, NOW) == "2.5 ч"
    assert inbox.waiting({"since": _at(3 * 1440)}, NOW) == "3 дн"


def _pool(home):
    return ns(storage=ns(home=home, directory=os.path.join(home, "sessions"),
                         usernames={os.path.join(home, "sessions", W): "worker1"}))


def test_the_screen_lists_them_each_with_its_answer_and_close(home):
    _said(home, 1, 90)
    inbox.claim(home, W, 1, 42, "Аня")
    text, markup = screen._view(_pool(home), 3, inbox.queue(home))
    assert "Ждут ответа: <b>1</b>" in text and "1. @u1 · @worker1 · ждёт" in text and "🙋 Аня" in text
    assert "«а сколько?»" in text
    assert button_texts(markup)[:2] == ["✍️ 1", "☑️ 1"]
    reply = ReplyCB.unpack(markup.inline_keyboard[0][0].callback_data)
    assert reply == ReplyCB(project=3, worker=W, user=1, edit=True)  # its prompt in 📮's place


def test_an_empty_queue_says_so(home):
    text, _ = screen._view(_pool(home), 3, [])
    assert "никто не ждёт" in text


def test_close_takes_them_off_and_redraws_the_screen(home):
    _said(home, 1, 90)
    callback = Callback()
    asyncio.run(screen.close(callback, InboxCB(project=3, worker=W, user=1, action="close"), _pool(home),
                             ns(project_id=3)))
    assert _waiting(home) == []
    assert "никто не ждёт" in callback.message.edits[-1][0]


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text, kwargs.get("reply_markup")))


def test_claim_marks_them_the_admin_s_and_tells_the_others(home):
    _said(home, 1, 90)
    bot = _Bot()
    notice = Message(bot=bot)
    data = InboxCB(project=3, worker=W, user=1, action="claim")
    notice.reply_markup = ns(inline_keyboard=[[ns(text=autoreply.CLAIM, callback_data=data.pack())]])
    callback = Callback(message=notice, bot=bot)
    callback.from_user = ns(id=42, full_name="Аня", username=None)

    asyncio.run(replies.claim(callback, data, _pool(home), {42, 43}))

    assert inbox.queue(home)[0]["claimed"] == 42
    assert [(chat, text) for chat, text, _ in bot.sent] == [(43, "🙋 Аня отвечает: @u1")]
    assert button_texts(bot.sent[0][2]) == ["📮 Входящие ›"]  # not a dead end
    assert notice.markups[-1].inline_keyboard[0][0].text == "🙋 Аня"


def test_the_claim_button_is_there_only_with_more_than_one_admin():
    class Bot:
        markup = None

        async def send_message(self, chat, text, reply_markup=None, **kwargs):
            Bot.markup = reply_markup

    reply = ReplyCB(project=2, worker="w", user=5)
    asyncio.run(autoreply.make_notify(Bot(), {1})("hi", "https://t.me/ann", reply))
    assert autoreply.CLAIM not in button_texts(Bot.markup)
    asyncio.run(autoreply.make_notify(Bot(), {1, 2})("hi", "https://t.me/ann", reply))
    assert autoreply.CLAIM in button_texts(Bot.markup)


@pytest.fixture
def _no_reminded(monkeypatch):
    monkeypatch.setattr(inbox_remind, "_reminded", set())


def _workspaces(home):
    return ns(all=lambda: [ns(project_id=3, pool=_pool(home))])


def test_a_reminder_once_they_wait_past_its_time_once_each(home, _no_reminded):
    _said(home, 1, 10)  # not yet
    bot = _Bot()
    asyncio.run(inbox_remind.run_due(bot, _workspaces(home), {7, 8}, NOW))
    assert bot.sent == []
    _said(home, 2, 45)
    asyncio.run(inbox_remind.run_due(bot, _workspaces(home), {7, 8}, NOW))
    assert [chat for chat, _, _ in bot.sent] == [7, 8]
    assert "ждут ответа 1 дольше 30 мин" in bot.sent[0][1] and "@u2, 45 мин" in bot.sent[0][1]
    assert button_texts(bot.sent[0][2]) == ["📮 Входящие ›"]
    # 📮 as a new message, as the digest's: the reminder stays
    assert NavCB.unpack(bot.sent[0][2].inline_keyboard[0][0].callback_data) == NavCB(screen=INBOX, project=3,
                                                                                     fresh=True)
    asyncio.run(inbox_remind.run_due(bot, _workspaces(home), {7, 8}, NOW + timedelta(minutes=5)))
    assert len(bot.sent) == 2  # not again for the same messages
    asyncio.run(inbox_remind.run_due(bot, _workspaces(home), {7, 8}, NOW + timedelta(minutes=25)))
    assert len(bot.sent) == 4  # the first one's time has come now
    assert "ждут ответа 2" in bot.sent[-1][1]


def test_a_claimed_one_is_reminded_of_to_its_admin_alone(home, _no_reminded):
    _said(home, 1, 45)
    inbox.claim(home, W, 1, 8, "Петя")
    bot = _Bot()
    asyncio.run(inbox_remind.run_due(bot, _workspaces(home), {7, 8}, NOW))
    assert [chat for chat, _, _ in bot.sent] == [8]


def test_the_card_says_how_many_wait_and_where(home, monkeypatch):
    """The card, opened daily, tells whom to answer: a line while anyone waits, none once no one does or the
    files can't be read (📮 itself says why)."""
    from modules import project_card, projects

    project = projects.Project("Green", [])
    monkeypatch.setattr(projects, "home", lambda _: home)
    monkeypatch.setattr(project_card, "home", lambda _: home)
    assert "📮 Ждут ответа" not in project_card.summary(project, 1)
    _said(home, 1, 90)
    _said(home, 2, 60)
    assert "📮 Ждут ответа: 2 — в «📮 Входящие»" in project_card.summary(project, 1)

    def broken(_):
        raise ValueError("bad json")

    monkeypatch.setattr(inbox, "queue", broken)
    assert "📮 Ждут ответа" not in project_card.summary(project, 1)


def test_a_reminder_no_admin_got_is_sent_again_on_the_next_round(home, _no_reminded):
    _said(home, 1, 45)

    class Down(_Bot):
        async def send_message(self, chat, text, **kwargs):
            raise ConnectionError("Bot API down")

    asyncio.run(inbox_remind.run_due(Down(), _workspaces(home), {7}, NOW))
    bot = _Bot()
    asyncio.run(inbox_remind.run_due(bot, _workspaces(home), {7}, NOW + timedelta(minutes=5)))
    assert [chat for chat, _, _ in bot.sent] == [7]
