"""The broadcasts' functions (functions/broadcast*.py, functions/pmbroadcast.py): sending into chats and under posts,
their errors, mentions and stickers, the trigger listener; a PM to one person."""

import asyncio
import contextlib
import types
from types import SimpleNamespace as ns

import pytest
from telethon import types as tl
from telethon.errors import ChatWriteForbiddenError, ForbiddenError

from functions.broadcast import Broadcast
from functions.pmbroadcast import PmBroadcastFunc
from modules.rich_message import MediaItem, RichContent

from fakes import Message, Session, State, Storage, Worker, collect, no_sleep


def _storage(sessions):
    @contextlib.asynccontextmanager
    async def ainitialize_session(session):
        yield session

    return types.SimpleNamespace(sessions=list(sessions), ainitialize_session=ainitialize_session)


class _Session:
    def __init__(self, name="acc"):
        self.name = name
        self.left = []

    async def get_me(self):
        return types.SimpleNamespace(first_name=self.name)

    async def delete_dialog(self, peer):
        self.left.append(peer)


def _run_broadcast(outcomes, messages_count, delays=None, progress=None):
    """Run Broadcast.broadcast where each _send yields the next outcome (None = sent);
    delays, if given, gets one entry per delay slept."""
    session = _Session()
    settings = types.SimpleNamespace(delay=[0], worker_gap=[0], messages_count=messages_count, messages=["hi"])
    fn = Broadcast(_storage([session]), settings)
    fn.configure(choice=0, content=RichContent(text="hi"))
    fn.progress = progress

    outcomes = iter(outcomes)
    sends = []

    async def _send(*args, **kwargs):
        sends.append(1)
        err = next(outcomes)
        if err is not None:
            raise err

    async def _no_delay():
        if delays is not None:
            delays.append(1)

    fn._send = _send
    fn.gap = _no_delay

    reports = []

    async def report(text):
        reports.append(text)

    asyncio.run(fn.broadcast(session, "chat", report))
    return session, sends, reports


class TestBroadcastErrors:
    def test_three_errors_in_a_row_stop_without_leaving(self):
        session, sends, reports = _run_broadcast([ValueError("bad")] * 3 + [None] * 5, 0)

        assert len(sends) == 3
        assert session.left == []
        assert any("3 ошибки подряд" in r for r in reports)

    def test_summary_counts_each_send_once(self):
        from bot.services.progress import Progress

        progress = Progress()
        e = ValueError("bad")
        _run_broadcast([None, None, e, e, e], 0, progress=progress)

        # the "3 ошибки подряд" stop line is no fourth error
        assert (progress.ok, progress.failed) == (2, 3)

    def test_success_resets_error_counter(self):
        e = ValueError("bad")
        session, sends, _ = _run_broadcast([e, e, None, e, e, None], 2)

        assert len(sends) == 6  # never 3 errors in a row -> reached messages_count
        assert session.left == []

    def test_chat_error_leaves_immediately(self):
        session, sends, _ = _run_broadcast([ChatWriteForbiddenError(request=None), None], 0)

        assert len(sends) == 1
        assert session.left == ["chat"]


class TestDelayBetweenSendsOnly:
    def test_no_delay_after_the_last_message(self):
        delays = []
        _, sends, _ = _run_broadcast([None, None], 2, delays)

        assert len(sends) == 2 and len(delays) == 1  # between the two sends, not after

    def test_errors_still_wait_in_an_unlimited_campaign(self):
        delays = []
        _run_broadcast([ValueError("bad")] * 3, 0, delays)

        assert len(delays) == 2  # no tight error loop; the third error stops it

    def test_comments_no_delay_after_the_last_message(self, monkeypatch):
        from functions import broadcast_comments
        from functions.broadcast_comments import CommentsBroadcastFunc, variants

        sends, delays = [], []

        async def send(*args, **kwargs):
            sends.append(1)

        async def delay():
            delays.append(1)

        monkeypatch.setattr(broadcast_comments.rich_message, "send", send)
        fn = CommentsBroadcastFunc(_storage([_Session()]),
                                   types.SimpleNamespace(delay=[0], worker_gap=[0],
                                                         messages_count=2, comments_per_account_daily=[0]))
        fn.gap = delay

        async def report(text):
            pass

        asyncio.run(fn.broadcast(_Session(), "chan", 5, variants([RichContent(text="hi")]), report))

        assert len(sends) == 2 and len(delays) == 1


