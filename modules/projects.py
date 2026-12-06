"""Projects: named sets of scrape sources, kept in stats/projects.json and used by the bot
and the session scripts. A project's name is the name its scrapes run under, so its files are the
<name>_posts / _reactors / _participants ones in the bases folder (scraped_files.project_files)
and an interrupted scrape of it is continued by that name (scraper.scrape.pending_resume).

All the work is a project's: its workers, proxies, mailing stats and contacts ledger live in its own
folder, projects/<id>/ (home), named by its id so a rename moves none of them. An account is in one
project only; one in none is free (FREE_DIR) and works nowhere until moved into one (move_account)."""
import os
import re
import shutil
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from datetime import date, datetime, timedelta, timezone

from modules import atomic_file, json_file, outreach, restricted_workers, scraped_files, stop_list
from modules.registry import ADD_CHANNELS, emojis, menu_path, title
from modules.storages.sessions_storage import SessionsStorage
from scraper.datafiles import read_attrs
from scraper.channels import TME_PREFIX, ChatInfo
from scraper.scrape import checkpoint_dir, pending_resume
from modules.types.account import full_name

PATH = os.path.join("stats", "projects.json")
PROJECTS_DIR = "projects"  # projects/<id>/: a project's own folder (home)
FREE_DIR = "sessions"  # accounts in no project (the workers from before projects had their own)
NO_FREE = f"Свободных аккаунтов нет — все уже в проектах (свободные — файлы .jsession в {FREE_DIR}/)."
MAILING_STATS = "pm_mailing.json"  # the mailing's ledger, in a project's folder (functions/pmmailing.py)
MAX_NAME = 40  # a project's name is a button label and a file name prefix
DEFAULT_ICON = "📁"  # before a project's name, unless it has its own (🛠 Управление → 🎨 Значок)
# what the bot marks a project's line with: ⚠️ a risky screen (screens.title_line), ⏸ an interrupted scrape
# (project_card.label) — as an icon, it would read as one of them
MARKERS = {"⚠": "так бот помечает рискованные экраны", "⏸": "так бот помечает незавершённый парсинг"}
TOPUP_OVERLAP = timedelta(days=7)  # a top-up re-reads its last week: late comments and reactions under it


@dataclass
class Project:
    name: str
    # as typed: @name / t.me link / invite / numeric id (see parse_channels); none for a project whose
    # base comes from groups' members or a list only — its scrape waits for channels
    channels: list[str]
    # a chat (as typed) -> {"title", "id", "username"} as the last check on an account named it
    # (remember): its channels, and every other chat checked in its work (a list corrected for one
    # scrape, the groups of 👥, a verify's channel), so each is shown by name; one never checked is not here
    chats: dict[str, dict] = field(default_factory=dict)
    id: int = 0  # its folder's name (home): never changes, a rename keeps it
    icon: str = DEFAULT_ICON  # before its name everywhere: in the list, the screens' titles, the notifications

    def chat(self, raw: str) -> ChatInfo:
        """The chat as last checked (no problem kept: it is the checking account's), else as typed."""
        known = self.chats.get(raw, {})
        return ChatInfo(raw, known.get("title"), None, known.get("id"), known.get("username"))


def load() -> list[Project]:
    """The projects; none without the file (an install without projects works as before).
    ValueError, with the reason, if the file can't be read: it is never overwritten then."""
    try:
        data = json_file.load(PATH, [])
        return [Project(name=item["name"], channels=list(item["channels"]), chats=dict(item.get("chats", {})),
                        id=item.get("id", 0), icon=item.get("icon", DEFAULT_ICON)) for item in data]
    except (OSError, ValueError, TypeError, KeyError) as err:
        raise ValueError(f"{PATH} не читается ({type(err).__name__}: {err}) — исправьте или удалите его; "
                         f"предыдущая версия: {PATH}.bak") from err


