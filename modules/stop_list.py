"""🚫 The stop list: people who asked not to be written to — no mailing nor follow-up of any project writes to them.

One for all the projects, in stats/stop_list.json:
{"<user_id>": {"username", "at", "reason": "auto" | "manual" | "closed"}}.
A person is put on it by the replies' check when what they wrote asks to stop (wants_out: "auto"), or by an admin's
🚫 Не писать under their forwarded reply ("manual"); ↩️ there takes them off. A list sent to 🚫 Стоп-лист's ➕ puts its
people on it by what it names them ("list", add_list): "@<username>" {"username"} or "+<digits>" {"phone"}, no id —
till that person answers a mailing: then by their id (adopt), as the others. A follow-up finding the chat with them gone
(deleted, or they blocked the worker) or a send told they blocked it puts them on it too ("closed").
"""
import os
import re
import threading
from datetime import datetime

from modules import json_file

PATH = os.path.join("stats", "stop_list.json")
AUTO, MANUAL, LIST, CLOSED = "auto", "manual", "list", "closed"
_lock = threading.Lock()  # one change at a time: the replies' check, the bot's buttons, a list sent in parts at once

# the stems people write when they want no more messages: a false alarm costs one person, ↩️ brings them back
_STOP = re.compile(
    # (?<!\w): a word's start — «мне пишите» holds «не пиш…» and asks the opposite
    r"(?<!\w)не\s*(?:надо\s*|нужно\s*)?пиш|отпиш|отстан|спам|(?<!\w)не\s*беспоко|"
    r"хватит\s*(?:мне\s*)?(?:писать|слать|спам)|"
    r"удалит[еь]\s*мен|пош[её]л\s*(?:на|в)\s|иди\s*на\s|нах[уе]|\bstop\b|unsubscribe|"
    r"don'?t\s+(?:text|write|message)",
    re.IGNORECASE,
)


def wants_out(text: str) -> bool:
    """What a person wrote asks not to be written to any more."""
    return bool(_STOP.search(text or ""))


def asked(entry: dict) -> bool:
    """The person is on the list by asking — themselves or by 🚫 —, not by a list sent to the bot (that says nothing of
    the worker), nor as a chat found closed (no one asked)."""
    return entry.get("reason") not in (LIST, CLOSED)


def load() -> dict:
    return json_file.load_or(PATH, {})  # a broken file: no one stopped rather than no mailing at all


def add(user: int, username: str | None, reason: str):
    with _lock:
        stopped = load()
        stopped[str(user)] = {"username": username, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                              "reason": reason}
        json_file.save(PATH, stopped)


def add_list(people: list[str]) -> tuple[int, int]:
    """Put a list's people on it, each "@username" or "+digits" (projects.recipient): (added, already on it — or twice
    in the list)."""
    at, added = datetime.now().strftime("%Y-%m-%d %H:%M:%S"), 0
    with _lock:
        stopped = load()
        names = {username_key(entry.get("username")) for entry in stopped.values()} - {None}
        phones = {entry.get("phone") for entry in stopped.values()} - {None}
        for person in people:
            if name := username_key(person):
                if name in names:
                    continue
                names.add(name)
                stopped[f"@{name}"] = {"username": person.lstrip("@"), "at": at, "reason": LIST}
            else:
                if person in phones:
                    continue
                phones.add(person)
                stopped[person] = {"username": None, "phone": person, "at": at, "reason": LIST}
            added += 1
        if added:
            json_file.save(PATH, stopped)
    return added, len(people) - added


def remove(user: int | str):
    with _lock:
        stopped = load()
        if stopped.pop(str(user), None) is not None:
            json_file.save(PATH, stopped)


def adopt(user: int, username: str | None, phone: str | None) -> bool:
    """A person who answered: whether they are on the stop list — by their id, or by their @username or number from a
    list (that entry then theirs by the id, its date and reason kept: the inbox and the replies' buttons know people
    by it)."""
    with _lock:
        stopped = load()
        if str(user) in stopped:
            return True
        name, number = username_key(username), _phone(phone)
        key = next((key for key in (name and f"@{name}", number) if key and key in stopped), None)
        if key is None:
            return False
        stopped[str(user)] = {**stopped.pop(key), "username": username}
        json_file.save(PATH, stopped)
        return True


def username_key(text) -> str | None:
    """A username as compared (@Alice = alice); None for none, an id or a phone."""
    name = str(text or "").strip().lstrip("@").casefold()
    return name if name and not name.lstrip("+").isdigit() else None


def _phone(text) -> str | None:
    """A phone number as compared ("+digits", projects.recipient's); None for none or a username."""
    digits = re.sub(r"[\s()\-]", "", str(text or "")).lstrip("+")
    return f"+{digits}" if digits.isdigit() else None


def drop(recipients: list, stopped: dict) -> tuple[list, int]:
    """(the recipients not on the stop list, how many were): a base row by its id, username or phone, a list's line by
    its @username or number."""
    names = {username_key(entry.get("username")) for entry in stopped.values()} - {None}
    phones = {entry.get("phone") for entry in stopped.values()} - {None}

    def out(recipient) -> bool:
        if isinstance(recipient, dict):
            return (str(recipient.get("user_id")) in stopped or username_key(recipient.get("username")) in names
                    or _phone(recipient.get("phone")) in phones)
        return username_key(recipient) in names or _phone(recipient) in phones

    kept = [r for r in recipients if not out(r)]
    return kept, len(recipients) - len(kept)
