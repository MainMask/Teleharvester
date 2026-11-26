"""Reports (bot/routers/moderation.py, functions/report.py, functions/report_user.py): a user's, and the interactive
one on posts — its steps, its replay by the other workers, its slot."""

import asyncio
import contextlib
import types
from types import SimpleNamespace as ns

import pytest
from telethon import types as tl

from bot.callbacks import ChoiceCB
from bot.keyboards.common import cancel_kb
from bot.routers._common import STALE_BUTTON
from bot.services.jobs import JobManager
from bot.states import ReportMessage
from functions.report import ReportFunc

from fakes import Bot, Callback, Message, Session, State, Storage, button_texts, collect


class TestReportReplay:
    """The next workers repeat the report path the first one chose: a menu it never saw is not answered for it."""

    @staticmethod
    def _session(results):
        sent = []

        async def session(request):
            sent.append(request.option)
            return results.pop(0)
        return session, sent

    @staticmethod
    def _menu(*options):
        from telethon import types as tl

        return tl.ReportResultChooseOption("Причина", [tl.MessageReportOption(o.decode(), o) for o in options])

    def test_the_recorded_path_is_followed(self):
        from telethon import types as tl

        from functions.report import ReportFunc

        session, sent = self._session([self._menu(b"spam", b"fake"), tl.ReportResultReported()])
        func = ReportFunc(types.SimpleNamespace(sessions=[]), types.SimpleNamespace())
        asyncio.run(func.replay(session, "https://t.me/durov/1", [1], "", [1]))
        assert sent == [b"", b"fake"]

    def test_a_menu_the_first_worker_never_saw_is_not_answered(self):
        from functions.report import ReportFunc

        # the first worker chose once; this one is asked a second time: nothing it may pick for it
        session, sent = self._session([self._menu(b"spam", b"fake"), self._menu(b"a", b"b")])
        func = ReportFunc(types.SimpleNamespace(sessions=[]), types.SimpleNamespace())
        with pytest.raises(ValueError, match="другой путь жалобы"):
            asyncio.run(func.replay(session, "https://t.me/durov/1", [1], "", [1]))
        assert sent == [b"", b"fake"]  # never b"a": a reason nobody picked


class TestReportPeer:
    """Telethon can't resolve a post link as a peer: the report takes the post's chat from it."""

    @staticmethod
    def _peer(link):
        from functions.report import ReportFunc

        sent = []

        class _Session:
            async def __call__(self, request):
                sent.append(request.peer)

            async def get_input_entity(self, peer):  # a private link's chat, from the cache
                return peer

        asyncio.run(ReportFunc(Storage(), ns(delay=[0], worker_gap=[0])).report_step(_Session(), link, [1], "", b""))
        return sent[0]

    def test_a_post_link_reports_in_its_chat(self):
        assert self._peer("https://t.me/chan/123") == "chan"
        assert self._peer("t.me/c/123/45").channel_id == 123

    def test_a_private_chat_link_reports_in_that_chat(self):
        """t.me/c/<id> alone (the post ids are asked separately) is the chat, not a chat named "c"."""
        for link in ("https://t.me/c/123", "t.me/c/123/", "https://t.me/c/123?single"):
            assert self._peer(link).channel_id == 123

    def test_a_chat_link_or_name_goes_as_is(self):
        for peer in ("https://t.me/chan", "@chan"):
            assert self._peer(peer) == peer

    def test_a_numeric_id_is_the_chat(self):
        """Telethon reads a "-100…" string as a phone number: the id is turned into the chat's peer."""
        from telethon import types

        assert self._peer("-1001234567890") == types.PeerChannel(1234567890)
        assert self._peer("-123") == types.PeerChat(123)


class _Manager:
    active = False
    key = 0  # its slot's: a report flow is its chat's and project's

    def __init__(self):
        self.released = 0

    def release(self):
        self.released += 1


def _callback(value):
    answers = []

    async def answer(*a, **k):
        answers.append(a)

    cb = ns(message=ns(chat=ns(id=7), message_id=5, answer=answer), answer=answer, bot=None)  # the options' message
    return cb, ns(value=str(value)), answers