def _save(projects: list[Project]):
    """The previous file is copied to .bak first: every write can be undone once."""
    if os.path.exists(PATH):
        shutil.copy2(PATH, PATH + ".bak")
    json_file.save(PATH, [asdict(project) for project in projects])


def name_problem(name: str, projects: list[Project]) -> str | None:
    """Why `name` can't be a new project's name, or None: a scrape's name (it is one) that fits a
    button and isn't another project's."""
    if problem := scraped_files.name_problem(name):
        return problem
    if len(name) > MAX_NAME:
        return f"имя длиннее {MAX_NAME} символов"
    if any(project.name.casefold() == name.casefold() for project in projects):
        return "проект с таким именем уже есть"
    return None


def add(name: str, channels: list[str]) -> Project:
    """A new project, with no channels too; ValueError with the reason on a bad name."""
    projects = load()
    name = name.strip()
    if problem := name_problem(name, projects):
        raise ValueError(problem)
    # past every folder too: a deleted project's stays (remove), with its proxies and mailing stats
    folders = [int(path.name) for path in Path(PROJECTS_DIR).glob("*") if path.name.isdigit()]
    project = Project(name, list(channels), id=max([*(project.id for project in projects), *folders], default=0) + 1)
    _save([*projects, project])
    return project


def set_channels(name: str, channels: list[str]) -> Project:
    """Replace the project's channels (none: no scrape until it has some); ValueError if it is gone."""
    projects = load()
    project = _existing(projects, name)
    project.channels = list(channels)  # the names checked stay: a channel dropped and added back is named
    _save(projects)
    return project


def icon_problem(text: str) -> str | None:
    """Why `text` can't be a project's icon, or None: one emoji — with its skin tone, a flag, a family (joined by
    ZWJ) are one —, not one the bot's sections start with (registry.emojis), so a project is not taken for one
    (but 📁, the projects' own: DEFAULT_ICON), nor one of the bot's MARKERS."""
    bare = text.strip().replace("\ufe0f", "")
    if not bare or any(unicodedata.category(char) not in ("So", "Sk", "Mn", "Cf") for char in bare):
        return "нужно одно эмодзи"
    bases = [char for index, char in enumerate(bare)
             if unicodedata.category(char) == "So" and (index == 0 or bare[index - 1] != "\u200d")]
    letters = sum(0x1F1E6 <= ord(char) <= 0x1F1FF for char in bases)  # a flag: two of them
    if letters % 2 or len(bases) - letters // 2 != 1:  # a lone flag letter is half a flag
        return "нужно одно эмодзи"
    if bare in emojis() - {DEFAULT_ICON}:
        return f"{text.strip()} — эмодзи раздела бота, проект с ним перепутается"
    if bare in MARKERS:
        return f"{text.strip()} — {MARKERS[bare]}"
    return None


def set_icon(name: str, icon: str) -> Project:
    """The project's icon (icon_problem's checked first); ValueError if the project is gone."""
    projects = load()
    project = _existing(projects, name)
    project.icon = icon.strip()
    _save(projects)
    return project


def remember(name: str, infos) -> None:
    """Keep what a check on an account (scraper.channels.lookup_on) found out about the chats of the
    project's work — title, id, @username —, so its card and its flows' messages show them by name
    (chat_list); one not named, or no such project: nothing kept. Written only if it changed."""
    try:
        projects = load()
    except ValueError:  # an unreadable file: never overwritten
        return
    project = _named(projects, name)
    if project is None:
        return
    found = {info.raw: {"title": info.title, "id": info.chat_id, "username": info.username}
             for info in infos if info.title}
    if all(project.chats.get(raw) == known for raw, known in found.items()):
        return
    project.chats.update(found)
    # not _save: names a check found are a cache, and .bak must stay the undo of the operator's last change
    json_file.save(PATH, [asdict(project) for project in projects])


def rename_problem(old: str, new: str, projects: list[Project]) -> str | None:
    """Why the project `old` can't be renamed to `new`, or None (a case change is fine)."""
    if new == old:
        return "имя не изменилось"
    return name_problem(new, [project for project in projects if project.name != old])


