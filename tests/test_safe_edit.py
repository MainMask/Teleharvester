"""A screen edited in place (bot/services/safe_edit.py): Telegram's refusals turned into what the operator expects."""

import asyncio

import pytest

from bot.keyboards.menu import back_kb
from modules.registry import ACTIVITY


def _refusing(why):
    """make_request: an edit refused for `why`, anything else sent (and recorded)."""
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage

    sent = []

    async def make_request(bot, method):
        if isinstance(method, SendMessage):
            sent.append(method)
            return "sent"
        raise TelegramBadRequest(method=method, message=f"Bad Request: {why}")
    return make_request, sent


def test_the_same_screen_again_is_no_error():
    from aiogram.methods import EditMessageReplyMarkup, EditMessageText

    from bot.services.safe_edit import SafeEdit

    make_request, sent = _refusing("message is not modified: specified new message content and reply markup "
                                   "are exactly the same")
    for method in (EditMessageText(chat_id=1, message_id=2, text="x"), EditMessageReplyMarkup(chat_id=1, message_id=2)):
        assert asyncio.run(SafeEdit()(make_request, None, method)) is True
    assert sent == []


def test_a_message_that_can_t_be_edited_comes_as_a_new_one():
    from aiogram.methods import EditMessageReplyMarkup, EditMessageText

    from bot.services.safe_edit import SafeEdit

    make_request, sent = _refusing("message can't be edited")
    markup = back_kb(ACTIVITY)
    edit = EditMessageText(chat_id=1, message_id=2, text="<b>x</b>", parse_mode="HTML", reply_markup=markup)
    assert asyncio.run(SafeEdit()(make_request, None, edit)) == "sent"
    [new] = sent
    assert (new.chat_id, new.text, new.parse_mode, new.reply_markup) == (1, "<b>x</b>", "HTML", markup)
    # an old message's buttons that can't be dropped: left as they are
    assert asyncio.run(SafeEdit()(make_request, None, EditMessageReplyMarkup(chat_id=1, message_id=2))) is True
    assert len(sent) == 1


def test_another_refusal_is_raised():
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import EditMessageText

    from bot.services.safe_edit import SafeEdit

    make_request, _ = _refusing("chat not found")
    with pytest.raises(TelegramBadRequest):
        asyncio.run(SafeEdit()(make_request, None, EditMessageText(chat_id=1, message_id=2, text="x")))
