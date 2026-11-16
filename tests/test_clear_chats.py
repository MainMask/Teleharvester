"""🧹 Clearing the dialogs (functions/clear_chats.py, bot/routers/service.py): the wipe, and its confirmation."""

import asyncio
from types import SimpleNamespace as ns

from fakes import Storage, Worker, collect


class TestClearChatsOffset:
    def test_repeats_until_offset_zero(self):
        from functions.clear_chats import ClearDialogsFunc

        offsets = iter([100, 0])
        calls = []

        class _S:
            async def get_me(self):
                return ns(first_name="w")

            async def iter_dialogs(self):
                yield ns(entity=ns(), id=1, title="chat")

            async def __call__(self, request):
                calls.append(request)
                return ns(offset=next(offsets))

        fn = ClearDialogsFunc(Storage(), ns(delay=[0]))
        _, report = collect()
        asyncio.run(fn.clear(_S(), report))

        assert len(calls) == 2


class TestClearChatsChannelForbidden:
    def test_banned_channel_is_left(self):
        from telethon import types as tl
        from telethon.tl.functions.channels import LeaveChannelRequest

        from functions.clear_chats import ClearDialogsFunc

        calls = []
        forbidden = tl.ChannelForbidden(id=1, access_hash=2, title="x")

        class _S:
            async def get_me(self):
                return ns(first_name="w")

            async def iter_dialogs(self):
                yield ns(entity=forbidden, id=-1001, title="x")

            async def __call__(self, request):
                calls.append(request)

        fn = ClearDialogsFunc(Storage(), ns(delay=[0]))
        _, report = collect()
        asyncio.run(fn.clear(_S(), report))
        assert isinstance(calls[0], LeaveChannelRequest)


def test_clear_dialogs_survives_a_failed_listing():
    from functions.clear_chats import ClearDialogsFunc

    class _Dialogs(Worker):
        def __init__(self, me, fail):
            super().__init__(me)
            self.fail = fail

        async def iter_dialogs(self):
            if self.fail:
                raise ConnectionError("dropped")
            yield ns(entity=ns(), id=5, title="chat")

        async def __call__(self, request):
            self.requests.append(request)
            return ns(offset=0)

    broken, ok = _Dialogs(ns(id=1, first_name="a"), True), _Dialogs(ns(id=2, first_name="b"), False)
    fn = ClearDialogsFunc(Storage([broken, ok]), ns())
    msgs, report = collect()

    asyncio.run(fn.run(report))
    assert any("не удалось получить список диалогов" in m for m in msgs)
    assert len(ok.requests) == 1 and any("удалён" in m for m in msgs)


def _clear(age, value="yes.1", project=1):
    import datetime

    from bot.callbacks import ChoiceCB
    from bot.routers import service

    alerts, runs = [], []

    async def answer(text=None, show_alert=False):
        if show_alert:
            alerts.append(text)

    class _Manager:
        active = False

        async def run(self, *args, **kwargs):
            runs.append(args)

    async def edit_reply_markup(reply_markup=None):
        return None

    message = ns(date=datetime.datetime.now(datetime.timezone.utc) - age, edit_date=None, chat=ns(id=1),
                 edit_reply_markup=edit_reply_markup)
    callback = ns(message=message, answer=answer, bot=None)
    functions = {"ClearDialogsFunc": object}
    asyncio.run(service.clear_run(callback, ChoiceCB(scope="clear_confirm", value=value),
                                  ns(), functions, _Manager(), ns(project_id=project)))
    return alerts, runs


def test_a_stale_clear_confirmation_runs_nothing():
    import datetime

    alerts, runs = _clear(datetime.timedelta(hours=1))
    assert not runs and alerts and "устарело" in alerts[0]


def test_a_fresh_clear_confirmation_runs_the_wipe():
    import datetime

    alerts, runs = _clear(datetime.timedelta(seconds=5))
    assert runs and not alerts


def test_a_clear_confirmation_asked_in_another_project_wipes_nothing():
    """Asked in project 1, tapped once the chat is in project 2 (its card opened since): stale, not 2's wipe."""
    import datetime

    alerts, runs = _clear(datetime.timedelta(seconds=5), value="yes.1", project=2)
    assert not runs and alerts and "устарела" in alerts[0]
    alerts, runs = _clear(datetime.timedelta(seconds=5), value="yes", project=1)  # a button from before the fix
    assert not runs and alerts


def test_the_clear_dialogs_question_takes_the_screen_s_place_and_its_cancel_brings_it_back():
    from types import SimpleNamespace as ns

    from bot.callbacks import ChoiceCB
    from bot.routers import service

    edits, answers = [], []

    async def edit_text(text, **kwargs):
        edits.append((text, kwargs.get("reply_markup")))

    async def answer(text=None, **kwargs):
        answers.append(text)

    message = ns(edit_text=edit_text, answer=answer, chat=ns(id=1))
    callback = ns(message=message, answer=answer)
    asyncio.run(service.clear_start(callback, ns(count=lambda: 1), ns(project_id=0)))
    assert edits[0][0].startswith("<b>🧹 Очистить диалоги</b> — ⚠️ очистить ВСЕ диалоги")  # in 🔐's place
    no = edits[0][1].inline_keyboard[0][1].callback_data  # its ✖️, as drawn: names its project
    asyncio.run(service.clear_run(callback, ChoiceCB.unpack(no), ns(), {}, ns(active=False), ns(project_id=0)))
    assert edits[1][0].startswith("<b>🔐 Безопасность</b>")  # ↩️: the screen again, in the question's place
