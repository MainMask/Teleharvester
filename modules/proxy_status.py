"""A project's proxies' state as last found — alive or not, their ping to Telegram, exit IP and provider (checked by
modules/proxy_geo.check_all) — and how long each is paid for (proxy6.net's API: modules/proxy6.py, or typed in by
📅 Срок). Kept in the project's folder by proxy (name: scheme://user@ip:port, the password as a short hash); read
offline, for 🌐 Прокси and the accounts' cards."""
import datetime
import hashlib
import os
import re

from modules import json_file
from modules.types.proxy import Proxy

STATUS_NAME = "proxies_status.json"  # {name: {"state", "ping", "ip", "org", "at"}}
EXPIRY_NAME = "proxies_expiry.json"  # {name: {"until": "YYYY-MM-DD", "source": PROXY6 | MANUAL}}
OK, NO_TG, DEAD = "ok", "no_tg", "dead"  # Telegram reached; the proxy answers, Telegram does not; no answer at all
ICONS = {OK: "✅", NO_TG: "⚠️", DEAD: "❌", None: "❔"}  # None: not checked yet
PROXY6, MANUAL = "proxy6", "manual"
SOON = 3  # days left from which a proxy's term is told as ending


def name(proxy: Proxy) -> str:
    """The proxy in the project's files: its password as a short hash, never itself — a provider may pick the exit's
    country by the password (`pass_country-kz`), so two that differ by it alone are two proxies."""
    tail = f"#{hashlib.sha256(proxy.password.encode()).hexdigest()[:8]}" if proxy.password else ""
    return f"{proxy.proxy_type}://{proxy.user or ''}@{proxy.ip}:{proxy.port}{tail}"


def _load(home: str, file: str) -> dict:
    """{} without a project's folder (the personal accounts) or for a broken file (edited by hand)."""
    return json_file.load_or(os.path.join(home, file), {}) if home else {}


def statuses(home: str) -> dict:
    return _load(home, STATUS_NAME)


def status(home: str, proxy: Proxy | None, known: dict | None = None) -> dict:
    """The proxy's last check ({} for none yet). `known`: statuses(home), if the caller asks of many proxies."""
    if proxy is None:
        return {}
    return (statuses(home) if known is None else known).get(name(proxy), {})


def save_checks(home: str, found: dict):
    """The checks just made ({name: its status}) over the ones before."""
    json_file.save(os.path.join(home, STATUS_NAME), {**statuses(home), **found})


def dead(home: str, proxies: list[Proxy]) -> set:
    """The keys of the `proxies` that did not answer at their last check: no account is moved onto one."""
    known = statuses(home)
    return {proxy.key() for proxy in proxies if known.get(name(proxy), {}).get("state") == DEAD}


def expiry(home: str) -> dict:
    return _load(home, EXPIRY_NAME)


def until(home: str, proxy: Proxy | None, known: dict | None = None) -> tuple[datetime.date | None, str]:
    """(the day the proxy is paid till, where it is from); (None, "") if not known. `known`: expiry(home), if the
    caller asks of many proxies."""
    entry = (expiry(home) if known is None else known).get(name(proxy), {}) if proxy is not None else {}
    try:
        return datetime.date.fromisoformat(entry["until"]), entry.get("source", MANUAL)
    except (KeyError, TypeError, ValueError):
        return None, ""


def set_until(home: str, dates: dict, source: str):
    """{name: date} kept as paid till, from `source`."""
    kept = {key: {"until": day.isoformat(), "source": source} for key, day in dates.items()}
    json_file.save(os.path.join(home, EXPIRY_NAME), {**expiry(home), **kept})


def term(day: datetime.date | None, today: datetime.date) -> str:
    """"⏳ 12 дн.", "⏳ сегодня", "⛔ истёк"; "" if not known."""
    if day is None:
        return ""
    left = (day - today).days
    return "⛔ истёк" if left < 0 else "⏳ сегодня" if left == 0 else f"⏳ {left} дн."


def ending(day: datetime.date | None, today: datetime.date) -> bool:
    """Paid for SOON days or less (or no more)."""
    return day is not None and (day - today).days <= SOON


def _day(token: str, today: datetime.date) -> datetime.date:
    """A number of days from today, or a date: 15.12.2026 or 2026-12-15."""
    if token.isdigit():
        return today + datetime.timedelta(days=int(token))
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(token, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"не понимаю срок «{token}»: число дней или дата 15.12.2026")


def _address(token: str) -> str:
    """ip:port of `ip:port`, of a proxy's URL too (scheme://user:pass@ip:port)."""
    return token.rpartition("://")[2].rpartition("@")[2]


def parse_term(text: str, proxies: list[Proxy], today: datetime.date) -> tuple[dict, bool]:
    """📅 Срок's message: one number of days or date — for every proxy (True) —, or a line `ip:port срок` a proxy
    (False). ({name: date}, every); ValueError for a line not understood or a proxy not in `proxies`."""
    lines = [line.split() for line in text.splitlines() if line.strip()]
    if len(lines) == 1 and len(lines[0]) == 1:
        day = _day(lines[0][0], today)
        return {name(proxy): day for proxy in proxies}, True
    dates: dict = {}
    for parts in lines:
        if len(parts) != 2:
            raise ValueError(f"нужно «ip:port срок»: «{' '.join(parts)}»")
        address, day = _address(parts[0]), _day(parts[1], today)
        matched = [proxy for proxy in proxies if f"{proxy.ip}:{proxy.port}" == address]
        if not re.fullmatch(r"\S+:\d+", address) or not matched:
            raise ValueError(f"нет такого прокси в списках: «{parts[0]}»")
        dates.update((name(proxy), day) for proxy in matched)
    return dates, False
