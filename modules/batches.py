"""🏷 Партии: the workers as they were bought — a batch's name and price (typed at ➕ Добавить → 📎 Из файлов) and which
accounts are its, with when each died, was first restricted for good or frozen (the @SpamBot check) — and what each
batch gave: how many still work, how many worked a week and a month on, the sends and leads of its accounts in every
project, what an account, 1000 sends and a lead of it cost. Kept in stats/batches.json, by the account's user id.
An account of no batch (added before batches were kept, or by phone) is in the one of the day it was added; a death
before this was kept is counted, with no date: it is left out of the week's and the month's numbers."""
import os
import re
from collections import defaultdict
from datetime import datetime

from modules import costs, json_file, outreach, paused_workers, projects, restricted_workers

PATH = os.path.join("stats", "batches.json")
TIME_FORMAT = outreach.TIME_FORMAT  # its dates as the logs'
NONE = "без партии"
SPANS = (7, 30)  # the days on which a batch's accounts are seen still working
FALLEN = ("died", "restricted", "frozen")  # the days an account stopped working, kept for it
BAD_PRICE = "Цена партии — в рублях и не меньше нуля, например 50. Пришлите ещё раз:"
_PRICED = re.compile(rf"\s*{costs.AMOUNT}(?=\s|$)", re.IGNORECASE)  # a price, then a space or nothing


def _load() -> dict:
    data = json_file.load_or(PATH, {})
    return {"batches": data.get("batches", {}), "accounts": data.get("accounts", {})}


def _now() -> str:
    return datetime.now().strftime(TIME_FORMAT)


def parse(text: str) -> tuple[str, float | None] | None:
    """(name, price) of «3000 ПродавецX», «3000₽ ПродавецX», «ПродавецX» (no price) or «3000» (named by today); None
    for a negative price or one not in rubles. A price is a number with a space after it: «5sim» is a name."""
    if costs.foreign(text):
        return None
    priced = _PRICED.match(text) and costs.parse(text)
    price, name = priced or (None, " ".join(text.split()))
    if price is not None and price < 0:
        return None
    return name or f"партия {datetime.now():%d.%m.%Y}", price


def record(home: str, name: str, price: float | None):
    """A batch bought for the project in `home`: its price in the project's 💸 Расходы («аккаунты: <name>») too."""
    if price:
        costs.add(home, price, f"аккаунты: {name}")
    add_batch(name, price)


def add_batch(name: str, price: float | None):
    """A batch bought: its price added to what it cost (the same name again: another delivery of it)."""
    data = _load()
    entry = data["batches"].setdefault(name, {"price": 0, "at": _now()})
    entry["price"] = round(entry["price"] + (price or 0), 2)
    json_file.save(PATH, data)


def tag(user_id, batch: str):
    """The account is the batch's; a death or a restriction kept for it before (an account added again) is dropped."""
    tag_all([user_id], batch)


def tag_all(user_ids, batch: str):
    """tag's, of several accounts: the file written once."""
    keys = [str(user_id) for user_id in user_ids if user_id is not None]
    if not keys:
        return
    data = _load()
    for key in keys:
        data["accounts"][key] = {"batch": batch}
    json_file.save(PATH, data)


def _mark(user_id, field: str):
    if user_id is None:
        return
    data = _load()
    entry = data["accounts"].setdefault(str(user_id), {})
    if field not in entry:  # the first time: when it stopped working
        entry[field] = _now()
        json_file.save(PATH, data)


def mark_dead(user_id):
    _mark(user_id, "died")


def mark_restricted(user_id):
    _mark(user_id, "restricted")


def mark_frozen(user_id):
    _mark(user_id, "frozen")


def fallen(directory: str, day: str) -> tuple[int, int, int]:
    """(died, restricted for good, frozen) on `day` ("YYYY-MM-DD") of the workers in `directory` (a project's
    sessions/, its inactive/ too), as the @SpamBot check kept them — the evening's summary's
    (bot/services/digest.py)."""
    kept = _load()["accounts"]
    found = [0, 0, 0]
    for folder in (directory, os.path.join(directory, "inactive")):
        for path in projects.account_files(folder):
            entry = kept.get(str((projects.read_account(path) or {}).get("user_id")), {})
            for i, field in enumerate(FALLEN):
                found[i] += entry.get(field, "").startswith(day)
    return found[0], found[1], found[2]


def _accounts() -> list[dict]:
    """Every worker's .jsession, free or a project's, live or dead (inactive/): its file's name, user id, when added."""
    found = []
    for directory in projects._worker_dirs():
        for alive, folder in ((True, directory), (False, os.path.join(directory, "inactive"))):
            for path in projects.account_files(folder):
                account = projects.read_account(path)
                if account is not None and account.get("user_id") is not None:
                    found.append({"path": path, "file": os.path.basename(path), "user_id": account["user_id"],
                                  "added": datetime.fromtimestamp(account.get("added_at") or 0), "alive": alive})
    return found


