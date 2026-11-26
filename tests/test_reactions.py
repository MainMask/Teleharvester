"""❤️ Reactions and 📊 a poll's vote (functions/reactions.py, functions/poll_vote.py, bot/routers/activity.py)."""

import asyncio
import contextlib
import types
from types import SimpleNamespace as ns

from bot.callbacks import ChoiceCB
from bot.routers._common import STALE_BUTTON
from bot.states import PollVote
from functions.base.base import BaseFunction

from fakes import Callback, Message, Session, State, Storage, collect


class TestCommentLinks:
    """A …/<post>?comment=<id> link: the reaction / vote lands on the comment, in the discussion group."""

    class _S:
        def __init__(self, linked=50):
            self.linked, self.requests = linked, []

        async def get_me(self):
            return ns(first_name="A")

        async def __call__(self, request):
            from telethon.tl.functions.channels import GetFullChannelRequest

            if isinstance(request, GetFullChannelRequest):
                return ns(full_chat=ns(linked_chat_id=self.linked),
                          chats=[ns(id=10, title="channel"), ns(id=50, title="discussion")])
            self.requests.append(request)

    def test_comment_id(self):
        assert BaseFunction.comment_id("https://t.me/durov/123?comment=45") == 45
        assert BaseFunction.comment_id("https://t.me/durov/123?single&comment=45") == 45
        assert BaseFunction.comment_id("https://t.me/durov/123") is None

    def test_reaction_goes_on_the_comment(self):
        from functions.reactions import ReactionsFunc

        session = self._S()
        fn = ReactionsFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        _, report = collect()
        asyncio.run(fn.set_reaction(session, "durov", 123, report, reaction="👍", comment=45))
        (request,) = session.requests
        assert (request.peer.id, request.msg_id) == (50, 45)

    def test_no_discussion_group_is_reported(self):
        from functions.reactions import ReactionsFunc

        session = self._S(linked=None)
        fn = ReactionsFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        msgs, report = collect()
        asyncio.run(fn.set_reaction(session, "durov", 123, report, reaction="👍", comment=45))
        assert session.requests == [] and "нет чата обсуждения" in msgs[-1]

    def test_without_a_comment_the_post_itself(self):
        from functions.reactions import ReactionsFunc

        session = self._S()
        fn = ReactionsFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        _, report = collect()
        asyncio.run(fn.set_reaction(session, "durov", 123, report, reaction="👍"))
        (request,) = session.requests
        assert (request.peer, request.msg_id) == ("durov", 123)


class TestHeartReaction:
    def test_variation_selector_stripped(self):
        from functions.reactions import ReactionsFunc

        sent = []

        class _S:
            async def get_me(self):
                return ns(first_name="A")

            async def __call__(self, request):
                sent.append(request.reaction[0].emoticon)

        fn = ReactionsFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        _, report = collect()
        asyncio.run(fn.set_reaction(_S(), "chan", 1, report, reaction="❤️"))
        assert sent == ["❤"]


def test_a_reaction_set_or_taken_off():
    from functions.reactions import ReactionsFunc

    fn = ReactionsFunc(Storage(), ns(delay=[0], worker_gap=[0]))
    fn.sessions = [Session("A")]
    msgs, report = collect()
    asyncio.run(fn.run("t.me/chan/5", "🔥", report))
    asyncio.run(fn.run("t.me/chan/5", ReactionsFunc.REMOVE, report))
    put, taken = (request.reaction for request in fn.sessions[0].requests)
    assert [r.emoticon for r in put] == ["🔥"] and not taken  # none: Telegram takes this account's off
    assert msgs == ["[A] реакция «🔥» поставлена", "[A] реакция убрана"]


def test_the_picker_offers_to_take_them_off():
    from bot.callbacks import ChoiceCB
    from bot.routers import activity
    from functions.reactions import ReactionsFunc

    rows = activity._reactions_kb().inline_keyboard
    assert [len(row) for row in rows] == [4, 4, 4, 4, 1, 1]  # the emoji 4 a row, then 🎲 and 🚫 alone
    assert (rows[-1][0].text, ChoiceCB.unpack(rows[-1][0].callback_data).value) == \
        (activity.REMOVE, ReactionsFunc.REMOVE)


class TestPostLink:

    def test_bot_steps_ask_again(self):
        from bot.routers import activity, chat_broadcasts

        class _State:
            def __init__(self):
                self.data = {}

            async def get_data(self):
                return dict(self.data)

            async def update_data(self, **kwargs):
                self.data.update(kwargs)

            async def set_state(self, step):
                self.data["step"] = step

        for step in (activity.reactions_link, lambda m, state: activity.poll_link(m, state, ns(workers=[]), {})):
            m, state = Message("t.me/chan"), _State()
            asyncio.run(step(m, state))
            assert state.data == {} and "Нужна ссылка на пост" in m.texts[0]

        m, state = Message("@chan"), _State()
        state.data["flow"] = "comments"
        asyncio.run(chat_broadcasts.link_input(m, state, ns(messages_count=0)))
        assert state.data == {"flow": "comments"} and "Нужна ссылка на пост" in m.texts[0]

        m, state = Message("t.me/chan/5"), _State()
        asyncio.run(activity.poll_link(m, state, ns(workers=[]), {}))  # no free worker: the number typed
        assert state.data["link"] == "t.me/chan/5" and "Варианты не прочитаны" in m.sent[0].texts[-1]


