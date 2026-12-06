import inspect
import random


from functions.base.base import AccountLimited, BaseFunction
from modules import account_age, profile_done, warmup
from modules.account_limits import RAMP, RESTART_RAMP, ramp_cap, restarted_at
from modules.registry import WARMUP
from modules.storages.sessions_storage import SessionsStorage
from modules.settings import Settings

from typing import List
from telethon import functions, types
from telethon.sync import TelegramClient


class TelethonFunction(BaseFunction):
    def __init__(self, storage: SessionsStorage, settings: Settings):
        self.storage = storage
        self.settings = settings

        self.sessions: List[TelegramClient] = storage.sessions
        # workers the bot keeps out of this run for now (the one the scraper runs on, see WorkerPool.delegate): not
        # gone, their people wait for them
        self.on_hold: List[TelegramClient] = []

    def daily_limited(self, session, key, counter, what: str, warmed_only: bool = False) -> str | None:
        """Why the worker does no more of it today (`what`: "ЛС", "контактов", "инвайтов"), or None: its daily cap
        (`counter`'s for it, 0: none), or a new account's (RAMP) — by its days with the bot (its .jsession's
        added_at; a .session worker has none: the usual cap), or one restarted after a restriction (RESTART_RAMP), the
        stricter. `counter` counts with no cap too (`track`). Before any of it: none at all while the account is young
        by its registration (account_age.young) or its warmup is begun and not done (warming, or failed) — or, with
        `warmed_only` (the PMs': a cold PM is what Telegram restricts for), never begun either."""
        cap = counter.cap_of(key)
        path = self.storage.get_session_path(session)
        json_session = self.storage.jsessions_paths.get(path) if path is not None else None
        settings = json_session.account if json_session else None
        if (age := account_age.young(settings.registered_at if settings else None, key,
                                     settings.registration_month if settings else None)) is not None:
            return f"молодой аккаунт ({age}): с {account_age.YOUNG_DAYS}-го дня"
        # its warmup's key (modules/warmup.key): its user id, a StringSession worker's file path
        warmup_key = str(key) if json_session is not None or path is None else path
        status = warmup.category(warmup.load_state().get(warmup_key))
        if status in (warmup.WARMING, warmup.FAILED):
            return "прогрев не закончен: после него"
        if warmed_only and status == warmup.NEW:
            return f"не прогрет: сначала {WARMUP}"
        ramps = [(ramp, why) for ramp, why in (
            (ramp_cap(json_session.account.account.added_at if json_session else None, cap), "новый аккаунт (у бота "),
            (ramp_cap(restarted_at(key), cap, ramp=RESTART_RAMP), "после ограничения (")) if ramp is not None]
        if ramps:
            (today, days), why = min(ramps, key=lambda item: item[0][0])
            if not counter.reached(key, today):
                return None
            return f"{why}{days} дн.): " + (
                f"с {RAMP[0][0] + 1}-го дня" if today == 0 else f"сегодня до {today} {what}")
        if counter.reached(key):
            return f"дневной лимит {cap} исчерпан"
        return None

    async def get_me(self, session):
        """session.get_me(), raising for a banned / logged-out account (Telethon returns None for it),
        so the caller's get_me error branch skips the worker instead of crashing on me.first_name."""
        me = await session.get_me()
        if me is None:
            raise AccountLimited("сессия мертва (бан или выход)")
        return me

    async def cached_me(self, session):
        """get_me() once per worker in a run (self._me_cache, which the run resets); AccountLimited if it
        can't be polled, so a rotation moves on to the next worker."""
        if id(session) not in self._me_cache:
            try:
                self._me_cache[id(session)] = await self.get_me(session)
            except AccountLimited:
                raise
            except Exception as err:
                raise AccountLimited(f"не удалось опросить воркера: {err}") from err
        return self._me_cache[id(session)]

    async def poll_me(self, session, report):
        """get_me() for a worker's run; None once it is reported as failed (an error in the job's
        summary): the caller skips the worker, the others still run."""
        try:
            return await self.get_me(session)
        except Exception as err:
            await self.report_failed(report, f"не удалось опросить воркера: {err}")
            return None

    async def resolve_chat(self, session, peer):
        """A private link's chat (PeerChannel: no username to look up) resolves only from the session's
        cache, empty in a fresh process and after each release: on a miss the dialogs are loaded once,
        as the scraper's _warm_channel does. Any other peer is returned as is."""
        if not isinstance(peer, types.PeerChannel):
            return peer
        try:
            return await session.get_input_entity(peer)
        except ValueError:
            await session.get_dialogs()  # their entities land in the cache
            return await session.get_input_entity(peer)

    async def resolve_message(self, session, peer, message_id, comment=None):
        """(chat, message id) to act on: the post itself, or with `comment` (a …?comment=<id>
        link, see comment_id) that comment, which lives in the channel's discussion group."""
        peer = await self.resolve_chat(session, peer)
        if comment is None:
            return peer, message_id
        full = await session(functions.channels.GetFullChannelRequest(peer))
        linked = full.full_chat.linked_chat_id
        chat = next((c for c in full.chats if c.id == linked), None) if linked else None
        if chat is None:
            raise ValueError("у канала нет чата обсуждения")
        return chat, comment

    async def each_worker(self, session, report, act, failed: str, keep=None) -> bool:
        """await act(me) on one worker, once it is polled, reported under its name: the text act returns, or `failed:
        <error>`; True if it went through. keep(): what was done noted here (the .jsession, the ledger) — before the
        report and the release, which a ⏹ may cut short; its error told with the rest, not taken for act's."""
        async with self.storage.ainitialize_session(session):
            me = await self.poll_me(session, report)
            if me is None:
                return False

            try:
                done = await act(me)
            except Exception as err:
                await self.report_failed(report, f"[{me.first_name}] {failed}: {err}")
                return False
            if keep is not None:
                try:
                    keep()
                except Exception as err:
                    done += f" — ⚠️ но не сохранено: {err}"
            await self.report_ok(report, f"[{me.first_name}] {done}")
            return True

    async def request_each(self, session, report, make_request, done: str, failed: str, keep=None) -> bool:
        """One request on one worker (each_worker) — make_request(), called once the worker is polled (a worker
        skipped takes no value picked from a list; a coroutine function's is awaited: it may read the worker first)."""
        async def act(me) -> str:
            request = make_request()
            await self.call(session, await request if inspect.isawaitable(request) else request)
            return done

        return await self.each_worker(session, report, act, failed, keep)

    def mark_done(self, session, value=None, classname=None, path=None):
        """Note that this function — or `classname`'s, done by another (the warmup) — has changed the worker (to
        `value`, if picked from a list; see modules.profile_done). `path`: its session file's, taken before a step that
        swaps its client in the storage (modules/login's)."""
        key = profile_done.worker_key(self.storage, path or self.storage.get_session_path(session))
        profile_done.mark(key, classname or type(self).__name__, value)

    async def by_username(self, session, row):
        """A base row's peer by its username, if the username is still that person's: an old base's
        username may have been taken by someone else since, who must not be written to or added."""
        peer = await self.safe_call(lambda: session.get_input_entity(row["username"]), session)
        if getattr(peer, "user_id", None) != row["user_id"]:
            raise ValueError(f"@{row['username']} теперь у другого аккаунта")
        return peer

    async def import_phone_contact(self, session, phone):
        """Resolve a phone number to users via ImportContactsRequest.

        Returns the resolved users list (empty if Telegram found no account). AccountLimited when
        the worker is out of imports: Telegram then puts the number in retry_contacts, not an error.
        """
        result = await self.call(session, functions.contacts.ImportContactsRequest(
            contacts=[types.InputPhoneContact(
                client_id=random.randrange(-2**63, 2**63),
                phone=phone,
                first_name='contact',
                last_name=''
            )]
        ))

        if result.retry_contacts:
            raise AccountLimited("лимит импорта контактов")
        return result.users