class TestPmBroadcastPhone:
    def test_resolve_failure_on_one_account_does_not_abort_others(self, monkeypatch):
        bad, good = _Session("bad"), _Session("good")
        fn = PmBroadcastFunc(_storage([bad, good]), types.SimpleNamespace(delay=[0], worker_gap=[0]))

        async def import_phone_contact(session, phone):
            if session is bad:
                raise RuntimeError("resolve failed")
            return [types.SimpleNamespace(id=1)]

        fn.import_phone_contact = import_phone_contact

        sent = []

        async def fake_send(session, peer, content, safe_call, report=None, **kwargs):
            sent.append(session.name)

        monkeypatch.setattr("functions.pmbroadcast.rich_message.send", fake_send)

        reports = []

        async def report(text):
            reports.append(text)

        asyncio.run(fn.run("+100", RichContent(text="hi"), True, report))

        assert sent == ["good"]
        assert any("не удалось найти номер" in r and "resolve failed" in r for r in reports)

    def test_get_me_failure_is_reported(self):
        class _Broken(_Session):
            async def get_me(self):
                raise RuntimeError("auth key")

        fn = PmBroadcastFunc(_storage([_Broken()]), types.SimpleNamespace(delay=[0], worker_gap=[0]))

        reports = []

        async def report(text):
            reports.append(text)

        asyncio.run(fn.run("user", RichContent(text="hi"), False, report))

        assert any("не удалось опросить воркера" in r and "auth key" in r for r in reports)


class TestBroadcastMediaUpload:
    def test_worker_uploads_media_once_per_campaign(self, tmp_path):
        photo = tmp_path / "a.jpg"
        photo.write_bytes(b"x")
        uploaded = object()  # the media of the first send, which later sends re-use

        class _Sender(_Session):
            def __init__(self):
                super().__init__()
                self.files = []

            async def send_file(self, peer, file, **kwargs):
                self.files.append(file)
                return types.SimpleNamespace(media=uploaded)

        session = _Sender()
        settings = types.SimpleNamespace(delay=[0], worker_gap=[0], messages_count=3, messages=["hi"])
        fn = Broadcast(_storage([session]), settings)
        fn.configure(choice=2, content=RichContent(text="hi", media=[MediaItem(path=str(photo))]))

        async def _no_delay():
            pass

        async def report(text):
            pass

        fn.gap = _no_delay
        asyncio.run(fn.broadcast(session, "chat", report))

        assert session.files == [str(photo), uploaded, uploaded]


def test_pm_broadcast_names_a_recipients_settings_refusal(monkeypatch):
    fn = PmBroadcastFunc(_storage([_Session("acc")]), types.SimpleNamespace(delay=[0], worker_gap=[0]))

    async def refused(*args, **kwargs):
        raise ForbiddenError(None, "PRIVACY_PREMIUM_REQUIRED")

    monkeypatch.setattr("functions.pmbroadcast.rich_message.send", refused)
    reports = []

    async def report(text):
        reports.append(text)

    asyncio.run(fn.run("user", RichContent(text="hi"), False, report))

    assert "[acc] не отправлено: пишут только контакты и Premium" in reports




def test_a_running_campaign_keeps_its_own_count_and_trigger_when_another_project_changes_them():
    """config.toml's trigger and count are every project's: another project's run writes them while this one
    runs — this one keeps the ones it was started with."""
    settings = types.SimpleNamespace(delay=[0], worker_gap=[0], messages_count=2, trigger="go")
    fn = Broadcast(_storage([_Session()]), settings)
    fn.configure(choice=0, content=RichContent(text="hi"))
    sends = []

    async def _send(*args, **kwargs):
        sends.append(1)
        settings.messages_count = 50  # another project's campaign starts meanwhile

    async def _no_delay():
        pass

    fn._send, fn.gap = _send, _no_delay

    async def report(text):
        pass

    asyncio.run(fn.broadcast(_Session(), "chat", report))
    assert len(sends) == 2

    handlers, started = [], []

    class _Listener(_Session):
        disconnected = None

        def add_event_handler(self, handler, event):
            handlers.append(handler)

        def remove_event_handler(self, handler, event):
            pass

    async def broadcast(session, peer, report, reply_to=None):
        started.append(peer)

    async def listen_once():
        fn.broadcast = broadcast
        session = _Listener()
        session.session = types.SimpleNamespace(_entities=set())
        fn.storage.get_session_path = lambda s: None
        task = asyncio.ensure_future(fn.handle(session, report))
        await asyncio.sleep(0)
        settings.trigger = "start"  # another project's trigger
        for chat, text in ((1, "start"), (2, "go")):
            await handlers[0](types.SimpleNamespace(raw_text=text, chat_id=chat, reply_to=None))
        task.cancel()

    asyncio.run(listen_once())
    assert started == [2]  # only its own "go"


