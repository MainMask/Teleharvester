from contextvars import ContextVar

from aiogram import BaseMiddleware

# The form's step a message came at, for the time of its handler: the helpers that ask for an answer again take
# the message only (bot/routers/_common.ask_again), yet their question needs that step's ✖️ Отмена.
STEP: ContextVar[str | None] = ContextVar("step", default=None)


class StepMiddleware(BaseMiddleware):
    """Outer, on messages: the chat's step (aiogram's raw_state, set by its FSM middleware before) kept in STEP."""

    async def __call__(self, handler, event, data):
        token = STEP.set(data.get("raw_state"))
        try:
            return await handler(event, data)
        finally:
            STEP.reset(token)
