import asyncio
import datetime
import html
import os
from collections.abc import Sequence

from aiohttp import ClientError
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.keyboards.common import PAGE_SIZE, cancel_kb, choice_kb
from bot.keyboards.menu import back_kb, main_menu, nav_button
from bot.middlewares.step import STEP
from bot.services import login as logins
from bot.services.capture import capture
from bot.services.jobs import busy
from bot.services.screens import fold, send
from modules import batches, outreach, project_base
from modules.registry import BOT_FUNCTIONS_BY_KEY, NO_WORKERS, PROXIES
from functions.base.base import POST_LINK_HINT, BaseFunction
from scraper.channels import bad_channels, bad_channels_text, parse_channels

# a stale tap: a button of an old message (stale_tap); a stale step: text sent to a step whose flow is gone
STALE_BUTTON = "Кнопка устарела — откройте раздел заново."
STALE_STEP = "Действие устарело — откройте раздел заново."
TWO_FA = "🔐 Пароль 2FA"  # a sign-in's (by phone, from tdata) question for the account's cloud password
# a personal account is in a short use (a login code read, chat names checked): a scrape or a removal waits
PERSONAL_BUSY = ("⛔ Бот сейчас читает коды входа или проверяет названия чатов на этом аккаунте — "
                 "повторите через несколько секунд.")
MAX_MESSAGE = 4000  # send_chunked keeps each chunk under Telegram's 4096-char limit

SEND_MESSAGE_PROMPT = (
    "Отправьте сообщение, которое пошлют воркеры, — текст, медиа или альбом, "
    "с любым форматированием и кастомными эмодзи. Оно будет отправлено как есть."
)
# a PM mailing's and a follow-up's: each recipient's {a|b|…} picked anew (modules/rich_message.spin); its tips folded
SEND_PM_PROMPT = SEND_MESSAGE_PROMPT + "\n\n" + fold(
    "Чтобы тексты различались, пишите варианты в фигурных скобках: {Здравствуйте|Добрый день} — каждому получателю "
    "случайный.",
    "🔗 Ссылку — только после ответа человека: со ссылкой в первом сообщении аккаунт быстрее ограничат.",
    # HTML (the phrase copied by a tap): «неактуально» is a refusal (outreach.refuses), «нет» is not
    "💡 Добавьте в конец: <code>Если неактуально — просто ответьте «неактуально», больше не напишу.</code> Такие "
    "ответы бот запомнит: этому человеку больше не напишет ни один проект.")


async def build_content(message, album):
    """Capture the broadcast message; report and return None if media can't be fetched
    (e.g. the Bot API's ~20 MB download cap) or the message has nothing to send
    (unsupported type like a poll/contact/location), so the step asks for another instead of
    failing silently on every recipient (the caller leaves its step only once it has the content)."""
    try:
        content = await capture(message, message.bot, album)
    except Exception as err:
        await ask_again(message, f"Не удалось обработать сообщение для рассылки: {err}. Пришлите другое:")
        return None

    if not content.text and not content.media:
        content.cleanup()
        await ask_again(message, "Это сообщение нельзя разослать (пустое или неподдерживаемый тип). Пришлите другое:")
        return None

    return content


async def refetch(bot, chat: int, source: dict):
    """(the forwarded messages, their content): a mailing's message once sent to the bot (`source`: {chat, ids}, its
    album's every message) forwarded into `chat` — it is seen there — and captured as if sent (build_content: None,
    said why in the chat). (None, None) if it is gone from where it was sent (or that chat is closed to the bot); a
    network error, a flood wait, Telegram's 5xx are raised: the message is there still."""
    try:
        sent = [await bot.forward_message(chat, source["chat"], i) for i in source["ids"]]
    except (TelegramBadRequest, TelegramForbiddenError):
        return None, None
    return sent, await build_content(sent[0], sent if len(sent) > 1 else None)


