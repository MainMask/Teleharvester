"""A form's way out only under its latest question: each step's prompt has its ✖️ Отмена (keyboards.common.cancel_kb),
and once the next one comes the earlier one's buttons are taken off — no dead ✖️ (or a step's stale choices) left up
the chat. The same step's question asked again (a ✖️ alone: _common.ask_again, busy_step) leaves its prompt's choices
up — «♾ Все выше» is still there to tap —, the next step's prompt takes both off. Once for the whole bot (a request
middleware: bot/app.py). A prompt that became something else (its screen back, a result) is no longer one: left as
it is."""
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import EditMessageReplyMarkup, EditMessageText, SendMessage
from aiogram.types import InlineKeyboardMarkup

CANCEL = "ch:cancel:"  # a cancel_kb button's callback data starts so (ChoiceCB, scope "cancel")

# chat id -> (its latest prompt's step, the message ids asking it: the prompt and the times it was asked again)
_latest: dict[int, tuple[str, list[int]]] = {}


def _buttons(markup) -> list:
    return [button for row in markup.inline_keyboard for button in row] if isinstance(
        markup, InlineKeyboardMarkup) else []


def _step(buttons) -> str | None:
    """The step of a prompt's ✖️ Отмена (its callback data's rest); None for no prompt."""
    return next((data[len(CANCEL):] for button in buttons
                 if (data := button.callback_data or "").startswith(CANCEL)), None)


class OldPrompts(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        result = await make_request(bot, method)
        if not isinstance(method, (SendMessage, EditMessageText, EditMessageReplyMarkup)):
            return result
        chat = method.chat_id
        message = getattr(method, "message_id", None) or getattr(result, "message_id", None)
        if not isinstance(chat, int) or message is None:  # an inline message's edit: no chat's prompt
            return result
        buttons = _buttons(method.reply_markup)
        earlier_step, earlier = _latest.get(chat, (None, []))
        if (step := _step(buttons)) is not None:
            if step == earlier_step and len(buttons) == 1:  # asked again: the prompt keeps its choices
                _latest[chat] = (step, earlier + [message] if message not in earlier else earlier)
                return result
            _latest[chat] = (step, [message])
            for old in earlier:
                if old != message:  # after the new one is up: never without a way out
                    try:
                        await bot.edit_message_reply_markup(chat_id=chat, message_id=old, reply_markup=None)
                    except Exception:  # gone, too old, or already without buttons: nothing to take off
                        pass
        elif message in earlier:  # the prompt became something else
            earlier.remove(message)
            if not earlier:
                del _latest[chat]
        return result