class TestReportFlowConcurrency:
    def teardown_method(self):
        from bot.routers import moderation
        moderation._FLOWS.clear()

    def test_double_tap_does_not_run_second_step(self):
        from bot.routers import moderation

        stepped = []

        async def step(flow, option):
            stepped.append(option)
            return "choose", []

        flow = {"busy": True, "selections": [], "menu": 5}
        moderation._FLOWS[(7, 0)] = (ns(step=step), flow, [ns(option=b"a")])
        cb, data, _ = _callback(0)
        asyncio.run(moderation.rm_choose(cb, data, _Manager(), ns(in_job=[])))

        assert stepped == [] and flow["selections"] == []

    def test_abort_during_step_does_not_release_foreign_slot(self):
        from bot.routers import moderation

        async def step(flow, option):
            moderation._FLOWS.pop((7, 0), None)  # /cancel (_abort) ran while we awaited
            raise RuntimeError("disconnected")

        class _Session:
            async def disconnect(self):
                return None

        flow = {"busy": False, "selections": [], "session": _Session(), "menu": 5}
        moderation._FLOWS[(7, 0)] = (ns(step=step), flow, [ns(option=b"a")])
        cb, data, _ = _callback(0)
        manager = _Manager()
        asyncio.run(moderation.rm_choose(cb, data, manager, ns(in_job=[])))

        assert manager.released == 0
        assert (7, 0) not in moderation._FLOWS

    def test_stale_index_ignored(self):
        from bot.routers import moderation

        flow = {"busy": False, "selections": [], "menu": 5}
        moderation._FLOWS[(7, 0)] = (ns(step=None), flow, [ns(option=b"a")])
        cb, data, _ = _callback(5)
        asyncio.run(moderation.rm_choose(cb, data, _Manager(), ns(in_job=[])))

        assert flow["selections"] == [] and flow["busy"] is False

    def test_two_projects_reports_in_one_chat_keep_their_own_flows(self, monkeypatch):
        """A report of project A waits for its option while one of project B runs in the same chat: A's
        timeout (/cancel) lets go of A's worker only, and B's menu still answers."""
        from bot.routers import moderation

        released = []

        async def release(session):
            released.append(session)

        monkeypatch.setattr(moderation, "release_client", release)
        stepped = []

        async def step(flow, option):
            stepped.append(option)
            return "choose", [ns(option=b"b", text="b")]

        a = {"busy": False, "selections": [], "session": "A's worker", "menu": 4}
        b = {"busy": False, "selections": [], "session": "B's worker", "menu": 5}
        moderation._FLOWS[(7, 1)] = (ns(step=None), a, [ns(option=b"a")])
        moderation._FLOWS[(7, 2)] = (ns(step=step), b, [ns(option=b"a")])
        asyncio.run(moderation._abort((7, 1), ns(in_job=["A's worker"])))
        assert released == ["A's worker"] and (7, 2) in moderation._FLOWS

        cb, data, _ = _callback(0)  # B's menu (message 5), tapped in project B
        cb.message.edit_text = lambda *a, **k: asyncio.sleep(0)
        manager = _Manager()
        manager.key = 2
        asyncio.run(moderation.rm_choose(cb, data, manager, ns(in_job=[])))
        assert stepped == [b"a"] and b["selections"] == [0]

    def test_a_report_menu_sent_anew_takes_the_taps_from_then_on(self):
        """The options' message gone, SafeEdit sends the next level as a new one: its taps are the flow's."""
        import datetime

        from aiogram.types import Chat, Message

        from bot.routers import moderation

        async def step(flow, option):
            return "choose", [ns(option=b"b", text="b")]

        async def edit_text(*a, **k):
            return Message(message_id=9, date=datetime.datetime.now(), chat=Chat(id=7, type="private"))

        flow = {"busy": False, "selections": [], "session": "worker", "menu": 5}
        moderation._FLOWS[(7, 0)] = (ns(step=step), flow, [ns(option=b"a")])
        cb, data, _ = _callback(0)
        cb.message.edit_text = edit_text
        asyncio.run(moderation.rm_choose(cb, data, _Manager(), ns(in_job=[])))
        assert flow["menu"] == 9 and flow["busy"] is False
        moderation._FLOWS.pop((7, 0), None)


class TestReportCancelDuringConnect:
    def test_no_step_after_abort(self):
        from bot.routers import moderation

        stepped = []

        class _First:
            async def connect(self):
                moderation._FLOWS.pop((7, 0), None)  # /cancel ran _abort while connecting

            async def disconnect(self):
                return None

        async def step(flow, option):
            stepped.append(option)
            return "done", None

        class _Manager:
            active, label, key = False, "", 0

            def acquire(self, *a, **k):
                return True

            def release(self):
                raise AssertionError("slot no longer ours")

        async def answer(*a, **k):
            return None

        instance = ns(step=step)
        pool = ns(delegate=lambda inst, risky: [_First()])
        functions = {"ReportFunc": lambda: instance}
        msg = ns(text="-", chat=ns(id=7), answer=answer, bot=None)
        try:
            asyncio.run(moderation.rm_begin(msg, State({"link": "l", "ids": [1]}), pool, functions, _Manager()))
        finally:
            moderation._FLOWS.clear()

        assert stepped == []


