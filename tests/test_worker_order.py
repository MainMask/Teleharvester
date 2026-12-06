"""Workers go by username (Curator1, Curator2, … Curator10) in the pool and in reports."""

import asyncio
import contextlib
import json
import types
from types import SimpleNamespace as ns

import pytest
from telethon.sessions import StringSession
from telethon.sync import TelegramClient

from bot.services.delegation import HostActionBlocked, WorkerPool
from modules import flood_quarantine
from modules.registry import BOT_FUNCTIONS_BY_KEY, RISKY, SAFE
from modules.storages.sessions_storage import SessionsStorage
from modules.types.account_settings import AccountSettings

import conftest
from fakes import write_jsession


def _storage(tmp_path, accounts):
    for phone, username in accounts:
        write_jsession(tmp_path, phone, username)
    return SessionsStorage(str(tmp_path), 1, "x", home=conftest.home())


def _usernames(storage):
    by_client = {client: path for path, client in storage.full_sessions.items()}
    return [storage.usernames.get(by_client[client]) for client in storage.sessions]


def test_pool_is_ordered_by_username_not_by_phone(tmp_path):
    storage = _storage(tmp_path, [("1", "Curator3"), ("2", None), ("3", "Curator10"),
                                  ("4", "Curator1"), ("5", "Curator2")])

    assert _usernames(storage) == ["Curator1", "Curator2", "Curator3", "Curator10", None]


def test_remember_username_reorders_and_persists(tmp_path):
    storage = _storage(tmp_path, [("1", "Curator2"), ("2", None)])
    unnamed = storage.full_sessions[str(tmp_path / "2.jsession")]

    storage.remember_username(unnamed, "Curator1")

    assert _usernames(storage) == ["Curator1", "Curator2"]
    saved = json.loads((tmp_path / "2.jsession").read_text())
    assert saved["account"]["username"] == "Curator1"
    assert SessionsStorage(str(tmp_path), 1, "x", home=conftest.home()).usernames[
        str(tmp_path / "2.jsession")] == "Curator1"


def test_remember_same_username_does_not_rewrite_the_file(tmp_path, monkeypatch):
    storage = _storage(tmp_path, [("1", "Curator1")])
    client = storage.sessions[0]
    monkeypatch.setattr(AccountSettings, "save", lambda *a: (_ for _ in ()).throw(AssertionError))

    storage.remember_username(client, "Curator1")


def test_remember_name_persists(tmp_path):
    storage = _storage(tmp_path, [("1", "Curator1")])
    path = str(tmp_path / "1.jsession")

    storage.remember_name(storage.full_sessions[path], "Ivan", "Petrov")

    assert storage.jsessions_paths[path].account.account.first_name == "Ivan"
    saved = json.loads((tmp_path / "1.jsession").read_text())
    assert (saved["account"]["first_name"], saved["account"]["last_name"]) == ("Ivan", "Petrov")


def test_remember_same_name_does_not_rewrite_the_file(tmp_path, monkeypatch):
    storage = _storage(tmp_path, [("1", "Curator1")])
    monkeypatch.setattr(AccountSettings, "save", lambda *a: (_ for _ in ()).throw(AssertionError))

    storage.remember_name(storage.sessions[0], "W", "")


def test_fetch_me_refreshes_a_stale_stored_name(tmp_path):
    storage = _storage(tmp_path, [("1", "Curator1")])
    client = storage.sessions[0]

    @contextlib.asynccontextmanager
    async def ainitialize_session(session):
        yield

    async def get_me():
        return ns(username="Curator1", first_name="Ivan", last_name=None)

    storage.ainitialize_session = ainitialize_session
    client.get_me = get_me
    asyncio.run(storage.fetch_me(client))

    saved = json.loads((tmp_path / "1.jsession").read_text())
    assert (saved["account"]["first_name"], saved["account"]["last_name"]) == ("Ivan", None)


def test_changename_remembers_the_new_name():
    from functions.changename import ChangeNameFunc

    class _Session:
        async def get_me(self):
            return ns(first_name="Old", last_name=None)

        async def __call__(self, request):
            return None

    @contextlib.asynccontextmanager
    async def ainitialize_session(session):
        yield

    remembered = []
    storage = ns(sessions=[], ainitialize_session=ainitialize_session,
                 remember_name=lambda session, first, last: remembered.append((first, last)),
                 get_session_path=lambda session: None)
    fn = ChangeNameFunc(storage, ns(delay=[0]))

    async def report(text):
        pass

    asyncio.run(fn.change_name(_Session(), report, first_name="Ivan", last_name=None))

    assert remembered == [("Ivan", None)]