def rename(old: str, new: str) -> tuple[Project, int]:
    """Rename the project and everything of it on disk (scraped_files.project_entries), its
    unfinished scrape's checkpoint included: (the project, how many files and folders moved).
    ValueError with the reason — a bad name, a bot scrape of it under way, a name taken on disk —
    and then nothing is changed; a move that fails midway is undone."""
    projects = load()
    project = _existing(projects, old)
    new = new.strip()
    if problem := rename_problem(old, new, projects):
        raise ValueError(problem)
    if home(project) in scraped_files.scrape_markers():  # the bot's scrape (running, or continued
        # after its restart) writes the old name's files
        raise ValueError("по проекту идёт парсинг бота (или бот продолжит его после перезапуска) — "
                         "переименуйте, когда он закончится")
    moves = [(path, path.with_name(new + path.name[len(old):])) for path in scraped_files.project_entries(old)]
    # a case-only rename on a case-insensitive disk (macOS) finds the file itself under the new name
    if taken := [target.name for source, target in moves if target.exists() and not target.samefile(source)]:
        raise ValueError(f"на диске уже есть {', '.join(taken[:3])}{'…' if len(taken) > 3 else ''} — "
                         "выберите другое имя")
    done = []
    try:
        for source, target in moves:
            os.replace(source, target)
            done.append((source, target))
        _rename_checkpoint(old, new)
    except OSError as err:
        for source, target in reversed(done):
            os.replace(target, source)
        raise ValueError(f"файлы не переименованы ({err}) — всё возвращено как было") from err
    project.name = new
    _save(projects)
    return project, len(moves)


def _rename_checkpoint(old: str, new: str):
    """The unfinished scrape's resume.json: its name, and a top-up's previous posts file (extend)."""
    resume = checkpoint_dir(scraped_files.BASES_DIR, new) / "resume.json"
    try:
        meta = json_file.load(str(resume), None)
    except ValueError:  # a broken checkpoint: pending_resume ignores it too
        return
    if meta is None:
        return
    meta["name"] = new
    extend = Path(meta.get("extend") or "")
    if extend.name.startswith(f"{old}_"):
        meta["extend"] = str(extend.with_name(new + extend.name[len(old):]))
    json_file.save(str(resume), meta)


def remove(name: str):
    """Drop the project; its scraped files and its folder stay where they are. ValueError while it has
    workers: an account in no project must be one moved out of it on purpose (move_account)."""
    projects = load()
    project = _named(projects, name)
    if project is not None and (count := len(account_files(sessions_dir(project)))):
        raise ValueError(f"у проекта аккаунтов: {count} — сначала перенесите их в другой проект или в свободные")
    kept = [project for project in projects if project.name != name]
    if len(kept) != len(projects):
        _save(kept)


def importable(limit: int = 30) -> list[tuple[str, list[str]]]:
    """(name, channels) of the finished scrapes a project can be made from, newest first, none a
    project already has: the name of their files (a members base's too) and the channels the newest
    posts file was scraped from (kept in the file, see verify_presets) — none without one.
    Reads the files: off the bot's event loop."""
    projects = load()
    found = []
    for name in scraped_files.scrape_names(limit):
        if name_problem(name, projects):
            continue
        posts = scraped_files.project_files(name, kinds=("posts",))
        found.append((name, list(scraped_files.verify_presets(posts[0][0])[0]) if posts else []))
    return found


# a list's line as the mailing takes it: a username (@name, or a t.me/name link) or a phone number
_USERNAME = re.compile(rf"(?:@|{TME_PREFIX}/)?([A-Za-z][A-Za-z0-9_]{{3,31}})")
_PHONE = re.compile(r"\+?\d{7,15}")


def as_username(line: str) -> str | None:
    """The line as "@username" (@name, name, a t.me/name link); None if it is no username."""
    found = _USERNAME.fullmatch(line.strip())
    return f"@{found[1]}" if found else None


