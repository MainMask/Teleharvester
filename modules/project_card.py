"""A project's card in the bot (HTML): its head, its channels as checked, its base and files."""
import html as html_text

from modules import contacts_ledger, inbox, project_base, scraped_files
from modules.projects import (
    FIRST_BASE, MAILING_STATS, NO_CHANNELS_TEXT, TOPUP_OVERLAP, Project, home, mailed, topup, unfinished,
)
from modules.registry import ACCOUNTS, ADD, ADD_CHANNELS, COLLECT, INBOX, title
from scraper.channels import chat_block, ChatInfo

# the card must stay within a Telegram message (4096): the channels' text and the files listed
MAX_CHANNELS_TEXT = 1500
MAX_CARD_FILES = 20
MAX_CARD_CHANNELS = 20
MAX_CARD_TEXT = 3800  # the bot's card as sent (escaped HTML): its channels fill what the rest leaves
UNKNOWN_CHAT = f"❔ название — при «{title('scrape')}»"  # a channel no check has named yet


def chat_list(project: Project | None, raws: list[str], problems: dict | None = None,
              limit: int = MAX_CARD_CHANNELS, budget: int | None = None, unknown_note: str | None = None) -> str:
    """The chats, numbered, one block each as the card lists its channels (scraper.channels.chat_block): the
    title, @username or link, 🆔 — as the project's checks named them (Project.chats) —, ⚠️ and why from
    `problems` ({raw: why}). At most `limit` of them, whole blocks within `budget` characters (a cut one
    could cut a tag), then "… и ещё N"."""
    blocks, size = [], 0
    for number, raw in enumerate(raws[:limit], 1):
        info = project.chat(raw) if project is not None else ChatInfo(raw, None, None)
        block = chat_block(number, info._replace(problem=(problems or {}).get(raw)), unknown_note)
        size += len(block) + 2
        if budget is not None and size > budget:
            break
        blocks.append(block)
    if len(blocks) < len(raws):
        blocks.append(f"… и ещё {len(raws) - len(blocks)}")
    return "\n\n".join(blocks)


def label(project: Project) -> str:
    """The project in a list (a bot button); ⏯ marks an interrupted scrape."""
    channels = f"каналов: {len(project.channels)}" if project.channels else "без каналов"
    return f"{project.icon} {project.name} · {channels}{' ⏯' if unfinished(project.name) else ''}"


def _head(project: Project, workers: int, warmup: str = "") -> list[str | None]:
    """The card's first lines: its name, its workers (`warmup`: their warmup, modules/warmup.summary), its
    base, who waits for an answer (if anyone), its channels."""
    return [f"{project.icon} <b>{html_text.escape(project.name)}</b>",  # as screens.title_line
            f"🤖 Воркеров: {workers}" + (f" · {warmup}" if warmup else "") if workers else
            f"🤖 Воркеров нет — добавьте их: «{ACCOUNTS}» → «{ADD}» (по номеру, из файлов или из свободных).",
            # escaped, as base_text has it: a ledger's error text may hold anything
            html_text.escape(base_line(project)),
            _waiting_line(project),
            f"📢 Каналы — {len(project.channels)}" if project.channels else
            f"📢 Каналов нет — для парсинга добавьте их: «{COLLECT}» → «{ADD_CHANNELS}»."]


def _waiting_line(project: Project) -> str | None:
    """How many wait for an answer in 📮 Входящие (modules/inbox.py); None if no one does, or its files can't be read
    (the card still opens: 📮 itself says what is wrong)."""
    try:
        waiting = len(inbox.queue(home(project)))
    except ValueError:
        return None
    return f"📮 Ждут ответа: {waiting} — в «{INBOX}»" if waiting else None


