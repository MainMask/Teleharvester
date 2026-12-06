import asyncio
from collections import Counter

from telethon import TelegramClient

from modules.storages.sessions_storage import connect_client, release_client

from modules import flood_quarantine, restricted_workers
from modules.registry import ADD, PROXIES, RISKY, BotFunction, menu_path


class Interrupted(ConnectionError):
    """borrow()'s work cut short: a job's end released the account mid-use (Telethon cancels a disconnected client's
    requests)."""

    def __init__(self):
        super().__init__("соединение прервано")


async def borrow(pool, client, path: str, work, timeout: float):
    """work() on the account's own client — a worker's is the one its jobs and the auto-reply use,
    so its key is never used from a second connection — connected for it, within `timeout`
    (connect() too: a dead proxy must not hang the button). The account counts as busy meanwhile
    (no scrape starts on it); one a job or the auto-reply uses stays connected, else it is released.
    Whatever goes wrong is an Exception for the caller (a timeout's has no text), Interrupted for a release mid-use;
    only the bot's own stop cancels."""
    async def run():
        await connect_client(client)  # a no-op if a job already has it connected
        return await work()

    pool.borrowed[path] += 1  # before any await: a scrape must not start on it meanwhile
    try:
        return await asyncio.wait_for(run(), timeout)
    except asyncio.CancelledError:
        task = asyncio.current_task()
        assert task is not None  # a coroutine runs in a task
        if task.cancelling():  # the bot is stopping
            raise
        raise Interrupted() from None
    finally:
        pool.borrowed[path] -= 1  # before the busy check, or it would see this use itself
        if not pool.borrowed[path]:
            del pool.borrowed[path]
        if not pool.busy(path):
            await release_client(client)  # the cache would grow every use


class HostActionBlocked(Exception):
    """A risky action was about to run on something that is not a delegated worker."""


