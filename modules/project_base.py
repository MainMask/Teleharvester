"""📚 Вся база: a project's base as one, each person once — its scrapes' participants, its groups' members and its
own list (➕ Добавить людей), glued at the moment they are used, so a new scrape is in it at once and no copy of the
same people lies on disk. The mailing, 📇 В контакты, 🎯's count and 📦 Скачать базу take it."""
import csv
import os
from datetime import datetime, timedelta, timezone

from modules import parquet_db, profile_done, scraped_files

WHOLE = "whole"  # the mailing's and the contacts' choice of it, in place of a file's path
EXPORT_COLUMNS = ("user_id", "access_hash", "owner_id", "username", "name", "phone", "premium")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")  # what Excel takes a cell for a formula by
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"  # a base's Last Active, in UTC (scraper/members.py, scraper/analysis.py)


def sources(name: str) -> list[tuple[str, str]]:
    """(path, label) of the files the project's base is made of, newest first: the participants' bases, every one
    (not the newest a list shows: an older scrape's people must not drop out of it), then its list
    (scraped_files.project_files)."""
    return scraped_files.project_files(name, limit=None, kinds=("participants", "list"))


def _username(value) -> str | None:
    """A username as compared across the files (@Alice = alice); None for none, a phone or an id."""
    name = str(value or "").strip().lstrip("@").casefold()
    return name if name and not name.lstrip("+").isdigit() else None


def drop_inactive(rows: list, days: int, now: datetime | None = None) -> tuple[list, int]:
    """([limits] inactive_days) the rows without the base's people last online more than `days` ago — or with none
    known (their status hidden for longer than a month) —, and how many went. As of the base's scrape: an old base
    loses more. A list's line and a base with no Last Active column are kept; `days` 0: all kept."""
    if days <= 0:
        return rows, 0
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).strftime(TIME_FORMAT)
    kept = [row for row in rows if not isinstance(row, dict) or "last_active" not in row
            or (row["last_active"] or "") >= since]
    return kept, len(rows) - len(kept)


def merged(name: str, owners=frozenset(), only=None) -> list:
    """The project's people, each once: its bases' rows (dicts, as parquet_db.load gives them), then its list's
    lines no row is (strings, as the mailing reads a list). A person in several bases keeps the row whose access hash
    one of `owners` (the project's workers' ids) can use, else one with no owner, else the newest file's; with
    the username of another of their rows when it has none, so a worker the hash isn't for can still reach them,
    the latest last_active of their rows, and premium: True if any of them has it, False if one says no, none if no
    row knows. The rows the most recently active first (stable: the rest in their order).
    `only`: the rows' columns to read (parquet_db.load), all by default."""
    rows: dict[int, dict] = {}
    usernames: dict[int, str] = {}
    active: dict[int, str] = {}  # a person's latest Last Active over their rows
    premium: dict[int, bool] = {}  # Premium in any of their rows; False: a row says no, none yes
    lines = []
    for path, _ in sources(name):  # newest first: an older file's row replaces none of equal rank
        if path.endswith(".txt"):
            lines = scraped_files.read_list(path)
            continue
        try:
            found = parquet_db.load(path, only)
        except (OSError, ValueError):  # gone meanwhile, or no base (no user_id / access_hash): not the people's
            continue
        for row in found:
            user_id = row["user_id"]
            if user_id is None or row.get("access_hash") is None:
                continue
            if row.get("username"):
                usernames.setdefault(user_id, row["username"])
            if (at := row.get("last_active")) and at > active.get(user_id, ""):
                active[user_id] = at
            if (flag := row.get("premium")) is not None:
                premium[user_id] = premium.get(user_id, False) or flag
            if user_id not in rows or _rank(row, owners) < _rank(rows[user_id], owners):
                rows[user_id] = row
    people = [{**row, "username": row.get("username") or usernames.get(user_id),
               **({"last_active": active[user_id]} if user_id in active else {}),
               **({"premium": premium[user_id]} if user_id in premium else {})} for user_id, row in rows.items()]
    # the most recently active first (the mailing writes to them before the rest, a limit takes them), the ones of no
    # known date after them in their files' order
    people.sort(key=lambda row: row.get("last_active") or "", reverse=True)
    known = {_username(row["username"]) for row in people} - {None}
    return people + [line for line in lines if _username(line) is None or _username(line) not in known]


def worker_ids(storage) -> set[int]:
    """The ids of the project's workers (`storage`: its sessions), merged's `owners`."""
    keys = (profile_done.worker_key(storage, path) for path in storage.jsessions_paths)
    return {int(key) for key in keys if key}


def _rank(row: dict, owners) -> int:
    """0: a row a worker of the project can use; 1: one of no known owner; 2: another account's."""
    owner = row.get("owner_id")
    return 0 if owner in owners else 1 if owner is None else 2


_COUNTED = ("user_id", "access_hash", "owner_id", "username", "premium")  # what merged decides by, and Premium
_counts: dict = {}  # name -> (its files as they were, (people, with an id, Premium)): the card counts at every opening


def people(name: str, with_id: bool = False) -> int:
    """How many people the project's base has, each once (merged's count); `with_id`: only those with an id (the
    contacts': no line of its list). Read again only once its files change."""
    return _count(name)[with_id]


def premium_people(name: str) -> int:
    """How many of the project's base's people have Telegram Premium (people's count, its cache)."""
    return _count(name)[2]


def _count(name: str) -> tuple[int, int, int]:
    """(people, with an id, Premium) of the project's base; read again only once its files change."""
    files = []
    for path, _ in sources(name):
        try:
            stat = os.stat(path)
        except OSError:  # gone meanwhile: merged leaves it out too
            continue
        files.append((path, stat.st_mtime_ns, stat.st_size))
    cached = _counts.get(name)
    if cached is None or cached[0] != files:
        found = merged(name, only=_COUNTED)
        cached = _counts[name] = (files, (len(found), sum(1 for person in found if isinstance(person, dict)),
                                          sum(1 for person in found if isinstance(person, dict)
                                              and person.get("premium") is True)))
    return cached[1]


def export(name: str, path: str) -> int:
    """The project's base, each person once, written to `path` as a CSV (Excel opens it: utf-8 with a BOM; a name
    Excel would run as a formula gets a leading «'»); a list's line has its username or its phone only. Returns how
    many people."""
    found = merged(name)
    with open(path, "w", encoding="utf-8-sig", newline="") as fileobj:
        writer = csv.DictWriter(fileobj, EXPORT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for person in found:
            if isinstance(person, dict):
                row = {column: "" if person.get(column) is None else person[column] for column in EXPORT_COLUMNS}
                # a name is anyone's own, typed in Telegram: «=HYPERLINK(…)» must open as text, not run (CSV injection)
                if str(row["name"]).startswith(FORMULA_START):
                    row["name"] = f"'{row['name']}"
                writer.writerow(row)
            elif _username(person):
                writer.writerow({"username": person})
            else:
                writer.writerow({"phone": person})
    return len(found)
