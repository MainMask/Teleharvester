"""An account's age, for its card and 📋 Все аккаунты; a young one writes to no one yet (young). Its registration
date: Telegram's own month, once asked (ask_month, kept as the .jsession's registration_month); else the seller's (its
.json's register_time, kept as the .jsession's registered_at, modules/session_import.py), exact; else estimated from
its user id.

Telegram shows a stranger's registration month to whom it writes first: the age check (🎂 in an account's card)
has the account write to another worker, which reads it and deletes the chat.

Telegram tells no account's registration date, but its user ids grew with time: an id's date is interpolated
between the known ones of telegram_id_dates.json (next to this file) — the dataset of
https://github.com/Jobians/telegram-id-age (MIT License, © 2025 JOBIANSTECHIE), as its estimator does, its dates
first made to grow with the id (_monotone). It is off by 2 weeks for the accounts of 2013–2021 (up to 3 months
for 9 in 10), by 2 months (up to 4 for 9 in 10, 7 at most) for newer ones, whose ids are no longer given out
strictly in order: enough to tell a year from five, not a month from three.

The dataset grows: the bot downloads it weekly (bot/services/id_dates_update.py) into UPDATED_PATH, used once it
is checked (validate) and no older than the one next to this file, which stays the fallback.
"""
import bisect
import datetime
import json
import os
import re
from functools import cache

from telethon import functions, types

from modules import atomic_file

DATA_PATH = os.path.join(os.path.dirname(__file__), "telegram_id_dates.json")  # the bundled one
UPDATED_PATH = os.path.join("stats", "telegram_id_dates.json")  # the weekly update's
FIRST_DAY = datetime.date(2013, 8, 1)  # no account is older
MIN_POINTS = 100
MONTH_RE = re.compile(r"(\d{1,2})\.(\d{4})")  # Telegram's registration month: "10.2026"
GREETING = "👋"  # the age check's message, deleted for both at once
YOUNG_DAYS = 30  # younger than this by its registration: writes to no one yet (functions/base/telethon.daily_limited)
ESTIMATE_HINT = "оценка по id — точнее: «🎂 Возраст» в карточке"  # a young one's age only estimated


def validate(entries, current: tuple[list[int], list[int]] | None = None) -> tuple[list[int], list[int]]:
    """The dataset's `entries` ([{"id": "123", "date": "2020-01-31"}, …]) as points — (ids, their dates' ordinals),
    by id — if they are plausible and, given the `current` points, no fewer, no older, reaching no lower id;
    ValueError saying why not."""
    if not isinstance(entries, list) or len(entries) < MIN_POINTS:
        raise ValueError(f"не список из {MIN_POINTS}+ записей")
    latest = datetime.date.today() + datetime.timedelta(days=1)
    points = []
    for entry in entries:
        try:
            user_id, date = int(entry["id"]), datetime.date.fromisoformat(entry["date"])
        except (TypeError, KeyError, ValueError, OverflowError):  # OverflowError: an "id" of Infinity
            raise ValueError(f"неверная запись: {str(entry)[:80]}") from None
        if user_id < 0 or not FIRST_DAY <= date <= latest:
            raise ValueError(f"невозможная запись: {str(entry)[:80]}")
        points.append((user_id, date.toordinal()))
    points.sort()
    ids, days = [user_id for user_id, _ in points], [day for _, day in points]
    if current is not None and (len(ids) < len(current[0]) or max(days) < max(current[1])
                                or ids[-1] < current[0][-1]):
        raise ValueError(f"старее или меньше текущей ({len(ids)} точек против {len(current[0])})")
    return ids, days


def _load(path: str):
    with open(path, encoding="utf-8") as fileobj:
        return json.load(fileobj)


def _monotone(points: tuple[list[int], list[int]]) -> tuple[list[int], list[int]]:
    """The points with their dates made non-decreasing by id (pool adjacent violators: a run going back in time
    takes its mean date). Ids given out out of order since 2022 make neighbours disagree by months: a line between
    two such would date a lower id later than a higher one."""
    ids, days = points
    blocks = []  # [sum of the dates, how many]
    for day in days:
        blocks.append([day, 1])
        while len(blocks) > 1 and blocks[-2][0] * blocks[-1][1] > blocks[-1][0] * blocks[-2][1]:
            total, count = blocks.pop()
            blocks[-1][0] += total
            blocks[-1][1] += count
    return ids, [round(total / count) for total, count in blocks for _ in range(count)]


@cache
def _points() -> tuple[list[int], list[int]]:
    """(ids, their dates' ordinals made monotone), by id: the update's when it is good and no older than the bundled
    one (code updated since may bring a newer one), else the bundled one."""
    bundled = validate(_load(DATA_PATH))
    try:
        return _monotone(validate(_load(UPDATED_PATH), bundled))
    except (OSError, ValueError):  # none yet, broken, or older than the bundled one
        return _monotone(bundled)


def update(raw: bytes) -> str | None:
    """A downloaded dataset kept (UPDATED_PATH) and used at once, if it is good and differs from the one in use:
    what to log; None if it is the same. ValueError if it is no good (validate), OSError if it can't be kept."""
    current = _points()
    found = validate(json.loads(raw), current)
    if _monotone(found) == current:
        return None
    os.makedirs(os.path.dirname(UPDATED_PATH), exist_ok=True)
    atomic_file.write(UPDATED_PATH, raw.decode("utf-8"))
    _points.cache_clear()
    return (f"таблица возрастов обновлена: {len(found[0])} точек, "
            f"до {datetime.date.fromordinal(max(found[1])):%d.%m.%Y}")


