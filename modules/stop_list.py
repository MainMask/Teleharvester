"""🚫 The stop list: people who asked not to be written to — no mailing nor follow-up of any project writes to them.

One for all the projects, in stats/stop_list.json: {"<user_id>": {"username", "at", "reason": "auto" | "manual"}}.
A person is put on it by the replies' check when what they wrote asks to stop (wants_out: "auto"), or by an admin's
🚫 Не писать under their forwarded reply ("manual"); ↩️ there takes them off.
"""
import os
import re
from datetime import datetime

from modules import json_file

PATH = os.path.join("stats", "stop_list.json")
AUTO, MANUAL = "auto", "manual"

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


def load() -> dict:
    return json_file.load_or(PATH, {})  # a broken file: no one stopped rather than no mailing at all


def add(user: int, username: str | None, reason: str):
    stopped = load()
    stopped[str(user)] = {"username": username, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          "reason": reason}
    json_file.save(PATH, stopped)


def remove(user: int):
    stopped = load()
    if stopped.pop(str(user), None) is not None:
        json_file.save(PATH, stopped)


def _username(text) -> str | None:
    """A username as compared (@Alice = alice); None for none, an id or a phone."""
    name = str(text or "").lstrip("@").casefold()
    return name if name and not name.lstrip("+").isdigit() else None


def drop(recipients: list, stopped: dict) -> tuple[list, int]:
    """(the recipients not on the stop list, how many were): a base row by its id or username, a list's line by its
    @username."""
    names = {_username(entry.get("username")) for entry in stopped.values()} - {None}

    def out(recipient) -> bool:
        if isinstance(recipient, dict):
            return str(recipient.get("user_id")) in stopped or _username(recipient.get("username")) in names
        return _username(recipient) in names

    kept = [r for r in recipients if not out(r)]
    return kept, len(recipients) - len(kept)
