"""A few inline buttons coloured, once for the whole bot (a request middleware: bot/app.py), by the emoji their text
starts with: red — stop, delete, clear, wipe (⏹ 🗑 🧹 🧨); blue — start (▶️). The rest (a bare ◀️/▶️ of a page too) as
Telegram has them."""
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.enums import ButtonStyle
from aiogram.types import InlineKeyboardMarkup

DANGER = {"⏹", "🗑", "🧹", "🧨"}
START = {"▶"}
NEXT_STEPS = {"Далее", "Добавить в проект"}  # ▶️ of a form's next step, not a start: as Telegram has it


def style_of(text: str) -> str | None:
    """A button's colour by its text; None: Telegram's own."""
    emoji, _, label = text.replace("️", "").partition(" ")
    if not label:
        return None
    if emoji in DANGER:
        return ButtonStyle.DANGER
    if emoji in START and label not in NEXT_STEPS:
        return ButtonStyle.PRIMARY
    return None


def styled(markup: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    """A copy of `markup` (shared keyboards stay as they are) with each button not coloured yet coloured by style_of."""
    return markup.model_copy(update={"inline_keyboard": [
        [item if item.style else item.model_copy(update={"style": style_of(item.text)}) for item in row]
        for row in markup.inline_keyboard]})


class ButtonStyler(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        if isinstance(getattr(method, "reply_markup", None), InlineKeyboardMarkup):
            method = method.model_copy(update={"reply_markup": styled(method.reply_markup)})
        return await make_request(bot, method)
