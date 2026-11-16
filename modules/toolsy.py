"""Payments taken by Toolsy bots (@toolsy_bot), from its API (https://docs.toolsy.bot/): the account's key in .env
(TOOLSY_API_KEY), which sees every Toolsy project of the account; each project here takes the payments of the Toolsy
projects chosen for it (CHOSEN_NAME in its folder), each payer by their Telegram ID matched to the mailing's sends by
modules/outreach.sync_payments."""
import os
from datetime import datetime

import aiohttp

from modules import json_file

API = "https://api.toolsy.bot/v1/"
PAGE = 45  # items per request: the API's most
TIMEOUT = 30  # seconds, per request
CHOSEN_NAME = "toolsy.json"  # in a project's folder: {"projects": [Toolsy project ids]}


def key() -> str:
    """The API key; "" without one: no payment is asked."""
    return os.getenv("TOOLSY_API_KEY", "").strip()


def _page(data) -> tuple[list, int]:
    """(a page's items, the last page's number); ValueError for an error's answer."""
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        message = data.get("message") if isinstance(data, dict) else None
        raise ValueError(f"Toolsy: {message or 'неверный ответ'}")
    return data["data"], int((data.get("pagination") or {}).get("lastPage") or 1)


def parse(data: dict) -> tuple[list[dict], int]:
    """(its payments, each {"user": Telegram ID, "amount", "currency", "at": aware datetime, "project": Toolsy's};
    the last page's number) of a page of /v1/payments. A payment by no Telegram user (MAX, the web) is left out."""
    items, last = _page(data)
    payments = []
    for item in items:
        try:
            visit = item["invoice"]["visit"]
            payments.append({"user": int(visit["client"]["tgId"]),
                             "amount": float(item["amountGross"]),
                             "currency": (item.get("currency") or {}).get("code") or "",
                             "at": datetime.fromisoformat(item["createdAt"].replace("Z", "+00:00")),
                             "project": str((visit.get("project") or {}).get("id") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    return payments, last


def parse_projects(data: dict) -> tuple[list[dict], int]:
    """(its projects, each {"id", "name", "bot": its bot's username}; the last page's number) of /v1/projects'."""
    items, last = _page(data)
    return [{"id": str(item["id"]), "name": item.get("name") or "", "bot": item.get("botTgUsername") or ""}
            for item in items if isinstance(item, dict) and item.get("id")], last


async def _all(api_key: str, path: str, params: dict, parse_page) -> list:
    """Every page's items, as `parse_page` gives them."""
    items, page = [], 1
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT),
                                     headers={"x-api-key": api_key}) as session:
        while True:
            async with session.get(API + path, params={**params, "page": page, "pageSize": PAGE}) as response:
                found, last = parse_page(await response.json(content_type=None))
            items += found
            if page >= last:
                return items
            page += 1


async def fetch(api_key: str) -> list[dict]:
    """Every completed payment the key sees, as parse gives them (a refunded one is not: it is "refunded" then)."""
    return await _all(api_key, "payments", {"status": "completed"}, parse)


async def fetch_projects(api_key: str) -> list[dict]:
    """Every Toolsy project the key sees, as parse_projects gives them."""
    return await _all(api_key, "projects", {}, parse_projects)


def chosen(home: str) -> list[str]:
    """The Toolsy projects chosen for the project in `home`; [] if none (a file edited badly: none)."""
    data = json_file.load_or(os.path.join(home, CHOSEN_NAME), {})
    found = data.get("projects") if isinstance(data, dict) else None
    return [str(item) for item in found] if isinstance(found, list) else []


def toggle(home: str, project: str) -> list[str]:
    """The Toolsy project chosen for it, or no longer; the choice after."""
    now = chosen(home)
    now = [item for item in now if item != project] if project in now else [*now, project]
    json_file.save(os.path.join(home, CHOSEN_NAME), {"projects": now})
    return now


def projects_for(home: str, seen: list[dict]) -> list[str] | None:
    """The Toolsy projects whose payments the project takes: its chosen, else the only one the key sees (`seen`);
    None if it must choose (several, none chosen)."""
    return chosen(home) or ([seen[0]["id"]] if len(seen) == 1 else None)
