import os
import re

from collections import Counter
from datetime import datetime
from types import SimpleNamespace
from typing import Dict, List


from telethon.errors import (AuthKeyDuplicatedError, UnauthorizedError, UserDeactivatedBanError,
                             UserDeactivatedError, YouBlockedUserError)
from telethon.sync import TelegramClient
from telethon.tl.functions.contacts import UnblockRequest
from telethon.tl.functions.help import GetAppConfigRequest
from telethon.tl.functions.users import GetUsersRequest
from telethon.tl.types import InputUserSelf

from functions.base import TelethonFunction
from modules import (account_limits, batches, contacts_ledger, login, profile_done, projects, restricted_workers,
                     tdata_import)
from modules.storages.sessions_storage import release_client

# the report's groups, in order: working first, then the ones restricted, frozen, dead, unchecked
GROUPS = ("✅", "🚫", "⛔", "🥶", "💀", "⚠️")


# @SpamBot answers in the session's language (random for an account added by phone): a temporary
# restriction is told by its release date's year, which every language writes the same
YEAR = re.compile(r"(?<!\d)20\d\d(?!\d)")
DATES = [re.compile(pattern) for pattern in (
    r"\d{1,2}\.?\s\S+\s20\d\d",                       # 12 Nov 2026, 12 нояб. 2026, 12. listopadu 2026
    r"20\d\d\s?年\s?\d{1,2}\s?月\s?\d{1,2}\s?日",       # 2026年11月12日
    r"\d{1,2}[./]\d{1,2}[./]20\d\d",                    # 12.11.2026
    r"20\d\d-\d\d-\d\d",                              # 2026-11-12
)]
REPLY_LIMIT = 700  # characters of a @SpamBot reply quoted in the report
FOR_GOOD = ("permanent", "frozen")  # out of work until released, not until a date


def _group(line: str) -> int:
    return next((i for i, mark in enumerate(GROUPS) if line.startswith(mark)), len(GROUPS))


def worker_name(storage, path: str) -> str:
    """@username for a report, or the session file's name."""
    username = storage.usernames.get(path)
    return f"@{username}" if username else os.path.basename(path)


def release_date(text: str):
    """The release date in a @SpamBot reply (the year alone if its format is unknown); None if
    there is no year: a permanent restriction."""
    year = YEAR.search(text)
    if year is None:
        return None
    return next((m.group() for m in (d.search(text) for d in DATES) if m), year.group())


def set_restricted_proxies(storage, raw: str | None):
    """Replace (`raw`, one proxy per line, saved as sent, as the pool's) or clear (None) the project's
    proxies for its restricted workers. The workers on the old ones are off the pool still: the next rehome
    finds them (see SessionsStorage.rehome_restricted)."""
    path = projects.restricted_proxies_path(storage.home)
    if raw:
        tdata_import.save_proxies(raw, path)
    elif os.path.exists(path):
        os.remove(path)


def rehome(storage, dry_run: bool = False, busy=()) -> dict:
    """The project's permanently restricted workers onto its proxies for them, the others off its pool (and,
    with no such list, the restricted too) back into it: SessionsStorage.rehome_restricted by the project's
    lists. ValueError naming the list with a bad line."""
    lists = []
    for path in (projects.proxies_path(storage.home), projects.restricted_proxies_path(storage.home)):
        try:
            lists.append(tdata_import.load_proxies(path))
        except ValueError as err:
            raise ValueError(f"ошибка в {os.path.basename(path)}: {err}") from err
    main, spare = lists
    return storage.rehome_restricted(restricted_workers.load(), main, spare, dry_run, busy)


def rehome_report(moves: dict) -> str:
    lines = [f"🌐 На прокси для ограниченных: {len(moves['out'])}, в основной пул: {len(moves['back'])}."]
    if moves["stuck"]:
        lines.append(f"⚠️ В основном пуле нет мест: {len(moves['stuck'])} остаются на прежних прокси. "
                     "Добавьте прокси (🌐 Прокси) — следующая проверка статуса вернёт их сама.")
    if moves["busy"]:
        lines.append(f"⏳ Заняты сейчас (сбор или вход): {len(moves['busy'])} — их пересадит следующая проверка "
                     "статуса.")
    return "\n".join(lines)