def recipient(line: str) -> str | None:
    """The line as "@username" or "+digits" (the mailing resolves a number as a contact); None if it is neither."""
    line = line.strip()
    if username := as_username(line):
        return username
    phone = re.sub(r"[\s()\-]", "", line)
    return "+" + phone.lstrip("+") if _PHONE.fullmatch(phone) else None


def add_to_list(name: str, lines: list[str]) -> tuple[int, int, int]:
    """Add a pasted list's or a .txt's lines to the project's list (scraped_files.list_path), its base for
    the mailing: (added, in it now, skipped — neither a username nor a number). One already in it, in
    any case, is not added again; the list is never replaced, as a group's members are added to its base."""
    path = scraped_files.list_path(name)
    current = scraped_files.read_list(path)
    known = {recipient.casefold() for recipient in current}
    added, skipped = [], 0
    for line in filter(str.strip, lines):  # a blank line is no recipient, nor a bad one
        person = recipient(line)
        if person is None:
            skipped += 1
        elif person.casefold() not in known:
            known.add(person.casefold())
            added.append(person)
    if added:  # whole or not at all: a mailing may read it meanwhile
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_file.write(path, "".join(f"{recipient}\n" for recipient in current + added))
    return len(added), len(current) + len(added), skipped


FIRST_COLLECT = f"сначала «{title('scrape')}» или «{title('members')}»"
FIRST_BASE = f"сначала «{title('scrape')}», «{title('members')}» или «{title('upload')}»"
NOTHING_TO_TOPUP = "Дособирать не к чему: у проекта нет готового файла постов."
# a scrape needs them: said on 📥 Сбор (the bot's pop-up), where its button is
NO_CHANNELS_TEXT = f"У проекта нет каналов — добавьте их: «{ADD_CHANNELS}»."


# the card's buttons that need the project's data (missing): the bot's card checks them first
MISSING_CHECKED = ("scrape", "topup", "addcontacts", "pmmailing", "followup", "exportbase", "verify", "analysis",
                   "delete")
NO_SENDS = f"Дожимать пока некого: сначала «{title('pmmailing')}» — дожим пишет тем, кто на неё не ответил."


def missing(project: Project, what: str) -> str | None:
    """Why the card's `what` (MISSING_CHECKED, registry keys) can't run on the project yet — what to collect
    first —, or None. The card shows them all, with data or not; reads the files' names and footers, so off
    the bot's event loop."""
    if what == "scrape":
        if project.channels or unfinished(project.name) is not None:
            return None
        return NO_CHANNELS_TEXT
    if what == "delete" and (count := len(account_files(sessions_dir(project)))):  # remove's refusal, said first
        return f"Проект с аккаунтами не удалить: их {count} — сначала перенесите их: {menu_path('move')}."
    if what == "followup":  # whom the mailing wrote to: its outreach log (modules/outreach.py)
        return None if os.path.exists(os.path.join(home(project), outreach.SENDS_NAME)) else NO_SENDS
    kinds = {label.partition(" ")[0] for _, label in scraped_files.project_files(
        project.name, kinds=("posts", "participants", "list"))}
    if what == "addcontacts" and "participants" not in kinds:
        return (f"У проекта ещё нет базы участников — {FIRST_COLLECT}. Загруженный список для контактов не "
                "подходит: в нём нет ID.")
    if what in ("pmmailing", "exportbase") and not kinds & {"participants", "list"}:
        return f"У проекта ещё нет базы — {FIRST_BASE}."
    if what in ("verify", "analysis") and "posts" not in kinds:
        return f"У проекта ещё нет файла постов — сначала «{title('scrape')}»."
    if what == "topup" and topup(project) is None:  # its posts file gone since 📥 Сбор was shown
        return NOTHING_TO_TOPUP
    return None


