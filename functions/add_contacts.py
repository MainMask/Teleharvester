import asyncio

from telethon.tl.functions.contacts import AddContactRequest
from telethon.tl.types import InputUser

from functions.base import TelethonFunction
from functions.base.base import SKIPPED, AccountLimited
from modules import contacts_ledger, parquet_db, stop_list
from modules.account_limits import DailyCounter


STOPPED = "🚫 Пропущено из стоп-листа (просили не писать)"
LEDGER_SAVE_EVERY = 25  # buffered like the mailing stats; run() always flushes the tail
LIMITS_PATH = "stats/contacts_limits.json"  # each worker's adds today (contacts_per_account_daily, RAMP)


class AddContactsFunc(TelethonFunction):
    """Add users to contacts from a .parquet database"""

    async def _add(self, session, user, row):
        await self.call(session, AddContactRequest(
            id=user,
            # a scrape base has the full name in "name" (no first/last split)
            first_name=row.get("first_name") or row.get("name") or row.get("username") or "contact",
            last_name=row.get("last_name") or "",
            phone=row.get("phone") or ""
        ))

    async def _add_by_username(self, session, row):
        await self._add(session, await self.by_username(session, row), row)

    async def add_one(self, session, row):
        aid = (await self.cached_me(session)).id

        if limited := self.daily_limited(session, aid, self._limits, "контактов"):
            # out for today: the person stays first in the queue, for its next worker (not lost)
            raise AccountLimited(limited)

        owner = row.get("owner_id")
        foreign = owner is not None and owner != aid

        if foreign and not row.get("username"):
            self.skipped += 1  # only the base's owner can reach them
            return SKIPPED

        try:
            if foreign:  # the base's access hash belongs to another account: it can't work here
                await self._add_by_username(session, row)
            else:
                try:
                    await self._add(session, InputUser(row["user_id"], row["access_hash"]), row)
                except AccountLimited:
                    raise
                except Exception:
                    # access_hash is per account: on any worker but the one that scraped the
                    # database it is invalid, so fall back to the username when there is one
                    if not row.get("username"):
                        raise
                    await self._add_by_username(session, row)
        except AccountLimited:
            raise
        except Exception as err:
            self.progress_failed()
            await self._report(f"пропуск 🆔 {row.get('user_id')}: {err}")
            return

        self.added += 1
        self._limits.bump(aid)
        self.ledger[str(row["user_id"])] = aid  # the mailing routes them here
        self._unsaved += 1
        if self._unsaved >= LEDGER_SAVE_EVERY:
            self.flush_ledger()
        self.progress_ok()
        await self._report(f"добавлен 🆔 {row['user_id']}, всего: {self.added}")

    def flush_ledger(self):
        if self._unsaved:
            contacts_ledger.save(self.storage.home, self.ledger)
            self._unsaved = 0

    async def run(self, source, report):
        """`source`: a .parquet base's path, or its rows already read (📚 Вся база: modules/project_base)."""
        self._report = report
        self.added = 0
        self.skipped = 0
        self._me_cache = {}
        self._unsaved = 0
        self._limits = DailyCounter(  # 0: no cap — counted all the same, for a new account's (RAMP)
            LIMITS_PATH, self.settings.contacts_per_account_daily, track=True
        )
        self.progress_prepare()

        try:
            # off the event loop: pq.read_table + to_pylist is blocking and a large
            # DB would otherwise stall the bot's polling loop for its whole duration
            rows = source if isinstance(source, list) else await asyncio.to_thread(parquet_db.load, source)
        except Exception as err:
            self.progress_failed()
            await report(str(err))
            return

        if not rows:
            self.progress_failed()
            await report("База пуста!")
            return
        rows, stopped = stop_list.drop(rows, stop_list.load())  # who asked not to be written to: not added either
        if stopped:
            await report(f"{STOPPED}: {stopped}")

        self.ledger = contacts_ledger.load(self.storage.home)
        await self.check_workers(report)
        # already in a current worker's contacts (one on hold too): skip; a removed worker's
        # people are re-added
        workers = {self.worker_id(s) for s in self.sessions + self.on_hold} - {None}
        total = len(rows)
        rows = [r for r in rows if self.ledger.get(str(r["user_id"])) not in workers]
        already = total - len(rows)
        self.progress_total(len(rows))

        async def on_out(worker, err, queues):
            me = self._me_cache.get(id(worker))
            await report(f"[{me.first_name if me else '?'}] {err} — в этом запуске больше не добавляет")

        processed = waiting = 0
        try:
            queues = []
            for sessions, queue in self.split_queues(rows):
                # on hold (scraping): its people wait for it
                if sessions and sessions[0] in self.on_hold:
                    waiting += len(queue)
                    self.progress_drop(len(queue))
                    continue
                queues.append([sessions, queue, 0])
            # the workers in turn, each worker_gap apart: not a worker's whole share within minutes
            processed = await self.run_in_turn(queues, self.add_one, on_out)
            for _, queue, done in queues:
                self.progress_drop(len(queue) - done)  # its accounts ran out: the rest is skipped
        finally:
            self.flush_ledger()  # persist the tail on any exit (success, error, cancel)

        await report(f"Готово. Добавлено контактов: {self.added}")
        if already:
            await report(f"Уже в контактах (пропущено): {already}")
        if self.skipped:
            await report(f"Пропущено без username (база другого аккаунта): {self.skipped}")
        if waiting:
            await report(f"Ждут своего воркера (он не участвует в этом запуске): {waiting}")
        if processed + waiting < len(rows):
            await report(
                f"Внимание: обработано {processed}/{len(rows)} — воркеры исчерпали лимиты, "
                "остаток пропущен."
            )