class TestReportAbortDuringAnswer:
    def test_no_step(self):
        from bot.routers import moderation

        stepped = []

        async def step(flow, option):
            stepped.append(option)
            return "choose", []

        async def answer(*a, **k):
            moderation._FLOWS.pop((7, 0), None)  # /cancel ran _abort meanwhile

        flow = {"busy": False, "selections": [], "menu": 5}
        moderation._FLOWS[(7, 0)] = (ns(step=step), flow, [ns(option=b"a")])
        cb = ns(message=ns(chat=ns(id=7), message_id=5, answer=answer), answer=answer, bot=None)
        try:
            asyncio.run(moderation.rm_choose(cb, ns(value="0"), _Manager(), ns(in_job=[])))
        finally:
            moderation._FLOWS.clear()
        assert stepped == []


class TestReportAnswerFailure:
    def test_busy_not_stuck(self):
        from bot.routers import moderation

        stepped = []

        async def step(flow, option):
            stepped.append(option)
            return "choose", [ns(option=b"b", text="b")]

        async def failing_answer(*a, **k):
            raise RuntimeError("query is too old")

        async def answer(*a, **k):
            return None

        flow = {"busy": False, "selections": [], "menu": 5}
        moderation._FLOWS[(7, 0)] = (ns(step=step), flow, [ns(option=b"a")])
        cb = ns(message=ns(chat=ns(id=7), message_id=5, answer=answer, edit_text=answer), answer=failing_answer,
                bot=None)
        try:
            asyncio.run(moderation.rm_choose(cb, ns(value="0"), _Manager(), ns(in_job=[])))
            assert stepped == [b"a"] and moderation._FLOWS[(7, 0)][1]["busy"] is False
        finally:
            moderation._FLOWS.clear()


class TestReportFlowHoldsItsWorkers:
    def test_busy_until_aborted(self):
        from bot.routers import moderation

        class _First:
            async def connect(self):
                return None

            async def disconnect(self):
                return None

        async def step(flow, option):
            return "choose", [ns(text="spam", option=b"1")]

        class _Manager:
            active, label, key = False, "", 0

            def acquire(self, *a, **k):
                return True

            def release(self):
                return None

        async def answer(*a, **k):
            return ns(message_id=5)  # the options' message

        workers = [_First(), _First()]
        pool = ns(delegate=lambda inst, risky: workers, in_job=[])
        msg = ns(text="-", chat=ns(id=7), answer=answer, bot=None)
        try:
            state = State({"link": "l", "ids": [1]})
            asyncio.run(moderation.rm_begin(msg, state, pool, {"ReportFunc": lambda: ns(step=step)}, _Manager()))
            assert pool.in_job == workers  # the flow drives them: no scrape may start on them
            asyncio.run(moderation._abort((7, 0), pool))  # /cancel or the inactivity timeout
            assert pool.in_job == []
        finally:
            moderation._FLOWS.clear()


class TestReportStepper:
    def test_choose_then_done(self):
        from functions.report import ReportFunc
        fn = ReportFunc(Storage(), ns())

        option = ns(text="Spam", option=b"1")
        results = iter([
            tl.ReportResultChooseOption(title="why", options=[option]),
            tl.ReportResultReported(),
        ])

        async def fake_step(session, peer, ids, comment, opt):
            return next(results)

        fn.report_step = fake_step
        flow = {"session": object(), "peer": "x", "ids": [1], "comment": "c", "selections": []}

        status, options = asyncio.run(fn.step(flow, b""))
        assert status == "choose" and len(options) == 1

        status2, _ = asyncio.run(fn.step(flow, options[0].option))
        assert status2 == "done"

    def test_replay_rest_reports(self):
        from functions.report import ReportFunc
        fn = ReportFunc(Storage(), ns(delay=[0], worker_gap=[0]))

        called = []

        async def fake_replay(session, peer, ids, comment, selections):
            called.append(session)

        fn.replay = fake_replay
        msgs, report = collect()
        asyncio.run(fn.replay_rest([Session()], "x", [1], "c", [0], report))

        assert called and any("жалоба отправлена" in m for m in msgs)


