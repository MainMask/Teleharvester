import asyncio
import os

from telethon import types

from functions import pmmailing  # the module, not its class: functions_storage.discover takes *Func names it finds here
from functions.base.base import SKIPPED, AccountLimited
from modules import outreach, projects, rich_message, stop_list
from modules.account_limits import DailyCounter

LIMITS_PATH = os.path.join("stats", "followup_limits.json")  # its own daily cap, inside the mailing's

NO_CHAT = "чата с ним у воркера нет (удалён или он заблокировал)"
ANSWERED = "уже ответил"
NOT_READ = "ещё не прочитал"
WAS_READ = "уже прочитал"


class FollowupFunc(pmmailing.PmMailingFunc):
    """Follow-up: one more message to the mailed who never answered, from the worker that wrote to them (bot/routers/
    followup.py picks them: modules/outreach.followup_candidates). In that worker's chat with them, looked up among its
    chats once a run — so no access hash, no Premium or paid-message check: they were written to there before. One
    who answered meanwhile (the last message is theirs) is skipped, and so is one whose chat is gone. The mailing's
    daily cap, stats and outreach log are this one's too, and it has a cap of its own within that one
    (followup_per_account_daily): the rest of a worker's day is the new people's."""

    _who = outreach.FOLLOW_ALL

    async def run(self, recipients, content, report, run_id=None, assigned=None, who=outreach.FOLLOW_ALL):
        """`assigned`: {"<user_id>": the session file's name of the worker that mailed them}; `who`:
        modules/outreach.FOLLOW_* — checked again in the chat itself (the reads the replies' check saw may be
        behind)."""
        self._who = who
        self._chats = {}  # id(session) -> {user id: its dialog}
        self._own = DailyCounter(LIMITS_PATH, self.settings.followup_per_account_daily)  # 0: only the mailing's
        days = self.settings.cross_project_days
        recipients, elsewhere = stop_list.drop(
            recipients, await asyncio.to_thread(projects.written_elsewhere, self.storage.home, days))
        if elsewhere:
            await report(f"🔀 Пропущено — им писал другой проект за {days} дн.: {elsewhere}")
        await super().run(recipients, content, report, run_id, assigned=assigned)

    def split_queues(self, rows, assigned=None):
        """Each person in the queue of the worker that mailed them, by its session file (a .session worker has no
        user id to go by); no shared queue: no other worker writes to them, one whose worker is gone is not written
        to."""
        by_name = {self.worker_file(s): s for s in self.sessions + self.on_hold}
        own = {}
        for row in rows:
            worker = by_name.get((assigned or {}).get(str(row["user_id"])))
            if worker is not None:
                own.setdefault(id(worker), (worker, []))[1].append(row)
        return [([worker], worker_rows) for worker, worker_rows in own.values()] + [([], [])]

    async def _dialogs(self, session) -> dict:
        """The worker's private chats; AccountLimited if they can't be listed (a long flood wait, a dropped
        connection): this worker stops, the others still run."""
        if id(session) not in self._chats:
            try:
                self._chats[id(session)] = {dialog.entity.id: dialog async for dialog in session.iter_dialogs()
                                            if isinstance(dialog.entity, types.User)}
            except Exception as err:
                raise AccountLimited(f"список чатов не получен: {err}") from err
        return self._chats[id(session)]

    def _why_not(self, dialog) -> str | None:
        if dialog is None or dialog.message is None:
            return NO_CHAT
        if not dialog.message.out:
            return ANSWERED
        raw = getattr(dialog, "dialog", None)
        read = (getattr(raw, "read_outbox_max_id", 0) or 0) >= dialog.message.id
        if self._who == outreach.FOLLOW_READ and not read:
            return NOT_READ
        if self._who == outreach.FOLLOW_UNREAD and read:
            return WAS_READ
        return None

    async def send_one(self, session, recipient):
        me = await self.cached_me(session)
        account_key, name = str(me.id), me.first_name or ""
        self.check_pm_day(session, account_key)
        if self._own.reached(account_key):
            self._capped.add(id(session))
            raise AccountLimited(f"дневной лимит дожима {self._own.cap_of(account_key)} исчерпан")
        await self.rest_today(session)

        dialog = (await self._dialogs(session)).get(recipient["user_id"])
        reason = self._why_not(dialog)
        if reason == NO_CHAT:  # deleted, or they blocked the worker: no worker of any project writes to them again
            # off the loop: the whole file is rewritten, and the skipped rows come back to back
            await asyncio.to_thread(stop_list.add, recipient["user_id"], recipient.get("username"), stop_list.CLOSED)
            reason += " — в 🚫 стоп-листе"
        if reason:
            await self._report(f"[{name}] пропущено: {self.recipient_label(recipient)} — {reason}")
            return SKIPPED

        try:
            sent = await self._deliver(session, dialog.input_entity, self._content_for(recipient))
        except AccountLimited:
            raise
        except Exception as err:
            self.progress_failed()
            await self._report(f"[{name}] не отправлено: {self.recipient_label(recipient)} — "
                               f"{rich_message.refusal_reason(err) or err}")
            return

        self.record_success(recipient)
        await self._log_send(session, recipient, None, sent)
        self._limits.bump(account_key)
        self._own.bump(account_key)
        await self.report_ok(self._report, f"[{name}] дожим отправлен: {self.recipient_label(recipient)}")
