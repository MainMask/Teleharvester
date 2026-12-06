"""Channel input and chat lookup: what a typed channel is (an @name, a t.me link, an invite, an id, a
forum topic), how it is resolved on an account, and how a checked chat is shown in the bot."""

import asyncio
import html as html_text
import re
from typing import NamedTuple

from telethon import utils
from telethon.errors import (
    ChannelPrivateError, InviteHashExpiredError, InviteHashInvalidError, UsernameInvalidError,
    UsernameNotOccupiedError,
)
from telethon.tl.functions.messages import CheckChatInviteRequest, GetForumTopicsByIDRequest
from telethon.tl.types import ChatInvite, ChatInvitePeek, ForumTopic, PeerChat

from scraper.errors import ScrapeError

NOT_AUTHORIZED = "сессия аккаунта больше не авторизована — добавьте аккаунт заново"


def _entity_name(entity) -> str:
    """Display name: a User's first + last name, else a Channel/Chat title; '' if unknown."""
    if entity is None:
        return ""
    name = " ".join(
        p for p in (getattr(entity, "first_name", None), getattr(entity, "last_name", None)) if p
    )
    return name or getattr(entity, "title", "") or ""


def channel_slug(channel: str) -> str:
    """Reduce '@name', 't.me/name', 'https://t.me/name/123?x=1' etc. to a bare 'name'."""
    s = channel.strip()
    for prefix in ("https://", "http://"):  # scheme and domain ignore case; the name keeps it
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
    if s.lower().startswith("www."):
        s = s[len("www."):]
    for prefix in ("t.me/", "telegram.me/", "telegram.dog/"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
    if s.startswith("s/"):  # web preview of the channel
        s = s[len("s/"):]
    elif s.startswith("joinchat/"):  # legacy invite, same chat as t.me/+<hash>
        s = "+" + s[len("joinchat/"):]
    s = s.split("?")[0].split("#")[0]
    s = s.strip("/").split("/")[0]
    return s.lstrip("@")


# how a chat is given, in the prompts that ask for chats (a project's channels, the groups of 👥 Участники групп),
# the bot's
CHAT_FORMAT = "@name, ссылка t.me, инвайт t.me/+… или числовой id"


STARTED, LONG = "запущено", "Это может занять много времени."  # a scraper job's status, while it runs


def started(title: str, account: str) -> str:
    """A scraper job's first word (a scrape, a verify, a members' export)."""
    return f"{title} — {STARTED} на аккаунте {account}. {LONG}"


def finished(status: str) -> str:
    """A started() status once its job is over (its result in a message of its own, below it): never left saying it
    runs; the rest of it — what ran meanwhile — goes with it."""
    return status.split("\n", 1)[0].replace(f" — {STARTED} ", " — закончено ").replace(LONG, "Итог — ниже.")


def parse_channels(raw: str) -> list[str]:
    """Split a comma/whitespace-separated channel list, dropping blanks."""
    return [c.strip() for c in re.split(r"[,\s]+", raw) if c.strip()]


TME_PREFIX = r"(?i:(?:https?://)?(?:www\.)?(?:t\.me|telegram\.(?:me|dog)))"  # a t.me link's host, any of its forms

# what a typed channel or group can be: an @username (with or without the @), a t.me link (an
# invite, t.me/c/…, a post's), a numeric id. Its length is left to the check on an account, which
# follows at once: this catches what can't be a chat at all — a dash, a word in Cyrillic, a stray sign
_CHANNEL_FORMS = (re.compile(r"@?[A-Za-z][A-Za-z0-9_]{0,31}"),
                  re.compile(rf"{TME_PREFIX}/\S+"),
                  re.compile(r"-?\d+"))


def bad_channels(channels: list[str]) -> list[str]:
    """Those of the typed channels (parse_channels') that can't be one: caught as they are typed,
    not when a scrape or a check on an account fails on them."""
    return [raw for raw in channels if not any(form.fullmatch(raw) for form in _CHANNEL_FORMS)]


def bad_channels_text(bad: list[str]) -> str:
    """What the operator is told about bad_channels'."""
    return (f"Не похоже на канал: {', '.join(f'«{raw}»' for raw in bad)} — нужен @username, ссылка t.me "
            "или числовой id.")


class _ChannelRef(NamedTuple):
    arg: str | int   # what to pass to Telethon: int for a numeric ID, "@name" for a t.me/s/ link,
                     # a t.me/+hash URL for an invite, else the raw string; the scrape loop
                     # replaces it with the resolved InputPeer
    slug: str        # Group column value + output filename component
    url_base: str    # a message URL is f"{url_base}/{message_id}"; "" for a basic group or a
                     # private chat, whose messages have no links (see _url)
    topic: int | None = None  # a forum topic to scrape alone (see _resolve_topic)
    forum: bool = False       # the chat is a forum: each post gets its Topic ID


def _url(ref: _ChannelRef, post_id: int, comment_id: int | None = None) -> str:
    if not ref.url_base:
        return ""
    url = f"{ref.url_base}/{post_id}"
    return f"{url}?comment={comment_id}" if comment_id is not None else url


def _link_topic(raw: str) -> int | None:
    """The number after the chat in a t.me link (t.me/<name>/N, t.me/c/<id>/N): a forum topic,
    or a post - only the resolved chat tells (see _resolve_topic)."""
    m = re.match(rf"{TME_PREFIX}/(?:s/)?"
                 r"(?:c/\d+|(?!c/)[A-Za-z0-9_]+)/(\d+)", raw.strip())
    return int(m[1]) if m else None


def _channel_ref(raw: str) -> _ChannelRef:
    """Resolve a user-supplied channel (@name / t.me URL / numeric ID) to how we
    address it and how we render it. Numeric IDs (e.g. '-1001629147115', as shown
    by Telegram clients) become `t.me/c/<short_id>` links and a 'c<short_id>' slug."""
    s = raw.strip()
    topic = _link_topic(s)
    m = re.match(rf"{TME_PREFIX}/c/(\d+)", s)
    if m:  # a private-channel link: the same channel as its -100<id> numeric ID
        s = f"-100{m[1]}"
    elif s.isdigit():  # a bare short id, as in t.me/c/<id>: the same channel as -100<id>
        s = f"-100{s}"
    if s.startswith("-") and s[1:].isdigit():
        cid = int(s)
        short, peer_type = utils.resolve_id(cid)  # -100… marker -> bare id
        if peer_type is PeerChat:  # a basic (legacy) group: -<id>, no t.me/c/ links
            return _ChannelRef(cid, f"chat{short}", "", topic)
        return _ChannelRef(cid, f"c{short}", f"https://t.me/c/{short}", topic)
    name = channel_slug(s)
    # an invite resolves only as a t.me/+<hash> URL; anything else goes as "@name", since
    # Telethon can't parse a t.me/s/<name> preview, a post link or a URL with a query
    arg = f"https://t.me/{name}" if name.startswith("+") else f"@{name}"
    return _ChannelRef(arg, name, f"https://t.me/{name}", topic)


async def _resolve_topic(client, ref: _ChannelRef, entity) -> tuple[_ChannelRef, str | None]:
    """Settle the link's number: a topic only in a forum that has it, else the whole chat (in a
    channel the number is a post). A topic's posts get their own Group "@<slug>-topic<N>" (a
    username has no "-"). Returns (ref, the topic's title)."""
    if not getattr(entity, "forum", False):
        return ref._replace(topic=None), None
    ref = ref._replace(forum=True)
    if ref.topic is None:
        return ref, None
    res = await client(GetForumTopicsByIDRequest(peer=ref.arg, topics=[ref.topic]))
    topic = next((t for t in res.topics if isinstance(t, ForumTopic) and t.id == ref.topic), None)
    if topic is None:  # a link to a message, not to a topic: the whole forum
        return ref._replace(topic=None), None
    return ref._replace(slug=f"{ref.slug}-topic{ref.topic}"), topic.title


def _topic_id(message, forum: bool) -> int | None:
    """A forum message's topic: its reply header names it, none means General (1)."""
    if not forum:
        return None
    header = getattr(message, "reply_to", None)
    if header is not None and getattr(header, "forum_topic", False):
        return header.reply_to_top_id or header.reply_to_msg_id
    return 1


def group_channel(group: str) -> str:
    """The channel to pass back to `_channel_ref` for a Group column value ("@<slug>")."""
    slug = group.lstrip("@")
    chat, sep, topic = slug.rpartition("-topic")
    if sep and topic.isdigit() and not chat.startswith("+"):  # a forum topic: its link
        if chat[:1] == "c" and chat[1:].isdigit():
            return f"https://t.me/c/{chat[1:]}/{topic}"
        return f"https://t.me/{chat}/{topic}"
    if slug.startswith("chat") and slug[4:].isdigit():  # a basic group given by numeric id
        return f"-{slug[4:]}"
    if slug[:1] == "c" and slug[1:].isdigit():  # a channel given by numeric id
        return f"-100{slug[1:]}"
    if slug.startswith("+"):  # an invite: resolves only as a t.me/+<hash> URL
        return f"https://t.me/{slug}"
    return f"@{slug}"


async def _warm_channel(client, ref: _ChannelRef, dialogs_loaded: bool) -> bool:
    """A channel given by numeric ID resolves only from the session's entity cache
    (no username to look up). A fresh or string session has none, so on a miss load
    the dialog list: its entities land in the cache, as for any response. Returns
    whether the dialogs are loaded, so a run does it at most once."""
    if dialogs_loaded or not isinstance(ref.arg, int):
        return dialogs_loaded
    try:
        await client.get_input_entity(ref.arg)
    except (ValueError, ChannelPrivateError):  # uncached; Telethon's access_hash=0 probe failed
        await client.get_dialogs()
        return True
    return False


# connect() retries a dead proxy for hours: a lookup at input time must not hang the flow
CHAT_LOOKUP_TIMEOUT = 60
# of it, the most spent walking the dialogs for numeric IDs: the other chats still get named
DIALOGS_LOOKUP_BUDGET = 40


class ChatInfo(NamedTuple):
    raw: str
    title: str | None    # the chat's title (+ its forum topic); a private chat: the user's name
    problem: str | None  # why it can't be scraped (an invite not joined yet: with its title)
    chat_id: int | None = None   # the marked id (-100… for a channel), when the chat resolved
    username: str | None = None  # without @


NOT_A_MEMBER = "аккаунт не состоит в чате — вступите"


def chat_problem(exc: BaseException) -> str:
    """Why a chat did not resolve, in the operator's words; an unknown error as it is."""
    text = str(exc)
    if isinstance(exc, (UsernameNotOccupiedError, UsernameInvalidError)) or text.startswith("No user has"):
        return "нет такого username"
    if isinstance(exc, ChannelPrivateError):
        return "приватный: аккаунт не состоит в нём или забанен"
    if isinstance(exc, InviteHashExpiredError):
        return "инвайт-ссылка истекла"
    if isinstance(exc, InviteHashInvalidError):
        return "инвайт-ссылка недействительна"
    # Telethon's own ValueErrors (telethon/client/users.py)
    if text.startswith("Cannot get entity from a channel (or group) that you are not part of"):
        return NOT_A_MEMBER
    if text.startswith(("Could not find the input entity", "Cannot find any entity")):
        return "аккаунт не видит этот чат (нет среди его диалогов)"
    return f"{type(exc).__name__}: {exc}"


async def _invite_title(client, ref: _ChannelRef) -> str | None:
    """The title of an invite's chat the account has not joined (Telegram shows it to anyone
    with the link); None for a chat that is no invite. Raises if the invite is dead."""
    if not ref.slug.startswith("+"):
        return None
    res = await client(CheckChatInviteRequest(utils.parse_username(ref.arg)[0]))
    if isinstance(res, ChatInvite):
        return res.title
    if isinstance(res, ChatInvitePeek):
        return _entity_name(res.chat)
    return None


async def _find_in_dialogs(client, ids: list[int]) -> None:
    """A numeric ID resolves only from the entity cache (see _warm_channel). For a lookup the
    dialogs are walked only until each uncached ID shows up, within DIALOGS_LOOKUP_BUDGET: the
    whole list, as a scrape loads it, may not fit on an account with thousands of chats. An ID
    not met stays unresolved and its chat gets the usual problem."""
    wanted = set()
    for cid in ids:
        try:
            await client.get_input_entity(cid)
        except (ValueError, ChannelPrivateError):
            wanted.add(cid)
    if not wanted:
        return
    try:
        async with asyncio.timeout(DIALOGS_LOOKUP_BUDGET):
            async for dialog in client.iter_dialogs():  # their entities land in the cache
                wanted.discard(dialog.id)
                if not wanted:
                    break
    except TimeoutError:
        pass


async def lookup_on(client, chats: list[str]) -> list[ChatInfo]:
    """The chats' names as the scrape would see them (same steps, on the same account), so the
    operator can check the input before a long run; a chat that fails gets its problem. On a
    connected client: the bot's own one of the account, so its key is never used from a second
    connection (no timeout here: the caller's)."""
    if not await client.is_user_authorized():
        raise ScrapeError(NOT_AUTHORIZED)
    refs = [_channel_ref(raw) for raw in chats]  # parsing only: never raises
    await _find_in_dialogs(client, [ref.arg for ref in refs if isinstance(ref.arg, int)])
    infos = []
    for raw, ref in zip(chats, refs, strict=True):
        try:
            entity = await client.get_entity(ref.arg)
            _, topic_title = await _resolve_topic(client, ref._replace(arg=entity), entity)
            title = f"«{_entity_name(entity)}»"
            if topic_title:
                title += f" / тема «{topic_title}»"
            infos.append(ChatInfo(raw, title, None, _peer_id(entity), getattr(entity, "username", None)))
        except Exception as exc:  # unknown name, not a member, ...
            try:
                invite_title = await _invite_title(client, ref)
            except Exception as invite_exc:  # expired / invalid invite
                infos.append(ChatInfo(raw, None, chat_problem(invite_exc)))
                continue
            if invite_title is not None:
                infos.append(ChatInfo(raw, f"«{invite_title}»", NOT_A_MEMBER))
            else:
                infos.append(ChatInfo(raw, None, chat_problem(exc)))
    return infos


def _peer_id(entity) -> int | None:
    """The chat's marked id; None if the entity can't tell it — the chat is still named."""
    try:
        return utils.get_peer_id(entity)
    except (TypeError, ValueError):
        return None


def _is_id(raw: str) -> bool:
    return raw.lstrip("-").isdigit()


def chat_block(number: int, info: ChatInfo, unknown_note: str | None = None) -> str:
    """One chat in a list (the checked chats, a project's card): its title, else what was typed;
    then its @username (or the typed link / id) and id; then why it can't be scraped, or
    `unknown_note` for a chat never looked up. HTML for the bot: escaped, the ids in <code>
    (a tap copies them)."""
    esc = html_text.escape

    def code(value):
        return f"<code>{value}</code>"

    raw = code(info.raw) if _is_id(info.raw) else esc(info.raw)
    lines = [f"{number}. {esc(info.title) if info.title else raw}"]
    if info.title is None:
        where = ""  # the first line is the input already
    elif info.username or info.raw.startswith("@"):
        where = f"👤 @{esc(info.username or info.raw[1:])}"
    elif _is_id(info.raw):  # the id itself: shown as 🆔 below, or here
        where = "" if info.chat_id is not None else f"🆔 {raw}"
    else:
        where = f"🔗 {raw}"
    details = [part for part in (where, info.chat_id is not None and f"🆔 {code(info.chat_id)}") if part]
    if details:
        lines.append(" · ".join(details))
    if info.problem is not None:
        lines.append(f"⚠️ {esc(info.problem)}")
    elif info.title is None and unknown_note:
        lines.append(esc(unknown_note))
    return "\n".join(lines)


def chat_label(info: ChatInfo) -> str:
    """How a chat is named in a scrape's checkpoint (ScrapeParams.chat_labels): its title, else what was
    typed. The bot shows chats by the project's names instead (modules/project_card.chat_list)."""
    return f"{info.title} ({info.raw})" if info.title else info.raw