def _sends_by_worker(now: datetime) -> dict[str, list[int]]:
    """Each worker's file name -> [its sends, its leads (an answer that is no refusal), its refusals, its sends old
    enough to be seen read (outreach.UNSEEN), those never read] over every project."""
    totals: defaultdict = defaultdict(lambda: [0, 0, 0, 0, 0])
    unseen = (now - outreach.UNSEEN).strftime(TIME_FORMAT)  # compared as text: no send's stamp parsed
    for project in projects.load():
        for send in outreach.all_sends(projects.home(project)):
            total = totals[send["worker"]]
            total[0] += 1
            total[1] += bool(send["reply"] and not send["refused"])
            total[2] += bool(send["reply"] and send["refused"])
            if send.get("msg") and send["at"] <= unseen:
                total[3] += 1
                total[4] += send["read"] is None and not send["reply"]
    return totals


def _paused() -> set[str]:
    """The file names of the workers paused in any project (modules/paused_workers.py)."""
    return {name for project in projects.load() for name in paused_workers.paused(projects.home(project))}


def report(now: datetime | None = None) -> list[dict]:
    """Each batch's numbers (`name`, `price` — None if unknown —, `count`, `alive`, `restricted`, `frozen`, `dead`,
    `sent`, `leads`, `refused`, `aged`: its sends old enough to be seen read, `unseen`: those never read, `paused`: its
    live workers on a pause of the mailing, `spans`: {days: (working then, of those added that long ago)}), the most
    recently added first."""
    now = now or datetime.now()
    data, forever, sends, paused = _load(), restricted_workers.load(), _sends_by_worker(now), _paused()
    frozen = restricted_workers.frozen_paths()
    groups = defaultdict(list)
    for account in _accounts():
        kept = data["accounts"].get(str(account["user_id"]), {})
        account.update(kept)
        if account["alive"]:
            account.pop("died", None)  # logged in again since (by phone: no new tag)
        elif "died" not in kept:
            account["died"] = None  # dead before deaths were kept: its day unknown
        groups[kept.get("batch") or f"{NONE} · {account['added']:%d.%m.%Y}"].append(account)

    rows = []
    for name, accounts in groups.items():
        spans = {}
        for days in SPANS:
            old = [a for a in accounts if (now - a["added"]).days >= days
                   and not (not a["alive"] and a["died"] is None)]
            working = sum(1 for a in old if not any(
                (a.get(field) and (datetime.strptime(a[field], TIME_FORMAT) - a["added"]).days < days)
                for field in FALLEN))
            spans[days] = (working, len(old))
        sent, leads, refused, aged, unseen = (sum(sends[a["file"]][i] for a in accounts if a["file"] in sends)
                                              for i in range(5))
        price = data["batches"].get(name, {}).get("price") or None
        rows.append({"name": name, "price": price, "count": len(accounts), "sent": sent, "leads": leads,
                     "refused": refused, "aged": aged, "unseen": unseen,
                     "paused": sum(a["alive"] and a["file"] in paused for a in accounts),
                     "alive": sum(a["alive"] for a in accounts),
                     "restricted": sum(a["alive"] and a["path"] in forever - frozen for a in accounts),
                     "frozen": sum(a["alive"] and a["path"] in frozen for a in accounts),
                     "dead": sum(not a["alive"] for a in accounts), "spans": spans,
                     "first": min(a["added"] for a in accounts)})
    return sorted(rows, key=lambda row: row["first"], reverse=True)


def lines(rows: list[dict]) -> list[str]:
    """The batches as the 🏷 Партии screen shows them (HTML-free: the caller escapes), a block each."""
    blocks = []
    for row in rows:
        spans = " · ".join(f"через {days} дн. работают {working}/{of}" for days, (working, of) in row["spans"].items()
                           if of)
        price = row["price"]
        costs = [f"{outreach.money(price / row['count'])} за аккаунт",
                 *([f"CPM {outreach.money(round(price / row['sent'] * 1000, 2))}"] if row["sent"] else []),
                 *([f"CPL {outreach.money(round(price / row['leads'], 2))}"] if row["leads"] else [])] if price else []
        blocks.append("\n".join([
            f"🏷 {row['name']} — {row['count']} шт" + (f" · 💸 {outreach.money(price)}" if price else ""),
            f"    ✅ работают {row['alive'] - row['restricted'] - row['frozen']} · ⛔ {row['restricted']}"
            + (f" · 🥶 {row['frozen']}" if row["frozen"] else "") + f" · 💀 {row['dead']}"
            + (f" · {spans}" if spans else ""),
            f"    📨 Sent {row['sent']} · 💬 Leads {row['leads']}" + (f" · {' · '.join(costs)}" if costs else ""),
            *([f"    {outreach.NOT_INTERESTED} {outreach.pct(row['refused'], row['sent'])}"
               + (f" · 🙈 Unread {outreach.UNSEEN_DAYS}d {outreach.pct(row['unseen'], row['aged'])}"
                  if row["aged"] else "")
               + (f" · ⏸ на паузе {row['paused']}" if row["paused"] else "")] if row["sent"] else []),
        ]))
    return blocks
