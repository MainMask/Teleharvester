"""A project's job slot (bot/services/jobs.py JobManager): a job run, stopped, refused while busy, freed."""

import asyncio
import functools
from types import SimpleNamespace as ns

from bot.services.jobs import JobManager
from modules.registry import BOT_FUNCTIONS_BY_KEY

from fakes import Bot, Pool

_STATUS = BOT_FUNCTIONS_BY_KEY["status"]  # a job's function: its ⬅️ leads to its screen


class TestJobManagerStops:
    def test_double_stop_still_frees_slot(self, monkeypatch):
        from bot.services import jobs as jobs_mod
        from bot.services.jobs import JobManager

        class _Reporter:
            async def start(self):
                return None

            async def finish(self, text):
                await asyncio.sleep(0)

        class _Session:
            async def disconnect(self):
                await asyncio.sleep(0.01)

        monkeypatch.setattr(jobs_mod, "TelegramReporter", lambda *a, **k: _Reporter())

        async def scenario():
            manager = JobManager()

            async def factory(f, reporter):
                await asyncio.sleep(10)

            pool = ns(workers=[_Session()], run=lambda inst, bf, fac, rep: fac(None))
            await manager.run(None, 1, pool, None, _STATUS, factory, "job")
            await asyncio.sleep(0)
            await manager.stop()
            await asyncio.sleep(0.005)  # inside _wrap's cleanup (disconnect)
            await manager.stop()        # second tap
            await asyncio.sleep(0.05)
            return manager

        manager = asyncio.run(scenario())
        assert manager.active is False

    def test_stop_while_starting_aborts_start(self, monkeypatch):
        from bot.services import jobs as jobs_mod
        from bot.services.jobs import JobManager

        manager = JobManager()

        class _Reporter:
            async def start(self):
                await manager.stop()  # /cancel lands while the status message is posted

            async def finish(self, text):
                return None

        monkeypatch.setattr(jobs_mod, "TelegramReporter", lambda *a, **k: _Reporter())
        started = asyncio.run(manager.run(None, 1, ns(workers=[]), None, _STATUS,
                                          lambda f, r: None, "job"))

        assert started is False and manager.active is False


class TestJobSlotBackstop:
    def test_cancel_before_first_step_frees_slot(self, monkeypatch):
        from bot.services import jobs as jobs_mod
        from bot.services.jobs import JobManager

        class _Reporter:
            async def start(self):
                return None

            async def finish(self, text):
                return None

        async def scenario():
            manager = JobManager()
            await manager.run(None, 1, ns(workers=[]), None, _STATUS, lambda f, r: None, "job")
            manager._task.cancel()  # before _wrap ever runs: its try/finally never starts
            await asyncio.sleep(0.01)
            return manager

        monkeypatch.setattr(jobs_mod, "TelegramReporter", lambda *a, **k: _Reporter())
        manager = asyncio.run(scenario())
        assert manager.active is False


class TestJobNotRunLabel:
    def test_a_skipped_job_is_not_done_and_runs_its_cleanup(self, monkeypatch):
        # the job's own finally (content.cleanup) never runs when pool.run skips it: the broadcast's temp media must
        # still go
        from bot.services import jobs as jobs_mod
        from bot.services.jobs import JobManager

        finished, cleaned = [], []

        class _Reporter:
            async def start(self):
                return None

            async def finish(self, text):
                finished.append(text)

        async def pool_run(*a, only=None):
            return False  # RISKY job, no workers (or the only one is scraping)

        async def scenario():
            manager = JobManager()
            await manager.run(None, 1, ns(workers=[], run=pool_run), ns(), _STATUS,
                              lambda f, r: None, "job",
                              cleanup=lambda: cleaned.append(True))
            await asyncio.sleep(0.01)

        monkeypatch.setattr(jobs_mod, "TelegramReporter", lambda *a, **k: _Reporter())
        asyncio.run(scenario())
        assert finished == ["⚠️ Не выполнено"] and cleaned == [True]

class TestStopWhileFinishing:
    def test_completed_job_not_relabelled(self, monkeypatch):
        from bot.services import jobs as jobs_mod
        from bot.services.jobs import JobManager

        finished = []
        manager = JobManager()

        class _Reporter:
            async def start(self):
                return None

            async def finish(self, text):
                # Stop pressed while the final status waits out flood control
                stopped.append(await manager.stop())
                await asyncio.sleep(0.01)
                finished.append(text)

        stopped = []

        async def pool_run(inst, bf, fac, rep, only=None):
            return True

        async def scenario():
            await manager.run(None, 1, ns(workers=[], run=pool_run), ns(), _STATUS,
                              lambda f, r: None, "job")
            await asyncio.sleep(0.05)

        monkeypatch.setattr(jobs_mod, "TelegramReporter", lambda *a, **k: _Reporter())
        asyncio.run(scenario())
        assert stopped == [False] and finished == [f"✅ Готово: {_STATUS.title}"] and manager.active is False


