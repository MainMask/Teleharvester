"""⏸ Workers paused by their numbers: one whose own last sends say no — too many of its people asked to stop, refused
or never read it, ✈️ Автопилот's bars (outreach.worker_verdicts) — writes to no one: the mailing and the follow-up
leave it out, its own people wait for it (as for one on hold); it still answers the replies. ▶️ Вернуть on its card
(📋 Все аккаунты) takes it back, its numbers counted afresh from then.

A project keeps them in its folder (paused_workers.json), by the worker's session file's name: {"at", "why"} while
paused ("told": every admin told, bot/services/pause_alert.py), {"back": when} once taken back.
"""
import os
from datetime import datetime

from modules import json_file, outreach

NAME = "paused_workers.json"


def _path(home: str) -> str:
    return os.path.join(home, NAME)


def _now(now: datetime | None) -> str:
    return (now or datetime.now()).strftime(outreach.TIME_FORMAT)


def paused(home: str) -> dict[str, dict]:
    """{worker: {"at", "why"}} of the project's paused workers."""
    return {name: entry for name, entry in json_file.load_or(_path(home), {}).items() if "at" in entry}


def check(home: str, now: datetime | None = None) -> dict[str, str]:
    """The workers paused now by their numbers, {worker: why}; the paused already are left as they are."""
    state = json_file.load_or(_path(home), {})
    since = {name: entry["back"] for name, entry in state.items() if "back" in entry}
    found = {name: why for name, why in outreach.worker_verdicts(home, since, now).items()
             if "at" not in state.get(name, {})}
    if found:
        state.update({name: {"at": _now(now), "why": why} for name, why in found.items()})
        json_file.save(_path(home), state)
    return found


def resume(home: str, name: str, now: datetime | None = None):
    """▶️ Вернуть: the worker writes again; its numbers count from now."""
    state = json_file.load_or(_path(home), {})
    state[name] = {"back": _now(now)}
    json_file.save(_path(home), state)


def untold(home: str) -> dict[str, dict]:
    """The paused workers the admins were not told of yet."""
    return {name: entry for name, entry in paused(home).items() if not entry.get("told")}


def mark_told(home: str, names: list[str]):
    """The admins told of these paused workers: not again."""
    state = json_file.load_or(_path(home), {})
    for name in names:
        if "at" in state.get(name, {}):  # still paused: one taken back meanwhile keeps its "back"
            state[name]["told"] = True
    json_file.save(_path(home), state)