class TestFinishReleasesSlot:
    def test_slot_freed_when_replay_raises(self):
        from bot.routers.moderation import _finish

        class _Inst:
            async def replay_rest(self, *a):
                raise RuntimeError("worker unreachable")

        class _Sess:
            async def disconnect(self):
                return None

        async def scenario():
            m = JobManager()
            m.acquire("Жалоба", timeout=0)
            flow = {"session": _Sess(), "rest": [], "peer": "x",
                    "ids": [1], "comment": "c", "selections": []}
            try:
                await _finish(_Inst(), flow, Bot(), 1, m, ns(in_job=[]))
            except RuntimeError:
                pass
            return m.active

        assert asyncio.run(scenario()) is False


class TestFinishLocksSlotDuringReplay:
    def test_cancel_during_replay_stops_softly(self):
        from bot.routers.moderation import _finish

        release = asyncio.Event()
        in_replay = asyncio.Event()
        aborted = []
        summaries = []

        class _Inst:
            async def replay_rest(self, *a):
                in_replay.set()
                await release.wait()  # replay is driving the rest of the workers right now
                return a[-1].is_set()  # the ⏹ reached it: the rest were skipped

        class _Sess:
            async def disconnect(self):
                return None

        class _ReportBot(Bot):  # what the job's message says: sent, then edited to its end
            async def send_message(self, chat_id, text, **kw):
                summaries.append(text)
                return ns(message_id=1)

            async def edit_message_text(self, text, **kw):
                summaries.append(text)

        async def scenario():
            m = JobManager()
            # on_abort would free the slot under the running replay: it must not fire
            m.acquire("Жалоба", on_abort=lambda: aborted.append(True), timeout=0)
            flow = {"session": _Sess(), "rest": [], "peer": "x",
                    "ids": [1], "comment": "c", "selections": []}
            task = asyncio.create_task(_finish(_Inst(), flow, _ReportBot(), 1, m, ns(in_job=[])))
            await in_replay.wait()
            stopped = await m.stop()        # a /cancel mid-replay
            active_during = m.active
            release.set()
            await task
            return stopped, active_during, m.active

        stopped, active_during, active_after = asyncio.run(scenario())
        assert stopped is True          # accepted, as a soft stop
        assert active_during is True    # slot stayed held during replay_rest
        assert aborted == []            # on_abort didn't free it
        assert active_after is False    # freed once _finish returned
        assert any("⏹ Остановлено: 🚩 Жалоба на пост" in text for text in summaries)


class TestSoftStop:
    def test_locked_slot_without_soft_stop_refuses(self):
        async def scenario():
            m = JobManager()
            m.acquire("Анализ", cancelable=False, timeout=0)
            return await m.stop(), m.active

        assert asyncio.run(scenario()) == (False, True)

    def test_soft_stop_is_set_and_cleared_with_the_slot(self):
        async def scenario():
            m = JobManager()
            m.acquire("Жалоба", timeout=0)
            m.lock()
            event = m.soft_stop()
            stopped, active = await m.stop(), m.active
            m.release()
            m.acquire("Следующая", cancelable=False, timeout=0)  # a later locked job: no stale event
            return stopped, active, event.is_set(), await m.stop()

        assert asyncio.run(scenario()) == (True, True, True, False)

    def test_replay_rest_skips_accounts_after_a_stop(self):
        from functions.report import ReportFunc

        stop = asyncio.Event()
        done = []

        @contextlib.asynccontextmanager
        async def ctx(session):
            yield

        class _Session:
            def __init__(self, name):
                self.name = name

            async def get_me(self):
                return ns(first_name=self.name)

        fn = ReportFunc(ns(sessions=[], ainitialize_session=ctx), ns(delay=[0], worker_gap=[0]))

        async def replay(session, *a):
            done.append(session.name)
            stop.set()  # ⏹ pressed while the first remaining account reports

        fn.replay = replay

        async def report(text):
            pass

        skipped = asyncio.run(fn.replay_rest([_Session("a"), _Session("b")], "x", [1], "", [], report, stop))
        assert done == ["a"] and skipped is True

    def test_stop_after_the_last_account_is_not_reported_as_stopped(self):
        from bot.routers.moderation import _finish

        summaries = []

        class _Inst:
            async def replay_rest(self, *a):
                a[-1].set()  # ⏹ pressed once every account had reported
                return False

        class _Sess:
            async def disconnect(self):
                return None

        class _ReportBot(Bot):  # what the job's message says: sent, then edited to its end
            async def send_message(self, chat_id, text, **kw):
                summaries.append(text)
                return ns(message_id=1)

            async def edit_message_text(self, text, **kw):
                summaries.append(text)

        async def scenario():
            m = JobManager()
            m.acquire("Жалоба", timeout=0)
            flow = {"session": _Sess(), "rest": [], "peer": "x",
                    "ids": [1], "comment": "c", "selections": []}
            await _finish(_Inst(), flow, _ReportBot(), 1, m, ns(in_job=[]))

        asyncio.run(scenario())
        assert any("✅ Готово: 🚩 Жалоба на пост" in t for t in summaries)
        assert not any("Остановлено" in t for t in summaries)