class TestCommentsErrorReset:
    def test_success_resets_counter(self, monkeypatch):
        from functions.broadcast_comments import CommentsBroadcastFunc, variants

        outcomes = iter([ValueError("x")] * 4 + [None] + [ValueError("x")] * 4 + [None])
        sends = []

        async def fake_send(*a, **k):
            sends.append(1)
            err = next(outcomes)
            if err is not None:
                raise err

        monkeypatch.setattr("functions.broadcast_comments.rich_message.send", fake_send)

        class _S:
            async def get_me(self):
                return ns(first_name="A")

        fn = CommentsBroadcastFunc(Storage(), ns(delay=[0], worker_gap=[0],
                                                 messages_count=2, comments_per_account_daily=[0]))
        fn.gap = no_sleep
        _, report = collect()
        asyncio.run(fn.broadcast(_S(), "chan", 1, variants([None]), report))

        assert len(sends) == 10  # 4 errors never reach the 5-error stop once reset


class TestStickerRequest:
    def test_hash_is_passed(self, monkeypatch):
        from functions.broadcast import Broadcast

        requests = []

        class _S:
            async def __call__(self, request):
                requests.append(request)
                return ns(documents=["doc"])

            async def send_file(self, *a, **k):
                return None

        fn = Broadcast(Storage(), ns(delay=[0], worker_gap=[0], messages_count=0))
        fn.configure(choice=4, sticker_set="https://t.me/addstickers/Pack", content=None)

        async def no_send(*a, **k):
            return None

        import functions.broadcast as mod
        monkeypatch.setattr(mod.rich_message, "send", no_send)
        asyncio.run(fn._send(_S(), "chat", None, None))

        assert requests[0].hash == 0 and requests[0].stickerset.short_name == "Pack"


class TestBasicGroupAdmins:
    def test_admins_by_participant_type(self):
        from functions.broadcast import Broadcast

        members = [ns(id=1, participant=tl.ChatParticipant(user_id=1, inviter_id=0, date=None)),
                   ns(id=2, participant=tl.ChatParticipantAdmin(user_id=2, inviter_id=0, date=None)),
                   ns(id=3, participant=tl.ChatParticipantCreator(user_id=3))]
        mentioned = []

        class _S:
            async def get_me(self):
                return ns(first_name="A")

            async def get_participants(self, peer, filter=None):
                return members  # a basic group: Telethon ignores the filter

        fn = Broadcast(Storage(), ns(delay=[0], worker_gap=[0], messages_count=1, messages=["hi"]))
        fn.configure(choice=0, mention_all=True, mention_mode="admins",
                     content=ns(text="hi", entities=[], media=[], sent_media={}))
        fn.gap = no_sleep

        async def send(session, peer, content, report, reply_to=None):
            mentioned.extend(e.user_id for e in content.entities)

        fn._send = send
        _, report = collect()
        asyncio.run(fn.broadcast(_S(), "chat", report))
        assert sorted(mentioned) == [2, 3]


def test_sticker_set_fetched_once_per_worker():
    from telethon.tl.functions.messages import GetStickerSetRequest

    from functions.broadcast import Broadcast
    from modules.rich_message import RichContent

    class _Chat(Worker):
        async def __call__(self, request):
            self.requests.append(request)
            return ns(documents=["sticker"])

        async def send_file(self, *args, **kwargs):
            self.requests.append(args)

    session = _Chat(ns(id=1, first_name="w"))
    fn = Broadcast(Storage([session]), ns(messages_count=3, delay=[0], worker_gap=[0]))
    fn.configure(4, sticker_set="https://t.me/addstickers/Pack", content=RichContent(text="hi"))
    msgs, report = collect()

    asyncio.run(fn.broadcast(session, "chat", report))
    assert sum(isinstance(r, GetStickerSetRequest) for r in session.requests) == 1
    assert sum("отправлено, всего" in m for m in msgs) == 3


