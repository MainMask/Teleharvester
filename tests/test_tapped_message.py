"""bot/routers/_common.py message_of / any_message_of: the tapped button's message, by what aiogram gives."""
import datetime

import pytest
from aiogram.types import CallbackQuery, Chat, InaccessibleMessage, Message, User

from bot.routers._common import any_message_of, message_of

CHAT = Chat(id=5, type="private")


def _tap(message):
    return CallbackQuery(id="1", from_user=User(id=5, is_bot=False, first_name="A"), chat_instance="c",
                         message=message)


def test_a_message_the_bot_can_edit_is_given_by_both():
    message = Message(message_id=7, date=datetime.datetime.now(datetime.timezone.utc), chat=CHAT)
    assert message_of(_tap(message)) is message and any_message_of(_tap(message)) is message


def test_an_old_message_still_has_its_chat_but_cant_be_edited():
    old = InaccessibleMessage(chat=CHAT, message_id=7)  # older than 48 h: Telegram gives only this
    assert any_message_of(_tap(old)).chat.id == 5 and any_message_of(_tap(old)).message_id == 7
    with pytest.raises(RuntimeError, match="inaccessible"):
        message_of(_tap(old))


def test_an_inline_mode_button_has_no_message():
    with pytest.raises(RuntimeError):
        any_message_of(_tap(None))
    with pytest.raises(RuntimeError):
        message_of(_tap(None))