def _scrape_state(project: Project) -> str | None:
    """An interrupted scrape, or the top-up there is to make."""
    meta = unfinished(project.name)
    if meta is not None:
        return (f"⏯ Незавершённый парсинг: собрано постов {meta.get('t_index', 0)} — парсинг проекта предложит "
                f"продолжить.")
    plan = topup(project)
    if plan is None:
        return None
    text = (f"⏩ Дособор: с {plan.date_min:%d.%m.%Y} по {plan.date_max:%d.%m.%Y} — новое вольётся "
            f"в файлы проекта, последние {TOPUP_OVERLAP.days} дней прошлого парсинга перечитаются.")
    if plan.channels != project.channels:  # a top-up continues the previous scrape as it was
        text += (f"\nКаналы дособора — как в прошлом парсинге (новому каналу нужна вся история: «{title('scrape')}»):"
                 f"\n\n{chat_list(project, plan.channels, budget=MAX_CHANNELS_TEXT)}")
    return text


def _files(project: Project) -> list[tuple[str, str]]:
    """The scrape's files: the uploaded list is the base's only (base_text)."""
    return scraped_files.project_files(project.name, kinds=("posts", "reactors", "participants"))


def _base_files(project: Project) -> list[tuple[str, str]]:
    """The files the mailing takes: the participants' bases and the uploaded list."""
    return project_base.sources(project.name)


def _people_line(project: Project, files: list[tuple[str, str]]) -> str:
    """🎯 База's people, each once (📚 Вся база: project_base), or that there is no base yet."""
    if not files:
        return f"🎯 Базы пока нет — {FIRST_BASE}."
    line = f"🎯 База: людей {project_base.people(project.name)} (без повторов)"
    if premium := project_base.premium_people(project.name):  # the mailing writes to them first
        line += f", из них ⭐ Premium: {premium}"
    return line


def base_line(project: Project, files: list[tuple[str, str]] | None = None) -> str:
    """The base and its mailings in a line: the base's people (_people_line), whom the mailing wrote to, whom the
    workers added to contacts. Reads the files and the project's ledgers, so off the bot's event loop."""
    files = _base_files(project) if files is None else files
    people = _people_line(project, files)
    if not files:
        return people
    try:
        written = mailed(home(project))
    except ValueError as err:  # edited by hand: the card still opens, and says which
        return f"{people} · ⚠️ {MAILING_STATS} не читается ({err})"
    try:
        contacts = len(contacts_ledger.load(home(project)))
    except ValueError as err:
        return f"{people} · написали {written} · ⚠️ {contacts_ledger.NAME} не читается ({err})"
    return f"{people} · написали {written} · в контактах {contacts}"


def base_text(project: Project) -> str:
    """🎯 База's text: its people, then its files."""
    files = _base_files(project)
    return "\n\n".join([html_text.escape(_people_line(project, files)), *([_files_block(files)] if files else [])])


def mailing_text(project: Project) -> str:
    """📣 Рассылки' text: the base, whom the mailing wrote to, whom the workers added to contacts (base_line)."""
    return html_text.escape(base_line(project))


def _files_block(files: list[tuple[str, str]]) -> str:
    if not files:
        return "📂 Файлов парсинга пока нет."
    lines = [f"📂 Файлы в {html_text.escape(scraped_files.BASES_DIR)} — {len(files)}",
             *(f"• {html_text.escape(text)}" for _, text in files[:MAX_CARD_FILES])]
    if len(files) > MAX_CARD_FILES:
        lines.append(f"… и ещё {len(files) - MAX_CARD_FILES}")
    return "\n".join(lines)


def summary(project: Project, workers: int, warmup: str = "") -> str:
    """The bot's card: its head (`warmup`: the workers' warmup), the scrape's state, the files counted —
    📥 Сбор lists them and the channels (collect_text)."""
    files = len(_files(project))
    count = f"📂 Файлов парсинга: {files} — список в «{COLLECT}»" if files else "📂 Файлов парсинга пока нет."
    blocks = (*_head(project, workers, warmup), _scrape_state(project), count)
    return "\n\n".join(block for block in blocks if block)


def collect_text(project: Project, budget: int = MAX_CARD_TEXT) -> str:
    """📥 Сбор's text: the project's channels, then its files; the channels get what the files leave of `budget`."""
    files = _files_block(_files(project))
    room = budget - len(files) - len("\n\n… и ещё 9999")
    channels = chat_list(project, project.channels, budget=room, unknown_note=UNKNOWN_CHAT)
    return "\n\n".join([channels or f"📢 {NO_CHANNELS_TEXT}", files])
