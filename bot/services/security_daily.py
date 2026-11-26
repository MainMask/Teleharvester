"""🛡 The workers' 2FA, checked once a day by itself (from AT; a restart doesn't check twice): every project's
workers, one after another, a pause between, each on its own client (delegation.borrow) — the scraper's left for
the next day. A password reset someone asked for (whoever has the SIM and no recovery email: it takes 7 days) is
declined, and every admin told at once. A worker without a password, with one the bot doesn't know or with a
recovery email (a seller's, likely: it logs in past the password) is told only when new since last told
(ALERTED_NAME), as the proxies' check. It changes no password: 🔐 2FA does (the warmup's among them), a
recovery email taken off with the old password. A worker's key before its reissue that its reissue couldn't log
out (a seller's copy of it alive) is logged out now, every day until it is, told once while it isn't. A worker's
reserve (🛟) gets one light request — kept in use, Telegram doesn't end it as long unused —; one Telegram ended is
no longer kept, and told. A .jsession worker with no reserve is told too (when new, as the others): the warmup makes
one only for the accounts it warms, a step skipped (a password the bot doesn't know) is skipped for good, a reserve
Telegram ended is not made again — 🛟 Запасная сессия is pressed for them; one whose reserve ended is told that alone
that day, and not again the next as one without."""
import asyncio
import datetime
import html
import logging
import os
import random

from aiogram.types import InlineKeyboardMarkup
from telethon import functions

from bot.callbacks import ReserveCB
from bot.keyboards.common import button
from bot.services import periodic
from bot.services.admins import tell
from bot.services.delegation import borrow
from bot.services.screens import fold, head, listed, project_label
from modules import json_file, login, projects
from modules.registry import menu_path

log = logging.getLogger(__name__)

ROUND = 3600  # seconds between looks whether the day's check is due
AT = datetime.time(12)
DONE_PATH = os.path.join("stats", "security_check.json")  # the day it was last done (periodic.daily_due)
ALERTED_NAME = "security_alerted.json"  # in the project's folder: the problems last told
TIMEOUT = 60  # a worker's check, connect() too: a dead proxy must not stall the rest
PAUSE = (5, 20)  # seconds between two workers' checks: a project's workers never come in a pack

PROBLEMS = (  # a problem's kind, what the message calls it
    ("old", "🗝 Старая сессия не закрыта (бот пробует каждый день)"),
    ("reserve", "🛟 Запасную сессию завершил Telegram — сделайте новую"),
    ("noreserve", "🛟 Без запасной сессии"),
    ("email", "📧 Почта восстановления (вход мимо пароля)"),
    ("unknown", "❓ Пароль неизвестен боту"),
    ("none", "🔓 Без пароля"),
)


async def check(client) -> tuple[object, str]:
    """The worker's password state, and what came of a reset asked for: "" (none), "отменён" or why not."""
    state = await client(functions.account.GetPasswordRequest())
    if state.pending_reset_date is None:
        return state, ""
    try:
        await client(functions.account.DeclinePasswordResetRequest())
        return state, "отменён"
    except Exception as err:
        return state, f"⚠️ не отменён: {err}"


def problems(state, known: str | None) -> list[str]:
    """The kinds of PROBLEMS the state has; `known`: the password the bot keeps for the worker."""
    if not state.has_password:
        return ["none"]
    return (["email"] if state.has_recovery else []) + (["unknown"] if known is None else [])


PASSWORD_KINDS = ("email", "unknown", "none")  # what problems() finds: not known of a worker whose check failed