def test_broadcast_comments():
    from functions.broadcast_comments import CommentsBroadcastFunc
    from modules.rich_message import RichContent
    fn = CommentsBroadcastFunc(Storage(), ns(delay=[0], worker_gap=[0],
                                             messages_count=1, comments_per_account_daily=[0]))
    fn.sessions = [Session()]
    msgs, report = collect()
    asyncio.run(fn.run("t.me/chan/5", [RichContent(text="hi")], report))
    assert any("отправлено" in m for m in msgs)


def test_broadcast_comments_says_why_it_stopped():
    # 5 failed sends in a row end the worker's run: the report says so, as the chat broadcast does
    from functions.broadcast_comments import CommentsBroadcastFunc
    from modules.rich_message import RichContent

    class _Failing(Session):
        async def send_message(*a, **k):
            raise RuntimeError("CHAT_WRITE_FORBIDDEN")

    fn = CommentsBroadcastFunc(Storage(), ns(delay=[0], worker_gap=[0],
                                             messages_count=0, comments_per_account_daily=[0]))
    fn.sessions = [_Failing()]
    msgs, report = collect()
    asyncio.run(fn.run("t.me/chan/5", [RichContent(text="hi")], report))
    assert msgs[-1] == "[A] 5 ошибок подряд, остановка."


class _ListenSession:
    def __init__(self):
        self.added = []
        self.removed = []

    def add_event_handler(self, handler, event):
        self.added.append((handler, event))

    def remove_event_handler(self, handler, event):
        self.removed.append((handler, event))

    async def connect(self):
        return None

    async def __call__(self, request):  # GetStateRequest
        return None

    @property
    def disconnected(self):  # the job released the worker at once
        return asyncio.sleep(0)


class TestBroadcastHandleCleanup:
    def test_handler_removed_after_listener_ends(self):
        from functions.broadcast import Broadcast

        b = Broadcast(Storage(), ns(trigger="go", messages=["m"], delay=[0], worker_gap=[0], messages_count=1))
        session = _ListenSession()

        async def report(_text):
            return None

        asyncio.run(b.handle(session, report))

        assert len(session.added) == 1
        assert len(session.removed) == 1
        assert session.added[0][0] is session.removed[0][0]  # same handler added and removed

    def test_a_stop_leaves_the_disconnect_to_the_job(self):
        """⏹ cancels the listener: it must not disconnect the worker itself (Telethon's
        run_until_disconnected did, bypassing release_client's lock), only drop its handler."""
        from functions.broadcast import Broadcast

        class Listening(_ListenSession):
            disconnects = 0

            @property
            def disconnected(self):  # connected until the job releases it
                return asyncio.Event().wait()

            async def disconnect(self):
                type(self).disconnects += 1

        b = Broadcast(Storage(), ns(trigger="go", messages=["m"], delay=[0], worker_gap=[0], messages_count=1))
        session = Listening()

        async def report(_text):
            return None

        async def scenario():
            task = asyncio.create_task(b.handle(session, report))
            await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        assert Listening.disconnects == 0
        assert len(session.removed) == 1

    def test_a_days_long_listener_keeps_the_entity_cache_bounded(self, monkeypatch):
        import functions.broadcast as bc
        from functions.broadcast import Broadcast

        monkeypatch.setattr(bc, "LISTENER_ENTITY_LIMIT", 3)
        b = Broadcast(Storage(), ns(trigger="go", messages=["m"], delay=[0], worker_gap=[0], messages_count=1))
        session = _ListenSession()
        session.session = ns(_entities={1, 2, 3})

        async def report(_text):
            return None

        asyncio.run(b.handle(session, report))
        handler = session.added[0][0]
        other = ns(raw_text="hello")  # not the trigger: nothing is sent

        asyncio.run(handler(other))
        assert session.session._entities == {1, 2, 3}  # at the limit: kept
        session.session._entities.add(4)
        asyncio.run(handler(other))
        assert session.session._entities == set()  # past it: dropped