# what a project's card clears: the bases that are only ever added to (a group's members, the uploaded
# list); a scrape's own participants base is rebuilt from its posts, never cleared
CLEARABLE = {"members": scraped_files.members_base, "list": scraped_files.list_path}


def clear(name: str, what: str) -> Path:
    """Move the project's group members' base (`what` "members") or its list ("list") to
    <name>_previous/, where it can be taken back from (a top-up empties that folder: scraper.scrape's
    _keep_previous); one moved there before under the same name is replaced. Returns its new path;
    ValueError if there is nothing to clear."""
    path = CLEARABLE[what](name)
    if not path.exists():
        raise ValueError("очищать нечего — файла уже нет")
    keep = Path(scraped_files.BASES_DIR) / f"{name}_previous"
    keep.mkdir(exist_ok=True)
    return path.replace(keep / path.name)


@dataclass
class Topup:
    posts: str            # the previous run's posts file: the top-up merges into its files
    channels: list[str]   # as that scrape was given them
    keyword: str
    date_min: date
    date_max: date


def topup(project: Project) -> Topup | None:
    """The project's top-up (ScrapeParams.extend): the newest scrape's posts file's (not 🧩's: scraped_files.
    scrape_posts) channels and keyword, from TOPUP_OVERLAP before the end of its scrape window to today. None
    without a finished scrape that stored its window and channels (an older or a combined-by-hand file)."""
    posts = next((path for path, _ in scraped_files.scrape_posts(project.name)), None)  # not 🧩's file
    if posts is None:
        return None
    try:
        attrs = read_attrs(posts)
    except Exception:  # unreadable / half-written: nothing to top up
        return None
    window, channels = attrs.get("scrape_window"), attrs.get("channels")
    if not window or not channels:
        return None
    end = date.fromisoformat(window["date_max"])
    today = datetime.now(timezone.utc).date()  # the scrape's dates are UTC
    return Topup(posts, list(channels), attrs.get("keyword", ""), end - TOPUP_OVERLAP, max(today, end))


def unfinished(name: str) -> dict | None:
    """The project's interrupted scrape (its checkpoint's resume.json), or None."""
    return pending_resume(scraped_files.BASES_DIR, name)


def _named(projects: list[Project], name: str | None) -> Project | None:
    return next((project for project in projects if project.name == name), None)


def _existing(projects: list[Project], name: str) -> Project:
    """The project named so; ValueError if it is gone."""
    if (project := _named(projects, name)) is None:
        raise ValueError(f"проекта «{name}» уже нет")
    return project


def find(name: str | None) -> Project | None:
    """The project of that name; None without one, or with an unreadable file (load says why where it matters)."""
    try:
        return _named(load(), name)
    except ValueError:
        return None


def home(project: Project) -> str:
    """The project's own folder: its workers (sessions/), proxies.txt, pm_mailing.json, contacts.json."""
    return os.path.join(PROJECTS_DIR, str(project.id))


def sessions_dir(project: Project) -> str:
    """Where the project's workers' session files are (a dead one goes to its inactive/, as before)."""
    return os.path.join(home(project), "sessions")


def storage(project: Project, api_id, api_hash) -> SessionsStorage:
    """The project's workers, its folder as their home (their mailing stats, ledger, proxies)."""
    return SessionsStorage(sessions_dir(project), api_id, api_hash, home=home(project))


def proxies_path(project_home: str) -> str:
    """The project's proxy list: its new accounts take theirs from it, 🌐 Прокси deals it out to its workers."""
    return os.path.join(project_home, "proxies.txt")


def restricted_proxies_path(project_home: str) -> str:
    """The project's proxies for its permanently restricted workers (see SessionsStorage.rehome_restricted):
    off the pool, so their places go to new accounts. None set: they keep their pool proxies."""
    return os.path.join(project_home, "proxies_restricted.txt")


def account_files(directory: str) -> list[str]:
    """The session files right in `directory` (not in its inactive/), by name."""
    if not os.path.isdir(directory):
        return []
    return [os.path.join(directory, name) for name in sorted(os.listdir(directory))
            if name.endswith((".session", ".jsession"))]


