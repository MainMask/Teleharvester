"""✈️ Автопилот's day (modules/autopilot.py): a project's follow-up and mailing, the ones switched on, each run once a
day by itself between FIRST_HOUR and its last start (last_start: early enough for its workers' PMs, pm_gap apart, to
be over by LAST_HOUR) — an hour the likelier the better the project's sends at it were answered (_plan), a random
minute —, once the project's job slot is free — the follow-up first, then the mailing (one job at a time: the next one
on a later round). A busy slot is tried again on the next round until its last start; past it the run waits for the
next day, as 🔥 Прогрев's daily one (bot/services/warmup_daily.py).

Its message is forwarded again from where it was sent to the bot (bot/routers/_common.refetch) into the chat that
switched it on, which gets the run's reports. The mailing goes on to the base's next people (those mailed already
skipped), `per_day` of them at most; with no one left it is switched off, as it is when its message is gone. A
follow-up day with no one due is quiet.

Before each run its last sends are looked at (outreach.guard): too many of its people asking to stop, refusing or never
reading it, or of its workers restricted by Telegram, and it is switched off, the reason said in its chat and to the
other admins (and in the evening's summary). The mailing waits for its hypothesis's pilot (outreach.pilot: its first
runs) to be PILOT_WAIT old, and is switched off the same way if the pilot failed. An A/B mailing whose test has a winner
(outreach.winner) goes on with the winner alone.
"""
import asyncio
import datetime
import functools
import html
import logging
import math
import random

from bot.routers import followup, mailing
from bot.routers.hypotheses import KIND_KEYS
from bot.routers._common import refetch, resolve
from bot.keyboards.menu import open_kb
from bot.services import screens
from bot.services import periodic
from bot.services.admins import tell
from modules import autopilot, outreach
from modules.registry import AUTOPILOT, MAILING, menu_path, title

log = logging.getLogger(__name__)

ROUND = 300  # seconds between checks
FIRST_HOUR, LAST_HOUR = outreach.FIRST_HOUR, outreach.LAST_HOUR
GONE = "сообщение рассылки удалено из чата, где его прислали боту"
NO_CAP = (f"без числа получателей в день и без дневного лимита на воркера ({menu_path('cap_pm')}) она разослала бы "
          "всю базу за день. Задайте лимит или включите автопилот заново с числом получателей.")

_planned: dict[tuple[int, str], datetime.datetime] = {}  # (project id, kind) -> today's time of its run


def planned(project_id: int, kind: str, now: datetime.datetime) -> datetime.datetime | None:
    """Today's time of the project's `kind` run (✈️ Автопилот shows it); None while today's is not picked yet (_plan)."""
    time = _planned.get((project_id, kind))
    return time if time is not None and time.date() == now.date() else None


def _weights(home: str, now: datetime.datetime) -> list[float] | None:
    """The hours FIRST_HOUR..LAST_HOUR-1 weighed by how their sends were answered (outreach.hour_scores: smoothed, an
    hour of no sends at the project's); None — every hour alike — while no hour has TOP_MIN_SENDS sends, or none was
    answered."""
    try:
        scores, p0, _ = outreach.hour_scores(home, now)
    except (OSError, ValueError):  # the logs unread: the hours alike
        return None
    if not p0 or not any(sent >= outreach.TOP_MIN_SENDS for _, sent in scores.values()):
        return None
    return [scores.get(hour, (p0, 0))[0] for hour in range(FIRST_HOUR, LAST_HOUR)]


def last_start(settings, kind: str) -> int:
    """The hour a `kind` run starts before at the latest, to be over by LAST_HOUR, not go on in the morning: a worker's
    day's PMs (the follow-up's cap, else the mailing's: a range's top) pm_gap apart on average; LAST_HOUR with no
    cap."""
    cap = (max(settings.followup_per_account_daily) if kind == autopilot.FOLLOWUP else 0) or max(
        settings.per_account_daily)
    if not cap:
        return LAST_HOUR
    hours = math.ceil(cap * sum(settings.pm_gap) / len(settings.pm_gap) / 3600)
    return max(FIRST_HOUR + 1, LAST_HOUR - hours)