async def death_cause(session) -> str | None:
    """Why get_me() found no account (it swallows the error): restricted_workers.BANNED or LOGGED_OUT; None if
    the probe tells neither (a network error, or it answered after all)."""
    try:
        await session(GetUsersRequest([InputUserSelf()]))
    except (UserDeactivatedBanError, UserDeactivatedError):  # UnauthorizedError's too: first
        return restricted_workers.BANNED
    except UnauthorizedError:  # the key unregistered, the session revoked or expired
        return restricted_workers.LOGGED_OUT
    except Exception:
        pass
    return None


def _day(unixtime) -> str:
    return datetime.fromtimestamp(unixtime).strftime("%d.%m.%Y")


async def freeze(session):
    """(frozen since, deleted on unless an appeal is accepted — "" if not given, the appeal's URL) of a frozen
    account by Telegram's app config (help.getAppConfig's freeze_*: core.telegram.org/api/config); None if it is
    not frozen. The config not read: its error raised (SpamBlockFunc.check decides)."""
    config = (await session(GetAppConfigRequest(hash=0))).config
    values = {item.key: getattr(item.value, "value", None) for item in config.value}
    if not values.get("freeze_since_date"):
        return None
    until = values.get("freeze_until_date")
    return _day(values["freeze_since_date"]), _day(until) if until else "", values.get("freeze_appeal_url") or ""


def _context(home: str | None):
    """What one status check reads once for all its workers (see SpamBlockFunc.scan); `home`: their project's folder."""
    assert home is not None  # a project's workers: their storage knows its folder
    return SimpleNamespace(
        counts=Counter(contacts_ledger.load(home).values()),  # worker id -> its people
        released=restricted_workers.load_released(),
        replies={},  # id(session) -> (who, @SpamBot reply) of the permanently restricted
        causes={},  # id(session) -> death_cause() of the dead
        frozen={},  # id(session) -> the frozen one's deletion date ("" if none)
    )


