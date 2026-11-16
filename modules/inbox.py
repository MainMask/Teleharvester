"""📮 Входящие: the people who answered a mailing and wait for an answer by a person (outreach.unanswered — the
auto-reply is none), the longest waiting first; an admin's ✍️ takes them off, as their next message puts them back.

A project keeps in its folder (inbox.json) what the admins did with them, by "worker:user": "closed" — ✅, taken off
with no answer (answered from the Telegram app, or nothing to answer), till the person writes again; "claimed" and
"name" — 🙋, the admin who took them (the reminders then go to that admin alone); "remind" — ⏰ on their lead's card
(🔖, bot/routers/leads.py), when to be reminded of them, and "reminded" — the "remind" told already.

🗂 Воронка's leads (leads): the people whose answer an admin marked at a stage on its way (outreach.lead_stages) and
who neither paid nor were lost.
"""
import os
from datetime import datetime, timedelta

from modules import json_file, outreach, stop_list

NAME = "inbox.json"


def _path(home: str) -> str:
    return os.path.join(home, NAME)


def _key(worker: str, user: int) -> str:
    return f"{worker}:{user}"


def _mark(home: str, worker: str, user: int, **fields):
    state = json_file.load_or(_path(home), {})
    state.setdefault(_key(worker, user), {}).update(fields)
    json_file.save(_path(home), state)


def close(home: str, worker: str, user: int):
    """✅: off the queue till the person writes again."""
    _mark(home, worker, user, closed=datetime.now().strftime(outreach.TIME_FORMAT))


def claim(home: str, worker: str, user: int, admin: int, name: str):
    """🙋: the admin `admin` (`name`, as shown) answers them."""
    _mark(home, worker, user, claimed=admin, name=name)


def queue(home: str) -> list[dict]:
    """outreach.unanswered without the stop list's and the ones closed since their last message, each with "claimed"
    and "name" (None: no one took them)."""
    state, stopped = json_file.load_or(_path(home), {}), stop_list.load()
    found = []
    for entry in outreach.unanswered(home):
        mark = state.get(_key(entry["worker"], entry["user"]), {})
        if str(entry["user"]) in stopped or mark.get("closed", "") >= entry["last"]:
            continue
        found.append({**entry, "claimed": mark.get("claimed"), "name": mark.get("name")})
    return found


def waiting(entry: dict, now: datetime) -> str:
    """How long the person has waited: «40 мин», «2.5 ч», «3 дн»."""
    minutes = (now - datetime.strptime(entry["since"], outreach.TIME_FORMAT)).total_seconds() / 60
    if minutes < 60:
        return f"{max(0, minutes):.0f} мин"
    return f"{minutes / 60:.1f} ч" if minutes < 48 * 60 else f"{minutes / 1440:.0f} дн"


def remind(home: str, worker: str, user: int, days: int, now: datetime | None = None) -> str:
    """⏰: the lead to be reminded of in `days`; when (TIME_FORMAT)."""
    now = now or datetime.now()
    at = (now + timedelta(days=days)).strftime(outreach.TIME_FORMAT)
    _mark(home, worker, user, remind=at, remind_set=now.strftime(outreach.TIME_FORMAT))
    return at


def _closed(home: str) -> dict[tuple[str, int], str]:
    """{lead: when it was closed} of the paid and the lost (its last stage ❌; marked at a stage of the way again, it is
    open)."""
    found = {pair: stage["at"] for pair, stage in outreach.lead_stages(home).items() if stage["stage"] == outreach.LOST}
    for pair, mark in outreach.paid_pairs(home).items():
        found[pair] = max(found.get(pair, ""), mark["at"])
    return found


def _pending(mark: dict, closed: str | None) -> bool:
    """A ⏰ not told yet, nor set before its lead was closed (one set after: «⏳ не сейчас», remind me later —
    stays)."""
    return bool(mark.get("remind")) and mark.get("reminded") != mark["remind"] and not (
        closed and closed > mark.get("remind_set", ""))


def reminder(home: str, worker: str, user: int) -> str | None:
    """When the lead is to be reminded of (_pending)."""
    mark = json_file.load_or(_path(home), {}).get(_key(worker, user), {})
    return mark["remind"] if _pending(mark, _closed(home).get((worker, user))) else None


def due_reminders(home: str, now: datetime) -> list[dict]:
    """The leads whose ⏰ has come (_pending): [{"worker", "user", "username", "stage": its label (or None), "remind",
    "claimed"}]."""
    at = now.strftime(outreach.TIME_FORMAT)
    found = []
    for key, mark in json_file.load_or(_path(home), {}).items():
        if mark.get("remind") and mark["remind"] <= at and mark.get("reminded") != mark["remind"]:
            worker, _, user = key.rpartition(":")
            found.append({"worker": worker, "user": int(user), "remind": mark["remind"], "claimed": mark.get("claimed"),
                          "mark": mark})
    if found:  # the logs read only for a reminder due
        closed = _closed(home)
        found = [lead for lead in found if _pending(lead.pop("mark"), closed.get((lead["worker"], lead["user"])))]
        usernames = outreach.usernames(home)
        stages = outreach.lead_stages(home)
        for lead in found:
            pair = (lead["worker"], lead["user"])
            lead["username"] = usernames.get(pair)
            lead["stage"] = outreach.STAGES.get(stages.get(pair, {}).get("stage"))
    return found


def reminded(home: str, worker: str, user: int, at: str):
    """The ⏰ of `at` told: not again."""
    _mark(home, worker, user, reminded=at)


def leads(home: str) -> list[dict]:
    """🗂 Воронка's leads in work (at one of outreach.STEPS, not paid): [{"worker", "user", "username", "stage", "at":
    since when, "remind": its ⏰ not told yet}], a due ⏰ first (the soonest first), then the longest at their stage."""
    state = json_file.load_or(_path(home), {})
    paid = outreach.paid_pairs(home)
    usernames = outreach.usernames(home)
    found = []
    for (worker, user), stage in outreach.lead_stages(home).items():
        if stage["stage"] not in outreach.STEPS or (worker, user) in paid:
            continue
        mark = state.get(_key(worker, user), {})
        pending = mark.get("remind") if mark.get("remind") and mark.get("reminded") != mark["remind"] else None
        found.append({"worker": worker, "user": user, "username": usernames.get((worker, user)),
                      "stage": stage["stage"], "at": stage["at"], "remind": pending})
    return sorted(found, key=lambda lead: (lead["remind"] is None, lead["remind"] or lead["at"]))


def counts(home: str) -> dict[str, int]:
    """{stage: how many leads are at it now} (outreach.STAGES), and outreach.PAID_STAGE: the payers among them."""
    paid = outreach.paid_pairs(home)
    found = {stage: 0 for stage in outreach.STAGES}
    found[outreach.PAID_STAGE] = 0
    for pair, stage in outreach.lead_stages(home).items():
        found[outreach.PAID_STAGE if pair in paid else stage["stage"]] += 1
    return found