def _fn(sessions):
    from functions.base.base import BaseFunction

    fn = BaseFunction()
    fn.sessions = sessions
    return fn


def test_gather_in_order_holds_a_faster_worker_s_lines():
    msgs = []

    async def report(text):
        msgs.append(text)

    async def work(session, report):
        await report(f"{session} start")
        await asyncio.sleep(0.03 if session == "w1" else 0)  # w2 and w3 finish first
        await report(f"{session} done")
        return session.upper()

    results = asyncio.run(_fn(["w1", "w2", "w3"]).gather_in_order(work, report))

    assert msgs == ["w1 start", "w1 done", "w2 start", "w2 done", "w3 start", "w3 done"]
    assert results == ["W1", "W2", "W3"]


def test_gather_in_order_survives_a_failing_worker():
    msgs = []

    async def report(text):
        msgs.append(text)

    async def work(session, report):
        await asyncio.sleep(0.02 if session == "w1" else 0)
        await report(session)
        if session == "w1":
            raise RuntimeError("boom")

    try:
        asyncio.run(_fn(["w1", "w2"]).gather_in_order(work, report))
    except RuntimeError:
        pass

    assert msgs == ["w1", "w2"]


def test_status_check_reports_in_username_order(tmp_path, monkeypatch):
    from functions.spamblock import SpamBlockFunc

    monkeypatch.chdir(tmp_path)

    class _Worker:
        def __init__(self, n):
            self.n = n

        async def get_me(self):
            return ns(id=self.n, username=f"CitadelCurator{self.n}", first_name="C", last_name=None)

        def conversation(self, *_):
            n = self.n

            class _Conv:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *exc):
                    return False

                async def send_message(self, text):
                    pass

                async def get_response(self):
                    await asyncio.sleep(0.01 * (6 - n))  # the last worker answers first
                    return ns(message="Good news, no limits are currently applied.")

            return _Conv()

    workers = [_Worker(n) for n in range(1, 6)]
    storage = ns(
        sessions=workers,
        home=conftest.home(),
        get_session_path=lambda s: None,
        remember_username=lambda s, u: None,
        remember_name=lambda s, first, last: names.append((first, last)),
    )
    names = []

    @contextlib.asynccontextmanager
    async def ainitialize_session(session):
        yield

    storage.ainitialize_session = ainitialize_session
    fn = SpamBlockFunc(storage, ns(delay=[0]))
    msgs = []

    async def report(text):
        msgs.append(text)

    asyncio.run(fn.scan(report))

    assert msgs == [f"✅ @CitadelCurator{n} — без ограничений" for n in range(1, 6)]
    assert names == [("C", None)] * 5  # each worker's live name is kept for the account pickers


def test_gather_in_order_keeps_a_worker_s_lines_while_flushing():
    msgs = []
    first_done = asyncio.Event()

    async def report(text):
        if text == "w1 held":  # the flusher is mid-send of w1's held line...
            await asyncio.sleep(0.02)
        msgs.append(text)

    async def work(session, report):
        if session == 0:
            await asyncio.sleep(0.01)
            first_done.set()
            return
        await report("w1 held")  # held: worker 0 is still running
        await first_done.wait()
        await asyncio.sleep(0.015)  # ...when w1 reports again
        await report("w1 next")

    asyncio.run(_fn([0, 1]).gather_in_order(work, report))

    assert msgs == ["w1 held", "w1 next"]


def _client():
    """A real but unconnected Telethon client (a valid worker instance)."""
    return TelegramClient(StringSession(), 1, "x")


def _proxied(proxy="socks5://1.2.3.4:1080"):
    """A .jsession's stored state as WorkerPool.has_proxy reads it."""
    return types.SimpleNamespace(account=types.SimpleNamespace(proxy=proxy))


class _Pool(WorkerPool):
    def __init__(self, workers):
        super().__init__(types.SimpleNamespace(get_session_path=lambda client: None))
        self._workers = list(workers)

    @property
    def workers(self):
        return list(self._workers)