async def _plan(project_id: int, kind: str, home: str, now: datetime.datetime, last: int = LAST_HOUR
                ) -> datetime.datetime:
    """Today's time of the project's `kind` run, picked once a day before `last` (last_start): an hour the more likely
    the better its sends were answered (_weights; every hour still has its chance: the others are tried too), a random
    minute."""
    time = planned(project_id, kind, now)
    if time is None:
        weights = await asyncio.to_thread(_weights, home, now)  # the logs read off the event loop
        hour = (random.choices(range(FIRST_HOUR, last), weights[:last - FIRST_HOUR])[0] if weights
                else random.randint(FIRST_HOUR, last - 1))
        time = _planned[(project_id, kind)] = now.replace(hour=hour, minute=random.randint(0, 59), second=0,
                                                          microsecond=0)
    return time


async def _contents(bot, home: str, kind: str, entry: dict, today: str, say) -> list | None:
    """The run's messages, forwarded again into its chat; None if not (said; a message gone: the autopilot off; one
    not captured: tomorrow again, not a copy in the chat every round)."""
    await say(f"{AUTOPILOT}: {'дожим' if kind == autopilot.FOLLOWUP else 'рассылка'} дня, это сообщение:")
    contents: list = []
    for source in entry["sources"]:
        sent, content = await refetch(bot, entry["chat"], source)
        if content is None:
            for taken in contents:
                taken.cleanup()
            if sent is None:
                autopilot.turn_off(home, kind)
                await say(f"🛑 Автопилот выключен: {GONE}. Запустите заново с новым сообщением.")
            else:  # not captured (build_content said why)
                autopilot.mark_day(home, kind, today)
            return None
        contents.append(content)
    return contents


def _winner(home: str, entry: dict) -> str | None:
    """The winner (outreach.winner) of the A/B test the autopilot's mailing runs: the one whose B was sent to the bot
    where the autopilot's B was (its A's place was not kept by its earlier runs); None while there is none."""
    tests = outreach.stats(home).get(entry.get("hypothesis"), {}).get("ab", [])
    test = next((t for t in reversed(tests) if t["source"][1] == entry["sources"][1]), None)
    return outreach.winner(test) if test else None


async def _mailing(bot, workspace, entry: dict, today: str, say, admins=()):
    home, pool = workspace.pool.storage.home, workspace.pool
    name = screens.project_name(workspace.project_id)
    if not name:  # the project's file unreadable meanwhile: next round
        return
    if len(entry["sources"]) > 1 and (won := await asyncio.to_thread(_winner, home, entry)):
        index = outreach.VARIANTS.index(won)
        autopilot.keep_source(home, autopilot.MAILING, index)
        entry = {**entry, "sources": [entry["sources"][index]]}
        await say(f"🏆 🆎 Вариант {won} победил — автопилот рассылки дальше шлёт только его.")
    first, _, _ = await asyncio.to_thread(outreach.pilot, home, entry.get("hypothesis"))
    data = {"path": entry["path"], "project": name, "skip": True, "limit": entry.get("per_day"),
            "hypothesis": entry.get("hypothesis"), "pilot": first}
    if len(entry["sources"]) > 1:  # where A was sent: the run's test knows both its variants' messages (🏆)
        data["a_source"] = entry["sources"][0]
    instance, bot_function = resolve(workspace.functions, "pmmailing")
    # «♾ Все» was let on with a worker's daily cap: that cap set to 0 since, the run waits for one
    if not entry.get("per_day") and not max(instance.settings.per_account_daily):
        autopilot.mark_day(home, autopilot.MAILING, today)
        await say(f"{AUTOPILOT}: рассылка сегодня не запущена — {NO_CAP}")
        return
    recipients, why = await mailing.pick_recipients(data, instance, pool, say)
    if why:
        if why.startswith("⚠️"):  # the base or the stats unread: tomorrow again
            autopilot.mark_day(home, autopilot.MAILING, today)
            await say(f"{AUTOPILOT}: рассылка сегодня не запущена — {why}")
        else:  # no one left
            autopilot.turn_off(home, autopilot.MAILING)
            await say(f"🏁 Автопилот рассылки выключен: {why}")
        return
    contents = await _contents(bot, home, autopilot.MAILING, entry, today, say)
    if contents is None:
        return
    content_b = contents[1] if len(contents) > 1 else None
    if await mailing.launch(bot, entry["chat"], pool, workspace.manager, instance, bot_function, data, recipients,
                            contents[0], content_b, entry["sources"][1] if content_b else None, admins=admins):
        autopilot.mark_day(home, autopilot.MAILING, today)


