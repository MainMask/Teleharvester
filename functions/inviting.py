import asyncio

from telethon import types
from telethon.tl.functions.messages import ImportChatInviteRequest, CheckChatInviteRequest
from telethon.tl.functions.channels import JoinChannelRequest, InviteToChannelRequest
from telethon.errors import (
    UserAlreadyParticipantError,
    UserPrivacyRestrictedError,
    UserNotMutualContactError,
    UserChannelsTooMuchError,
    UserBotError,
    ChatAdminRequiredError,
)


from functions.base import TelethonFunction
from functions.base.base import AccountLimited, pick_seconds
from modules import stop_list
from modules.account_limits import DailyCounter
from scraper.channels import channel_slug

LIMITS_PATH = "stats/invite_limits.json"  # each worker's invites today (invite_per_account_daily, RAMP)


class InvitingFunc(TelethonFunction):
    """Invite users from supergroup"""

    # channel_slug: the scraper's parser, which drops a trailing "/", a ?query and a post id
    @staticmethod
    def is_public(link):
        return not channel_slug(link).startswith("+")  # an invite's slug is "+<hash>"

    @staticmethod
    def invite_hash(link):
        return channel_slug(link).lstrip("+")

    @staticmethod
    def public_ref(link):
        return "@" + channel_slug(link)

    @staticmethod
    def chunkify(lst, n):
        """n runs of the list, as even as can be: a worker's share is one stretch of the listing,
        so its own listing of the source (see invite) can stop once past it."""
        size, extra = divmod(len(lst), n)
        bounds = [i * size + min(i, extra) for i in range(n + 1)]
        return [lst[bounds[i]:bounds[i + 1]] for i in range(n)]

    @staticmethod
    def joined_chat(result):
        """The chat a join result carries (ChatInviteJoinResultOk wraps the Updates); None
        for UpdatesTooLong, which has no chats: the caller looks the chat up instead. A join
        that waits for a confirmation in the chat's bot web app is not a join: ValueError."""
        if isinstance(result, types.messages.ChatInviteJoinResultWebView):
            raise ValueError("чат требует подтверждения вступления в web-app бота")
        chats = getattr(result.updates, "chats", None)
        return chats[0] if chats else None

    async def resolve_source(self, session, link):
        """Join the source with this account and return its entity (access hashes valid for it)."""
        if self.is_public(link):
            ref = self.public_ref(link)

            try:
                if chat := self.joined_chat(await self.call(session, JoinChannelRequest(ref))):
                    return chat
            except UserAlreadyParticipantError:
                pass
            return await session.get_entity(ref)

        hash_ = self.invite_hash(link)

        try:
            if chat := self.joined_chat(await self.call(session, ImportChatInviteRequest(hash_))):
                return chat
        except UserAlreadyParticipantError:
            pass
        return (await self.call(session, CheckChatInviteRequest(hash_))).chat  # ChatInviteAlready

    async def invite(self, session, source_link, destination, target_ids, report, index=0):
        """The worker invites its share (`target_ids`), worker_gap between its invites; the `index`-th worker of the
        run starts `index` delays after the first — not all in one second."""
        if not target_ids:
            return

        async with self.storage.ainitialize_session(session):
            try:
                me = await self.get_me(session)
                source = await self.resolve_source(session, source_link)
                dest = await session.get_entity(destination)
            except Exception as err:
                self.progress_failed()
                await report(f"[!] воркер не подготовлен: {err}")
                self.progress_drop(len(target_ids))
                return

            if isinstance(dest, types.Chat):  # a basic group: InviteToChannel needs a channel/supergroup
                self.progress_failed()
                await report(f"[!] [{me.first_name}] чат назначения — не супергруппа и не канал")
                self.progress_drop(len(target_ids))
                return

            added = 0
            tried = 0
            wanted = set(target_ids)
            aid = getattr(me, "id", None)
            if index:
                await asyncio.sleep(index * pick_seconds(self.settings.delay))

            try:
                async for user in session.iter_participants(source):
                    if user.id not in wanted:
                        continue
                    # seen: each worker lists the source itself (access hashes are per account),
                    # never past its whole share
                    wanted.discard(user.id)
                    if user.bot or user.deleted or user.is_self:
                        if not wanted:
                            break
                        continue

                    if limited := self.daily_limited(session, aid, self._limits, "инвайтов"):
                        await report(f"[{me.first_name}] {limited}, стоп")
                        break

                    try:
                        result = await self.call(session, InviteToChannelRequest(
                            channel=dest,
                            users=[user]
                        ))
                    except AccountLimited as err:
                        self.progress_failed()
                        await report(f"[{me.first_name}] лимит, остановка. {err}")
                        break
                    except ChatAdminRequiredError:
                        self.progress_failed()
                        await report(f"[!] [{me.first_name}] нет прав приглашать в чат назначения")
                        break
                    except (UserPrivacyRestrictedError, UserNotMutualContactError,
                            UserChannelsTooMuchError, UserBotError):
                        self._limits.bump(aid)  # the request was sent: counts toward the daily cap
                    except Exception as err:
                        self.progress_failed()
                        await report(f"[{me.first_name}] пропуск 🆔 {user.id}: {err}")
                    else:
                        self._limits.bump(aid)  # the request reached Telegram
                        # privacy-restricted users come back in missing_invitees, not as an
                        # error: not invited, but the request was sent, so the delay still applies
                        if not getattr(result, "missing_invitees", None):
                            added += 1
                            self.progress_ok()
                            await report(f"[{me.first_name}] приглашён 🆔 {user.id}, всего: {added}")

                    tried += 1
                    self.progress_step()
                    if not wanted:  # the share's last: no trailing wait
                        break
                    await self.gap()  # minutes, not seconds: invites are what Telegram limits hardest
            except Exception as err:
                self.progress_failed()
                await report(f"[{me.first_name}] не удалось прочитать участников: {err}")

            # a limit / no rights / users not found in the source: the rest won't be tried
            self.progress_drop(len(target_ids) - tried)

    async def parse_targets(self, source_link, report):
        """Resolve the source chat with the first able worker; return member ids."""
        for session in self.sessions:
            async with self.storage.ainitialize_session(session):
                try:
                    source = await self.resolve_source(session, source_link)
                    participants = await session.get_participants(source)
                except Exception as err:
                    await report(f"[!] {err}")
                    continue

                people = [user for user in participants if not (user.bot or user.deleted or user.is_self)]
                # who asked not to be written to (modules/stop_list.py): not invited either
                rows = [{"user_id": user.id, "username": user.username} for user in people]
                kept, stopped = stop_list.drop(rows, stop_list.load())
                if stopped:
                    await report(f"🚫 Пропущено из стоп-листа (просили не писать): {stopped}")
                return [row["user_id"] for row in kept]

        return None

    async def run(self, source_link, destination, report):
        self._limits = DailyCounter(  # 0: no cap — counted all the same, for a new account's (RAMP)
            LIMITS_PATH, self.settings.invite_per_account_daily, track=True
        )
        self.progress_prepare()

        target_ids = await self.parse_targets(source_link, report)

        if target_ids is None:
            self.progress_failed()
            await report("Не удалось получить участников исходного чата ни одним воркером")
            return
        if not target_ids:  # read, but only bots and the stop list's people in it
            await report("Приглашать некого: в исходном чате нет участников, кроме ботов и тех, кто в стоп-листе.")
            return

        await report(f"[*] Получено пользователей: {len(target_ids)}")
        self.progress_total(len(target_ids))

        chunks = self.chunkify(target_ids, len(self.sessions))

        await asyncio.gather(*[
            self.invite(session, source_link, destination, chunk, report, index)
            for index, (session, chunk) in enumerate(zip(self.sessions, chunks))
        ])