class TestListenerSafety:
    def _broadcast(self, trigger="go"):
        from functions.broadcast import Broadcast

        return Broadcast(Storage(), ns(trigger=trigger, messages=["m"], delay=[0], worker_gap=[0], messages_count=1))

    def _handler(self, b):
        session = _ListenSession()
        session.session = ns(_entities=set())

        async def report(_text):
            return None

        asyncio.run(b.handle(session, report))
        return session

    def test_listens_to_incoming_messages_only(self):
        session = self._handler(self._broadcast())
        event = session.added[0][1]
        assert event.incoming is True  # a worker's own broadcast never triggers it again

    def test_an_empty_trigger_matches_nothing(self):
        b = self._broadcast(trigger="")
        sent = []

        async def broadcast(*a, **k):
            sent.append(a)

        b.broadcast = broadcast
        handler = self._handler(b).added[0][0]
        asyncio.run(handler(ns(raw_text="", reply_to=None, chat_id=1)))  # a photo without a caption
        assert sent == []

    def test_a_repeated_trigger_in_a_busy_chat_is_ignored(self):
        """Telethon runs handlers concurrently: a second trigger in a chat this worker is
        already broadcasting to must not start a second loop there (the rate would double)."""
        b = self._broadcast()
        started, release = [], asyncio.Event()

        async def broadcast(session, chat_id, report, reply_to=None):
            started.append(chat_id)
            await release.wait()

        b.broadcast = broadcast
        session = _ListenSession()
        session.session = ns(_entities=set())
        reports = []

        async def report(text):
            reports.append(text)

        asyncio.run(b.handle(session, report))
        handler = session.added[0][0]

        def trigger(chat_id):
            return handler(ns(raw_text="go", reply_to=None, chat_id=chat_id))

        async def scenario():
            first = asyncio.create_task(trigger(1))
            await asyncio.sleep(0)
            # same chat, still running: ignored (returns at once instead of a second loop)
            await asyncio.wait_for(trigger(1), 1)
            other = asyncio.create_task(trigger(2))  # another chat: its own loop
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, other)
            await trigger(1)                      # finished: a new trigger starts again

        asyncio.run(scenario())
        assert started == [1, 2, 1]
        # the operator is told once, for the one ignored trigger
        assert [r for r in reports if "повторный триггер" in r] == [
            "[worker] уже рассылаю в этот чат — повторный триггер пропущен"]

    def test_a_lost_connection_reconnects_and_goes_on(self, monkeypatch):
        import functions.broadcast as bc

        monkeypatch.setattr(bc, "LISTENER_RECONNECT_DELAY", 0)

        class Flaky(_ListenSession):
            runs = 0

            async def __call__(self, request):
                type(self).runs += 1
                if type(self).runs < 3:  # Telethon's own reconnects ran out, twice
                    raise ConnectionError("Connection to Telegram failed 5 time(s)")

        b = self._broadcast()
        msgs = []

        async def report(text):
            msgs.append(text)

        session = Flaky()
        asyncio.run(b.handle(session, report))
        assert Flaky.runs == 3
        assert sum("переподключение" in m for m in msgs) == 2
        assert len(session.removed) == 1

    def test_a_refusing_proxy_reconnects_too(self, monkeypatch):
        """The proxy answers but refuses (its upstream down, a bad login): python_socks' ProxyError is
        no OSError, yet it is a dead proxy as well — the listener waits and tries again."""
        from python_socks import ProxyError

        import functions.broadcast as bc

        monkeypatch.setattr(bc, "LISTENER_RECONNECT_DELAY", 0)

        class Refused(_ListenSession):
            runs = 0

            async def __call__(self, request):
                type(self).runs += 1
                if type(self).runs < 2:
                    raise ProxyError("Host unreachable", error_code=4)

        b = self._broadcast()
        msgs = []

        async def report(text):
            msgs.append(text)

        asyncio.run(b.handle(Refused(), report))
        assert Refused.runs == 2
        assert sum("переподключение" in m for m in msgs) == 1 and not any("остановлен" in m for m in msgs)

    def test_one_broken_worker_does_not_end_the_others(self):
        class LoggedOut(_ListenSession):
            async def __call__(self, request):
                raise RuntimeError("AUTH_KEY_UNREGISTERED")

        b = self._broadcast()
        msgs = []

        async def report(text):
            msgs.append(text)

        async def both():  # as broadcast_chat runs them
            await asyncio.gather(b.handle(LoggedOut(), report), b.handle(_ListenSession(), report))

        asyncio.run(both())  # must not raise
        assert any("слушатель остановлен: AUTH_KEY_UNREGISTERED" in m for m in msgs)


