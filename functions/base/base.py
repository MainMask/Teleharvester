import asyncio
import itertools
import os
import random
import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse
from telethon import types
from telethon.errors import (
    FloodWaitError as RateLimitError,
    FrozenMethodInvalidError,
    PeerFloodError as PeerLimitError,
    SlowModeWaitError,
    UserBannedInChannelError,
    UserDeactivatedBanError as AccountDeactivatedError,
    UserRestrictedError as AccountRestrictedError,
)

from modules.registry import menu_path
from modules import batches, flood_quarantine, profile_done, restricted_workers
from scraper.channels import TME_PREFIX
from modules.account_limits import AccountLimited, SpamLimited  # here too: the functions import them from this module

if TYPE_CHECKING:  # annotations only: no import cycle at run time
    from telethon import TelegramClient

    from modules.settings import Settings
    from modules.storages.sessions_storage import SessionsStorage


def pick_seconds(pause) -> int:
    """Seconds to wait for a [sec] or [min, max] setting (a reversed range, e.g. "5-2", tolerated)."""
    return pause[0] if len(pause) == 1 else random.randint(*sorted(pause[:2]))


POST_LINK_HINT = "Нужна ссылка на пост: t.me/name/123 или t.me/c/…/123."
_TME_LINK = re.compile(rf"{TME_PREFIX}/")  # a post's link starts so

SKIPPED = object()  # returned by a rotation action that skipped an item without any request
# a channel's setup (📺, the warmup's), whose FloodWait is its method's alone, as a profile's (_benches)
_CHANNEL_SETUP = {"CreateChannelRequest", "UpdateUsernameRequest", "CheckUsernameRequest", "EditPhotoRequest",
                  "EditTitleRequest", "DeleteChannelRequest"}


def _benches(request) -> bool:
    """A long FloodWait on `request` rests the worker from every job (modules/flood_quarantine.py) — Telegram's wait
    is that method's alone: a profile's or a channel's setup (account.*, photos.*, _CHANNEL_SETUP) leaves its PMs,
    contacts and joins be, only the run leaves it; any other request does, an unknown one (None) too."""
    area = type(request).__module__.rsplit(".", 1)[-1]
    return not (area in ("account", "photos") or area == "channels" and type(request).__name__ in _CHANNEL_SETUP)


def _problems_only(report):
    """report for a @SpamBot check inside a run: "✅ active" × N would bury the run's own report."""
    async def problems(text):
        if not text.startswith("✅"):
            await report(text)
    return problems