async def check_project(pool, pause=PAUSE) -> tuple[dict, list[str], set[str]]:
    """Every worker of the pool checked: ({problem: [worker's session file name]}, ["<worker>: <reset declined…>"],
    {the file names of the workers whose password couldn't be checked})."""
    found, resets, unchecked = {kind: [] for kind, _ in PROBLEMS}, [], set()
    for index, client in enumerate(pool.workers):
        path = pool.storage.get_session_path(client)
        if path is None or pool.scraped(path):  # gone meanwhile; the scraper's key is in use by its own client
            continue
        if index:
            await asyncio.sleep(random.uniform(*pause))
        json_session = pool.storage.jsessions_paths.get(path)
        # a client of its own: no one else uses that key
        if json_session is not None and json_session.account.old_auth_key \
                and not await login.close_old_session(pool.storage, path):
            found["old"].append(os.path.basename(path))
        if json_session is not None:  # a .session worker has no place for a reserve: nothing to tell
            if not json_session.account.reserve_auth_key:
                found["noreserve"].append(os.path.basename(path))
            elif await login.check_reserve(pool.storage, path) is False:  # without one from now: told as ended
                found["reserve"].append(os.path.basename(path))
                found["noreserve"].append(os.path.basename(path))
        try:
            state, reset = await borrow(pool, client, path, lambda: check(client), TIMEOUT)
        except Exception as err:  # this worker only: a dead proxy, logged out
            log.warning("security check: %s: %s", path, str(err) or type(err).__name__)  # a timeout has no text
            unchecked.add(os.path.basename(path))
            continue
        for kind in problems(state, json_session.account.password if json_session else None):
            found[kind].append(os.path.basename(path))
        if reset:
            resets.append(f"{projects.account_label(path)}: {reset}")
    return found, resets, unchecked


def _told(home: str) -> set[str]:
    return set(json_file.load_or(os.path.join(home, ALERTED_NAME), []))


def message(project_id: int, directory: str, found: dict, resets: list[str]) -> str:
    """The admins' message (HTML): the resets declined, then every problem there is now."""
    lines = [f"🛡 {head(project_label(project_id))}: безопасность воркеров"]
    if resets:
        lines.append("🚨 Кто-то запросил сброс пароля:\n" + listed(resets, sep="\n"))
    for kind, title in PROBLEMS:
        # one whose reserve Telegram ended is without one too: told so once, by the line before
        names = [name for name in found[kind] if kind != "noreserve" or name not in found["reserve"]]
        if names:
            labels = [projects.account_label(os.path.join(directory, name)) for name in names]
            lines.append(f"{title}: " + listed(labels))
    fixes = []  # the ways to fix them, folded; the password itself never shown
    if any(found[kind] for kind in PASSWORD_KINDS):
        fixes.append(f"Пароль прогрева без почты продавца: {html.escape(menu_path('2fa'))}")
    if found["noreserve"]:
        fixes.append(f"Запасная сессия — кнопкой ниже (с подтверждением) или {html.escape(menu_path('reserve'))}; "
                     "купленным — сначала 🗝 Новая сессия")
    return "\n\n".join([*lines, fold(*fixes)] if fixes else lines)


RESERVE_BUTTON = "🛟 Сделать запасную сессию"


def markup(project_id: int, found: dict) -> InlineKeyboardMarkup | None:
    """🛟 for the workers with no reserve (the ones whose reserve ended among them), if there are; it asks first."""
    if not found["noreserve"]:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[button(RESERVE_BUTTON, ReserveCB(action="ask", project=project_id))]])


async def run_due(bot, workspaces, admins, now: datetime.datetime, pause=PAUSE):
    """One round: once a day, every project's workers checked, the admins told."""
    if not periodic.daily_due(DONE_PATH, AT, now):
        return
    for workspace in workspaces.all():
        pool = workspace.pool
        home = pool.storage.home
        found, resets, unchecked = await check_project(pool, pause)
        told = _told(home)
        now_wrong = {f"{kind}:{name}" for kind, names in found.items() for name in names}
        now_wrong |= told & {f"{kind}:{name}" for kind in PASSWORD_KINDS for name in unchecked}  # not new tomorrow
        if resets or now_wrong - told:
            if not await tell(bot, admins, message(workspace.project_id, pool.storage.directory, found, resets),
                              parse_mode="HTML", reply_markup=markup(workspace.project_id, found)):
                continue  # told no one: still new tomorrow
        json_file.save(os.path.join(home, ALERTED_NAME), sorted(now_wrong))
    periodic.daily_done(DONE_PATH, now)


_loop = periodic.Periodic("daily security check", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    _loop.start(lambda: run_due(bot, workspaces, admins, datetime.datetime.now()))
