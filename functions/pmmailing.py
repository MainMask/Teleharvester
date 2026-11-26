import asyncio
import math
import os
import random
from datetime import datetime

from telethon import types
from telethon.errors import (
    InputUserDeactivatedError, PeerIdInvalidError, UserIsBlockedError, UsernameInvalidError, UsernameNotOccupiedError,
)
from telethon.tl.functions.users import GetRequirementsToContactRequest

from functions.base import TelethonFunction
from functions.base.base import SKIPPED, AccountLimited, SpamLimited
from modules import contacts_ledger, json_file, outreach, parquet_db, paused_workers, rich_message, stop_list
from modules.projects import MAILING_STATS, as_username
from modules.account_limits import DailyCounter
from modules.registry import ACCOUNT_LIST, menu_path


STATS_NAME = MAILING_STATS  # who was written to, in the project's folder: a project keeps its own
LIMITS_PATH = os.path.join("stats", "account_limits.json")

# The stats ledger grows by one entry per unique recipient ever messaged and is
# rewritten in full on each save. Buffer this many successes in memory before
# flushing it (run() always flushes the tail), so a multi-day campaign doesn't
# rewrite a large file on every single send. A hard crash can then lose up to this
# many of the most recent records (at worst that many recipients re-messaged next
# run); acceptable for a dedup/stat ledger. account_limits.json stays per-send: it
# is small (pruned to today) and its per-send write guards the daily cap on a crash.
STATS_SAVE_EVERY = 25

# Recipients asked about in one users.getRequirementsToContact call (Telegram documents no
# limit; a failed call leaves its batch unchecked (reported once), see check_requirements).
REQUIREMENTS_BATCH = 100

GONE = "аккаунт удалён или недоступен, больше не пишу"
CLOSED = "заблокировал воркера — в 🚫 стоп-листе, больше не пишем"
GONE_SKIPPED = "Пропущено недоступных (удалены или нет такого username)"
NO_PREMIUM = "нет Premium"  # a worker the Premium pass polled without it: passes its recipient on, unsaid
SKIP_ASK = ("Кому писать: только тем, кому рассылка ещё не писала, или всем — и тем, кому уже "
            "писали?")  # bot/routers/mailing.py


class NightPause(AccountLimited):
    """Outside outreach.FIRST_HOUR..LAST_HOUR: the run stops (_stop_night), its rest left for the next run."""


def daytime() -> bool:
    """Between outreach.FIRST_HOUR and LAST_HOUR, Moscow time: a stranger's message at night is reported as spam
    sooner."""
    return outreach.FIRST_HOUR <= datetime.now().hour < outreach.LAST_HOUR


def night_line() -> str:
    return f"🌙 Ночная пауза: люди получают сообщения с {outreach.FIRST_HOUR}:00 до {outreach.LAST_HOUR}:00 МСК"


def gone(err) -> bool:
    """The recipient can't be reached by any worker, now or later: a deleted (or Telegram-banned)
    account, or a username nobody has. Kept in stats, so no later mailing writes to them.
    Not PeerIdInvalid (an older base's hash may be another account's) nor a phone not found
    (contacts.importContacts answers so at its limit too): a live person would be dropped."""
    if isinstance(err, (InputUserDeactivatedError, UsernameNotOccupiedError, UsernameInvalidError)):
        return True
    return isinstance(err, ValueError) and str(err).startswith("No user has")  # Telethon's unknown username