class BaseFunction:
    # set by the subclass (TelethonFunction.__init__)
    storage: "SessionsStorage"
    settings: "Settings"
    sessions: "list[TelegramClient]"
    on_hold: "list[TelegramClient]"  # kept out of this run for now (WorkerPool.delegate)
    rate_wait_limit = 300  # seconds; a longer wait means the account is exhausted
    max_rate_retries = 5   # consecutive rate-limit waits on one call before giving up
    progress = None        # the bot's Progress for the running job (the 📊 button); None outside a job
    turn_gap = "worker_gap"  # the settings' pause between one worker's actions in run_in_turn
    frozen_too = False  # handed the frozen workers too (WorkerPool.delegate): the status check's only

    def progress_prepare(self):  # the total comes after some prep (a check, a parse)
        if self.progress is not None:
            self.progress.prepare()

    def progress_total(self, total: int | None):  # None: open-ended, count steps only
        if self.progress is not None:
            self.progress.start(total)

    def progress_step(self):
        if self.progress is not None:
            self.progress.step()

    def progress_drop(self, n: int):  # a worker stopped early: n of the total won't happen
        if self.progress is not None:
            self.progress.drop(n)

    def progress_extend(self, n: int):  # n items get a second pass: n more steps in the total
        if self.progress is not None:
            self.progress.extend(n)

    # The job summary's counts: called next to the line reporting an item's or a worker's
    # outcome; totals, pauses and notes count nothing, whatever their wording.
    def progress_ok(self):
        if self.progress is not None:
            self.progress.ok += 1

    def progress_failed(self):
        if self.progress is not None:
            self.progress.failed += 1

    async def report_ok(self, report, text: str):
        """An outcome counted ok (progress_ok) and its line reported."""
        self.progress_ok()
        await report(text)

    async def report_failed(self, report, text: str):
        """An outcome counted failed (progress_failed) and its line reported."""
        self.progress_failed()
        await report(text)

    @staticmethod
    def parse_message_link(link):
        """Parse a t.me message link into (peer, message_id).

        Public: t.me/<name>/<id> -> ("<name>", id).
        Private: t.me/c/<channel_id>/<id> -> (PeerChannel(channel_id), id).
        Topic links (.../<topic>/<id>) and a ?single / ?comment= query are accepted.
        """
        parts = link.split("?")[0].rstrip("/").split("/")
        message_id = int(parts[-1])

        if "c" in parts[:-2]:
            return types.PeerChannel(int(parts[parts.index("c") + 1])), message_id

        # the peer is the segment right after the host (a topic id may follow it)
        # the hosts _TME_LINK takes, in any case
        host = next((i for i, p in enumerate(parts) if p.lower().endswith(("t.me", "telegram.me", "telegram.dog"))),
                    None)
        peer = parts[host + 1] if host is not None else parts[-2]
        if peer == "c":  # t.me/c/<id>: a private chat's own link, no post in it
            raise ValueError(f"not a post link: {link}")
        return peer, message_id

    @classmethod
    def is_message_link(cls, link: str) -> bool:
        """The link points at a post (see parse_message_link): checked as it is typed, not when
        every worker fails on it."""
        if not _TME_LINK.match(link.strip()):
            return False
        try:
            peer, _ = cls.parse_message_link(link)
        except (ValueError, IndexError):
            return False
        # t.me/+<hash> is an invite: no post in it
        return not (isinstance(peer, str) and peer.startswith("+"))

    @staticmethod
    def comment_id(link) -> int | None:
        """The comment a t.me post link points at (…/<post>?comment=<id>), or None."""
        comment = parse_qs(urlparse(link.strip()).query).get("comment")
        return int(comment[0]) if comment and comment[0].isdigit() else None

    async def safe_call(self, make_awaitable, session=None):
        """Run make_awaitable() (a no-arg callable returning a coroutine), waiting out
        short rate-limit waits and flagging inactive accounts via AccountLimited. `session`: the
        worker it runs on, which a longer FloodWait rests and a long one counts towards its quarantine
        (modules/flood_quarantine.py) — but a profile's or a channel's setup's (_benches)."""
        retries = 0

        while True:
            try:
                return await make_awaitable()
            except (RateLimitError, SlowModeWaitError) as err:
                if err.seconds <= self.rate_wait_limit and retries < self.max_rate_retries:
                    retries += 1
                    await asyncio.sleep(err.seconds + 1)
                    continue

                why = f"флуд-лимит {err.seconds} с"
                # slow mode is the chat's, not the account's
                if isinstance(err, RateLimitError) and err.seconds > self.rate_wait_limit and session is not None \
                        and _benches(err.request):
                    path = self.storage.get_session_path(session)
                    if path is not None and not flood_quarantine.rest(path, err.seconds) \
                            and err.seconds >= flood_quarantine.LONG and (end := flood_quarantine.record(path)):
                        why += f" — 🧊 карантин до {flood_quarantine.text(end)}"
                raise AccountLimited(why) from err
            except AccountDeactivatedError as err:
                raise AccountLimited(str(err)) from err
            # UserBannedInChannel: the account is spam-restricted from all groups/channels
            except (PeerLimitError, AccountRestrictedError, UserBannedInChannelError) as err:
                raise SpamLimited(str(err)) from err
            except FrozenMethodInvalidError as err:  # frozen: it can do next to nothing, every next request fails alike
                if session is not None:
                    await self._mark_frozen(session)
                raise SpamLimited("аккаунт заморожен Telegram — 🥶 в задачи не идёт до разморозки") from err

    async def _mark_frozen(self, session):
        """A worker a job found frozen: 🥶 at once (restricted_workers.mark_frozen), not at the next status check —
        no other job is handed it meanwhile (WorkerPool.delegate); its batch's numbers too."""
        from functions.spamblock import freeze  # spamblock imports this module

        path = self.storage.get_session_path(session)
        if path is None:
            return
        try:
            found = await freeze(session)  # its deletion date, if Telegram tells it
        except Exception:  # not read: frozen all the same (FROZEN_METHOD_INVALID), with no date
            found = None
        restricted_workers.mark_frozen(path, found[1] if found else "")
        batches.mark_frozen(profile_done.worker_key(self.storage, path))

    async def call(self, session, request):
        """session(request) through safe_call: short rate-limit waits waited out, an exhausted account flagged."""
        return await self.safe_call(lambda: session(request), session)

    async def run_in_turn(self, queues, action, on_out) -> int:
        """`queues`' rows, the workers in turn: the next to act is the worker whose pause (the settings' `turn_gap`:
        worker_gap, a PM mailing's pm_gap; read at each step: a change in ⚙️ applies to a running job) ended first,
        settings.delay between any two actions — no worker does its whole share within minutes, the next one's after it.
        `queues`: [[takers, rows, the next row's index], …], the index advanced here; a worker takes the first of them
        it is among the takers of with rows left (its own queue before a shared one). `action(worker, row)` acts
        (SKIPPED: no request, no pause). A worker out (AccountLimited) acts no more this run: its row stays first in its
        queue, for the queue's other takers, and `on_out(worker, err, queues)` says what becomes of the rest. Each
        worker is connected at its first turn, released once out or at the end. Returns the rows processed."""
        loop = asyncio.get_running_loop()
        workers = list({id(worker): worker for takers, _, _ in queues for worker in takers}.values())
        ready = dict.fromkeys(map(id, workers), 0.0)  # loop time each one may act again
        out: set = set()
        connected: dict = {}
        processed, next_action = 0, 0.0

        def queue_of(worker):
            return next((queue for queue in queues
                         if any(taker is worker for taker in queue[0]) and queue[2] < len(queue[1])), None)

        async def release(worker):
            if (context := connected.pop(id(worker), None)) is not None:
                await context.__aexit__(None, None, None)

        try:
            while able := [worker for worker in workers if id(worker) not in out and queue_of(worker)]:
                worker = min(able, key=lambda one: ready[id(one)])
                if (wait := max(ready[id(worker)], next_action) - loop.time()) > 0:
                    await asyncio.sleep(wait)
                if id(worker) not in connected:
                    connected[id(worker)] = context = self.storage.ainitialize_session(worker)
                    await context.__aenter__()
                queue = queue_of(worker)
                try:
                    result = await action(worker, queue[1][queue[2]])
                except AccountLimited as err:  # its try may have reached Telegram (PeerFlood): the delay all the same
                    next_action = loop.time() + pick_seconds(self.settings.delay)
                    out.add(id(worker))
                    await on_out(worker, err, queues)
                    await release(worker)
                    continue
                queue[2] += 1
                processed += 1
                self.progress_step()
                if result is not SKIPPED:
                    now = loop.time()
                    ready[id(worker)] = now + pick_seconds(getattr(self.settings, self.turn_gap))
                    next_action = now + pick_seconds(self.settings.delay)
        finally:
            for worker in [one for one in workers if id(one) in connected]:
                await release(worker)
        return processed

    async def gather_in_order(self, work, report, sessions=None):
        """Run work(session, report) on every worker at once, but keep the report in
        worker order: the first unfinished worker reports live, later ones are held
        until every worker before them is done. Returns the results in worker order.
        Meant for one-shot jobs: a long one would hide all workers but the first."""
        sessions = self.sessions if sessions is None else sessions
        held = [[] for _ in sessions]
        done = [False] * len(sessions)
        current = 0
        flushing = False  # one flusher at a time, or two could interleave held lines
        self.progress_total(len(sessions))

        def reporter(index):
            async def worker_report(text):
                # while a flusher is sending this worker's held lines, a new one queues behind them
                if index == current and not held[index] and not flushing:
                    await report(text)
                else:
                    held[index].append(text)
            return worker_report

        async def one(index, session):
            nonlocal current, flushing
            try:
                return await work(session, reporter(index))
            finally:
                done[index] = True
                self.progress_step()
                if not flushing:  # else the running flusher sees this worker done
                    flushing = True
                    try:
                        while current < len(sessions):
                            while held[current]:  # lines reported meanwhile land here too
                                await report(held[current].pop(0))
                            if not done[current]:
                                break
                            current += 1
                    finally:
                        flushing = False

        return await asyncio.gather(*[one(i, s) for i, s in enumerate(sessions)])

    async def run_sequential(self, work, report, sessions=None, pause="profile_pause"):
        """Run work(session, report) on each worker one at a time, pausing a random
        settings.<pause> ([min, max] or [sec]) between accounts (never before the first, nor
        after the last), read before each pause: one changed in ⚙️ applies to the running job.
        Returns the results in worker order.

        Firing the same action on every account within the same second (as gather_in_order
        does) marks the accounts as one operated cluster: profile-wide edits (name, bio,
        username, 2FA, photo) use profile_pause; engagement on one target (reactions, votes, reports, a PM) passes
        worker_gap — seconds apart would still be the pattern. Either way, spacing the actions out breaks it.
        """
        sessions = self.sessions if sessions is None else sessions
        self.progress_total(len(sessions))
        results = []

        for index, session in enumerate(sessions):
            if index:
                seconds = pick_seconds(getattr(self.settings, pause))
                await report(f"Пауза перед следующим воркером: {seconds} с")
                await asyncio.sleep(seconds)
            results.append(await work(session, report))
            self.progress_step()

        return results

    def worker_file(self, session) -> str:
        """The worker's session file name: its key in the outreach logs; "" for one no longer here."""
        return os.path.basename(self.storage.get_session_path(session) or "")

    def json_session(self, session):
        """The worker's .jsession; None for a .session worker or one no longer here."""
        return self.storage.jsessions_paths.get(self.storage.get_session_path(session))

    def worker_id(self, session):
        """The worker's Telegram user id from its .jsession (no request); None if unknown."""
        js = self.json_session(session)
        return js.account.account.user_id if js is not None else None

    def drop_restricted(self) -> int:
        """Leave out of self.sessions the workers the last status check found permanently
        restricted; returns how many were left out. Until the admin releases its contacts
        (stats/released.json) one goes on hold: its people wait. A released one is out for
        good, on hold too: its people go to the other workers."""
        excluded = restricted_workers.load()
        if not excluded:
            return 0
        released = restricted_workers.load_released()
        path = self.storage.get_session_path
        out = [s for s in self.sessions if path(s) in excluded]
        gone = [s for s in self.on_hold if path(s) in excluded and path(s) in released]
        self.sessions = [s for s in self.sessions if path(s) not in excluded]
        self.on_hold = [s for s in self.on_hold if s not in gone] + [s for s in out if path(s) not in released]
        return len(out) + len(gone)

    async def check_workers(self, report):
        """Ask @SpamBot about self.sessions before a run: dead sessions leave the pool,
        permanently restricted and frozen ones are left out (see functions/spamblock.py), ones
        restricted until a date sit this run out on hold."""
        from functions.spamblock import FOR_GOOD, SpamBlockFunc  # spamblock imports this module

        await report("Проверяю воркеров у @SpamBot…")
        checker = SpamBlockFunc(self.storage, self.settings)
        checker.sessions = self.sessions

        blocks = await checker.run(_problems_only(report))
        # a dead session was moved to sessions/inactive and forgotten by the storage
        self.sessions = [s for s in self.sessions if self.storage.get_session_path(s) is not None]

        # restricted until a date: can't write to strangers, so not this run; its people wait for it
        until = [s for date, sessions in blocks.items() if date not in FOR_GOOD for s in sessions]
        if until:
            self.sessions = [s for s in self.sessions if s not in until]
            self.on_hold += until
            await report(f"Пропущено воркеров, ограниченных до даты: {len(until)}")

        if dropped := self.drop_restricted():
            await report(f"Пропущено бессрочно ограниченных и замороженных воркеров: {dropped}")
        if waiting := checker.waiting():
            await report(f"Контакты бессрочно ограниченных воркеров ждут решения "
                         f"({sum(people for *_, people in waiting)} чел.): "
                         f"{menu_path('status')}")

    async def worker_gone(self, session, report) -> bool:
        """Ask @SpamBot about a worker that stopped mid-run: True if it is out for good, i.e.
        dead (moved to sessions/inactive). A permanently restricted one is not: its people wait
        for the admin's decision (see drop_restricted)."""
        from functions.spamblock import SpamBlockFunc  # spamblock imports this module

        checker = SpamBlockFunc(self.storage, self.settings)
        checker.sessions = [session]

        blocks = await checker.scan(_problems_only(report))
        return bool(await checker.drop_dead(blocks))

    def split_queues(self, rows, assigned=None):
        """[(sessions, rows), ...]: which workers may take which people of a scraped base.

        A person goes to one worker when
          1. `assigned` ({"<user_id>": worker id}, the contacts ledger) names a current worker;
          2. else, without a username, to the owner of their row: its access hash is valid for
             the account that scraped it only (a members base collected again by another
             account has rows of both, see scraper/members.py).
        Everyone else is a shared queue for all workers, the owners last: they take the shared
        people only once the others ran out (or when they are the only free workers). If a worker
        runs out (limit / restriction), its own people wait for it: nobody else takes them. A
        worker on hold keeps its people too: the caller holds its queue back.
        A plain list (.txt) has none of this: one queue for all workers; so has a list's line among a base's rows
        (📚 Вся база: modules/project_base.merged) — it is shared.
        """
        if not any(isinstance(row, dict) for row in rows):
            return [(self.sessions, rows)]

        by_id = {self.worker_id(s): s for s in self.sessions + self.on_hold}
        by_id.pop(None, None)
        owners = {id(by_id[row.get("owner_id")]) for row in rows
                  if isinstance(row, dict) and row.get("owner_id") in by_id}
        assigned = assigned or {}

        own, shared = {}, []
        for row in rows:
            worker = None
            if isinstance(row, dict):
                worker = by_id.get(assigned.get(str(row["user_id"])))
                if worker is None and not row.get("username"):
                    worker = by_id.get(row.get("owner_id"))
            if worker is None:
                shared.append(row)
            else:
                own.setdefault(id(worker), (worker, []))[1].append(row)

        queues = [([worker], worker_rows) for worker, worker_rows in own.values()]
        others = [s for s in self.sessions if id(s) not in owners]
        queues.append((others + [s for s in self.sessions if id(s) in owners], shared))
        return queues

    async def delay(self):
        await asyncio.sleep(pick_seconds(self.settings.delay))

    async def gap(self):
        """settings.worker_gap: the pause between one worker's touches of people (PMs, contact adds, invites), its
        sends into one chat, and between the workers' turns at one target (a join, a report)."""
        await asyncio.sleep(pick_seconds(self.settings.worker_gap))

    def starts(self, count: int) -> list[int]:
        """Seconds each of `count` workers at one chat or post at once waits before its first send: worker_gap after
        the one before it — all of them starting in the same second is the cluster's tell."""
        return [0, *itertools.accumulate(pick_seconds(self.settings.worker_gap) for _ in range(count - 1))]
