"""🌐 Прокси' check: every project's proxies (its pool and its restricted workers' own) checked through themselves
(modules/proxy_geo.check_all), with proxy6.net's terms — by 📶 Проверить, and once a day by itself (not again within a
day of the last check, 📶's too: kept in modules/proxy_status, so a restart doesn't check twice). Both move the
accounts on dead proxies onto live ones of their countries (bot/routers/accounts/proxies.rebalance_now). The daily one
tells every admin of the proxies dead, not reaching Telegram or paid for SOON days or less, proxy6.net's terms not got,
the accounts moved — only when something is new since it last told (ALERTED_NAME): nothing when all is well or as
told before."""
import datetime
import html
import os

from bot.services import periodic
from bot.services.admins import tell
from bot.services.screens import head, project_name
from modules import json_file, projects, proxy6, proxy_geo, proxy_status, tdata_import
from modules.registry import menu_path

ROUND = 3600  # seconds between checks for a project due
EVERY = datetime.timedelta(days=1)
ALERTED_NAME = "proxies_alerted.json"  # in the project's folder: the problems last told

_running: set[str] = set()  # the projects' folders whose proxies are being checked now


def proxies_of(home: str) -> tuple[list, list]:
    """(the project's pool, its proxies for the restricted); ValueError for a list edited badly."""
    return (tdata_import.load_proxies(projects.proxies_path(home)),
            tdata_import.load_proxies(projects.restricted_proxies_path(home)))


def running(home: str) -> bool:
    return home in _running


async def refresh(home: str, proxies: list) -> str:
    """Every proxy checked now and proxy6.net's terms asked (with its key in .env). "" or why the terms were not."""
    _running.add(home)
    try:
        await proxy_geo.check_all(home, proxies)
        if not (key := proxy6.key()):
            return ""
        try:
            found = await proxy6.fetch(key)
        except Exception as err:  # its site down, a wrong key: the checks are kept all the same
            return f"⚠️ Сроки с proxy6.net не получены: {str(err) or type(err).__name__}"
        proxy_status.set_until(home, proxy6.dates_of(proxies, found), proxy_status.PROXY6)
        return ""
    finally:
        _running.discard(home)


def due(home: str, proxies: list, now: datetime.datetime) -> bool:
    """Some proxy not checked for a day (or never)."""
    known = proxy_status.statuses(home)
    for proxy in proxies:
        try:
            if now - datetime.datetime.fromisoformat(known[proxy_status.name(proxy)]["at"]) >= EVERY:
                return True
        except (KeyError, TypeError, ValueError):
            return True
    return False


def problems(home: str, proxies: list, today: datetime.date, note: str) -> set[str]:
    """What is wrong now, each proxy's by its name: "dead:…", "no_tg:…", "ending:…"; "proxy6" for its terms not got
    (`note`, refresh's)."""
    found = {f"{state}:{proxy_status.name(proxy)}" for proxy in proxies
             if (state := proxy_status.status(home, proxy).get("state")) in (proxy_status.DEAD, proxy_status.NO_TG)}
    found |= {f"ending:{proxy_status.name(proxy)}" for proxy in proxies
              if proxy_status.ending(proxy_status.until(home, proxy)[0], today)}
    return found | ({"proxy6"} if note else set())


def _told(home: str) -> set[str]:
    return set(json_file.load_or(os.path.join(home, ALERTED_NAME), []))


def alert(home: str, proxies: list, today: datetime.date) -> str:
    """What is wrong with the proxies (HTML), "" if nothing."""
    states = [proxy_status.status(home, proxy).get("state") for proxy in proxies]
    parts = [f"{proxy_status.ICONS[state]} {what}: {states.count(state)}"
             for state, what in ((proxy_status.DEAD, "не отвечают"), (proxy_status.NO_TG, "без доступа к Telegram"))
             if state in states]
    if ending := sum(proxy_status.ending(proxy_status.until(home, proxy)[0], today) for proxy in proxies):
        parts.append(f"⏳ истекают за ≤{proxy_status.SOON} дн. или истекли: {ending}")
    return " · ".join(parts)


async def run_due(bot, workspaces, admins, now: datetime.datetime):
    """One round: the proxies of every project due checked, the accounts on dead ones moved, the admins told what is
    new since last told."""
    from bot.routers.accounts.proxies import rebalance_now  # here: that router's package imports this module
    for workspace in workspaces.all():
        home = workspace.pool.storage.home
        try:
            pool, spare = proxies_of(home)
        except ValueError:  # told in 🌐 Прокси
            continue
        proxies = pool + spare
        if not proxies or running(home) or not due(home, proxies, now):
            continue
        note = await refresh(home, proxies)
        geo = await rebalance_now(workspace.pool)
        moved = geo not in ("", proxy_geo.ALL_MATCH)
        now_wrong = problems(home, proxies, now.date(), note)
        if now_wrong - _told(home) or moved:
            name = project_name(workspace.project_id) or str(workspace.project_id)
            text = alert(home, proxies, now.date()) or "✅ все в порядке"
            message = (f"🌐 {head('📁 ' + name)}: прокси — {text}"
                       + "".join(f"\n{html.escape(part)}" for part in (note, geo if moved else "") if part)
                       + f"\n\nПодробнее: {html.escape(menu_path('proxycheck'))}")
            await tell(bot, admins, message, parse_mode="HTML")
        json_file.save(os.path.join(home, ALERTED_NAME), sorted(now_wrong))


_loop = periodic.Periodic("daily proxy check", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, admins, datetime.datetime.now()))
