"""🧊 Workers resting after long FloodWaits: COUNT waits of LONG seconds or more within WINDOW put one on quarantine
for REST — the bot takes it into no job meanwhile (bot/services/delegation.py), its own people wait for it.
⏸ A wait too long for a run to wait out rests the worker till it is over (+BUFFER) alike: no next job hits it meanwhile.

stats/flood_quarantine.json: {session file path: {"floods": [when, …], "until": when, "told": the "until" the
admins were told of (bot/services/pause_alert.py), "rest": when its rest ends}}, timestamps.
"""
import os
import time
from datetime import datetime

from modules import json_file

PATH = os.path.join("stats", "flood_quarantine.json")
LONG = 500  # seconds of a FloodWait that counts
COUNT = 3
WINDOW = REST = 24 * 3600
BUFFER = 60  # seconds of rest past the wait Telegram named


def rest(path: str, seconds: int, now: float | None = None) -> bool:
    """The worker (its session path) rests till its FloodWait of `seconds` is over: True if it rested already (the
    same wait again, met by a run that had it before the rest began — not one more to count)."""
    now = time.time() if now is None else now
    state = json_file.load_or(PATH, {})
    entry = state.setdefault(path, {})
    rested = entry.get("rest", 0) > now
    entry["rest"] = max(entry.get("rest", 0), now + seconds + BUFFER)
    json_file.save(PATH, state)
    return rested


def resting(path: str, now: float | None = None) -> float | None:
    """When the worker's rest or quarantine ends; None if it is on neither."""
    return rest_ends(now).get(path)


def rest_ends(now: float | None = None) -> dict[str, float]:
    """{session path: when its rest or quarantine ends} of the workers on either now: the file read once."""
    now = time.time() if now is None else now
    ends = {path: max(entry.get("rest", 0), entry.get("until", 0))
            for path, entry in json_file.load_or(PATH, {}).items()}
    return {path: end for path, end in ends.items() if end > now}


def record(path: str, now: float | None = None) -> float | None:
    """A long FloodWait of the worker (its session path): when its quarantine ends if this one started it, else
    None."""
    now = time.time() if now is None else now
    state = json_file.load_or(PATH, {})
    entry = state.setdefault(path, {})
    floods = [at for at in entry.get("floods", []) if at > now - WINDOW] + [now]
    started = None
    if len(floods) >= COUNT:
        started, floods = now + REST, []
        entry["until"] = started
    entry["floods"] = floods
    json_file.save(PATH, state)
    return started


def active(now: float | None = None) -> dict[str, dict]:
    """{session path: its entry} of the workers on quarantine now."""
    now = time.time() if now is None else now
    return {path: entry for path, entry in json_file.load_or(PATH, {}).items() if entry.get("until", 0) > now}


def until(path: str, now: float | None = None) -> float | None:
    """When the worker's quarantine ends; None if it is on none."""
    return active(now).get(path, {}).get("until")


def untold(entry: dict) -> bool:
    """The admins were not told of this quarantine yet (a new one is untold again)."""
    return entry.get("told") != entry["until"]


def mark_told(paths: list[str]):
    state = json_file.load_or(PATH, {})
    for path in paths:
        if "until" in state.get(path, {}):
            state[path]["told"] = state[path]["until"]
    json_file.save(PATH, state)


def text(end: float) -> str:
    return datetime.fromtimestamp(end).strftime("%d.%m %H:%M")