def test_a_poll_option_beyond_the_poll_s_is_asked_again():
    from bot.routers import activity

    state = State({"link": "https://t.me/c/1/2", "options": 3})
    state.state = PollVote.option
    msg = Message(text="7")
    asyncio.run(activity.poll_run(msg, state, None, {}, ns(active=False)))
    assert msg.shown == [("Такого варианта нет: в опросе их 3. Пришлите ещё раз:", None)]
    assert state.state == PollVote.option


def _poll_pool(busy=False):
    worker = object()
    return ns(workers=[worker], busy=lambda path: busy, scraped=lambda path: False,
              storage=ns(get_session_path=lambda client: "sessions/w.jsession"))


def test_the_poll_s_options_are_offered_as_buttons(monkeypatch):
    from bot.routers import activity
    from bot.states import PollVote

    async def borrow(pool, client, path, work, timeout):
        return await work()

    class _Poll:
        async def answers(self, session, link):
            return ["Да", "Нет", "Не знаю, но очень длинный вариант ответа, который не влезет в кнопку"]

    monkeypatch.setattr(activity, "borrow", borrow)
    msg, state = Message("https://t.me/chan/5"), State()
    asyncio.run(activity.poll_link(msg, state, _poll_pool(), {"PollVoteFunc": _Poll}))
    assert msg.answers[0][0].startswith("⏳ Читаю варианты опроса")  # said at once: it takes up to a minute
    text, markup = msg.sent[0].edits[-1]  # the question in its place
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert state.state == PollVote.option and labels[:2] == ["1. Да", "2. Нет"] and labels[-1] == "✖️ Отмена"
    assert len(labels[2]) <= 43

    runs = []

    class _Manager:
        active = False

        async def run(self, bot, chat_id, pool, instance, bot_function, factory, header):
            runs.append(factory(ns(run=lambda link, option, report: (link, option)), None))

    callback = Callback()
    callback.message.bot = None
    pick = ChoiceCB.unpack(markup.inline_keyboard[1][0].callback_data)
    asyncio.run(activity.poll_pick(callback, pick, state, _poll_pool(), {"PollVoteFunc": object}, _Manager()))
    assert runs == [("https://t.me/chan/5", 1)] and callback.message.markups == [None]  # «Нет», chosen once


def test_an_older_poll_s_option_is_not_voted_in_another_poll(monkeypatch):
    from bot.routers import activity

    async def borrow(pool, client, path, work, timeout):
        return await work()

    class _Poll:
        async def answers(self, session, link):
            return ["Да", "Нет", "Может быть"]

    monkeypatch.setattr(activity, "borrow", borrow)
    old, state = Message("https://t.me/chan/5"), State()
    asyncio.run(activity.poll_link(old, state, _poll_pool(), {"PollVoteFunc": _Poll}))
    stale = ChoiceCB.unpack(old.sent[0].edits[-1][1].inline_keyboard[2][0].callback_data)  # «Может быть» of post 5
    asyncio.run(activity.poll_link(Message("https://t.me/chan/9"), state, _poll_pool(), {"PollVoteFunc": _Poll}))

    class _Manager:
        active = False

        async def run(self, *args):
            raise AssertionError("no vote from another poll's button")

    callback = Callback()
    asyncio.run(activity.poll_pick(callback, stale, state, _poll_pool(), {"PollVoteFunc": object}, _Manager()))
    assert callback.alerts == [STALE_BUTTON] and callback.message.markups == []


def test_a_poll_that_can_t_be_read_asks_the_option_s_number():
    from bot.routers import activity
    from bot.states import PollVote

    msg, state = Message("https://t.me/chan/5"), State()
    asyncio.run(activity.poll_link(msg, state, _poll_pool(busy=True), {}))
    text, _ = msg.sent[0].edits[-1]
    assert state.state == PollVote.option and text.startswith("ℹ️ Варианты не прочитаны: все воркеры сейчас заняты")


class TestPollVote:
    class _Session:
        def __init__(self, error=None):
            self.error, self.requests = error, []

        async def get_me(self):
            return types.SimpleNamespace(first_name="Acc")

        async def get_messages(self, channel, ids):
            answer = types.SimpleNamespace(option=b"0")
            return types.SimpleNamespace(poll=types.SimpleNamespace(poll=types.SimpleNamespace(answers=[answer])))

        async def __call__(self, request):
            if self.error:
                raise self.error
            self.requests.append(request)

    def _run(self, sessions):
        @contextlib.asynccontextmanager
        async def ainitialize_session(session):
            yield

        storage = types.SimpleNamespace(sessions=list(sessions), ainitialize_session=ainitialize_session,
                                        get_session_path=lambda session: None)
        from functions.poll_vote import PollVoteFunc
        fn = PollVoteFunc(storage, types.SimpleNamespace(delay=[0], worker_gap=[0]))
        reports = []

        async def report(msg):
            reports.append(msg)

        asyncio.run(fn.run("https://t.me/chan/5", 0, report))
        return reports

    def test_success_is_reported(self):
        reports = self._run([self._Session(), self._Session()])
        assert sum(m == "[Acc] проголосовал" for m in reports) == 2
        assert "Итого: 2/2 воркеров" in reports

    def test_error_is_reported(self):
        reports = self._run([self._Session(error=RuntimeError("boom"))])
        assert "[Acc] не проголосовал: boom" in reports
        assert "Итого: 0/1 воркеров" in reports
