"""✈️ Автопилот: a project's mailing and follow-up run again by themselves once a day (bot/services/autopilot_daily.py)
— the mailing on to its base's next people until none is left, the follow-up to whoever is due by then.

Each is switched on at the end of its own flow (🗓 Каждый день) and kept in the project's autopilot.json:
{"mailing": entry | absent, "followup": entry | absent}. An entry: "chat" (where the flow was, its reports go there),
"sources" (where its message was sent to the bot, [{chat, ids}], two for an A/B run: forwarded again each day, the
media can't be kept), "hypothesis" (its number or None), "auto_day" (the day it last ran, so a restart doesn't run it
twice), "since"; the mailing's "path" (its base) and "per_day" (None: the workers' daily caps), the follow-up's "days"
and "who" (modules/outreach.pick). Under "stopped": the last time each was switched off by its guard (brake).
"""
import os
from datetime import datetime

from modules import json_file

NAME = "autopilot.json"
MAILING, FOLLOWUP = "mailing", "followup"
KINDS = (FOLLOWUP, MAILING)  # a day's order: the follow-ups due first, then the base's next people
STOPPED = "stopped"  # {kind: {"day", "why"}}: the last time its guard switched it off (brake)


def _path(home: str) -> str:
    return os.path.join(home, NAME)


def load(home: str) -> dict:
    return json_file.load_or(_path(home), {})  # a broken file: off rather than a run nobody asked for


def turn_on(home: str, kind: str, entry: dict):
    """The `kind`'s autopilot (KINDS), anew: it ran today already (the flow's own run)."""
    state = load(home)
    now = datetime.now()
    state[kind] = {**entry, "auto_day": now.date().isoformat(), "since": now.strftime("%Y-%m-%d %H:%M")}
    json_file.save(_path(home), state)


def turn_off(home: str, kind: str) -> bool:
    """False if it was off."""
    state = load(home)
    if state.pop(kind, None) is None:
        return False
    json_file.save(_path(home), state)
    return True


def turn_off_hypothesis(home: str, number: int) -> list[str]:
    """The kinds running under hypothesis `number`, switched off (it was closed: its verdict was drawn without what
    they would send); [] if none."""
    state = load(home)
    kinds = [kind for kind in KINDS if kind in state and state[kind].get("hypothesis") == number]
    for kind in kinds:
        del state[kind]
    if kinds:
        json_file.save(_path(home), state)
    return kinds


def mark_day(home: str, kind: str, day: str):
    """The `kind` ran (or had nothing to do) on `day`: not again that day. Read again first: switched off meanwhile,
    it stays off."""
    state = load(home)
    if kind in state:
        state[kind]["auto_day"] = day
        json_file.save(_path(home), state)


def keep_source(home: str, kind: str, index: int):
    """The `kind`'s A/B run goes on with its variant `index` alone (its test's winner). Read again first: switched off
    meanwhile, it stays off."""
    state = load(home)
    if kind in state:
        state[kind]["sources"] = [state[kind]["sources"][index]]
        json_file.save(_path(home), state)


def brake(home: str, kind: str, why: str):
    """The `kind` switched off by its guard (outreach.guard) for `why`: kept under STOPPED with the day, for the
    evening's summary (stopped_on)."""
    state = load(home)
    state.pop(kind, None)
    state.setdefault(STOPPED, {})[kind] = {"day": datetime.now().date().isoformat(), "why": why}
    json_file.save(_path(home), state)


def stopped_on(home: str, day: str) -> dict[str, str]:
    """{kind: why} of the ones its guard switched off on `day`."""
    return {kind: mark["why"] for kind, mark in load(home).get(STOPPED, {}).items() if mark.get("day") == day}
