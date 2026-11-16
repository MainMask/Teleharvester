"""How long proxies bought on proxy6.net are paid for, from its API (https://proxy6.net/en/developers): the account's
key in .env (PROXY6_API_KEY); the dates kept by modules/proxy_status.set_until."""
import datetime
import os

import aiohttp

from modules.proxy_status import name
from modules.types.proxy import Proxy

API = "https://px6.link/api/{key}/getproxy"
TIMEOUT = 30  # seconds


def key() -> str:
    """The API key; "" without one: no proxy's term is asked."""
    return os.getenv("PROXY6_API_KEY", "").strip()


def parse(data: dict) -> dict:
    """{(host, port, user or None): the day it is paid till} of getproxy's answer; ValueError for an error's."""
    if not isinstance(data, dict) or data.get("status") != "yes":
        error = data.get("error") if isinstance(data, dict) else None
        raise ValueError(f"proxy6: {error or 'неверный ответ'}")
    items = data.get("list") or {}
    found = {}
    for item in items.values() if isinstance(items, dict) else items:
        try:
            found[item["host"], int(item["port"]), item.get("user") or None] = \
                datetime.date.fromisoformat(item["date_end"][:10])
        except (KeyError, TypeError, ValueError):  # an item it describes otherwise: not one of ours to date
            continue
    return found


async def fetch(api_key: str) -> dict:
    """The account's proxies, every one (expired too: told as such), as parse gives them."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as session:
        async with session.get(API.format(key=api_key), params={"state": "all"}) as response:
            return parse(await response.json(content_type=None))


def dates_of(proxies: list[Proxy], found: dict) -> dict:
    """{proxy_status.name: date} of the `proxies` proxy6 has (by host, port and login: its type may be "auto")."""
    return {name(proxy): found[proxy.ip, proxy.port, proxy.user or None] for proxy in proxies
            if (proxy.ip, proxy.port, proxy.user or None) in found}