class TestWorkerPool:
    def test_risky_without_workers_refuses(self):
        pool = _Pool([])
        bf = BOT_FUNCTIONS_BY_KEY["pm"]
        assert bf.risk == RISKY

        messages = []
        ran = []

        async def report(text):
            messages.append(text)

        async def factory(f):
            ran.append(True)

        asyncio.run(pool.run(types.SimpleNamespace(), bf, factory, report))

        assert ran == []
        assert any("воркер" in m.lower() for m in messages)

    def test_assert_workers_rejects_non_client(self):
        with pytest.raises(HostActionBlocked):
            WorkerPool._assert_workers([object()])

    @staticmethod
    def _pool_of(*paths):
        clients = [_client() for _ in paths]
        by_id = dict(zip(map(id, clients), paths, strict=True))
        storage = types.SimpleNamespace(sessions=clients, get_session_path=lambda c: by_id.get(id(c)),
                                        jsessions_paths={path: _proxied() for path in paths})
        return WorkerPool(storage), clients

    def test_a_scraping_worker_is_left_out_of_jobs(self):
        pool, (scraping, other) = self._pool_of("sessions/a.jsession", "sessions/b.jsession")
        pool.scraping = types.SimpleNamespace(path="sessions/a.jsession", label="Ann (@a)")
        instance, messages, seen = types.SimpleNamespace(sessions=None), [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            seen.append((f.sessions, list(pool.in_job)))

        assert asyncio.run(pool.run(instance, BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is True
        assert seen == [([other], [other])] and pool.in_job == []
        assert instance.on_hold == [scraping]  # on hold, not gone: a mailing keeps its people for it
        assert messages == ["ℹ️ Воркер Ann (@a) занят парсингом — задача идёт без него."]

    def test_a_risky_job_waits_when_the_only_worker_is_scraping(self):
        pool, _ = self._pool_of("sessions/a.jsession")
        pool.scraping = types.SimpleNamespace(path="sessions/a.jsession", label="Ann (@a)")
        messages, ran = [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            ran.append(True)

        assert asyncio.run(pool.run(types.SimpleNamespace(), BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is False
        assert ran == [] and "занят парсингом" in messages[0]

    def test_a_quarantined_worker_is_left_out_of_jobs(self):
        pool, (resting, other) = self._pool_of("sessions/a.jsession", "sessions/b.jsession")
        for _ in range(flood_quarantine.COUNT):
            flood_quarantine.record("sessions/a.jsession")
        instance, messages, seen = types.SimpleNamespace(sessions=None), [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            seen.append(f.sessions)

        assert asyncio.run(pool.run(instance, BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is True
        assert seen == [[other]]
        assert instance.on_hold == [resting]  # on hold, not gone: its people wait for it
        assert messages == ["🧊 Пропущено воркеров на отдыхе или карантине после флуда: 1."]

    def test_a_frozen_worker_is_left_out_of_every_job_but_the_status_check(self):
        from modules import restricted_workers

        pool, (frozen, other) = self._pool_of("sessions/a.jsession", "sessions/b.jsession")
        restricted_workers.save(["sessions/a.jsession"])
        restricted_workers.save_status({"sessions/a.jsession": restricted_workers.FROZEN + "20.12.2026"})
        messages, seen = [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            seen.append(f.sessions)

        instance = types.SimpleNamespace(sessions=None)
        assert asyncio.run(pool.run(instance, BOT_FUNCTIONS_BY_KEY["join"], factory, report)) is True
        assert seen == [[other]] and instance.on_hold == [frozen]  # on hold: its people wait for the admin
        assert messages == ["🥶 Пропущено замороженных воркеров: 1."]

        restricted_workers.release("sessions/a.jsession")  # its people to the others: not on hold any more
        instance = types.SimpleNamespace(sessions=None)
        asyncio.run(pool.run(instance, BOT_FUNCTIONS_BY_KEY["join"], factory, report))
        assert seen[-1] == [other] and instance.on_hold == []

        status = types.SimpleNamespace(sessions=None, frozen_too=True)  # SpamBlockFunc's: it finds one unfrozen
        asyncio.run(pool.run(status, BOT_FUNCTIONS_BY_KEY["status"], factory, report))
        assert seen[-1] == [frozen, other]

    def test_a_risky_job_waits_when_every_worker_is_frozen(self):
        from modules import restricted_workers

        pool, _ = self._pool_of("sessions/a.jsession")
        restricted_workers.save(["sessions/a.jsession"])
        restricted_workers.save_status({"sessions/a.jsession": restricted_workers.FROZEN})
        messages = []

        async def report(text):
            messages.append(text)

        async def factory(f):
            raise AssertionError("not run")

        assert asyncio.run(pool.run(types.SimpleNamespace(), BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is False
        assert messages == ["⚠️ Воркеры заморожены Telegram — задачи на них не идут."]

    def test_a_worker_resting_after_a_flood_is_left_out_of_jobs(self):
        pool, (resting, other) = self._pool_of("sessions/a.jsession", "sessions/b.jsession")
        flood_quarantine.rest("sessions/a.jsession", 400)
        instance, messages, seen = types.SimpleNamespace(sessions=None), [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            seen.append(f.sessions)

        assert asyncio.run(pool.run(instance, BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is True
        assert seen == [[other]] and instance.on_hold == [resting]
        assert messages == ["🧊 Пропущено воркеров на отдыхе или карантине после флуда: 1."]

    def test_a_risky_job_leaves_out_a_worker_with_no_proxy(self):
        pool, (bare, other) = self._pool_of("sessions/a.jsession", "sessions/b.jsession")
        pool.storage.jsessions_paths["sessions/a.jsession"] = _proxied(None)
        instance, messages, seen = types.SimpleNamespace(sessions=None), [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            seen.append(f.sessions)

        assert asyncio.run(pool.run(instance, BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is True
        assert seen == [[other]] and instance.on_hold == [bare]  # its people wait for it
        assert messages == ["🌐 Пропущено воркеров без прокси: 1 — с IP сервера рискованные задачи не идут."]

    def test_a_risky_job_waits_when_no_worker_has_a_proxy(self):
        pool, _ = self._pool_of("sessions/a.session")
        del pool.storage.jsessions_paths["sessions/a.session"]  # a .session worker keeps no proxy
        messages, ran = [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            ran.append(True)

        assert asyncio.run(pool.run(types.SimpleNamespace(), BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is False
        assert ran == [] and "нет прокси" in messages[0]

    def test_a_safe_job_runs_on_a_worker_with_no_proxy(self):
        pool, (bare,) = self._pool_of("sessions/a.jsession")
        pool.storage.jsessions_paths["sessions/a.jsession"] = _proxied(None)
        seen = []

        async def report(text):
            pass

        async def factory(f):
            seen.append(f.sessions)

        assert asyncio.run(pool.run(types.SimpleNamespace(), BOT_FUNCTIONS_BY_KEY["bio"], factory, report)) is True
        assert seen == [[bare]]

    def test_a_risky_job_waits_when_every_worker_is_quarantined(self):
        pool, _ = self._pool_of("sessions/a.jsession")
        for _ in range(flood_quarantine.COUNT):
            flood_quarantine.record("sessions/a.jsession")
        messages, ran = [], []

        async def report(text):
            messages.append(text)

        async def factory(f):
            ran.append(True)

        assert asyncio.run(pool.run(types.SimpleNamespace(), BOT_FUNCTIONS_BY_KEY["pm"], factory, report)) is False
        assert ran == [] and "карантине" in messages[0] and "парсинг" not in messages[0]

    def test_a_worker_is_busy_while_its_job_runs_and_not_after(self):
        pool, _ = self._pool_of("sessions/a.jsession")
        during = []

        async def factory(f):
            during.append(pool.busy("sessions/a.jsession"))
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            asyncio.run(pool.run(types.SimpleNamespace(), BOT_FUNCTIONS_BY_KEY["status"], factory, report=None))
        assert during == [True] and not pool.busy("sessions/a.jsession")

    def test_delegates_workers_to_instance(self):
        workers = [_client()]
        pool = _Pool(workers)
        bf = BOT_FUNCTIONS_BY_KEY["status"]
        assert bf.risk == SAFE

        instance = types.SimpleNamespace(sessions=None)
        ran = []

        async def factory(f):
            ran.append(f.sessions)

        asyncio.run(pool.run(instance, bf, factory, report=None))

        assert instance.sessions == workers
        assert ran == [workers]
