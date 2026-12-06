"""💰 Payments from Toolsy (modules/toolsy.py) into every project's hypotheses (modules/outreach.sync_payments): by
itself every hour, and by 💳 Сверить Toolsy (📈 Итоги) at once. Each project takes the payments of its Toolsy
projects (🔗 Проекты Toolsy: modules/toolsy.projects_for); a person two projects would take goes to the one whose send
came later (outreach.claims). Each sync tells every admin each payment new,
renewed or refunded, and once that the payments are not got (a wrong key, Toolsy down) — and once that they are
again. Nothing without TOOLSY_API_KEY in .env."""
import asyncio
import html
import logging
from datetime import datetime
from typing import Any

from bot.services import periodic
from bot.services.admins import tell
from bot.services.screens import fold, head, project_label
from modules import outreach, toolsy

log = logging.getLogger(__name__)

ROUND = 3600  # seconds between syncs
SHOWN_CHANGES = 20  # payments in a message; the rest counted
PROJECTS = "🔗 Проекты Toolsy"  # 📈 Итоги' button choosing a project's
CHOOSE = f"ключ видит несколько проектов Toolsy — выберите этого проекта в «{PROJECTS}»"

_lock = asyncio.Lock()  # the hourly sync and the button's: one at a time, or both would write the same marks
_last: dict[str, tuple[datetime, str]] = {}  # project's folder -> (its last sync, "" or why it failed)
_failing = False  # the admin told the payments are not got, not yet that they are again


def _why(err: BaseException) -> str:
    return str(err) or type(err).__name__


def _sync_all(homes: list[str], payments: list[dict], seen: list[dict]) -> dict:
    """{project's folder: (its payments, people matched, the changes)}: each its Toolsy projects' payments, a person
    to the project whose send came later; a project with none chosen of several, or its outreach file unreadable,
    left out (_last says why)."""
    taken = {}
    for home in homes:
        if (projects := toolsy.projects_for(home, seen)) is None:
            _last[home] = (datetime.now(), CHOOSE)
        else:
            taken[home] = [p for p in payments if p["project"] in projects]
    claimed: dict = {}  # person -> (when the send their payments go to went, its project's folder)
    for home, mine in taken.items():
        for user, at in outreach.claims(home, mine).items():
            if user not in claimed or at > claimed[user][0]:
                claimed[user] = (at, home)
    results = {}
    for home, mine in taken.items():
        own = [p for p in mine if claimed.get(p["user"], ("", None))[1] == home]
        try:
            results[home] = (mine, *outreach.sync_payments(home, own))
            _last[home] = (datetime.now(), "")
        except ValueError as err:  # outreach.Unreadable: told on the screen, never rewritten
            _last[home] = (datetime.now(), f"{outreach.STATE_NAME} не читается ({err})")
    return results


async def sync(homes: list[str]) -> dict:
    """_sync_all's, Toolsy asked once for all `homes`; raises what the API's requests do."""
    async with _lock:
        # both awaited to their end: a failed one's partner leaves no unretrieved exception behind
        payments: Any
        seen: Any
        payments, seen = await asyncio.gather(toolsy.fetch(toolsy.key()), toolsy.fetch_projects(toolsy.key()),
                                              return_exceptions=True)
        if err := next((r for r in (payments, seen) if isinstance(r, BaseException)), None):
            _last.update({home: (datetime.now(), _why(err)) for home in homes})
            raise err
        return await asyncio.to_thread(_sync_all, homes, payments, seen)


def last(home: str) -> str:
    """The project's last sync, for the screen; "" before the first one."""
    if home not in _last:
        return ""
    when, why = _last[home]
    return f"⚠️ сверка в {when:%H:%M} не удалась: {why}" if why else f"сверено в {when:%H:%M}"


def _change(change: dict) -> str:
    who = outreach.who(change)  # as every other message of the bot names a person
    amount, was = outreach.money(change["amount"]), outreach.money(change["was"])
    if not change["was"]:
        line = f"💰 {who} оплатил {amount}"
    elif change["amount"] > change["was"]:
        line = f"💰 {who} доплатил {outreach.money(change['amount'] - change['was'])}, всего {amount}"
    elif change["amount"]:
        line = f"↩️ {who}: возврат, всего {amount} (было {was})"
    else:  # refunded, or no longer this project's (its Toolsy project unchosen, the person another project's)
        line = f"↩️ {who}: оплата {was} снята — возврат или она больше не этого проекта"
    where = f"гипотеза #{change['hypothesis']}" if change["hypothesis"] else outreach.NO_HYPOTHESIS.lower()
    return f"{line} · {where}" + (f", вариант {change['variant']}" if change["variant"] else "")


def changes_text(changes: list[dict]) -> str:
    """The payments new, renewed or refunded, a line each (SHOWN_CHANGES of them, the rest counted)."""
    lines = [_change(change) for change in changes[:SHOWN_CHANGES]]
    if len(changes) > SHOWN_CHANGES:
        lines.append(f"…и ещё {len(changes) - SHOWN_CHANGES}")
    return "\n".join(lines)


def summary(payments: list[dict], matched: int, changes: list[dict]) -> str:
    """A project's sync, for the screen: the counts, the changes, a warning of payments not in rubles."""
    text = (f"💰 Toolsy: оплат в проектах Toolsy {len(payments)}, из них от получателей рассылки: {matched} чел., "
            f"новых и изменённых: {len(changes)}.")
    if changes:
        text += "\n" + changes_text(changes)
    if other := sorted({p["currency"] for p in payments if p["currency"] and p["currency"] != "RUB"}):
        text += f"\n⚠️ Оплаты в {', '.join(other)} посчитаны как рубли: бот считает всё в рублях."
    return text


async def notify(bot, admins, workspaces, results: dict, skip: str = ""):
    """The admins told each project's changes (`skip`: the project's folder whose are on its screen)."""
    for workspace in workspaces.all():
        home = workspace.pool.storage.home
        if home != skip and home in results and (changes := results[home][2]):
            await tell(bot, admins, f"💰 {head(project_label(workspace.project_id))}: оплаты Toolsy\n"
                       + html.escape(changes_text(changes)), parse_mode="HTML")


async def run_round(bot, workspaces, admins):
    """One hourly sync of every project; the admins told what changed, or that the payments are not got (once)."""
    global _failing
    try:
        results = await sync([workspace.pool.storage.home for workspace in workspaces.all()])
    except Exception as err:
        log.warning("Toolsy payments not got: %s", _why(err))
        if not _failing:
            _failing = True
            await tell(bot, admins, f"⚠️ Оплаты из Toolsy не получены: {html.escape(_why(err))}.\n\n"
                                    + fold("Пробую каждый час; ключ — TOOLSY_API_KEY в .env."), parse_mode="HTML")
        return
    if _failing:
        _failing = False
        await tell(bot, admins, "✅ Оплаты из Toolsy снова подтягиваются.")
    await notify(bot, admins, workspaces, results)


_loop = periodic.Periodic("Toolsy payments sync", ROUND)
stop = _loop.stop


async def start(bot, workspaces, admins):
    if toolsy.key():
        _loop.start(lambda: run_round(bot, workspaces, admins))