def test_an_earlier_report_s_options_never_touch_the_running_one():
    from bot.routers import moderation

    stopped = []
    manager = ns(stop=lambda: stopped.append(True) or asyncio.sleep(0), project_id=7, key=0)
    moderation._FLOWS[(1, 0)] = (ns(step=None), {"busy": False, "selections": [], "menu": 20}, [ns(option=b"a")])
    try:
        for value in (moderation.STOP, "0"):  # ✖️ and an option of the report before
            callback = Callback()
            callback.message.message_id = 10
            asyncio.run(moderation.rm_choose(callback, ChoiceCB(scope="report_opt", value=value), manager, None))
            assert callback.alerts == [STALE_BUTTON] and callback.message.shown == []
        assert stopped == [] and moderation._FLOWS[(1, 0)][1]["selections"] == []
    finally:
        moderation._FLOWS.clear()


def test_a_report_without_a_comment_by_button(monkeypatch):
    from bot.routers import moderation
    from bot.states import ReportUser

    runs = []

    async def report_user(message, state, pool, functions, manager, comment):
        runs.append(comment)

    monkeypatch.setattr(moderation, "_report_user", report_user)
    callback = Callback()
    asyncio.run(moderation.no_comment(callback, State(state=ReportUser.comment), None, {},
                                      types.SimpleNamespace(active=False)))
    assert runs == [""] and callback.message.markups == [None]  # pressed once: one report


@pytest.mark.parametrize("link, post", [
    ("https://t.me/name/123", 123),
    ("t.me/c/1234567/89", 89),                 # a private chat's post
    ("https://t.me/name/42/123", 123),         # a forum topic's post
    ("https://t.me/name/123?comment=5", 123),
    ("@name", None), ("https://t.me/name", None), ("t.me/c/1234567", None),  # the chat itself
    ("https://t.me/+abcDEF", None), ("-1001629147115", None),
])
def test_post_id_is_the_post_a_link_points_at(link, post):
    assert ReportFunc.post_id(link) == post


def test_bot_report_offers_the_post_of_its_link():
    from bot.routers import moderation
    from bot.states import ReportMessage

    state = State()
    msg = Message(text="https://t.me/name/123")
    asyncio.run(moderation.rm_link(msg, state))
    text, markup = msg.shown[0]
    assert text.startswith("В ссылке пост 123") and button_texts(markup) == ["✅ Только на пост 123", "✖️ Отмена"]
    assert state.state == ReportMessage.ids

    go = Callback()
    asyncio.run(moderation.rm_post(go, state))
    assert state.data["ids"] == [123] and state.state == ReportMessage.comment
    assert go.message.edits[0][0] == moderation.COMMENT_ASK  # in the question's place


def test_bot_report_asks_the_numbers_for_a_chat_link_and_takes_them_typed():
    from bot.routers import moderation

    state = State()
    msg = Message(text="https://t.me/name")
    asyncio.run(moderation.rm_link(msg, state))
    assert msg.shown[0] == (moderation.POSTS_ASK, cancel_kb(ReportMessage.ids))

    typed = Message(text="12, 13")
    asyncio.run(moderation.rm_ids(typed, state))
    assert state.data["ids"] == [12, 13] and typed.shown[0][0] == moderation.COMMENT_ASK


def test_a_report_given_up_says_so_in_its_options_place(monkeypatch):
    """✖️, /cancel or the inactivity timeout (on_abort): the options' message says the report is off, ⬅️ under it —
    never left with options no tap can choose any more."""
    from bot.routers import moderation

    async def release(session):
        pass

    edited = []

    async def edit_message_text(text, chat_id, message_id, reply_markup=None):
        edited.append((text, chat_id, message_id, [b.text for row in reply_markup.inline_keyboard for b in row]))

    monkeypatch.setattr(moderation, "release_client", release)
    moderation._FLOWS[(7, 1)] = (ns(step=None), {"session": "w", "menu": 4}, [])
    asyncio.run(moderation._abort((7, 1), ns(in_job=["w"]), ns(edit_message_text=edit_message_text), 3))
    assert edited == [(moderation.CANCELLED, 7, 4, ["⬅️ 🚨 Жалобы"])] and (7, 1) not in moderation._FLOWS