class WorkerPool:
    """The single entry point for running a function on worker accounts.

    Host protection: the bot (Bot API) performs no MTProto actions and never appears
    here. This class enforces that invariant explicitly — every executor must be a
    Telethon worker of its project (bot/services/workspaces.py), and RISKY functions refuse to run with no workers.
    """

    def __init__(self, sessions_storage):
        self.storage = sessions_storage
        # the ScrapeAccount (a worker or a personal one) the scraper runs on (bot/routers/scraping/):
        # new jobs run without it, so one account never scrapes and mails at once
        self.scraping = None
        self.in_job: list = []  # the workers of the job run() is running: no scrape starts on them
        self.polling = None  # the session path autoreply is polling now: no scrape starts on it either
        # the session paths borrow() uses now — 🔑 Код входа, a chat names check (path -> uses in
        # flight: a double 🔄): nor on them
        self.borrowed: Counter = Counter()
        # every project's pool (bot/services/workspaces.py): a personal account is every project's, so
        # one in use by any of them is busy in all
        self.peers = [self]

    @property
    def workers(self) -> list:
        return list(self.storage.sessions)

    def count(self) -> int:
        return len(self.workers)

    @staticmethod
    def _assert_workers(sessions):
        for session in sessions:
            if not isinstance(session, TelegramClient):
                raise HostActionBlocked(
                    "risky actions are delegated to worker accounts only, never the host"
                )

    def busy(self, path: str) -> bool:
        """The account (session path) is in the job run() is running, autoreply polls it or
        borrow() uses it — in any project's pool (peers)."""
        return any(path == pool.polling or pool.borrowed[path] > 0
                   or any(pool.storage.get_session_path(worker) == path for worker in pool.in_job)
                   for pool in self.peers)

    def scraped(self, path: str) -> bool:
        """A scrape runs on the account (session path), in any project (peers)."""
        return any(pool.scraping is not None and pool.scraping.path == path for pool in self.peers)

    def delegate(self, func_instance, only=None, risky=False) -> list:
        """Point a function at the workers (never the host) but the one the scraper runs
        on, the ones resting or on quarantine after FloodWaits (modules/flood_quarantine.py), the frozen ones (but for
        the status check: SpamBlockFunc.frozen_too) and, for a `risky` one,
        the ones with no proxy (they would act from the server's own IP), which are put on hold;
        returns the worker list. `only` (session paths) narrows it to the workers the operator picked."""
        return self._hand(func_instance, only, risky)[0]

    def _hand(self, func_instance, only=None, risky=False) -> tuple[list, list, list[float], list, list]:
        """delegate's, with why the others are held, each told once: (the workers, the one the scrape runs on, the
        resting ones' rest ends, the proxyless, the frozen)."""
        workers = self.workers
        if only is not None:
            workers = [w for w in workers if self.storage.get_session_path(w) in only]
        scraped = [w for w in workers
                   if self.scraping is not None and self.storage.get_session_path(w) == self.scraping.path]
        workers = [w for w in workers if w not in scraped]
        frozen = [] if getattr(func_instance, "frozen_too", False) else self._frozen(workers)
        workers = [w for w in workers if w not in frozen]
        rest_ends = flood_quarantine.rest_ends()
        ends = {id(w): end for w in workers if (end := rest_ends.get(self.storage.get_session_path(w))) is not None}
        resting = [w for w in workers if id(w) in ends]
        workers = [w for w in workers if id(w) not in ends]
        proxyless = [w for w in workers if not self.has_proxy(w)] if risky else []
        workers = [w for w in workers if w not in proxyless]
        self._assert_workers(workers)
        func_instance.sessions = workers
        # a mailing keeps their people for them (see split_queues); a frozen one's till released: then they go to the
        # others, as a released one's (drop_restricted) — and it is not told twice, here and there
        released = restricted_workers.load_released()
        func_instance.on_hold = scraped + resting + proxyless + [
            w for w in frozen if self.storage.get_session_path(w) not in released]
        return workers, scraped, list(ends.values()), proxyless, frozen

    def _frozen(self, workers) -> list:
        """The ones the last status check found frozen: they can do next to nothing (Telegram's read-only mode)."""
        frozen = restricted_workers.frozen_paths()
        return [w for w in workers if self.storage.get_session_path(w) in frozen]

    def has_proxy(self, worker) -> bool:
        """The worker connects through a proxy of its own: a .jsession's; a .session keeps none."""
        session = self.storage.jsessions_paths.get(self.storage.get_session_path(worker))
        return session is not None and session.account.proxy is not None

    async def run(self, func_instance, bot_function: BotFunction, coro_factory, report, only=None) -> bool:
        """Delegate a job to the workers (`only`: the picked ones, see delegate); False if it
        was not run at all.

        coro_factory(func_instance) returns the awaitable to run (the function's run()).
        """
        workers, scraped, ends, proxyless_workers, frozen_workers = self._hand(
            func_instance, only, risky=bot_function.risk == RISKY)
        proxyless, frozen = len(proxyless_workers), len(frozen_workers)
        scraping = self.scraping if scraped else None  # the worker left out for the scrape
        resting = (f"⚠️ Воркеры на ⏸ отдыхе или 🧊 карантине после флуда: первый выйдет "
                   f"{flood_quarantine.text(min(ends))}.") if ends else None
        no_proxy = (f"⚠️ У воркеров нет прокси — с IP сервера рискованные задачи не идут. Выдайте: "
                    f"{menu_path(PROXIES)}.") if proxyless else None
        all_frozen = "⚠️ Воркеры заморожены Telegram — задачи на них не идут." if frozen else None

        if only is not None and not workers:
            await report(
                "⚠️ Выбранный воркер занят парсингом — дождитесь его окончания." if scraping else
                resting or no_proxy or all_frozen or
                f"⚠️ Выбранные воркеры недоступны. Начните заново: {menu_path(bot_function.key)}."
            )
            return False

        if bot_function.risk == RISKY and not workers:
            await report(
                "⚠️ Единственный воркер занят парсингом — дождитесь его окончания." if scraping else
                resting or no_proxy or all_frozen or f"⚠️ У проекта нет воркеров. Добавьте: {menu_path(ADD)}."
            )
            return False

        self.in_job = workers  # before any await: a scrape must not start on them meanwhile
        try:
            if scraping is not None:
                await report(f"ℹ️ Воркер {scraping.label} занят парсингом — задача идёт без него.")
            if ends:
                await report(f"🧊 Пропущено воркеров на отдыхе или карантине после флуда: {len(ends)}.")
            if frozen:
                await report(f"🥶 Пропущено замороженных воркеров: {frozen}.")
            if proxyless:
                await report(f"🌐 Пропущено воркеров без прокси: {proxyless} — с IP сервера рискованные задачи "
                             "не идут.")
            await coro_factory(func_instance)
        finally:
            self.in_job = []
        return True
