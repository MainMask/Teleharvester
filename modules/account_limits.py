import os
import random
from datetime import date, datetime

from modules import json_file

# a new account's PM mailing grows: (days with the bot under, that day's PMs at most); past the last, the usual cap.
# Its first days it only settles in (its warmup's security, a new IP and device), then writes a few, then more
RAMP = ((3, 0), (7, 5), (14, 15))
# the same again once a Telegram restriction is over (or a paused worker taken back): a new one comes soonest then
RESTART_RAMP = ((3, 5), (7, 15))
RESTARTS_PATH = os.path.join("stats", "ramp_restart.json")  # {worker key: when its RESTART_RAMP began}


def day_cap(cap: list[int], key, today: date | None = None) -> int:
    """The worker's (`key`) cap today within `cap` ([n] or [min, max]: [limits] per_account_daily): drawn by its key and
    the date — the same all day, through restarts and runs; another the next day, and each worker its own."""
    low, high = cap[0], cap[-1]
    if low == high:
        return low
    return random.Random(f"{key}:{(today or date.today()).isoformat()}").randint(low, high)


def ramp_cap(since: float | None, cap: int, now: datetime | None = None,
             ramp: tuple = RAMP) -> tuple[int, int] | None:
    """(the day's cap of a worker fewer days than `ramp`'s last since `since` — added to the bot, or restarted —,
    those days) — the lesser of the ramp's and `cap` (0: no cap of its own) —; None past it, or with no date known
    (a .session worker, one never restarted)."""
    if since is None:
        return None
    days = ((now or datetime.now()).date() - datetime.fromtimestamp(since).date()).days
    most = next((most for under, most in ramp if days < under), None)
    if most is None:
        return None
    return (min(most, cap) if cap > 0 else most), days


def restart(key: str | None, now: datetime | None = None):
    """The worker (its Telegram user id: profile_done.worker_key) writes again after a restriction: RESTART_RAMP
    from today."""
    if key is None:
        return
    restarts = json_file.load_or(RESTARTS_PATH, {})
    restarts[str(key)] = (now or datetime.now()).timestamp()
    json_file.save(RESTARTS_PATH, restarts)


def restarted_at(key) -> float | None:
    """When the worker's last RESTART_RAMP began; None if never."""
    return json_file.load_or(RESTARTS_PATH, {}).get(str(key))


class AccountLimited(Exception):
    """The account can no longer perform the action (rate limit / restriction / too long wait)."""


class SpamLimited(AccountLimited):
    """Out by Telegram's restriction for spam (PeerFlood, restricted, frozen): not by a cap or a wait."""


class DailyCounter:
    """Per-account action counter for one action type, reset each day, persisted to `path`.

    A cap of 0 (or less) means unlimited: nothing is read or written, `reached` is always
    False and `bump` is a no-op, so the feature is inert until a cap is set in config.toml — unless `track`: counted
    all the same, for a cap of one key's own (`reached`'s: a new account's, RAMP). The cap may be a range too, [n] or
    [min, max] ([limits] per_account_daily): each key's day its own number within (`cap_of`).
    """

    def __init__(self, path: str, cap: int | list[int], track: bool = False):
        self.path = path
        self.cap = cap
        top = max(cap) if isinstance(cap, list) else cap
        self.track = track or bool(top and top > 0)
        self.counts: dict = {}

        if self.track:
            self.counts = self._today()

    def _today(self) -> dict:
        data = json_file.load_or(self.path, {})

        # keep only today's counters; stale-date entries already count as 0, so dropping
        # them changes nothing but stops the file growing by one entry per account forever
        today = date.today().isoformat()
        return {
            key: entry for key, entry in data.items()
            if isinstance(entry, dict) and entry.get("date") == today
        }

    def cap_of(self, key) -> int:
        """The counter's cap for the key today: a range's, the key's own number within it (day_cap)."""
        return day_cap(self.cap, key) if isinstance(self.cap, list) else self.cap

    def reached(self, key, cap: int | None = None) -> bool:
        """The key's count today is at the cap: `cap`, its own (0: nothing today), else the counter's (0: none)."""
        if cap is None:
            cap = self.cap_of(key)
            if not cap or cap <= 0:
                return False
        if not self.track:
            return False

        entry = self.counts.get(str(key))
        today = date.today().isoformat()
        count = entry["count"] if entry and entry.get("date") == today else 0
        return count >= cap

    def bump(self, key):
        if not self.track:
            return

        # the file as it is now: another project's job, running at the same time, counts its own
        # workers in it, and saving only what this one loaded at its start would erase them
        self.counts.update(self._today())
        today = date.today().isoformat()
        entry = self.counts.get(str(key))

        if not entry or entry.get("date") != today:
            entry = {"date": today, "count": 0}
            self.counts[str(key)] = entry

        entry["count"] += 1
        json_file.save(self.path, self.counts)
