import contextlib
import hashlib
import io
import re

from telethon.tl.functions.account import UpdatePersonalChannelRequest, UpdateProfileRequest
from telethon.tl.functions.channels import (CreateChannelRequest, DeleteChannelRequest, DeleteMessagesRequest,
                                            EditPhotoRequest, EditTitleRequest, GetAdminedPublicChannelsRequest,
                                            GetFullChannelRequest, UpdateUsernameRequest)
from telethon.tl.functions.messages import EditChatAboutRequest, ForwardMessagesRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.types import InputChatUploadedPhoto, InputUserSelf, MessageActionChannelCreate

from functions.base import TelethonFunction
from functions.changeusername import candidates, first_free
from modules import profile_done, warmup


class ChannelStepError(Exception):
    """put()'s failure: the step it failed at and why."""

    def __init__(self, step: str, err: Exception):
        super().__init__(f"{step}: {err}")
        self.step, self.err = step, err


def _avatar_key(photo_path, source) -> str | None:
    """What the avatar is made of — the own picture's bytes, or the post's channel's photo —: the same one is not set
    again on a run again; None: there is none."""
    if photo_path:
        with open(photo_path, "rb") as fileobj:
            return "file:" + hashlib.sha256(fileobj.read()).hexdigest()
    photo_id = getattr(source.photo, "photo_id", None)  # ChatPhotoEmpty has none
    return f"src:{photo_id}" if photo_id else None


def bio_without(bio: str | None, *usernames: str | None) -> str:
    """The bio with these channels' @usernames taken out (📺 Убрать канал's, bio_with's)."""
    text = bio or ""
    for name in {u for u in usernames if u is not None}:
        # (?<!\w): a whole @username, not an e-mail's end (info@name)
        text = re.sub(rf"\s*(?<!\w)@{re.escape(name)}(?!\w)", "", text, flags=re.IGNORECASE)
    return text.strip()


def bio_with(bio: str | None, username: str, old: str | None, limit: int) -> str:
    """The bio ending with the channel's @username — the text before it cut to fit `limit` —, the channel's @old
    username (an earlier run's) and its own taken out first: a run again adds it once."""
    link = "@" + username
    text = bio_without(bio, old, username)[:limit - len(link) - 1].rstrip()
    return f"{text} {link}" if text else link


def cut_note(bio: str | None, username: str, limit: int) -> str:
    """For the report: the note that bio_with cut the text to fit the channel's @username at its end; "" if it kept
    it whole (the ledger keeps the text picked: what a list's freshness goes by)."""
    room = limit - len(username) - 2  # "@" and the space before it
    return f" — обрезано до {room} симв.: в конце ссылка @{username}" if len(bio_without(bio, username)) > room else ""


def bio_keeping(bio: str | None, username: str | None, limit: int) -> tuple[str | None, str]:
    """`bio` with the channel's @username (if any) kept at its end, and cut_note's note for the report."""
    if not username:
        return bio, ""
    return bio_with(bio, username, None, limit), cut_note(bio, username, limit)


def bio_limit(user) -> int:
    return 140 if getattr(user, "premium", False) else 70  # Telegram's bio limits


def channel_in_bio(full) -> str | None:
    """The @username of the profile's channel (users.getFullUser's `full`) if the bio holds it (put_in_bio put it
    there); None otherwise."""
    channel = next((chat for chat in full.chats if chat.id == full.full_user.personal_channel_id), None)
    username = getattr(channel, "username", None)
    bio = (full.full_user.about or "").strip()  # as bio_without leaves it: an edge's space is no @username
    return username if username and bio_without(bio, username) != bio else None


def _media_id(message):
    return getattr(message.photo, "id", None) or getattr(message.document, "id", None)


def _same_post(copy, source_id: int, message_id: int, original) -> bool:
    """`copy` (a message of the worker's channel) is the post `message_id` of the channel `source_id` forwarded, as
    the post (`original`) is now: its text and its media not edited since — a forward is a snapshot."""
    forwarded = copy.fwd_from
    return (forwarded is not None and original is not None
            and getattr(forwarded.from_id, "channel_id", None) == source_id and forwarded.channel_post == message_id
            and copy.message == original.message and _media_id(copy) == _media_id(original))


