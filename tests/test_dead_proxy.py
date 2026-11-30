"""A worker whose proxy is dead (connect() fails) is skipped; the job goes on with the others.

In the bot (initialize=False) SessionsStorage.ainitialize_session connects each worker; a
failure there used to raise past every function's per-worker get_me guard and end the job.
"""

import asyncio
import importlib
import types
from types import SimpleNamespace as ns

import pytest
from python_socks import ProxyError

import functions.pmmailing as pm
from functions.changebio import ChangeBioFunc
from functions.clear_chats import ClearDialogsFunc
from functions.pmmailing import PmMailingFunc
from modules.rich_message import RichContent
from modules.storages.sessions_storage import SessionsStorage

import conftest
from fakes import Session, Storage, Worker, collect, full_user


class _Worker:
    def __init__(self, name, dead=False, error=None):
        self.name, self.dead = name, dead
        self.error = error or ConnectionError("Connection to Telegram failed 5 time(s)")
        self.connected = False
        self.requests = []
        self.session = types.SimpleNamespace(_entities=set())

    async def connect(self):
        if self.dead:
            raise self.error
        self.connected = True

    async def disconnect(self):
        self.connected = False

    def _check(self):
        if not self.connected:  # as Telethon after a failed connect()
            raise ConnectionError("Cannot send requests while disconnected")

    async def get_me(self):
        self._check()
        return types.SimpleNamespace(id=hash(self.name) % 1000, first_name=self.name, username=None)

    async def __call__(self, request):
        self._check()
        self.requests.append(request)
        if type(request).__name__ == "GetFullUserRequest":
            return full_user()

    async def iter_dialogs(self):
        self._check()
        return
        yield

    async def send_message(self, peer, text, **kw):
        self._check()
        self.requests.append(("msg", peer))


def _storage(tmp_path):
    return SessionsStorage(str(tmp_path), 1, "x", home=conftest.home())


def _messages():
    out = []

    async def report(text):
        out.append(text)
    return out, report


# the proxy answers but refuses (bad login, its upstream down): python_socks' ProxyError is no
# OSError, and Telethon doesn't retry it — it must not end the job either
PROXY_REFUSED = ProxyError("Host unreachable", error_code=4)


@pytest.mark.parametrize("error", [None, PROXY_REFUSED], ids=["failed_connect", "refusing_proxy"])
def test_a_dead_worker_s_session_does_not_raise(tmp_path, error):
    storage, dead = _storage(tmp_path), _Worker("dead", dead=True, error=error)

    async def use():
        async with storage.ainitialize_session(dead):
            return "inside"

    assert asyncio.run(use()) == "inside"


def test_profile_job_skips_the_dead_worker(tmp_path):
    dead, ok = _Worker("dead", dead=True), _Worker("ok")
    fn = ChangeBioFunc(_storage(tmp_path), types.SimpleNamespace(profile_pause=[0]))
    fn.sessions = [dead, ok]
    msgs, report = _messages()

    asyncio.run(fn.run(report, bio="hi"))  # must not raise

    assert type(ok.requests[-1]).__name__ == "UpdateProfileRequest" and dead.requests == []
    assert any("не удалось опросить воркера" in m for m in msgs) and any("bio изменено" in m for m in msgs)


def test_clear_dialogs_skips_the_dead_worker(tmp_path):
    dead, ok = _Worker("dead", dead=True), _Worker("ok")
    fn = ClearDialogsFunc(_storage(tmp_path), types.SimpleNamespace())
    fn.sessions = [dead, ok]
    msgs, report = _messages()

    asyncio.run(fn.run(report))  # must not raise

    assert any("не удалось опросить воркера" in m for m in msgs)


@pytest.mark.parametrize("error", [None, PROXY_REFUSED], ids=["dead_worker", "refusing_proxy"])
def test_mailing_rotates_past_a_dead_worker(tmp_path, monkeypatch, error):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "limits.json"))
    dead, ok = _Worker("dead", dead=True, error=error), _Worker("ok")
    settings = types.SimpleNamespace(delay=[0], worker_gap=[0], per_account_daily=[0], pm_gap=[0])
    fn = PmMailingFunc(_storage(tmp_path), settings)
    fn.sessions = [dead, ok]

    async def no_check(report):  # the @SpamBot pre-check is not under test here
        pass

    monkeypatch.setattr(fn, "check_workers", no_check)
    msgs, report = _messages()

    asyncio.run(fn.run(["alice", "bob"], RichContent(text="hi"), report))

    assert [peer for _, peer in ok.requests] == ["alice", "bob"]


@pytest.mark.parametrize("function, call, settings", [
    ("changebio.ChangeBioFunc", lambda f, r: f.run(r, bio="x"), ns(profile_pause=[0])),
    ("reactions.ReactionsFunc", lambda f, r: f.run("https://t.me/c/1/2", "👍", r), ns(delay=[0], worker_gap=[0])),
    ("broadcast_comments.CommentsBroadcastFunc",
     lambda f, r: f.run("https://t.me/name/5", [RichContent(text="hi")], r),
     ns(messages_count=1, comments_per_account_daily=[0], worker_gap=[0])),
], ids=["profile", "reactions", "comments"])
def test_a_worker_that_can_t_be_polled_is_skipped_the_others_go_on(function, call, settings):
    module, name = function.split(".")
    cls = getattr(importlib.import_module(f"functions.{module}"), name)
    dead, alive = Worker(None), Worker(ns(id=1, first_name="alive"))
    msgs, report = collect()
    asyncio.run(call(cls(Storage([dead, alive]), settings), report))
    assert not dead.requests and len(alive.requests) == 1
    assert any("не удалось опросить воркера" in m for m in msgs)


class _DeadSession(Session):
    """A worker whose session is dead/unauthorized: get_me raises."""

    async def get_me(self):
        raise RuntimeError("unauthorized")


class TestDeadWorkerSkipped:
    """A dead worker is skipped, not fatal to the whole batch."""

    def test_report_user_skips_dead_worker(self):
        from functions.report_user import ReportUserFunc
        fn = ReportUserFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        fn.sessions = [_DeadSession(), Session()]
        msgs, report = collect()
        asyncio.run(fn.run("@someone", fn.reasons[0][1], "spam", report))
        assert any("не удалось опросить воркера" in m for m in msgs)  # dead one reported...
        assert any("жалоба отправлена" in m for m in msgs)      # ...and the healthy one still ran

    def test_changename_survives_dead_worker(self):
        from functions.changename import ChangeNameFunc
        fn = ChangeNameFunc(Storage(), ns(profile_pause=[0]))
        fn.sessions = [_DeadSession(), Session()]
        msgs, report = collect()
        asyncio.run(fn.run(report, first_name="Ivan", last_name=None))  # must not raise
        assert any("не удалось опросить воркера" in m for m in msgs)
        assert any("Имя изменено" in m for m in msgs)