class PmMailingFunc(TelethonFunction):
    """Mailing to PM (with stats)"""

    turn_gap = "pm_gap"  # a worker's PMs spread over hours (the follow-up's too: its subclass)
    _run_id = None  # the outreach run its sends are logged under (run)
    stopped = None  # what _stop_all said: the run stopped by its workers' restrictions (the launch tells every admin)
    _night = False  # the run stopped for the night (_stop_night): its rest unsent, said there
    _variants = {}  # recipient key -> its variant in an A/B run (_assign: replaced, never changed in place)

    def load_stats(self):
        self.stats = json_file.load(os.path.join(self.storage.home, STATS_NAME), {})

    def save_stats(self):
        json_file.save(os.path.join(self.storage.home, STATS_NAME), self.stats)

    def _record(self, recipient) -> dict:
        """The recipient's stats entry, counted towards the next save (see STATS_SAVE_EVERY)."""
        self._unsaved += 1
        return self.stats.setdefault(self.recipient_key(recipient), {"count": 0})

    def record_success(self, recipient):
        entry = self._record(recipient)
        entry["count"] += 1
        if isinstance(recipient, dict) and recipient.get("username"):  # a list's @name finds them by it
            entry["username"] = recipient["username"]
        entry["last_date"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if self._unsaved >= STATS_SAVE_EVERY:
            self.flush_stats()

    def record_gone(self, recipient):
        """A recipient no one can write to (see gone): kept with no sends, so it is skipped next time."""
        self._record(recipient)["gone"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if self._unsaved >= STATS_SAVE_EVERY:
            self.flush_stats()

    def flush_stats(self):
        """Persist successes buffered since the last save (see STATS_SAVE_EVERY)."""
        if self._unsaved:
            self.save_stats()
            self._unsaved = 0

    @staticmethod
    def recipient_key(recipient):  # stable string key for stats
        if isinstance(recipient, dict):
            return str(recipient["user_id"])  # a username can change or appear; the id can't

        return recipient

    @staticmethod
    def recipient_label(recipient):  # how a recipient is shown in reports
        if isinstance(recipient, dict):
            return recipient.get("username") or str(recipient["user_id"])

        return recipient

    async def _deliver(self, session, peer, content):
        """The sent message (a list of them for an album); its {a|b|…} variants each picked anew."""
        return await rich_message.send(session, peer, rich_message.spin(content), self.safe_call, report=self._report)

    def _assign(self, recipients, content, content_b):
        """An A/B run's (`content_b`): each recipient's variant, half A and half B at random, before the queues are
        split — so every worker sends both."""
        self._contents = {"A": content, "B": content_b}
        self._variants = {}
        if content_b is None:
            return
        labels = (list(outreach.VARIANTS) * (len(recipients) // 2 + 1))[:len(recipients)]
        random.shuffle(labels)
        self._variants = {self.recipient_key(r): label for r, label in zip(recipients, labels)}

    def _content_for(self, recipient):
        return self._contents[self._variants.get(self.recipient_key(recipient), "A")]

    async def resolve_peer(self, session, recipient, foreign=False):
        if isinstance(recipient, dict):
            if foreign:  # the base's access hash belongs to another account: it can't work here
                return await self.by_username(session, recipient)
            return types.InputPeerUser(recipient["user_id"], recipient["access_hash"])

        if self._is_phone(recipient):
            users = await self.import_phone_contact(session, recipient)
            if not users:
                raise ValueError(f"номер {recipient} не найден")
            return users[0]

        return recipient

    async def check_requirements(self, session, recipient, me):
        """Ask Telegram what this worker needs to write to `recipient` and the base's
        next people in its queue (one request for up to REQUIREMENTS_BATCH): the answer
        depends on the worker (its Premium, its contacts), so it is cached per worker.
        A failed check leaves the batch unknown: they are sent to as without it."""
        rows, start = self._positions.get(id(recipient), ([recipient], 0))
        batch = []
        for row in rows[start:]:
            if len(batch) == REQUIREMENTS_BATCH:
                break
            if not isinstance(row, dict):  # a list's line in 📚 Вся база's queue: nothing to check by
                continue
            if row.get("owner_id") in (None, me.id) and (id(session), row["user_id"]) not in self._requirements:
                batch.append(row)

        request = GetRequirementsToContactRequest(
            [types.InputUser(row["user_id"], row["access_hash"]) for row in batch]
        )
        try:
            result = await self.call(session, request)
            if len(result) != len(batch):
                raise ValueError(f"{len(result)} ответов на {len(batch)} получателей")
        except AccountLimited:
            raise
        except Exception as err:
            result = [None] * len(batch)
            if not self._check_failed:
                self._check_failed = True
                await self._report(f"проверка настроек получателей не удалась, отправляю без неё: {err}")

        for row, requirement in zip(batch, result):
            self._requirements[(id(session), row["user_id"])] = requirement

    async def contact_requirement(self, session, recipient, me):
        """Why the recipient's settings refuse this worker (see check_requirements), or None."""
        key = (id(session), recipient["user_id"])
        if key not in self._requirements:
            await self.check_requirements(session, recipient, me)

        requirement = self._requirements[key]
        if isinstance(requirement, types.RequirementToContactPaidMessages):
            return rich_message.paid_reason(requirement.stars_amount)
        if isinstance(requirement, types.RequirementToContactPremium) and not me.premium:
            return rich_message.PREMIUM_ONLY
        return None

    def hand_to_premium(self, recipient, me) -> bool:
        """Keep a "Premium only" refusal for the run's Premium workers (see premium_pass)
        when another worker may take this recipient at all: one of the shared queue."""
        if self._premium_pass or me.premium:
            return False
        if id(recipient) in self._own_ids or not (isinstance(recipient, str) or id(recipient) in self._shared_ids):
            return False  # the base owner's only, or a worker's own contact
        if not self.premium_candidates():
            return False
        self._for_premium.append(recipient)
        return True

    def premium_candidates(self):
        """The shared queue's workers that may have Premium: not out this run, and not
        polled without it (one not polled yet is asked in the pass)."""
        return [s for s in self._shared_sessions if id(s) not in self._out
                and (id(s) not in self._me_cache or self._me_cache[id(s)].premium)]

    @staticmethod
    def check_daytime():
        """NightPause outside daytime(). The run stops rather than sleeps till morning: asleep, it would hold the
        project's job slot all night (🗓 the morning's @SpamBot check, ✈️ the autopilot and 🔥 the warmup wait for it)."""
        if not daytime():
            raise NightPause("ночь")

    async def send_tracked(self, session, recipient):
        """send_one, remembering the workers that ran out this run (no Premium pass for them)."""
        self.check_daytime()
        try:
            return await self.send_one(session, recipient)
        except AccountLimited:
            self._out.add(id(session))
            raise

    async def send_premium(self, session, recipient):
        """send_one for the Premium pass: a worker without Premium passes the recipient on."""
        self.check_daytime()
        if not (await self.cached_me(session)).premium:
            raise AccountLimited(NO_PREMIUM)
        return await self.send_one(session, recipient)

    async def premium_pass(self, report):
        """The shared queue's "Premium only" refusals, again, by the Premium workers still free."""
        recipients, self._premium_pass = self._for_premium, True
        candidates = self.premium_candidates()  # one polled without Premium isn't even connected
        done = 0
        if candidates:
            await report(f"Ищу Premium-воркера для {len(recipients)} получателей «только Premium»")
            self.progress_extend(len(recipients))  # their first pass is already counted
            # a requirements check now takes the next of these, not the rest of their first queue
            self._positions.update({id(row): (recipients, i) for i, row in enumerate(recipients)
                                    if isinstance(row, dict)})

            async def on_out(worker, err, queues):
                if isinstance(err, NightPause):
                    await self._stop_night(queues)
                    return
                if str(err) != NO_PREMIUM:  # one not polled before: the candidates kept it, its "no" is no news
                    await report(f"[{self._name(worker)}] {err} — в Premium-проходе больше не пишет")
                await self._count_block(worker, err, queues)

            # in turn, pm_gap apart, as the run's first pass: never one Premium worker's burst of PMs
            done = await self.run_in_turn([[candidates, recipients, 0]], self.send_premium, on_out)
        # a stopped run said what went unsent
        if (left := len(recipients) - done) and not (self.stopped or self._night):
            self._premium_only += left
            if candidates:
                self.progress_drop(left)
            await report(f"Нет свободного Premium-воркера: {left} получателей «только Premium» не отправлены")

    async def _interleaved(self, own, shared, sharing, report) -> tuple[int, int]:
        """The run's sends, the workers in turn (run_in_turn): each takes its `own` queue (its contacts) first, then
        the `shared` one if it is among `sharing`. One out (a cap, a flood, dead, frozen) says why and sends no more
        this run: its own rest waits for it (a daily cap, a wait) or, gone for good, goes to the shared queue if
        anyone takes it. Returns (processed, waiting)."""
        queues = [[[worker], queue, 0] for worker, queue in own] + [[sharing, shared, 0]]
        self._shared_sessions = list(sharing)
        waiting = self._blocked = 0
        # this many restricted in one run (its Premium pass too): its text or base burns accounts, the rest must not
        # go on with it
        self._spam_stop = max(2, math.ceil(len({id(w) for w, _ in own} | {id(w) for w in sharing}) / 4))

        async def on_out(worker, err, queues):
            nonlocal waiting
            if isinstance(err, NightPause):
                await self._stop_night(queues)
                return
            self._shared_sessions = [s for s in self._shared_sessions if s is not worker]
            await report(f"[{self._name(worker)}] {err} — в этом запуске больше не пишет")
            await self._count_block(worker, err, queues)
            mine = next((queue for queue in queues[:-1] if queue[0][0] is worker), None)
            if mine is None or mine[2] >= len(mine[1]):
                return
            rest, mine[2] = mine[1][mine[2]:], len(mine[1])
            # a contact is that worker's own: another one would write to a stranger, so
            # its people move only when it is out for good, not for a daily cap or a wait
            gone = id(worker) not in self._capped and await self.worker_gone(worker, report)
            if gone and self._shared_sessions:
                queues[-1][1] = queues[-1][1] + rest
                self._shared_ids.update(id(row) for row in rest)
                self._own_ids.difference_update(id(row) for row in rest)
                await report(f"Воркер выбыл: {len(rest)} его получателей переданы другим воркерам.")
            else:  # waiting for it, or gone with no other worker to take them (the follow-up has none)
                waiting += len(rest)
                await report(f"Воркер выбыл: {len(rest)} его получателей в этом запуске не отправлены." if gone
                             else f"{len(rest)} получателей ждут своего воркера до следующего запуска.")
                self.progress_drop(len(rest))  # not this run: out of the total

        processed = await self.run_in_turn(queues, self.send_tracked, on_out)
        return processed, waiting

    async def _count_block(self, worker, err, queues):
        """A worker out by Telegram's restriction for spam: in the run's log (the guard and the pilot count it), and
        the run stopped at its _spam_stop-th — every queue closed: what follows finds nothing left to hand on."""
        if not isinstance(err, SpamLimited):
            return
        self._blocked += 1
        await self._log_block(worker)
        if self._blocked == self._spam_stop:
            await self._stop_all(queues, self._blocked)

    async def _log_block(self, worker):
        """A worker out by Telegram's restriction for spam in the run's outreach log, if the run is one's."""
        if self._run_id is None:
            return
        try:
            outreach.log_block(self.storage.home, self._run_id,
                               os.path.basename(self.storage.get_session_path(worker) or ""))
        except Exception as err:
            await self._report(f"аналитика: ограничение воркера не записано: {err}")

    def _close(self, queues) -> int:
        """Every queue closed (what follows finds nothing left to hand on): how many rows were left in them."""
        left = 0
        for queue in queues:
            left += len(queue[1]) - queue[2]
            queue[2] = len(queue[1])
        self.progress_drop(left)
        return left

    async def _stop_night(self, queues):
        """🌙 The run's queues closed for the night (check_daytime): the rest is the next run's — a mailing's
        «только тем, кому ещё не писали» takes them up, ✈️ the autopilot's next day too."""
        self._night = True
        left = self._close(queues)
        await self._report(f"{night_line()} — рассылка остановлена. Не отправлено: {left}, их можно отправить "
                           f"следующим запуском с {outreach.FIRST_HOUR}:00.")

    async def _stop_all(self, queues, blocked: int):
        """🛑 The run's queues closed: `blocked` of its workers restricted by Telegram; the run marked so (✈️ Автопилот's
        guard brakes on it)."""
        left = self._close(queues)
        why = f"{blocked} воркеров получили ограничение Telegram"
        self.stopped = (f"🛑 Рассылка остановлена: {why} за этот запуск — скорее всего, дело в тексте или базе. "
                        f"Смените их, прежде чем запускать снова. Не отправлено: {left}.")
        await self._report(self.stopped)
        if self._run_id is not None:
            try:
                outreach.mark_stopped(self.storage.home, self._run_id, why)
            except Exception as err:
                await self._report(f"аналитика: остановка не записана: {err}")

    def _name(self, session) -> str:
        """The worker as its lines name it: its first name (polled already, as a send does first), else its file."""
        me = self._me_cache.get(id(session))
        return (me.first_name if me is not None else None) or str(self.storage.get_session_path(session) or "?")

    async def rest_today(self, session):
        """The worker out for today (its people wait for it) if a person it wrote to asked today not to be written to
        (outreach.resting), as for its daily cap."""
        worker = os.path.basename(self.storage.get_session_path(session) or "")
        if why := await asyncio.to_thread(outreach.resting, self.storage.home, worker):
            self._capped.add(id(session))
            raise AccountLimited(why)

    def check_pm_day(self, session, account_key: str):
        """AccountLimited if the worker sends no more PMs today (daily_limited: its cap, a young, warming or cold
        account): out for today only, its people wait for it."""
        if limited := self.daily_limited(session, account_key, self._limits, "ЛС", warmed_only=True):
            self._capped.add(id(session))
            raise AccountLimited(limited)

    async def send_one(self, session, recipient):
        key = self.recipient_key(recipient)
        me = await self.cached_me(session)
        account_key = str(me.id)
        name = me.first_name or ""
        foreign = isinstance(recipient, dict) and recipient.get("owner_id") not in (None, me.id)
        fallback = foreign

        if foreign and not recipient.get("username"):
            self._skipped += 1  # only the base's owner can reach them; left unsent for it
            return SKIPPED

        self.check_pm_day(session, account_key)
        await self.rest_today(session)

        # a base row with this worker's own hash: checkable before any send (a username or a
        # phone would cost a resolve each; those learn it from the send's error instead)
        if isinstance(recipient, dict) and not foreign:
            reason = await self.contact_requirement(session, recipient, me)
            if reason:
                if reason != rich_message.PREMIUM_ONLY:
                    self._paid += 1
                elif self.hand_to_premium(recipient, me):
                    reason += ", передаю Premium-воркеру"
                else:
                    self._premium_only += 1
                await self._report(f"[{name}] пропущено: {self.recipient_label(recipient)} — {reason}")
                return SKIPPED

        try:
            peer = await self.resolve_peer(session, recipient, foreign)
            content = self._content_for(recipient)

            try:
                sent = await self._deliver(session, peer, content)
            except PeerIdInvalidError:
                if isinstance(recipient, dict) and recipient.get("username"):
                    fallback = True
                    sent = await self._deliver(session, await self.by_username(session, recipient), content)
                else:
                    raise
        except AccountLimited:
            raise
        except Exception as err:
            reason = rich_message.refusal_reason(err)
            if reason == rich_message.PREMIUM_ONLY and self.hand_to_premium(recipient, me):
                await self._report(f"[{name}] не отправлено: {self.recipient_label(recipient)} "
                                   f"— {reason}, передаю Premium-воркеру")
                return
            # by a base row's username: a renamed person isn't gone (its owner, or the hash, may reach them);
            # a phone isn't either: Telegram gives a number to someone new
            phone = isinstance(recipient, str) and self._is_phone(recipient)
            if reason is None and not fallback and not phone and gone(err):
                self.record_gone(recipient)
                reason = GONE
            elif isinstance(err, UserIsBlockedError):  # only a send raises it: the peer is resolved
                user = recipient["user_id"] if isinstance(recipient, dict) else getattr(peer, "id", None)
                if user is not None:  # a list's @name: no id to keep them by
                    stop_list.add(user, self._username(self.recipient_label(recipient)), stop_list.CLOSED)
                    reason = CLOSED
            self.progress_failed()
            await self._report(f"[{name}] не отправлено: {self.recipient_label(recipient)} "
                               + (f"— {reason}" if reason else str(err)))
            return

        self.record_success(recipient)
        await self._log_send(session, recipient, peer, sent)
        self._limits.bump(account_key)
        self.progress_ok()
        await self._report(
            "[{name}] отправлено{via}: {recipient}, всего: {count}".format(
                name=name,
                via=" (по username)" if fallback else "",
                recipient=self.recipient_label(recipient),
                count=self.stats[key]["count"],
            )
        )

    async def _log_send(self, session, recipient, peer, sent=None):
        """The send in the run's outreach log (modules/outreach.py), if the run is one's: whom, by which worker,
        which variant (an A/B run's), the sent message's id (an album's last), for its read. A failure here is
        reported, never the mailing's."""
        if self._run_id is None:
            return
        try:
            source = premium = None
            if isinstance(recipient, dict):
                user, username, source = recipient["user_id"], recipient.get("username"), recipient.get("group")
                premium = recipient.get("premium")
            else:  # a list's @name or number: the id the send resolved, from the session's cache
                user = await session.get_peer_id(peer)
                username = None if self._is_phone(recipient) else recipient.lstrip("@")
            worker = os.path.basename(self.storage.get_session_path(session) or "")
            ids = [getattr(m, "id", None) for m in (sent if isinstance(sent, list) else [sent])]
            msg = max((i for i in ids if isinstance(i, int)), default=None)
            outreach.log_send(self.storage.home, self._run_id, worker, user, username,
                              self._variants.get(self.recipient_key(recipient)), msg, source, premium)
        except Exception as err:
            await self._report(f"аналитика: отправка {self.recipient_label(recipient)} не записана: {err}")

    @staticmethod
    def parse_list(lines) -> list[str]:
        """A list's recipients, a line each: a username as a project's list keeps it (@name, also from a
        t.me link — filter_unsent then knows it from a base's username), anything else as typed."""
        return [as_username(line) or line.strip() for line in lines if line.strip()]

    def load_recipients(self, path):
        """Read recipients from a .parquet DB (dict rows) or a .txt list (strings)."""
        if path.endswith(".parquet"):
            return parquet_db.load(path)

        with open(path, encoding="utf-8-sig") as fileobj:
            return self.parse_list(fileobj)

    @staticmethod
    def _is_phone(recipient: str) -> bool:
        """A list's line resolved as a phone number (an id too, as typed digits)."""
        return recipient.startswith("+") or recipient.lstrip("+").isdigit()

    @staticmethod
    def _username(text) -> str | None:
        """A username as compared across a base and a list (@Alice = alice); None for an id or a phone."""
        name = str(text or "").lstrip("@").casefold()
        return name if name and not name.lstrip("+").isdigit() else None

    async def hold_paused(self, report):
        """The workers whose people say no (modules/paused_workers.py: the newly paused said, with why) sit the run
        out on hold: their own people wait for them, the shared ones go to the others."""
        home = self.storage.home
        for name, why in (await asyncio.to_thread(paused_workers.check, home)).items():
            await report(f"⏸ {name} — на паузе рассылки: {why}. Вернуть — его карточка в {menu_path(ACCOUNT_LIST)}.")
        paused = paused_workers.paused(home)
        if not paused:
            return
        out = [s for s in self.sessions if os.path.basename(self.storage.get_session_path(s) or "") in paused]
        if out:
            self.sessions = [s for s in self.sessions if s not in out]
            self.on_hold = self.on_hold + out  # a new list: on_hold defaults to a class attribute
            await report(f"⏸ Пропущено воркеров на паузе рассылки: {len(out)} — их получатели ждут их.")

    def drop_gone(self, recipients) -> list:
        """The recipients not kept as gone (requires load_stats first): no one can write to those. Before a
        limit, so the gone ones take no place in it. A list's @name in any case (Telegram's usernames have none)."""
        gone = {key for key, entry in self.stats.items() if "gone" in entry}
        names = {self._username(key) for key in gone} - {None}

        def alive(recipient):
            if self.recipient_key(recipient) in gone:
                return False
            return isinstance(recipient, dict) or self._username(recipient) not in names

        return [r for r in recipients if alive(r)]

    def filter_unsent(self, recipients):
        """Drop recipients already recorded in stats (requires load_stats first): by their key, or by
        their username, so a person mailed from a list (@name) and from a base (user id) is mailed once.
        Not the gone ones: never written to, drop_gone drops them (its callers count them). A base row whose username
        a list's gone @name held is someone new (a base row is its user id), so it is not taken for sent."""
        # gone, never written to: not sent; one written to before it went still is (the same person by id)
        sent_to = {key: entry for key, entry in self.stats.items() if entry.get("count") or "gone" not in entry}
        # a list's keys (@name), a base row's entry username; older stats kept a base's people by username
        usernames = {self._username(key) for key in sent_to}
        # a base row's: not once gone (a deleted account can't rename: its old @name's holder is someone new)
        usernames |= {self._username(entry.get("username")) for key, entry in sent_to.items()
                      if not (key.isdigit() and "gone" in entry)}
        usernames.discard(None)

        def sent(recipient):
            if self.recipient_key(recipient) in sent_to:
                return True
            username = recipient.get("username") if isinstance(recipient, dict) else recipient
            return self._username(username) in usernames

        return [r for r in recipients if not sent(r)]

    async def run(self, recipients, content, report, run_id=None, content_b=None, assigned=None):
        """`run_id`: the outreach run (modules/outreach.add_run) its sends are logged under; None: not logged.
        `content_b`: an A/B run's second variant (_assign). `assigned`: whose each person is ({"<user_id>": worker
        id}, split_queues'); None: the contacts ledger's."""
        self._report = report
        self._run_id = run_id
        self._assign(recipients, content, content_b)
        self._me_cache = {}
        self._unsaved = 0
        self._skipped = 0
        self._capped = set()
        self._requirements = {}  # (id(session), user_id) -> RequirementToContact*, None: unknown
        self._check_failed = False
        self._premium_only = self._paid = 0
        self._for_premium = []  # "Premium only" refusals of the shared queue, see premium_pass
        self._premium_pass = False
        self.stopped = None
        self._night = False
        self._out = set()  # id(session) of the workers that ran out this run
        self._shared_sessions = []
        self._own_ids = set()  # the workers' own contacts: never handed to another (hand_to_premium)
        self.progress_prepare()

        self.load_stats()  # the gone ones its callers dropped (drop_gone, before their limit)
        # 0: unlimited — counted all the same, for a new account's cap (RAMP); a range: each worker's day its own number
        self._limits = DailyCounter(LIMITS_PATH, self.settings.per_account_daily, track=True)
        await self.check_workers(report)
        await self.hold_paused(report)
        self.progress_total(len(recipients))

        try:
            processed = waiting = 0
            queues = self.split_queues(recipients, contacts_ledger.load(self.storage.home) if assigned is None
                                       else assigned)
            # where each base row stands in its queue: a requirements check takes the people after it
            self._positions = {id(row): (rows, i) for _, rows in queues
                               for i, row in enumerate(rows) if isinstance(row, dict)}
            *own, (shared_sessions, shared) = queues
            self._shared_ids = {id(row) for row in shared if isinstance(row, dict)}
            active = []
            for (worker,), queue in own:
                # on hold (scraping): its people wait, as for a daily cap
                if worker in self.on_hold:
                    waiting += len(queue)
                    await report(f"{len(queue)} получателей ждут своего воркера: он не участвует в этом запуске.")
                    self.progress_drop(len(queue))
                    continue
                active.append((worker, queue))
            self._own_ids = {id(row) for _, queue in active for row in queue}
            done, waited = await self._interleaved(active, shared, shared_sessions, report)
            processed, waiting = processed + done, waiting + waited
            if self._for_premium and not (self.stopped or self._night):
                await self.premium_pass(report)
        except asyncio.CancelledError:  # ⏹: the run marked so in the report — not as stopped, which brakes the guard
            if self._run_id is not None:
                try:
                    outreach.mark_cancelled(self.storage.home, self._run_id)
                except Exception:  # noqa: BLE001 - the analytics' only: the cancel goes on
                    pass
            raise
        finally:
            self.flush_stats()  # persist the tail on any exit (success, error, cancel)

        if self._skipped:
            await report(f"Пропущено без username (база другого аккаунта): {self._skipped}")

        if self._premium_only or self._paid:
            await report(f"Пропущено по настройкам получателя: только Premium — {self._premium_only}, "
                         f"платные — {self._paid}")

        if processed + waiting < len(recipients):
            if not (self.stopped or self._night):  # a stopped run said why, and how many went unsent (_stop_*)
                await report(
                    f"Внимание: обработано {processed}/{len(recipients)} — воркеры исчерпали лимиты, "
                    "остаток не отправлен."
                )
        else:
            await report(f"Итого обработано получателей: {processed}")
