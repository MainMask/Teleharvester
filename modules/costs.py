"""💸 A project's expenses (📈 Итоги → 💸 Расходы): what was spent on it — accounts, proxies, anything — as typed,
an amount and a note each, in its costs.jsonl. A negative amount corrects an earlier one. What a client costs is
reckoned from them against the mailing's numbers (modules/outreach.economy)."""
import os
import re
from datetime import datetime

from modules import json_file

NAME = "costs.jsonl"
_ENTRY = re.compile(r"\s*([-+]?\d+(?:[.,]\d+)?)\s*(.*)", re.DOTALL)


def parse(text: str) -> tuple[float, str] | None:
    """(amount, note) of «3000 20 аккаунтов», «-500 ошибка», «1500,50»; None if it doesn't start with a number other
    than 0."""
    found = _ENTRY.fullmatch(text or "")
    if not found:
        return None
    amount = float(found[1].replace(",", "."))
    return (amount, " ".join(found[2].split())) if amount else None


def add(home: str, amount: float, note: str):
    json_file.append_line(os.path.join(home, NAME), {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                                     "amount": amount, "note": note})


def load(home: str) -> list[dict]:
    """The entries in order; a line cut by a crash is skipped."""
    return json_file.load_lines(os.path.join(home, NAME))


def total(entries: list[dict]) -> float:
    return round(sum(entry["amount"] for entry in entries), 2)