async def _followup(bot, workspace, entry: dict, today: str, say, admins=()):
    home, pool = workspace.pool.storage.home, workspace.pool
    people, assigned = await asyncio.to_thread(followup.due, home, followup.worker_files(pool), entry["days"],
                                               entry["who"])
    if not people:
        autopilot.mark_day(home, autopilot.FOLLOWUP, today)
        return
    contents = await _contents(bot, home, autopilot.FOLLOWUP, entry, today, say)
    if contents is None:
        return
    data = {"days": entry["days"], "who": entry["who"], "hypothesis": entry.get("hypothesis")}
    if await followup.launch(bot, entry["chat"], pool, workspace.manager, workspace.functions, data, people,
                             assigned, contents[0], admins=admins):
        autopilot.mark_day(home, autopilot.FOLLOWUP, today)


RUNS = {autopilot.FOLLOWUP: _followup, autopilot.MAILING: _mailing}


async def run_due(bot, workspaces, now: datetime.datetime, admins=()):
    """One round: every project's run whose time has come today, one job a project."""
    today = now.date().isoformat()
    for workspace in workspaces.all():
        home = workspace.pool.storage.home
        entries = autopilot.load(home)
        for kind in autopilot.KINDS:
            entry = entries.get(kind)
            last = last_start(workspaces.settings, kind)
            if not entry or entry.get("auto_day") == today or now < await _plan(workspace.project_id, kind, home, now,
                                                                                 last):
                continue
            if now.hour >= last:  # too late to be over by LAST_HOUR (its slot busy till now): tomorrow's time then
                continue
            if workspace.manager.active or workspace.pool.count() == 0:  # the next round tries again
                break
            say = functools.partial(bot.send_message, entry["chat"])
            try:
                pilot_why = None
                if kind == autopilot.MAILING:  # its hypothesis's pilot still waits: a later round; failed: braked
                    _, wait, pilot_why = await asyncio.to_thread(outreach.pilot, home, entry.get("hypothesis"), now)
                    if wait is not None:
                        continue
                why = pilot_why or await asyncio.to_thread(outreach.guard, home, kind == autopilot.FOLLOWUP,
                                                           entry.get("hypothesis"), entry.get("since", ""), now)
                if why:  # its people say no: no more of it until switched on again
                    autopilot.brake(home, kind, why)
                    # in its chat and to the other admins alike, the project named: one chat may run several
                    text = (f"🛑 {screens.head(screens.project_label(workspace.project_id))}: "
                            f"автопилот «{title(KIND_KEYS[kind])}» выключен — "
                            f"{html.escape(why)}.\n\n"
                            + screens.fold(f"Включить снова — «🗓 Каждый день» в конце «{title(KIND_KEYS[kind])}»."))
                    again = open_kb((MAILING, workspace.project_id, ""))  # where it is switched on again
                    await say(text, parse_mode="HTML", reply_markup=again)
                    await tell(bot, set(admins) - {entry["chat"]}, text, parse_mode="HTML", reply_markup=again)
                    continue
                await RUNS[kind](bot, workspace, entry, today, say, admins)
            except Exception:  # this project's run only: the others still get theirs; not again every round today
                log.exception("autopilot: project %s, %s", workspace.project_id, kind)
                autopilot.mark_day(home, kind, today)
            break  # its slot is taken (or was tried): the next kind on a later round


_loop = periodic.Periodic("autopilot round", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, datetime.datetime.now(), admins))
