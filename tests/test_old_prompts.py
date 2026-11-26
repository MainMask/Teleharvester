"""A form's ✖️ only under its latest question (bot/services/old_prompts.py)."""
import asyncio
from types import SimpleNamespace as ns

import pytest
from aiogram.methods import EditMessageReplyMarkup, EditMessageText, SendMessage

from bot.keyboards.common import cancel_kb, choice_kb
from bot.services import old_prompts
from bot.services.old_prompts import OldPrompts


@pytest.fixture(autouse=True)
def _no_latest(monkeypatch):
    monkeypatch.setattr(old_prompts, "_latest", {})


class _Bot:
    def __init__(self):
        self.next_id, self.stripped = 10, []

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
        self.stripped.append((chat_id, message_id))
        return await OldPrompts()(_request(self), self, EditMessageReplyMarkup(chat_id=chat_id, message_id=message_id))


def _request(bot):
    async def make_request(_, method):
        if isinstance(method, SendMessage):
            bot.next_id += 1
            return ns(message_id=bot.next_id)
        return True
    return make_request


def _send(bot, markup=None, edit: int | None = None):
    method = (EditMessageText(chat_id=7, message_id=edit, text="?", reply_markup=markup) if edit else
              SendMessage(chat_id=7, text="?", reply_markup=markup))
    return asyncio.run(OldPrompts()(_request(bot), bot, method))


def test_a_new_prompt_takes_the_buttons_off_the_one_before():
    bot = _Bot()
    _send(bot, cancel_kb("Scrape:date_min"))  # message 11
    _send(bot)  # a note between them: no prompt, nothing taken off
    assert bot.stripped == []
    _send(bot, cancel_kb("Scrape:date_max", choice_kb("x", [("⏭", "skip")])))  # message 13
    assert bot.stripped == [(7, 11)]


def test_a_prompt_edited_in_place_or_turned_back_into_its_screen_is_left_alone():
    bot = _Bot()
    _send(bot, cancel_kb("SetSetting:value"), edit=5)  # a form's first prompt, in its screen's place
    _send(bot, cancel_kb("SetSetting:value"), edit=5)  # asked again in place: the same message
    assert bot.stripped == []
    _send(bot, choice_kb("x", [("⬅️ Назад", "back")]), edit=5)  # ✖️: the screen back in its place
    _send(bot, cancel_kb("Join:link"))  # another form's prompt: the screen keeps its buttons
    assert bot.stripped == []


def test_a_question_asked_again_keeps_its_prompt_s_choices_the_next_step_takes_both_off():
    """A wrong answer's ask_again (a ✖️ alone, the same step): «♾ Все выше» is still there to tap."""
    bot = _Bot()
    _send(bot, cancel_kb("Mail:limit", choice_kb("mail_all", [("♾ Все", "all")])))  # message 11
    _send(bot, cancel_kb("Mail:limit"))  # message 12: asked again
    assert bot.stripped == []
    _send(bot, cancel_kb("Mail:text"))  # message 13: the next step
    assert bot.stripped == [(7, 11), (7, 12)]
