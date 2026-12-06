"""The countries of a project's proxies — where their exit IPs are, as Telegram sees them — and its accounts moved onto
proxies of their numbers' countries: after 🌐 Прокси, and after accounts are added (bot/routers/accounts/proxies.py,
rebalance_now).

A proxy's country: ipinfo.io asked through the proxy itself (https://ipinfo.io/country → "RU"), so the service sees the
proxy's exit IP only — no account, no login. Kept in projects/<id>/proxies_geo.json by proxy (scheme://user@ip:port,
no password: a rotating provider's one host:port has many logins); a check that failed is not kept, it is tried again
RETRY_AFTER later. A full check (check_all: 📶 in 🌐 Прокси, and daily) asks ipinfo.io/json and opens a connection to
Telegram through each proxy: its state, ping, exit IP and provider kept in modules/proxy_status.py, its country here.

The accounts: on the project's pool (proxies.txt) only — the permanently restricted ones on their own proxies stay
(functions/spamblock.rehome), a `.session` worker keeps no proxy —, each onto a proxy of its number's country
(modules/phone_countries.country_of), at most ACCOUNTS_PER_PROXY a proxy; one with no such proxy free stays where it
is and is told, so proxies of its country can be added. An account already on a proxy of its country never moves,
nor one on a proxy whose country could not be told: it may well be its own.
"""
import asyncio
import datetime
import json
import math
import os
import re
import ssl
import time
from collections import Counter

from python_socks import ProxyType
from python_socks.async_.asyncio import Proxy as SocksProxy

from modules import json_file, phone_countries, projects, proxy_status, restricted_workers, tdata_import
from modules.registry import PROXIES
from modules.proxy_status import name as _name  # the proxy in the cache
from modules.types.proxy import ACCOUNTS_PER_PROXY, Proxy

GEO_NAME = "proxies_geo.json"  # in the project's folder
HOST, PATH = "ipinfo.io", "/country"
TIMEOUT = 15  # seconds for one proxy's check
AT_ONCE = 5  # proxies checked side by side
RETRY_AFTER = 6 * 3600  # seconds before a proxy whose check failed is checked again
TELEGRAM = ("149.154.167.50", 443)  # a Telegram data centre (DC2): a check's ping

_failed: dict[str, float] = {}  # proxy -> when its check last failed (time.monotonic): in memory, a restart retries
_TYPES = {"socks5": ProxyType.SOCKS5, "socks4": ProxyType.SOCKS4, "http": ProxyType.HTTP}
_CODE = re.compile(rb"(?m)^([A-Z]{2})\s*$")  # a body of its own line: plain, or a chunk of a chunked one


def _socks(proxy: Proxy) -> SocksProxy:
    return SocksProxy(_TYPES[proxy.proxy_type], proxy.ip, proxy.port, proxy.user or None, proxy.password or None)


