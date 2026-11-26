"""Inline buttons coloured by what they do (bot/services/button_style.py)."""

import asyncio

import pytest
from aiogram.enums import ButtonStyle
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from bot.services.button_style import ButtonStyler, style_of


@pytest.mark.parametrize("text, style", [
    ("⏹ Стоп", ButtonStyle.DANGER), ("🗑 Удалить", ButtonStyle.DANGER), ("🧹 Очистить базу", ButtonStyle.DANGER),
    ("▶️ Начать парсинг", ButtonStyle.PRIMARY), ("▶️ Запустить", ButtonStyle.PRIMARY),
    ("▶️ Далее", None), ("▶️ Добавить в проект", None), ("🧨 Да, стереть", ButtonStyle.DANGER), ("1️⃣ Один раз", None),
    ("❌ Нет", None), ("✅ Да", None), ("✅ Прогреты · 3", None), ("📋 Все аккаунты ›", None),
    ("▶️", None), ("◀️", None), ("⬅️ Назад", None), ("✖️ Отмена", None), ("🔄 Обновить", None),
])
def test_style_of(text, style):
    assert style_of(text) == style


def _sent(method):
    """What ButtonStyler hands on to Telegram for `method`."""
    async def make_request(bot, method):
        return method
    return asyncio.run(ButtonStyler()(make_request, None, method))


def _button(text, style=None):
    return InlineKeyboardButton(text=text, callback_data="x", style=style)


def test_inline_buttons_go_out_coloured_the_keyboard_itself_unchanged():
    markup = InlineKeyboardMarkup(inline_keyboard=[[_button("▶️ Запустить"), _button("🗑 Да, удалить")],
                                                   [_button("⬅️ Назад")]])
    for method in (SendMessage(chat_id=1, text="?", reply_markup=markup),
                   EditMessageText(chat_id=1, message_id=2, text="?", reply_markup=markup)):
        rows = _sent(method).reply_markup.inline_keyboard
        assert [[b.style for b in row] for row in rows] == [[ButtonStyle.PRIMARY, ButtonStyle.DANGER], [None]]
    assert all(b.style is None for row in markup.inline_keyboard for b in row)


def test_a_colour_set_by_hand_stays():
    markup = InlineKeyboardMarkup(inline_keyboard=[[_button("🗑 Удалить", ButtonStyle.PRIMARY)]])
    assert _sent(SendMessage(chat_id=1, text="?", reply_markup=markup)).reply_markup.inline_keyboard[0][0].style \
        == ButtonStyle.PRIMARY


def test_a_reply_keyboard_and_no_keyboard_go_as_they_are():
    reply = SendMessage(chat_id=1, text="?",
                        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="✅ Да")]]))
    plain = SendMessage(chat_id=1, text="?")
    assert _sent(reply) is reply
    assert _sent(plain) is plain