def marks_step(value: str, picked: list[int], page: int, total: int, presets: dict) -> tuple[list[int], int]:
    """A tap on a marks_kb list: (the ticked indexes, the page) after it — an index ticks or unticks, ⬅️ / ➡️
    turn the page round, a preset's value (☑️ Все…) ticks its own list."""
    pages = max(1, -(-total // PAGE_SIZE))
    if value in presets:
        return list(presets[value]), page
    if value == "prev":
        return picked, (page - 1) % pages
    if value == "next":
        return picked, (page + 1) % pages
    if value.isdigit() and int(value) < total:
        return sorted(set(picked) ^ {int(value)}), page
    return picked, page  # 📄: the page shown


def pick_from(items: Sequence, value: str):
    """The item a button names by its index into `items` (its value); None for a stale one."""
    index = int(value) if value.isdigit() else -1
    return items[index] if 0 <= index < len(items) else None


async def offer_bases(message, state, step, scope: str, prompt: str, project: str, whole: int,
                      bases: list[tuple[str, str]], default: str):
    """A flow's base, from a project's 📣 Рассылки (bot/routers/projects/card.py): 📚 its whole base (`whole`
    people, each once: project_base) or one of its files (`bases`) by button (`scope`), or `default`; the step
    (`step`) waits for typed input too. In 📣 Рассылки' place, as start_form's prompts."""
    await state.clear()  # an abandoned flow's data must not reach this one
    await state.set_state(step)
    await state.update_data(bases=[path for path, _ in bases], project=project)  # buttons carry an index into this
    await message.edit_text(prompt, parse_mode="HTML", reply_markup=cancel_kb(step, choice_kb(
        scope, [*([(f"📚 Вся база · {whole}", project_base.WHOLE)] if bases else []),
                *((f"📄 {label}", str(i)) for i, (_, label) in enumerate(bases)),
                (f"📄 {os.path.basename(default)}", "default")])))  # the file's name: its folder is the server's


def picked_base(data: dict, value: str, default: str) -> str | None:
    """The base an offer_bases button names: project_base.WHOLE (📚), `default` or a file's path; None for a button of
    an older list, or a 📚 of a flow gone."""
    if value == project_base.WHOLE:
        return project_base.WHOLE if data.get("project") else None
    if value == "default":
        return default
    return pick_from(data.get("bases", []), value)


def resolve(functions: dict, key: str):
    """Return (a new instance, BotFunction) for a registry key: each run has its own.

    Every classname is checked against the discovered functions at bot startup
    (see bot/app.py), so the lookup here cannot miss.
    """
    bot_function = BOT_FUNCTIONS_BY_KEY[key]
    return functions[bot_function.classname](), bot_function


async def ensure_workers(callback, pool) -> bool:
    """A function's button tapped (answered here): True if the project has a worker; else False after saying
    so in a pop-up over its screen."""
    if pool.count() == 0:
        await callback.answer(NO_WORKERS, show_alert=True)
        return False
    await callback.answer()
    return True


async def start_form(callback, state, step, text: str, pool=None, markup=None, data: dict | None = None) -> bool:
    """A function's first step from its screen's button: with `pool`, none without a worker (ensure_workers);
    else the chat at `step` (a form before it left), `data` kept for the next steps, and the step's prompt
    (`text`, HTML, which starts with the function's title in bold: screens.head) with ✖️ Отмена under its own
    buttons (`markup`), in the screen's place: ✖️ brings the screen back there, none is left above. False: not
    started."""
    if pool is not None:
        if not await ensure_workers(callback, pool):
            return False
    else:
        await callback.answer()
    await state.clear()
    await state.set_state(step)
    if data:
        await state.update_data(**data)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=cancel_kb(step, markup))
    return True


def chunked(header: str, lines: list[str], sep: str = "\n\n") -> list[str]:
    """header + cards (blank line between, or `sep`) packed into message-sized texts."""
    chunks, current = [], header
    for line in lines:
        if len(current) + len(line) + len(sep) > MAX_MESSAGE:
            chunks.append(current)
            current = ""
        current += (sep if current else "") + line
    chunks.append(current)
    return chunks


async def send_chunked(message, header: str, lines: list[str], sep: str = "\n\n", reply_markup=None):
    """Send header + cards (blank line between, or `sep`) in message-sized chunks; `reply_markup` under the last."""
    chunks = chunked(header, lines, sep)
    for index, chunk in enumerate(chunks, 1):
        await message.answer(chunk, parse_mode="HTML", reply_markup=reply_markup if index == len(chunks) else None)


def fit_lines(lines: list[str], limit: int = MAX_MESSAGE, more: int = 0) -> str:
    """`lines` (HTML) joined, whole ones within `limit` characters — a cut one could split a tag or an &entity; —,
    then "…и ещё N" for the ones left out (`more`: left out before)."""
    kept, size = [], len("\n…и ещё 99999")
    for line in lines:
        size += len(line) + 1
        if size > limit:
            break
        kept.append(line)
    if left := len(lines) - len(kept) + more:
        kept.append(f"…и ещё {left}")
    return "\n".join(kept)


async def menu_answer(message, text: str):
    """Send a closing message and return the operator to the main menu."""
    await message.answer(text, reply_markup=main_menu())


async def ask_again(message, text: str, **kwargs):
    """A step's question asked again (a wrong or unusable answer; the step stays): with its ✖️ Отмена, as its
    prompt had, so the way out is under the last message, not scrolled away (no step known: without it)."""
    step = STEP.get()
    await message.answer(text, reply_markup=cancel_kb(step) if step else None, **kwargs)


async def back_answer(message, text: str, screen: str, project: int = 0, **kwargs):
    """A flow's last word with ⬅️ to the screen it was started from (in its `project`): never a dead end."""
    await message.answer(text, reply_markup=back_kb(screen, project), **kwargs)


async def busy_step(message, manager, screen: str, again: str = "пришлите сообщение ещё раз") -> bool:
    """A form's last step while the project's job slot is busy: True after saying so; the step stays, so what was sent
    is not lost — it can be sent again (`again`) once that job is over. Under it the step's ✖️ Отмена (back to its
    screen), as a question asked again: a ⬅️ would read as the form left; without a step known (a button's), ⬅️ to
    `screen`."""
    if not manager.active:
        return False
    text = f"{busy(manager.label)}\nКогда она закончится, {again}."
    if STEP.get() is not None:
        await ask_again(message, text)
    else:
        await back_answer(message, text, screen, manager.project_id)
    return True


async def busy_tap(callback, manager) -> bool:
    """A form's last button while the project's job slot is busy: True after saying so in a pop-up over it; the
    step and its buttons stay, to be tapped again once that job is over."""
    if not manager.active:
        return False
    await callback.answer(f"{busy(manager.label)}\nКогда она закончится, нажмите ещё раз.", show_alert=True)
    return True


async def leave_form(message, state):
    """A main-menu button or /start: out of any form; a sign-in by phone waiting for its code is
    closed now, as /cancel does, not after its timeout; a run awaiting its ▶️ let go (drop_go)."""
    await logins.close(message.chat.id)
    drop_go(message.chat.id)
    await state.clear()


# A mass run's last step (📨 Рассылка, 🔁 Дожим, 📇 В контакты): its summary — whom, how many, what — with ▶️ Запустить,
# so it is seen whole before the workers write. The chat's run awaiting it: (start, drop) — its content (a
# RichContent) can't sit in the FSM data; replaced by its next, let go when its form is left (leave_form); one left
# behind otherwise waits till the bot restarts (capture.py clears tmp/broadcast then).
GO = "▶️ Запустить"
_awaiting_go: dict[int, tuple] = {}


async def ask_go(message, state, step, summary: str, start, drop=None, edit: bool = False):
    """The run's `summary` (HTML) with ▶️ Запустить and ✖️ Отмена, the chat at `step` till one is tapped; `start()`
    (async): the run, on ▶️ (bot/routers/mailing.run_go); `drop()`: what it holds let go if it never starts. `edit`: in
    the message's place (a button's), else a new one."""
    drop_go(message.chat.id)
    _awaiting_go[message.chat.id] = (start, drop)
    await state.set_state(step)
    name = getattr(step, "state", step).replace(":", ".")
    await send(message, edit)(
        summary, parse_mode="HTML", reply_markup=cancel_kb(step, choice_kb("run_go", [(GO, name)])))


def take_go(chat: int):
    """The chat's run awaiting ▶️, taken (its `start`); None if there is none (the bot restarted since)."""
    start, _ = _awaiting_go.pop(chat, (None, None))
    return start


def drop_go(chat: int):
    """The chat's run awaiting ▶️, let go: what it holds cleaned up."""
    _, drop = _awaiting_go.pop(chat, (None, None))
    if drop is not None:
        drop()


# the confirmation of an irreversible step: an old message's «Да» must not run it days later
CONFIRM_TTL = datetime.timedelta(minutes=10)


def confirm_stale(button: str) -> str:
    """The pop-up over a confirmation left too long (confirm_expired): what to tap again, one wording everywhere."""
    return f"Подтверждение устарело — нажмите «{button}» заново."


async def confirm_late(callback, button: str) -> bool:
    """The confirmation tapped is too old (confirm_expired): said in a pop-up (confirm_stale) — the caller does
    nothing more."""
    if not confirm_expired(callback.message):
        return False
    await callback.answer(confirm_stale(button), show_alert=True)
    return True


def confirm_expired(message, ttl: datetime.timedelta = CONFIRM_TTL, sent: bool = False) -> bool:
    """A confirmation older than `ttl` (inaccessible: too old for the bot to read, its date 0): by its last edit,
    so one asked in a screen's place (an edit of it) is as old as the question, not as the screen
    (Telegram gives edit_date as a unix time, date as a datetime); `sent`: by when it was sent — an offer whose own
    buttons edit it must not be kept fresh by them."""
    if isinstance(message, InaccessibleMessage):
        return True
    asked = datetime.datetime.fromtimestamp(message.edit_date, datetime.timezone.utc) \
        if message.edit_date and not sent else message.date
    return datetime.datetime.now(datetime.timezone.utc) - asked > ttl


def any_message_of(callback: CallbackQuery) -> Message | InaccessibleMessage:
    """The message under the tapped button, an inaccessible one (too old for the bot to read) too: its chat and id
    are still there. None only for a button of an inline-mode message, which the bot doesn't send."""
    if callback.message is None:
        raise RuntimeError("the tapped button has no message")
    return callback.message


def message_of(callback: CallbackQuery) -> Message:
    """The message under the tapped button, to edit or answer: an inaccessible one can't be edited anyway — the error
    handler reports it."""
    message = any_message_of(callback)
    if isinstance(message, InaccessibleMessage):
        raise RuntimeError("the message of the tapped button is inaccessible")
    return message


MAX_RECIPIENTS_FILE_SIZE = 5 * 1024 * 1024  # a recipients list is text: the mailing's, a project's list
DOWNLOAD_TIMEOUT = 300  # seconds: the Bot API fetches a big file from Telegram first, often past its usual 60


async def download(message, document) -> bytes | None:
    """A file the user sent; None after asking for it again if Telegram didn't give it (a timeout, a file too
    big for the Bot API): the step stays."""
    try:
        file = await message.bot.get_file(document.file_id, request_timeout=DOWNLOAD_TIMEOUT)
        return (await message.bot.download_file(file.file_path, timeout=DOWNLOAD_TIMEOUT)).read()
    except (TelegramAPIError, ClientError, asyncio.TimeoutError, OSError) as err:
        await ask_again(message, f"⚠️ Не удалось получить файл {document.file_name or ''} от Telegram ({err}). "
                                 "Пришлите его ещё раз:")
        return None


async def read_text_document(message, max_size: int) -> str | None:
    """Text of a .txt the user sent; report and return None if it's too big or Telegram didn't give it."""
    if (message.document.file_size or 0) > max_size:
        await ask_again(message, "Файл слишком большой. Пришлите .txt поменьше:")
        return None
    data = await download(message, message.document)
    return None if data is None else data.decode("utf-8-sig", "replace")


async def sent_lines(message, max_size: int, none: str = "ни одной строки") -> list[str] | None:
    """The non-empty lines of a .txt the user sent; None after a reply (too big, not given, or `none` of them in it)."""
    text = await read_text_document(message, max_size)
    if text is None:
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        await ask_again(message, f"В файле нет {none}. Пришлите ещё раз:")
        return None
    return lines


async def list_text(message) -> str | None:
    """A list sent as text or as a .txt (➕ Добавить людей, 🚫 Стоп-лист's ➕); None after asking again for anything
    else."""
    if message.document is None:
        return await require_text(message)
    if not (message.document.file_name or "").lower().endswith(".txt"):
        await ask_again(message, "Нужен .txt файл или список текстом. Пришлите ещё раз:")
        return None
    return await read_text_document(message, MAX_RECIPIENTS_FILE_SIZE)


async def left_flow(callback, state, step) -> bool:
    """A stale button: the chat is no longer at `step` (the State its keyboard was shown at) but in
    another flow, or none. Says so over the message (stale_tap); the caller then changes nothing."""
    if await state.get_state() == step.state:
        return False
    await stale_tap(callback)
    return True


async def stale_tap(callback):
    """A button of a message left behind: said in a pop-up over it, as by the last router (stale.py), no
    message piled up under it."""
    await callback.answer(STALE_BUTTON, show_alert=True)


async def require_post_link(message) -> str | None:
    """A post's link of a text step (t.me/name/123, t.me/c/…/123); re-prompt and return None if it is
    none, so the step stays instead of every worker failing on it."""
    link = await require_text(message)
    if link is not None and not BaseFunction.is_message_link(link):
        await ask_again(message, f"{POST_LINK_HINT} Пришлите ещё раз:")
        return None
    return link


async def require_channel_post(message) -> str | None:
    """A channel post's link (require_post_link), not a comment's — 📺's post, forwarded as it is, its channel the
    worker's channel's model (a comment's would be its discussion group's) —; None after asking again."""
    link = await require_post_link(message)
    if link is not None and BaseFunction.comment_id(link) is not None:
        await ask_again(message, "Нужна ссылка на сам пост канала, а не на комментарий к нему. Пришлите ещё раз:")
        return None
    return link


async def typed_channels(message) -> list[str] | None:
    """The typed channels or groups; None after asking for them again (no text, none, or one that can't be a
    chat)."""
    raw = await require_text(message)
    if raw is None:
        return None
    channels = parse_channels(raw)
    if not channels:
        await ask_again(message, "Не вижу ни одного канала или группы. Пришлите ещё раз:")
        return None
    if bad := bad_channels(channels):
        await ask_again(message, f"{bad_channels_text(bad)} Пришлите список ещё раз:")
        return None
    return channels


async def delete_quietly(message):
    """Best effort: a password or a login code must not stay in the chat history."""
    try:
        await message.delete()
    except Exception:
        pass


async def require_text(message) -> str | None:
    """Text of a text-only FSM step, stripped; re-prompt and return None if the user
    sent a non-text message (sticker/photo/…), so the step isn't lost to AttributeError."""
    text = (message.text or "").strip()
    if not text:
        await ask_again(message, "Нужен текст. Пришлите ещё раз:")
        return None
    return text


async def typed_batch(message) -> tuple[str, float | None] | None:
    """🏷 партия typed (modules/batches.parse): (name, price); None after asking again (no text, a negative price or
    not in rubles) — the step stays."""
    text = await require_text(message)
    if text is None:
        return None
    if (parsed := batches.parse(text)) is None:
        await ask_again(message, batches.BAD_PRICE)
    return parsed


# a worker added while the project has no proxy list: not refused, but its risk said first (why: folded)
NO_PROXY_ASK = ("— ⚠️ в проекте нет прокси.\n\n" + fold(
                "Без прокси вход будет с IP сервера: первый вход с нового устройства Telegram проверяет строже всего, "
                "а все такие аккаунты окажутся на одном IP — риск бана выше. Прогрев, рассылки, дожим, ЛС, комментарии "
                "и другие рискованные задачи такие воркеры не получат, пока вы не загрузите прокси, — тогда бот сам "
                "пересадит их на прокси, лучше всего страны их номера."))


def no_proxy_kb(scope: str, project: int) -> InlineKeyboardMarkup:
    """Under NO_PROXY_ASK: 🌐 Прокси to upload them first, or ⚠️ on without (its ChoiceCB `scope`)."""
    return InlineKeyboardMarkup(inline_keyboard=[[nav_button("🌐 Загрузить прокси", PROXIES, project)],
                                                 *choice_kb(scope, [("⚠️ Добавить без прокси", "go")]).inline_keyboard])


def batch_label(name: str, price: float | None) -> str:
    """« · 🏷 name · 💸 price» of a typed batch: what was understood of it seen in the next step's head."""
    return f" · 🏷 {html.escape(name)} · 💸 {outreach.money(price) if price else 'без цены'}"
