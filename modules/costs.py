"""💸 A project's expenses (📈 Итоги → 💸 Расходы): what was spent on it — accounts, proxies, anything — as typed,
an amount and a note each, in its costs.jsonl. A negative amount corrects an earlier one. What a client costs is
reckoned from them against the mailing's numbers (modules/outreach.economy)."""
import os
import re
from datetime import datetime

from modules import json_file

NAME = "costs.jsonl"
# an amount in rubles: «3000», «3000₽», «₽3000», «3000 р.», «3000 руб» (its sign a word of its own: «5 рынков» is 5)
AMOUNT = r"₽?\s*([-+]?\d+(?:[.,]\d+)?)(?:\s*(?:₽|руб\.?|р\.?)(?=\s|$))?"
_ENTRY = re.compile(rf"\s*{AMOUNT}\s*(.*)", re.DOTALL | re.IGNORECASE)
_FOREIGN = re.compile(r"\s*(?:[$€£]|[-+]?\d+(?:[.,]\d+)?\s*(?:[$€£]|(?:usd|eur|евро|долл\w*)(?=[\s.]|$)))",
                      re.IGNORECASE)


def foreign(text: str) -> bool:
    """The amount in another currency than rubles: «50$», «$50», «50 USD», «50 евро»."""
    return bool(_FOREIGN.match(text or ""))


def amount(text: str) -> float | None:
    """A lone amount in rubles: «1500», «1 500,50», «1500₽», «1500 р.»; None of anything else, another currency too."""
    found = re.fullmatch(AMOUNT, (text or "").replace(" ", ""), re.IGNORECASE)
    return float(found[1].replace(",", ".")) if found else None


def parse(text: str) -> tuple[float, str] | None:
    """(amount, note) of «3000 20 аккаунтов», «3000₽ прокси», «-500 ошибка», «1500,50»; None if it doesn't start with
    a number other than 0, or its currency isn't rubles (all is counted in rubles, as Toolsy's payments)."""
    found = _ENTRY.fullmatch(text or "")
    if not found or foreign(text):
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