def newer(user_id: int | None) -> bool:
    """An id above the dataset's last one: registered after its date — how long after, unknown."""
    return user_id is not None and user_id > _points()[0][-1]


def estimate(user_id: int) -> datetime.date:
    """The id's registration date interpolated between its neighbours in the dataset; past its ends, the end's
    date (an id above its last one: registered no earlier than that, see newer)."""
    ids, days = _points()
    k = bisect.bisect_left(ids, user_id)
    if k == 0:
        return datetime.date.fromordinal(days[0])
    if k == len(ids):
        return datetime.date.fromordinal(days[-1])
    (id0, day0), (id1, day1) = (ids[k - 1], days[k - 1]), (ids[k], days[k])
    return datetime.date.fromordinal(round(day0 + (day1 - day0) * (user_id - id0) / (id1 - id0)))


def month_date(month: str | None) -> datetime.date | None:
    """Telegram's registration month ("10.2026") as its first day; None for none or another form."""
    match = MONTH_RE.fullmatch(month or "")
    try:
        return datetime.date(int(match[2]), int(match[1]), 1) if match else None
    except ValueError:  # a month 13
        return None


def registered(registered_at: float | None, user_id: int | None,
               month: str | None = None) -> tuple[datetime.date, bool] | None:
    """(the registration date, True if it is Telegram's month or the seller's date, not an estimate); None with
    neither a date nor an id."""
    if date := month_date(month):
        return date, True
    if registered_at:
        return datetime.date.fromtimestamp(registered_at), True
    if user_id:
        return estimate(int(user_id)), False
    return None


def young(registered_at: float | None, user_id: int | None, month: str | None = None,
          today: datetime.date | None = None) -> str | None:
    """The account's days since its registration — "12 дн. с регистрации", "~12 дн. …, ESTIMATE_HINT" for an estimate —
    if fewer than YOUNG_DAYS (registered's date; Telegram's month from its last day: the account may be that day's);
    None if older, or unknown."""
    found = registered(registered_at, user_id, month)
    if found is None:
        return None
    date, exact = found
    if month_date(month):
        date = (date + datetime.timedelta(days=31)).replace(day=1) - datetime.timedelta(days=1)
    days = max(((today or datetime.date.today()) - date).days, 0)
    if days >= YOUNG_DAYS:
        return None
    return f"{days} дн. с регистрации" if exact else f"~{days} дн. с регистрации, {ESTIMATE_HINT}"


def label(registered_at: float | None, user_id: int | None, today: datetime.date | None = None,
          month: str | None = None) -> str:
    """"2 г. 3 мес." (Telegram's month, the seller's date), "~8 мес." (estimated), "новый, после 09.2026" (an id
    newer than the dataset); "" if unknown."""
    found = registered(registered_at, user_id, month)
    if found is None:
        return ""
    date, exact = found
    if not exact and newer(user_id):
        return f"новый, после {date:%m.%Y}"
    today = today or datetime.date.today()
    months = max((today.year - date.year) * 12 + today.month - date.month - (today.day < date.day), 0)
    years, months = divmod(months, 12)
    text = " ".join(part for part in (f"{years} г." if years else "", f"{months} мес." if months else "") if part)
    return ("" if exact else "~") + (text or "меньше месяца")



async def ask_month(sender, sender_id: int, receiver, receiver_me) -> str | None:
    """Telegram's registration month ("10.2026") of the `sender`'s account (its id `sender_id`), as Telegram shows
    it to whom a stranger writes first: the sender writes to the `receiver` (`receiver_me`: its profile; found by
    its username, else by its number, a contact for the while), the receiver reads the chat's settings, the chat is
    deleted for both. None if Telegram showed none (the two are contacts, say)."""
    contact = None
    if receiver_me.username:
        peer = await sender.get_input_entity(receiver_me.username)
    else:
        imported = await sender(functions.contacts.ImportContactsRequest([types.InputPhoneContact(
            client_id=0, phone=receiver_me.phone, first_name=receiver_me.first_name or "-", last_name="")]))
        if not imported.users:  # its privacy hides it from search by number
            raise ValueError("получатель не находится по номеру")
        peer = contact = imported.users[0]
    try:
        await sender.send_message(peer, GREETING)
        try:
            await receiver.get_dialogs(limit=10)  # the sender's access hash: a fresh session knows none
            stranger = await receiver.get_input_entity(sender_id)
        except Exception:  # the receiver can't tell who wrote: the sender takes the greeting off for both
            await sender(functions.messages.DeleteHistoryRequest(peer, max_id=0, revoke=True))
            raise
        try:
            settings = await receiver(functions.messages.GetPeerSettingsRequest(stranger))
        finally:
            await receiver(functions.messages.DeleteHistoryRequest(stranger, max_id=0, revoke=True))
    finally:
        if contact is not None:
            await sender(functions.contacts.DeleteContactsRequest([contact]))
    return settings.settings.registration_month