class SetPersonalChannelFunc(TelethonFunction):
    """Set personal channel"""

    # Telegram puts in a profile only a public channel the account owns — an admin's, even with every right, is
    # refused (ChatAdminRequired): so each worker has a channel of its own, not one shared by all

    def __init__(self, storage, settings):
        super().__init__(storage, settings)
        # a run's, shared by its workers (the warmup's too: one instance a run): the usernames looked at, the names
        # and descriptions picked from a list
        self.used, self.taken = set(), {"title": [], "about": []}

    def journal_key(self, session) -> str:
        """The worker's key in the journal: as the warmup's (warmup.key) — its Telegram user id, a StringSession
        worker's file path (it has no known id: without one every run would make it another channel)."""
        return warmup.key(self.storage, self.storage.get_session_path(session))

    async def made_before(self, session):
        """(channel, its journal entry) an earlier run made, if the worker still owns it as a public one; (None, {})
        otherwise. The entry (modules.profile_done's value): {"id": the channel's, "avatar": _avatar_key's,
        "username": the channel's}."""
        entry = profile_done.value(self.journal_key(session), type(self).__name__) or {}
        if "id" not in entry:
            return None, {}
        owned = await self.call(session, GetAdminedPublicChannelsRequest(for_personal=True))
        channel = next((chat for chat in owned.chats if chat.id == entry["id"]), None)
        return (channel, entry) if channel is not None else (None, {})

    async def free_username(self, session, base):
        username = await first_free(session, candidates(base), self.used)
        if username is None:
            raise ValueError("не нашлось свободного")
        return username

    def pick(self, field, value, current):
        """A str (or None): it; a list: the channel's `current` if it is one of them (a run again reshuffles nothing),
        else one no other worker of this run took, while there is one."""
        if not isinstance(value, list):
            return value
        picked = current if current in value else profile_done.pick_fresh(value, self.taken[field])
        self.taken[field].append(picked)
        return picked

    async def source_of(self, session, link):
        """(the post's channel, its full, the post's peer and id)."""
        peer, message_id = await self.resolve_message(session, *self.parse_message_link(link))
        full = await self.call(session, GetFullChannelRequest(peer))
        return next(chat for chat in full.chats if chat.id == full.full_chat.id), full, peer, message_id

    async def put(self, session, link, title=None, about=None, base=None, photo_path=None, bio=True):
        """The worker's channel made like the post's one — its name, description, avatar (a little different on each
        worker: warmup.unique_photo) and a username on its username's base, each but the ones given (a name or a
        description: one, or a list to pick from) —: the one an earlier run made, edited, else a new one; the post
        forwarded to it as its only one, the channel put in the profile. Its @username then put in the bio
        (put_in_bio), unless `bio` is False. (channel, «создан» | «обновлён» | «без изменений» и стоит в профиле[,
        bio's]); ChannelStepError, a half-made new channel deleted first."""
        step = "канал поста"
        channel, created, edited = None, False, False

        async def change(request):  # an edit of a channel made before: «обновлён»; none of them: «без изменений»
            nonlocal edited
            await self.call(session, request)
            edited = True
        try:
            source, full, peer, message_id = await self.source_of(session, link)
            base = base or source.username
            if not base:
                raise ValueError("у канала поста нет username — задайте свой")

            step = "канал воркера"
            channel, entry = await self.made_before(session)
            # the bio's @username to take out: the channel's, or the one an earlier run set (that channel gone since)
            old_username = channel.username if channel is not None else (
                profile_done.value(self.journal_key(session), type(self).__name__) or {}).get("username")
            title = self.pick("title", title, channel and channel.title) or source.title
            current_about = None
            if channel is not None:
                current_about = (await self.call(session, GetFullChannelRequest(channel))).full_chat.about
            about = self.pick("about", about, current_about)
            about = full.full_chat.about if about is None else about
            if channel is None:
                step = "username"
                username = await self.free_username(session, base)  # first: no channel left without one
                step = "создание канала"
                created_updates = await self.call(session, CreateChannelRequest(title=title, about=about,
                                                                                broadcast=True))
                channel = created_updates.chats[0]
                created = True
                step = "username"
                await self.call(session, UpdateUsernameRequest(channel, username))
                channel.username = username
            else:
                step = "название"
                if channel.title != title:  # an unchanged one Telegram refuses
                    await change(EditTitleRequest(channel, title))
                step = "описание"
                if current_about != about:
                    await change(EditChatAboutRequest(channel, about))
                step = "username"
                # already on this base (base, base24…): kept, not a new random one each run
                if not re.fullmatch(re.escape(base) + r"\d*", channel.username or "", re.IGNORECASE):
                    channel.username = await self.free_username(session, base)
                    await change(UpdateUsernameRequest(channel, channel.username))

            step = "аватар"
            avatar = _avatar_key(photo_path, source)
            if avatar is not None and avatar != entry.get("avatar"):  # the same one: not set again
                photo = photo_path or io.BytesIO(await self.safe_call(
                    lambda: session.download_profile_photo(source, file=bytes), session))
                uploaded = await self.safe_call(lambda: session.upload_file(warmup.unique_photo(photo)), session)
                await change(EditPhotoRequest(channel, InputChatUploadedPhoto(uploaded)))
            step = "старые сообщения"
            # all but «channel created» (it can't go: Telegram takes its delete and deletes nothing) and the post if
            # it is forwarded already, unchanged since: «photo / title changed», an earlier run's other post go
            messages = [message for message in await self.safe_call(
                lambda: session.get_messages(channel, limit=None), session)
                if not isinstance(message.action, MessageActionChannelCreate)]
            original = await self.safe_call(lambda: session.get_messages(peer, ids=message_id), session)
            kept = next((message for message in messages if _same_post(message, source.id, message_id, original)),
                        None)
            old = [message.id for message in messages if message is not kept]
            if old:
                await change(DeleteMessagesRequest(channel, old))
            if kept is None:  # new, another post, or the post edited since: forwarded (anew)
                step = "пересылка поста"  # last: the channel's last post is the one a profile shows
                await change(ForwardMessagesRequest(from_peer=peer, id=[message_id], to_peer=channel))
            step = "установка в профиль"
            await self.call(session, UpdatePersonalChannelRequest(channel))
        except Exception as err:
            if created:  # half made: gone, a run again makes a whole one (an earlier run's stays)
                with contextlib.suppress(Exception):
                    await self.call(session, DeleteChannelRequest(channel))
            raise ChannelStepError(step, err) from err

        # the next run edits this one
        profile_done.mark(self.journal_key(session), type(self).__name__,
                          {"id": channel.id, "avatar": avatar, "username": channel.username})
        outcome = "создан" if created else "обновлён" if edited else "без изменений"
        note = await self.put_in_bio(session, channel.username, old_username) if bio else ""
        return channel, f"{outcome} и стоит в профиле{note}"

    async def put_in_bio(self, session, username, old) -> str:
        """The channel's @username at the end of the worker's bio (bio_with); what was done, for the report — a
        failure only said: the channel is set all the same."""
        try:
            full = await self.call(session, GetFullUserRequest(InputUserSelf()))
            bio = bio_with(full.full_user.about, username, old, bio_limit(full.users[0]))
            if bio == (full.full_user.about or ""):
                return ""
            await self.call(session, UpdateProfileRequest(about=bio))
        except Exception as err:
            return f", bio не обновлено: {err}"
        return f", @{username} в bio"

    async def set_channel(self, session, report, link, **fields):
        async with self.storage.ainitialize_session(session):
            me = await self.poll_me(session, report)
            if me is None:
                return
            try:
                channel, outcome = await self.put(session, link, **fields)
            except ChannelStepError as err:
                await self.report_failed(report, f"[{me.first_name}] канал не установлен ({err.step}): {err.err}")
                return
            await self.report_ok(report, f"[{me.first_name}] канал @{channel.username} {outcome}")

    async def post_problem(self, session, link) -> str | None:
        """Why no worker could forward the post — it is gone, or its channel forbids forwarding —, asked once before
        the run by one worker; None: it can be, or the asking itself failed (each worker then says for itself)."""
        try:
            async with self.storage.ainitialize_session(session):
                source, _, peer, message_id = await self.source_of(session, link)
                message = await session.get_messages(peer, ids=message_id)
        except Exception:
            return None
        if message is None:
            return "такого поста нет"
        if getattr(source, "noforwards", False) or getattr(message, "noforwards", False):
            return "в канале поста запрещена пересылка"
        return None

    async def run(self, report, link, title=None, about=None, base=None, photo_path=None, bio=True):
        """None: as the post's channel has it; about="": no description; a title or about list: one each; bio:
        the channel's @username in the bio."""
        if self.sessions and (problem := await self.post_problem(self.sessions[0], link)):
            await self.report_failed(report, f"Каналы не установлены: {problem} ({link})")
            return
        await self.run_sequential(
            lambda session, report: self.set_channel(session, report, link, title=title, about=about, base=base,
                                                     photo_path=photo_path, bio=bio),
            report,
        )