class TestBroadcastMentionFailure:
    def test_participants_error_does_not_abort(self):
        from functions.broadcast import Broadcast
        from modules.rich_message import RichContent

        b = Broadcast(Storage(), ns(trigger="go", messages=["m"], delay=[0], worker_gap=[0], messages_count=1))
        b.configure(0, mention_all=True, mention_mode="admins", content=RichContent(text="hi"))

        class _S(Session):
            async def get_participants(self, *a, **k):
                raise RuntimeError("no rights")

        msgs, report = collect()
        asyncio.run(b.broadcast(_S(), "peer", report))

        assert any("не удалось прочитать участников" in m for m in msgs)
        assert any("отправлено" in m for m in msgs)  # the message still went out, just without mentions


@pytest.mark.parametrize("peer, by_phone, kept", [
    ("+7 999 123-45-67", True, "+79991234567"), ("79991234567", True, "+79991234567"), ("@durov", False, "@durov"),
    ("durov", False, "durov"), ("https://t.me/durov", False, "https://t.me/durov"), ("+12", False, "+12")])
def test_pm_to_a_person_sees_a_number_or_a_username(peer, by_phone, kept):
    """✉️ Написать человеку asks no «по username / по номеру»: what was sent says which."""
    from bot.routers import pm_broadcast
    from bot.states import PmBroadcast

    state = State()
    asyncio.run(pm_broadcast.got_peer(Message(text=peer), state))
    assert state.data == {"peer": kept, "by_phone": by_phone} and state.state == PmBroadcast.message


@pytest.mark.parametrize("mode", ["admins", "users"])
def test_a_message_mentions_as_many_as_its_button_says(mode):
    from telethon import types as tl

    from functions.broadcast import MENTION_ADMINS, MENTION_USERS, Broadcast

    from fakes import Storage, collect, no_sleep

    admin = tl.ChannelParticipantAdmin(user_id=0, promoted_by=0, date=None, admin_rights=tl.ChatAdminRights())
    members = [types.SimpleNamespace(id=i, participant=admin if i < 20 else None) for i in range(60)]
    mentioned = []

    class _Session:
        async def get_me(self):
            return types.SimpleNamespace(first_name="A")

        async def get_participants(self, peer, filter=None):
            return members[:20] if filter is not None else members

    fn = Broadcast(Storage(), types.SimpleNamespace(delay=[0], worker_gap=[0], messages_count=1, messages=["hi"]))
    fn.configure(choice=0, mention_all=True, mention_mode=mode,
                 content=types.SimpleNamespace(text="hi", entities=[], media=[], sent_media={}))
    fn.gap = no_sleep

    async def send(session, peer, content, report, reply_to=None):
        mentioned.extend(e.user_id for e in content.entities)

    fn._send = send
    asyncio.run(fn.broadcast(_Session(), "chat", collect()[1]))
    assert len(mentioned) == (MENTION_ADMINS if mode == "admins" else MENTION_USERS)


def test_the_workers_at_one_chat_start_worker_gap_apart(monkeypatch):
    """⚡ / 🗨 / 🔔: not every worker in the same second — each one worker_gap after the one before it."""
    from functions.broadcast_instant import InstantBroadcastFunc

    fn = InstantBroadcastFunc(Storage(), ns(worker_gap=[60], messages_count=1))
    assert fn.starts(1) == [0] and fn.starts(3) == [0, 60, 120]

    waited = []

    async def one(broadcast, session, link, report, start):
        waited.append(start)

    monkeypatch.setattr(fn, "_one", one)
    fn.sessions = ["a", "b", "c"]
    asyncio.run(fn.run(1, False, None, None, RichContent(text="hi"), "chat", collect()[1]))
    assert waited == [0, 60, 120]