class SpamBlockFunc(TelethonFunction):
    """Check accounts status"""

    frozen_too = True  # a frozen worker is in no other job: only this check finds it unfrozen
    _context = None  # set while scan() runs; check() alone builds its own
    _causes: dict = {}  # the last scan()'s context.causes, for drop_dead (never written to: scan sets a new dict)

    def holds_people(self, path, counts, released) -> bool:
        """A worker some people wait for: its contacts (a .jsession knows its user id; a
        StringSession's people are everyone's anyway) not given to the other workers."""
        js = self.storage.jsessions_paths.get(path)
        return js is not None and path not in released and counts[js.account.account.user_id] > 0

    async def check(self, session: TelegramClient, report, unblocked: bool = False):
        context = self._context or _context(self.storage.home)
        async with self.storage.ainitialize_session(session):
            path = self.storage.get_session_path(session)
            name = os.path.basename(path) if path else "?"
            cause = None
            try:
                me = await session.get_me()
            except AuthKeyDuplicatedError:  # its key used from two IPs at once: Telegram dropped it for good
                me, cause = None, restricted_workers.LOGGED_OUT
            except Exception as err:
                await self.report_failed(report, f"⚠️ {name} — не удалось опросить: {err}")
                return

            if me is None:  # get_me() swallows the auth error of a banned / logged-out account
                cause = cause or await death_cause(session)
                why = restricted_workers.CAUSE_TEXTS.get(cause or "", "бан или вылет — причину узнать не удалось")
                json_session = self.storage.jsessions_paths.get(path) if path is not None else None
                if cause == restricted_workers.LOGGED_OUT and path is not None and json_session is not None \
                        and json_session.account.reserve_auth_key:
                    try:  # alive: Telegram ended its working key alone — a new one through the reserve
                        await login.restore_worker(self.storage, path)
                    except login.ReserveLost as err:
                        why = f"{why}; {err}"
                    except Exception as err:  # not now (a dead proxy, no code, too soon): a later check tries again
                        self.progress_failed()
                        await report(f"⚠️ {name} — сессию завершил Telegram, из запасной не восстановлена: "
                                     f"{str(err) or type(err).__name__} — {login.next_restore(path)}")
                        return
                    else:  # its new client is the pool's: it works from the next job on
                        await self.report_ok(report,
                                             f"♻️ {name} — сессию завершил Telegram, выпущена новая через запасную")
                        return
                self.progress_failed()
                context.causes[id(session)] = cause
                await report(f"💀 {name} — сессия мертва ({why}), перенесена в inactive/ папки проекта")
                return "dead", session

            self.storage.remember_username(session, me.username)  # orders the pool
            self.storage.remember_name(session, me.first_name, me.last_name)
            # workers often share one display name: the username tells them apart
            who = f"@{me.username}" if me.username else me.first_name

            # asked of every worker: a frozen one's @SpamBot reply is not known to tell it (it may even read clean)
            try:
                frozen = None if unblocked else await freeze(session)
            except Exception as err:
                if restricted_workers.frozen(path, restricted_workers.load_status()):  # stays frozen: not unchecked
                    self.progress_failed()                                            # back to work by its reply
                    await report(f"⚠️ {who} — заморожен, проверить не удалось: {err}")
                    return
                frozen = None  # never found frozen: the @SpamBot reply decides, as before
            if frozen:
                # out of every job but this check, as a permanently restricted one: its people wait, its proxy goes
                # to the list for the restricted
                self.progress_failed()
                since, until, url = frozen
                context.frozen[id(session)] = until
                deleted = f"; удаление {until}, если апелляцию не примут" if until else ""
                appeal = f": {url}" if url else ""
                await report(f"🥶 {who} — заморожен Telegram с {since}{deleted}{appeal}"
                             f"{self._people_tail(path, me.id, context)}")
                return "frozen", session

            try:
                async with session.conversation("SpamBot") as conv:
                    await conv.send_message("/start")
                    response = await conv.get_response()
            except YouBlockedUserError:
                if unblocked:  # unblocked just now and still refused: one retry, not a loop
                    await self.report_failed(report, f"⚠️ {who} — @SpamBot всё ещё заблокирован")
                    return
                try:
                    await session(UnblockRequest("spambot"))
                except Exception as err:
                    await self.report_failed(report, f"⚠️ {who} — не удалось разблокировать @SpamBot: {err}")
                    return
                return await self.check(session, report, unblocked=True)

            except Exception as err:
                await self.report_failed(report, f"⚠️ {who} — не удалось проверить: {err}")
                return

            text = response.message
            if len(text.split("\n")) == 1:
                await self.report_ok(report, f"✅ {who} — без ограничений")
                return "active", session

            # a restricted worker is a problem the admin must see, as a dead one: «⚠️ Ошибок»
            self.progress_failed()
            date = release_date(text)
            if date is None:
                # excluded from mailing/contacts; its people wait for the admin's decision
                # (the button after a status check), then go to other workers
                context.replies[id(session)] = (who, text)
                await report(f"⛔ {who} — ограничен бессрочно{self._people_tail(path, me.id, context)}")
                return "permanent", session
            await report(f"🚫 {who} — ЛС ограничены до {date}")
            return date, session

    def _people_tail(self, path, user_id, context) -> str:
        """A permanently restricted (or frozen) worker's line's end: what became of its people."""
        people = context.counts[user_id]
        if not people:
            return ""
        if self.holds_people(path, context.counts, context.released):
            return f", его контакты ({people}) ждут решения"
        return f", его контакты ({people}) переданы другим воркерам"

    async def scan(self, report, replies: bool = False) -> Dict[str, List[TelegramClient]]:
        """Check every worker against @SpamBot; return {restriction_date: [sessions]}
        ("permanent", "frozen" and "dead" are dates too). Rewrites the lists of permanently
        restricted workers and of the others' statuses: a worker that could not be
        checked keeps its entry; entries of sessions no longer on disk are dropped. The report
        comes at the end, grouped (see GROUPS), also when stopped midway; `replies` adds the
        @SpamBot reply of the permanently restricted ones (the admin's decision rests on it),
        once per distinct text, in worker order."""
        blocks: Dict[str, List[TelegramClient]] = {}

        lines = []

        async def collect(text):
            lines.append(text)

        context = self._context = _context(self.storage.home)
        self._causes = context.causes
        try:
            results = await self.gather_in_order(self.check, collect)
        finally:
            self._context = None
            for line in sorted(lines, key=_group):  # stable: worker order within a group
                await report(line)

        if replies:
            quotes: dict = {}
            for session in self.sessions:  # worker order, not the order the checks finished in
                if id(session) in context.replies:
                    who, text = context.replies[id(session)]
                    quotes.setdefault(text, []).append(who)
            for text, whos in quotes.items():
                cut = text if len(text) <= REPLY_LIMIT else text[:REPLY_LIMIT] + "…"
                await report(f"💬 Ответ @SpamBot ({', '.join(whos)}):\n{cut}")

        excluded = {path for path in restricted_workers.load() if os.path.exists(path)}
        status = {path: s for path, s in restricted_workers.load_status().items() if os.path.exists(path)}
        released = {path for path in restricted_workers.load_released() if os.path.exists(path)}

        for result in results:
            if result is None:
                continue

            date, session = result
            path = self.storage.get_session_path(session)
            if path is None:  # already moved/forgotten
                pass
            elif date in FOR_GOOD:
                excluded.add(path)
                worker = profile_done.worker_key(self.storage, path)
                if date == "frozen":  # told apart from a permanent restriction by its status
                    status[path] = restricted_workers.FROZEN + context.frozen[id(session)]
                    batches.mark_frozen(worker)  # its batch's numbers
                else:
                    status.pop(path, None)
                    batches.mark_restricted(worker)
            else:
                # a restriction over (until a date, or a permanent one lifted): it writes again, slowly at first
                if date == "active" and (path in excluded or status.get(path, "active") != "active"):
                    account_limits.restart(profile_done.worker_key(self.storage, path))
                excluded.discard(path)
                if date == "dead":
                    status.pop(path, None)
                else:  # "active" or a date
                    status[path] = date

            if date != "active":
                blocks.setdefault(date, []).append(session)

        restricted_workers.save(excluded)
        restricted_workers.save_status(status)
        # a worker no longer permanently restricted: should it be again, the admin decides again
        restricted_workers.save_released(released & excluded)
        return blocks

    def waiting(self) -> List[tuple]:
        """[(path, user_id, name, people)]: the permanently restricted workers in the pool whose
        contacts wait for the admin's decision."""
        context = _context(self.storage.home)
        result = []
        for path in sorted(restricted_workers.load()):  # as the file kept them
            if self.holds_people(path, context.counts, context.released):
                user_id = self.storage.jsessions_paths[path].account.account.user_id
                result.append((path, user_id, worker_name(self.storage, path), context.counts[user_id]))
        return result

    async def drop_dead(self, blocks: Dict[str, List[TelegramClient]]) -> List[TelegramClient]:
        """Take the dead sessions out of `blocks` and the pool (to sessions/inactive): their
        people become everyone's at once; their causes noted (restricted_workers.load_dead). Returns them."""
        dead = blocks.pop("dead", [])
        causes = {}
        for session in dead:
            path = self.storage.get_session_path(session)
            if path is not None:
                await release_client(session)  # a connected one: a forgotten client runs on
                batches.mark_dead(profile_done.worker_key(self.storage, path))  # its day, for its batch's numbers
                # its cause, or none: an unknown one clears a cause kept for that file before (the account died
                # there once, was added again, and died again)
                causes[self.storage.move_to_inactive(path)] = self._causes.get(id(session))
        if causes:
            kept = {**restricted_workers.load_dead(), **causes}
            restricted_workers.save_dead({path: cause for path, cause in kept.items() if cause})
        return dead

    async def run(self, report, replies: bool = False) -> Dict[str, List[TelegramClient]]:
        blocks = await self.scan(report, replies)
        await self.drop_dead(blocks)
        return blocks