async def _fetch(proxy: Proxy, path: str = PATH) -> bytes:
    """The service's raw HTTP answer to `path`, asked through `proxy`."""
    sock = await _socks(proxy).connect(HOST, 443, timeout=TIMEOUT)
    try:
        reader, writer = await asyncio.open_connection(sock=sock, ssl=ssl.create_default_context(),
                                                       server_hostname=HOST)
    except BaseException:  # the TLS handshake failed: the proxy's socket is no stream's yet, closed here
        sock.close()
        raise
    try:
        writer.write(f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\nUser-Agent: curl/8.0\r\nAccept: */*\r\n"
                     "Connection: close\r\n\r\n".encode())
        await writer.drain()
        return await reader.read()  # to its end (Connection: close): headers and body may come apart
    finally:
        writer.close()


def _country(response: bytes) -> str | None:
    """The country code of a 200 answer; None for any other."""
    head, _, body = response.partition(b"\r\n\r\n")
    if not re.match(rb"HTTP/1\.[01] 200", head):
        return None
    found = _CODE.search(body)
    return found.group(1).decode() if found else None


async def lookup(proxy: Proxy) -> str | None:
    """The proxy's exit country ("RU"); None if it could not be told (a dead proxy, the service refusing)."""
    try:
        return _country(await asyncio.wait_for(_fetch(proxy), TIMEOUT))
    except Exception:
        return None


def _info(response: bytes) -> dict | None:
    """{"ip", "country", "org"} of a 200 answer to /json (its body plain, or chunked); None for any other."""
    head, _, body = response.partition(b"\r\n\r\n")
    if not re.match(rb"HTTP/1\.[01] 200", head):
        return None
    if re.search(rb"(?im)^transfer-encoding:\s*chunked", head):
        whole = b""
        try:
            while (size := int(body.partition(b"\r\n")[0].split(b";")[0].strip() or b"0", 16)) > 0:
                body = body.partition(b"\r\n")[2]
                whole, body = whole + body[:size], body[size + 2:]
        except ValueError:  # a chunk's size not a number: an answer cut or garbled on the way
            return None
        body = whole
    try:
        found = json.loads(body)
    except ValueError:
        return None
    return {key: found.get(key) for key in ("ip", "country", "org")} if isinstance(found, dict) else None


async def _ping(proxy: Proxy) -> int:
    """Milliseconds to open a connection to Telegram through `proxy`: what the accounts' clients do."""
    start = time.monotonic()
    sock = await _socks(proxy).connect(*TELEGRAM, timeout=TIMEOUT)
    sock.close()
    return round((time.monotonic() - start) * 1000)


async def check(proxy: Proxy) -> dict:
    """The proxy as it is now: {"state" (proxy_status OK, NO_TG, DEAD), "ping", "ip", "org", "country"}."""
    async def tried(coroutine):
        try:
            return await asyncio.wait_for(coroutine, TIMEOUT)
        except Exception:  # a dead proxy, a refusal, a timeout
            return None

    response, ping = await asyncio.gather(tried(_fetch(proxy, "/json")), tried(_ping(proxy)))
    info = (_info(response) if response else None) or {}
    state = proxy_status.OK if ping is not None else proxy_status.NO_TG if info else proxy_status.DEAD
    return {"state": state, "ping": ping, **{key: info.get(key) for key in ("ip", "org", "country")}}


async def check_all(home: str, proxies: list[Proxy]) -> dict:
    """Every proxy checked now (AT_ONCE at a time), kept (proxy_status) with its time, its country found kept too
    (a newer one over the one before). {proxy.key(): its check}."""
    semaphore = asyncio.Semaphore(AT_ONCE)

    async def one(proxy):
        async with semaphore:
            return await check(proxy)

    unique = list({proxy.key(): proxy for proxy in proxies}.values())
    results = await asyncio.gather(*map(one, unique))
    at = datetime.datetime.now().isoformat(timespec="minutes")
    proxy_status.save_checks(home, {_name(proxy): {**{key: result[key] for key in ("state", "ping", "ip", "org")},
                                                   "at": at} for proxy, result in zip(unique, results, strict=True)})
    if found := {_name(proxy): result["country"]
                 for proxy, result in zip(unique, results, strict=True) if result["country"]}:
        json_file.save(_path(home), {**known_countries(home), **found})
    return {proxy.key(): result for proxy, result in zip(unique, results, strict=True)}


def _path(home: str) -> str:
    return os.path.join(home, GEO_NAME)


def known_countries(home: str) -> dict:
    """The countries found so far; {} for a broken file (edited by hand): checked again rather than break a screen."""
    return json_file.load_or(_path(home), {})


def cached(home: str, proxy: Proxy | None, found: dict | None = None) -> str | None:
    """The proxy's country as last found, without asking (a card); None for none, or no project's (`home` None:
    the personal accounts). `found`: known_countries(home), if the caller asks of many proxies."""
    if proxy is None or not home:
        return None
    return (known_countries(home) if found is None else found).get(_name(proxy))


def first_of(home: str, proxies: list[Proxy], country: str | None) -> list[Proxy]:
    """`proxies` for a new account (modules/login.role_proxy): the ones that answered at their last check first, of
    them the ones of `country` (as last found) first; a dead one last, still taken when no other has a place."""
    known, dead = known_countries(home), proxy_status.dead(home, proxies)
    return sorted(proxies, key=lambda proxy: (proxy.key() in dead,
                                              bool(country) and known.get(_name(proxy)) != country))


def wait_minutes(count: int) -> int:
    """At most how long `count` proxies take to check (AT_ONCE at a time, TIMEOUT each), in whole minutes."""
    return math.ceil(math.ceil(count / AT_ONCE) * TIMEOUT / 60)


async def countries(home: str, proxies: list[Proxy], before=None) -> dict:
    """{proxy.key(): its country or None} of `proxies`: the ones not known yet checked now (AT_ONCE at a time), but
    one that failed less than RETRY_AFTER ago (a dead proxy must not hold every login and import up).
    `before(count)`, awaited only when some are checked — how many —: to say why the wait."""
    known, now = known_countries(home), time.monotonic()
    missing = list({_name(proxy): proxy for proxy in proxies
                    if _name(proxy) not in known and now - _failed.get(_name(proxy), -RETRY_AFTER) >= RETRY_AFTER}
                   .values())
    if missing:
        if before is not None:
            await before(len(missing))
        semaphore = asyncio.Semaphore(AT_ONCE)

        async def one(proxy):
            async with semaphore:
                return await lookup(proxy)

        results = await asyncio.gather(*map(one, missing))
        _failed.update((_name(proxy), now) for proxy, code in zip(missing, results, strict=True) if not code)
        found = {_name(proxy): code for proxy, code in zip(missing, results, strict=True) if code}
        if found:
            known = {**known_countries(home), **found}
            json_file.save(_path(home), known)
    return {proxy.key(): known.get(_name(proxy)) for proxy in proxies}


async def ensure(home: str, before=None):
    """The countries of the project's pool known before a new account takes one of its proxies (role_proxy reads
    them), so its first login is from its own country's IP; a broken list is told where it is used. `before`: as
    countries'."""
    try:
        pool = tdata_import.load_proxies(projects.proxies_path(home))
    except ValueError:
        return
    await countries(home, pool, before)


def plan(accounts: dict, pool: list[Proxy], found: dict, busy=(), dead=()) -> dict:
    """Where the accounts go: `accounts` {path: (its country or None, its proxy or None)}, the ones on the pool;
    `found` {proxy.key(): country or None} (countries). The ones on a proxy of another country (of a known
    country), or on none (of any, not `busy`), give their places up, then each takes the least used proxy of its
    country with a place free;
    one with none goes back to its proxy (or, taken meanwhile or on none, to any with a place: a proxy of another
    country is better than the server's IP) and is told among "unmatched" — its country's proxies wanted, it moves
    onto one once there is —, or among "unplaced" when no proxy has a place.
    So two accounts on each other's country's proxies, both full, change places. No one goes onto a `dead` proxy
    (its key: no answer at its last check, proxy_status.dead), and one on a dead proxy of its country moves off it
    onto a live one of its country with a place — never onto another country's: else it stays, among "stranded".
    Returns {"moves": {path: Proxy}, "unmatched": Counter(country), "unplaced": Counter(country), "busy": [paths],
    "stranded": [paths]}."""
    keys = {proxy.key() for proxy in pool}
    load = Counter(proxy.key() for _, proxy in accounts.values() if proxy is not None and proxy.key() in keys)

    def misplaced(path):
        """On no proxy (of any country, or none known), or of a known country on a dead one or on one known to be
        of another: one whose proxy's country could not be told may well be on its own — not moved for it."""
        country, proxy = accounts[path]
        return proxy is None or bool(country) and (proxy.key() in dead or found.get(proxy.key()) not in (None, country))

    waiting = [path for path in sorted(accounts) if misplaced(path)]
    # the ones with no proxy last: they take only places left free, never one given up by an account that, finding
    # no proxy of its country, must have it back
    movable = sorted((path for path in waiting if path not in busy), key=lambda path: accounts[path][1] is None)
    for path in movable:
        if (proxy := accounts[path][1]) is not None:
            load[proxy.key()] -= 1

    def least(candidates):
        return min(candidates, key=lambda proxy: load[proxy.key()], default=None)

    moves: dict = {}
    unmatched: Counter = Counter()
    unplaced: Counter = Counter()
    for path in movable:
        country, old = accounts[path]
        target = country and least(p for p in pool if found.get(p.key()) == country and p.key() not in dead
                                   and load[p.key()] < ACCOUNTS_PER_PROXY)
        if not target:
            if old is not None and load[old.key()] < ACCOUNTS_PER_PROXY:
                target = old
            else:  # on none, or its place taken by one of the country: any place free (as many as were given up)
                target = least(p for p in pool if p.key() not in dead and load[p.key()] < ACCOUNTS_PER_PROXY) or old
            # one on a dead proxy of its own country is on its country's still: told among "stranded" only
            if target is None:
                unplaced[country] += 1
            elif found.get(target.key()) != country or not country:
                unmatched[country] += 1
        if target is not None:
            load[target.key()] += 1
        if (target and target.key()) != (old and old.key()):
            moves[path] = target
    held = [path for path in waiting if path in busy]
    stranded = [path for path in sorted(accounts) if path not in held
                and (proxy := moves.get(path, accounts[path][1])) is not None and proxy.key() in dead]
    return {"moves": moves, "unmatched": +unmatched, "unplaced": +unplaced, "busy": held, "stranded": stranded}


ALL_MATCH = "🌍 Страны воркеров и прокси совпадают."  # report's when there was nothing to do or tell


def _by_country(counts: Counter) -> str:
    """«🇷🇺 Россия — 2, ❔ — 1»: the accounts by their numbers' countries (❔: none known)."""
    return ", ".join(f"{phone_countries.label(code)} — {count}" for code, count in Counter(counts).most_common())


def report(result: dict, unknown: int) -> str:
    """What rebalance did, in a few lines; `unknown`: the pool's proxies whose country could not be told."""
    unplaced = result.get("unplaced", {})
    if not (result["moves"] or result["unmatched"] or unplaced or result["busy"] or result["stranded"] or unknown):
        return ALL_MATCH
    lines = [f"🌍 Прокси по странам: пересажено воркеров — {len(result['moves'])}."]
    if result["unmatched"]:
        lines.append(f"⚠️ На прокси другой страны: {_by_country(result['unmatched'])}. Желательно, чтобы страны "
                     f"совпадали: добавьте прокси этих стран («{PROXIES}») — бот пересадит сам.")
    if unplaced:
        lines.append(f"⚠️ Остались без прокси: {_by_country(unplaced)} — свободных мест на прокси нет, добавьте прокси "
                     f"(«{PROXIES}»).")
    if result["busy"]:
        lines.append(f"⏳ Заняты сейчас: {len(result['busy'])} — пересадятся в следующий раз.")
    if result["stranded"]:
        lines.append(f"❌ На неотвечающих прокси остались воркеров: {len(result['stranded'])} — нет свободного живого "
                     f"прокси их страны, добавьте прокси: «{PROXIES}».")
    if unknown:
        lines.append(f"⚠️ Не удалось узнать страну прокси: {unknown} (не отвечает?) — воркеров на них не трогаю, "
                     "проверю позже (через 6 ч).")
    return "\n".join(lines)


def lists(home: str) -> tuple[list[Proxy], list[Proxy]]:
    """(the project's pool, its proxies for the restricted); ValueError for one edited badly."""
    return (tdata_import.load_proxies(projects.proxies_path(home)),
            tdata_import.load_proxies(projects.restricted_proxies_path(home)))


def moves_by_country(home: str | None, path: str, proxy: Proxy) -> bool:
    """rebalance moves the account (`path`, on `proxy`) by its country: on the project's pool, not one of the
    restricted kept on their own proxies (a list for them set). No for a personal one (`home` None) or a list broken."""
    if not home:
        return False
    try:
        pool, spare = lists(home)
    except ValueError:
        return False
    return proxy.key() in {other.key() for other in pool} and not (spare and path in restricted_workers.load())


async def rebalance(storage, in_use=set, before=None) -> str:
    """The project's accounts onto proxies of their countries (see the module's doc), but the `in_use()` ones —
    asked after the countries are checked, right before the moves, as an account may be taken meanwhile. The
    report, or "" without a proxy list. `before`: as countries'."""
    try:
        pool, _ = lists(storage.home)
        found = await countries(storage.home, pool, before) if pool else {}
        # read again: a list sent while the countries were checked replaced this one (its new proxies' countries
        # unknown till the next check: no one moves onto them now)
        pool, spare = lists(storage.home)
    except ValueError as err:  # a list edited by hand
        return f"⚠️ Страны прокси не сверены: {err}. Исправьте: «{PROXIES}»."
    if not pool:
        return ""
    found = {proxy.key(): found.get(proxy.key()) for proxy in pool}
    # the accounts as they are now — another rebalance may have moved some while the countries were checked —, and
    # no await from here to the moves: none is taken or moved in between
    # the restricted ones go on their own proxies (rehome), never by country: one still on the pool, not moved there
    # yet, is counted as no country's — it takes its place, and moves not
    aside = restricted_workers.load() if spare else set()
    keys = {proxy.key() for proxy in pool}
    accounts = {path: (None if path in aside else phone_countries.country_of(js.account.account.phone_number),
                       js.account.proxy)
                for path, js in storage.jsessions_paths.items()
                if (js.account.proxy is None and path not in aside)
                or (js.account.proxy is not None and js.account.proxy.key() in keys)}
    result = plan(accounts, pool, found, in_use(), proxy_status.dead(storage.home, pool))
    for path, proxy in result["moves"].items():
        storage.set_proxy(path, proxy)
    return report(result, sum(code is None for code in found.values()))


def summary(home: str, proxies: list[Proxy]) -> str:
    """The proxies by country as last found — "🇷🇺 5 · 🇰🇿 2 · ❔ 1" —, for 🌐 Прокси; "" with none known yet."""
    known = known_countries(home)
    counts = Counter(known.get(_name(proxy)) for proxy in proxies)
    if not any(code for code in counts):
        return ""
    return " · ".join(f"{phone_countries.flag(code)} {count}"
                      for code, count in sorted(counts.items(), key=lambda row: (row[0] is None, -row[1])))