def free_accounts() -> list[str]:
    """The .jsession files of the accounts in no project (FREE_DIR), by name."""
    return [path for path in account_files(FREE_DIR) if path.endswith(".jsession")]


def _worker_dirs() -> list[str]:
    """Every folder a worker's session file can be in: the free ones', then each project's."""
    return [FREE_DIR, *sorted(str(path) for path in Path(PROJECTS_DIR).glob("*/sessions"))]


# {path: ((mtime, size), read_account's)}: a file parsed again only once it changed — an import or a move checks
# every worker's file for its account, once per account
_READ: dict[str, tuple[tuple[int, int, int], dict | None]] = {}


def read_account(path: str) -> dict | None:
    """A .jsession's "account" part (read offline), with the seller's "registered_at" and Telegram's
    "registration_month" (kept beside it: modules/types/account_settings.py); None for a broken file or a .session
    (no metadata)."""
    if not path.endswith(".jsession") or (stamp := json_file.stamp(path)) is None:
        return None
    cached = _READ.get(path)
    if cached is None or cached[0] != stamp:
        cached = _READ[path] = (stamp, _parse_account(path))
    return None if cached[1] is None else dict(cached[1])  # a copy: the caller's to change


def _parse_account(path: str) -> dict | None:
    try:
        data = json_file.load(path, {})
        return {**data["account"], "registered_at": data.get("registered_at"),
                "registration_month": data.get("registration_month")}
    except (OSError, ValueError, KeyError, TypeError):  # a broken file is skipped by SessionsStorage too
        return None


def find_account(phone: str | None = None, user_id: int | None = None) -> str | None:
    """The session file of the worker with this phone (with or without the +) or user id, wherever it
    is — free or in any project —, read offline; None if there is none. An account is in one place only."""
    phones = {phone.lstrip("+"), "+" + phone.lstrip("+")} if phone else set()
    for directory in _worker_dirs():
        for path in account_files(directory):
            account = read_account(path)
            if account is not None and (account.get("phone_number") in phones
                                        or (user_id is not None and account.get("user_id") == user_id)):
                return path
    return None


def place(path: str) -> str:
    """Where a worker's session file is, for a message: «в проекте «X»» or «среди свободных (sessions/)»."""
    directory = os.path.dirname(os.path.normpath(path))
    if directory == os.path.normpath(FREE_DIR):
        return f"среди свободных ({FREE_DIR}/)"
    try:
        project = next((project for project in load() if os.path.normpath(sessions_dir(project)) == directory),
                       None)
    except ValueError:
        project = None
    return f"в проекте «{project.name}»" if project is not None else f"в {directory}/"


def taken(path: str) -> str:
    """Why an account can't be added here: it is a worker elsewhere, and how to bring it over."""
    if os.path.dirname(os.path.normpath(path)) == os.path.normpath(FREE_DIR):
        how = f"возьмите его: {menu_path('free')}"
    else:
        how = f"перенесите его оттуда: {menu_path('move')}"
    return f"уже воркер {place(path)} — {how}"


def account_label(path: str) -> str:
    """A worker's file in a list, read offline: @username, else the name, and the phone."""
    return label_of(path, read_account(path) or {})


def label_of(path: str, account: dict) -> str:
    """account_label's, of its file's "account" part already read (read_account's)."""
    name = (f"@{account['username']}" if account.get("username")
            else full_name(account.get("first_name"), account.get("last_name")))
    phone = account.get("phone_number")
    phone = f"+{phone.lstrip('+')}" if phone else os.path.basename(path)
    return f"{name} · {phone}" if name else phone