class TestJobManager:
    def test_second_run_refused_while_busy(self):
        async def scenario():
            m = JobManager()
            bot = Bot()
            started = asyncio.Event()
            release = asyncio.Event()

            async def job(f, r):
                started.set()
                await release.wait()

            ok1 = await m.run(bot, 1, Pool(), ns(), BOT_FUNCTIONS_BY_KEY["status"], job, "H1")
            await started.wait()
            ok2 = await m.run(bot, 1, Pool(), ns(), BOT_FUNCTIONS_BY_KEY["status"],
                              lambda f, r: asyncio.sleep(0), "H2")
            release.set()
            await asyncio.sleep(0.05)
            return ok1, ok2, m.active

        ok1, ok2, active = asyncio.run(scenario())
        assert ok1 is True and ok2 is False and active is False

    def test_stop_cancels_and_disconnects(self):
        class S:
            def __init__(self):
                self.disconnected = False

            async def disconnect(self):
                self.disconnected = True

        async def scenario():
            m = JobManager()
            bot = Bot()
            s = S()
            started = asyncio.Event()

            async def job(f, r):
                started.set()
                await asyncio.sleep(3600)

            await m.run(bot, 1, Pool([s]), ns(), BOT_FUNCTIONS_BY_KEY["status"], job, "H")
            await started.wait()
            stopped = await m.stop()
            await asyncio.sleep(0.05)
            return stopped, s.disconnected, m.active

        stopped, disconnected, active = asyncio.run(scenario())
        assert stopped is True and disconnected is True and active is False

    def test_only_the_job_s_own_workers_are_disconnected(self):
        # a worker outside the job (the auto-reply may poll it, a login code be read) stays connected
        class S:
            def __init__(self):
                self.disconnected = False
                self.session = ns(_entities=set())

            async def disconnect(self):
                self.disconnected = True

        class _PickedPool(Pool):
            async def run(self, instance, bot_function, factory, report, only=None):
                instance.sessions = self.workers[:1]  # as WorkerPool.delegate with `only`
                await factory(instance)

        async def scenario():
            m = JobManager()
            mine, other = S(), S()
            await m.run(Bot(), 1, _PickedPool([mine, other]), ns(), BOT_FUNCTIONS_BY_KEY["status"],
                        lambda f, r: asyncio.sleep(0), "H")
            await asyncio.sleep(0.05)
            return mine.disconnected, other.disconnected

        assert asyncio.run(scenario()) == (True, False)

    def test_run_returns_false_when_status_message_fails(self):
        # reporter.start() can't post (chat unreachable): run frees the slot and reports
        # "not started" so the caller's not-started cleanup runs instead of leaking past a raise.
        class _DeadBot(Bot):
            async def send_message(self, *a, **k):
                raise RuntimeError("chat unreachable")

        async def scenario():
            m = JobManager()
            started = await m.run(_DeadBot(), 1, Pool(), ns(), BOT_FUNCTIONS_BY_KEY["status"],
                                  lambda f, r: asyncio.sleep(0), "H")
            return started, m.active

        started, active = asyncio.run(scenario())
        assert started is False and active is False

    def test_job_clears_worker_entity_cache(self):
        # A finished job drops each worker's Telethon in-memory entity set, so a
        # multi-day bot run doesn't accumulate every seen user/chat until restart.
        class S:
            def __init__(self):
                self.session = ns(_entities={("u", 1), ("u", 2)})

            async def disconnect(self):
                pass

        async def scenario():
            m = JobManager()
            s = S()
            await m.run(Bot(), 1, Pool([s]), ns(), BOT_FUNCTIONS_BY_KEY["status"],
                        lambda f, r: asyncio.sleep(0), "H")
            await asyncio.sleep(0.05)
            return s.session._entities

        assert asyncio.run(scenario()) == set()


def test_acquire_is_exclusive():
    m = JobManager()
    assert m.acquire("A", timeout=0) is True
    assert m.acquire("B", timeout=0) is False
    m.release()
    assert m.acquire("C", timeout=0) is True


def test_stop_interactive_calls_on_abort():
    called = []
    m = JobManager()
    m.acquire("X", on_abort=lambda: called.append(True), timeout=0)
    stopped = asyncio.run(m.stop())
    assert stopped is True and called == [True] and m.active is False


def test_non_cancelable_stop_refused():
    m = JobManager()
    m.acquire("Scrape", cancelable=False, timeout=0)
    assert asyncio.run(m.stop()) is False
    assert m.active is True


def test_the_bot_runs_a_new_instance_each_time():
    # a mailing's stats, a run's ledger or progress never outlive the run: resolve() makes a new instance

    from bot.routers._common import resolve

    class _Func:
        def __init__(self, storage, settings):
            self.made_with = (storage, settings)

    functions = {"PmMailingFunc": functools.partial(_Func, "storage", "settings")}
    first, bot_function = resolve(functions, "pmmailing")
    second, _ = resolve(functions, "pmmailing")
    assert first is not second and first.made_with == ("storage", "settings") and bot_function.key == "pmmailing"