def move_account(path: str, target_dir: str) -> str:
    """Move a worker's session file to another project's sessions/ (or FREE_DIR), its restrictions
    (restricted_workers, keyed by the file's path) with it; returns its new path. ValueError, nothing
    moved, if a scrape on it is left to continue (its checkpoint names the old path), or the target
    has a file of that name or the same account in another file (it would not load: SessionsStorage skips a
    second one). The caller takes it out of its live pool first, and checks it is not busy."""
    if scraped_files.unfinished_scrape(path):
        raise ValueError("на аккаунте незавершённый парсинг — сначала завершите его")
    target = os.path.join(target_dir, os.path.basename(path))
    if os.path.exists(target):
        raise ValueError(f"там уже есть {os.path.basename(path)}")
    user_id = (read_account(path) or {}).get("user_id")
    if user_id is not None and (twin := next((other for other in account_files(target_dir)
                                              if (read_account(other) or {}).get("user_id") == user_id), None)):
        raise ValueError(f"этот аккаунт там уже есть: {os.path.basename(twin)}")
    os.makedirs(target_dir, exist_ok=True)
    os.replace(path, target)
    restricted_workers.rename(path, target)
    return target


def _homes() -> list[str]:
    """Every project's folder on disk — as the logs are, not projects.json: a deleted project's people were written
    to all the same."""
    return [os.path.join(PROJECTS_DIR, name) for name in os.listdir(PROJECTS_DIR)] if os.path.isdir(PROJECTS_DIR) \
        else []


def written_elsewhere(project_home: str, days: int, now: datetime | None = None) -> dict:
    """Whom another project's mailing or follow-up wrote to within the last `days` ([limits] cross_project_days; 0:
    none): {"<user_id>": {"username"}}, as stop_list.drop takes them — one person is written to by one project at a
    time, not by two in a row."""
    if days <= 0:
        return {}
    since = ((now or datetime.now()) - timedelta(days=days)).strftime(outreach.TIME_FORMAT)
    own = os.path.abspath(project_home)
    found = {}
    for other in _homes():
        if os.path.abspath(other) == own:
            continue
        for send in outreach.sends(other):
            if send["at"] >= since:
                found[str(send["user"])] = {"username": send.get("username")}
    return found


def refused_anywhere() -> dict:
    """Whom any project's worker has marked a refusal from («не интересно»: outreach.refused_pairs; one taken off ↩️
    not): {"<user_id>": {"username", "at": the latest refusal}}, as stop_list.drop takes them — no project writes to
    them again."""
    found: dict = {}
    for home in _homes():
        if not (refusals := outreach.refusals(home)):  # its sends' log read only for a refusal to name
            continue
        names = outreach.usernames(home)
        for pair, at in refusals.items():
            entry = found.setdefault(str(pair[1]), {"username": None, "at": at})
            entry["username"] = names.get(pair) or entry["username"]
            entry["at"] = max(entry["at"], at)
    return found


REFUSED = "refused"  # never_write's reason of one refused in a project: not on the stop list, counted with it


def never_write() -> dict:
    """Whom no mailing nor follow-up of any project writes to: the stop list and those refused in any project
    (refused_anywhere, reason REFUSED), one on both once — {"<user_id>": entry} (🚫 Стоп-лист's, its count)."""
    refused = {user: {**entry, "reason": REFUSED} for user, entry in refused_anywhere().items()}
    return {**refused, **stop_list.load()}


def unrefuse(user: int | str):
    """The person's refusals taken off in every project (outreach.log_refusal's mark off, as ↩️ Не отказ): mailings
    and follow-ups may write to them again."""
    for home in _homes():
        for worker, refused in outreach.refused_pairs(home):
            if str(refused) == str(user):
                outreach.log_refusal(home, worker, refused, on=False)


def mailed(project_home: str, before: str | None = None) -> int:
    """How many people the project's mailing wrote to (MAILING_STATS); `before`: of them, the ones last written to
    before that time ("%Y-%m-%d %H:%M:%S", as the ledger keeps it)."""
    stats = json_file.load(os.path.join(project_home, MAILING_STATS), {})
    return sum(1 for entry in stats.values()
               if entry.get("count") and (before is None or entry.get("last_date", "") < before))
