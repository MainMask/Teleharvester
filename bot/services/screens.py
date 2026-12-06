import html
from collections.abc import Awaitable, Callable

from bot.keyboards.menu import screen_kb
from modules import projects
from modules.registry import (CARD, PROJECTS, RISK_NOTE, RISKY, SCREENS, all_risky, by_category, children, entries,
                              in_project, trail)

# How the bot shows the registry's screens (modules/registry.py): their messages, and how each
# is opened. bot/routers/menu.py opens every screen through open_screen — from the main menu as a new
# message, by a button in that message's place — so a screen needs no handler of its own: one with
# live values, or of a kind of its own, registers its view (view) from its router.

# (message, state, edit, **deps): `edit` — in the message's place, not a new one; `deps` — what
# aiogram gave the handler (pool, settings, the job slots…), each view takes the ones it needs by name
View = Callable[..., Awaitable[None]]
VIEWS: dict[str, View] = {}


def view(title: str):
    """Register the decorated function as the screen's view (instead of show)."""
    def register(function: View) -> View:
        VIEWS[title] = function
        return function
    return register


async def open_screen(title: str, message, state, edit: bool, deps: dict):
    """The screen by its view, or as the registry has it (a project's: its project's, ProjectMiddleware's)."""
    if title in VIEWS:
        await VIEWS[title](message, state, edit, **deps)
    else:
        project = deps["workspace"].project_id if in_project(title) else 0
        await show(message, title, edit, project=project)


def send(message, edit: bool):
    """How a screen is sent: `edit` — in the message's place (a button's), else as a new message."""
    return message.edit_text if edit else message.answer


def find_project(matches) -> projects.Project | None:
    """The first project `matches(project)`; None if there is none or its file can't be read."""
    try:
        return next((project for project in projects.load() if matches(project)), None)
    except ValueError:
        return None


def project_name(project_id: int) -> str:
    """The project's name; "" if it is gone or its file can't be read (the screen then goes without it)."""
    project = find_project(lambda p: p.id == project_id)
    return project.name if project else ""


def project_label(project_id: int) -> str:
    """The project as notifications name it, its icon and its name — "🦊 GreenBase" —; "📁 <its id>" if it is gone or
    its file can't be read."""
    project = find_project(lambda p: p.id == project_id)
    return f"{project.icon} {project.name}" if project else f"{projects.DEFAULT_ICON} {project_id}"


def _icon(name: str) -> str:
    """The icon of the project named so; 📁 if it is gone or its file can't be read."""
    project = find_project(lambda p: p.name == name)
    return project.icon if project else projects.DEFAULT_ICON


SHOWN = 10  # the names a list in a message shows: a message holds 4096 characters, a list may hold the whole pool


def listed(labels: list[str], sep: str = ", ") -> str:
    """The first SHOWN of `labels` (plain text, escaped here for HTML), then "…и ещё N" for the rest: a message too
    long is refused by Telegram, and what it told lost with it."""
    shown = sep.join(html.escape(label) for label in labels[:SHOWN])
    return shown + (f"{sep}…и ещё {len(labels) - SHOWN}" if len(labels) > SHOWN else "")

def head(title: str) -> str:
    """A title in a message (HTML) — a screen's, a function's, a button's, a choice's —, its emoji too: bold, as
    the screens show theirs (title_line, screen_text). A form's prompt, question or confirmation starts with its own."""
    return f"<b>{html.escape(title)}</b>"


def fold(*parts: str) -> str:
    """A message's reference part (HTML) — what its buttons do, formats and examples, tips, legends — in one
    collapsed quote Telegram opens by a tap: the empty parts left out, the rest a blank line apart; "" with none.
    Its parts hold no quote of their own: Telegram nests none. What must be seen (the data, the question, a ⚠️) stays
    out of it."""
    body = "\n\n".join(part for part in parts if part)
    return f"<blockquote expandable>{body}</blockquote>" if body else ""


def title_line(title: str, name: str = "") -> str:
    """A screen's title (HTML): a project's (its `name`) as the path from its card — 📁 GreenBase › 🤖 Аккаунты ›
    🪪 Профиль, the project's own icon in place of 📁 —; ⚠️ once on it when every button there is risky
    (registry.all_risky)."""
    risky = " ⚠️" if all_risky(title) else ""
    if not name:
        return head(title) + risky
    below = [part for part in trail(title) if part not in (PROJECTS, CARD)]
    return " › ".join([f"{_icon(name)} {head(name)}", *(head(part) for part in below)]) + risky


async def show(message, title: str, edit: bool, header: str = "", project: int = 0, hidden=(),
               titles: dict | None = None):
    """A screen as the registry has it: its message (`header` on top, by default its title_line) and its
    buttons, acting on `project` (screen_kb)."""
    header = header or title_line(title, project_name(project) if project else "")
    await send(message, edit)(screen_text(title, header, hidden, titles), parse_mode="HTML",
                              reply_markup=screen_kb(title, project, hidden, titles))


def _line(title: str, hint: str, marker: str = "") -> str:
    return f"{head(title)}{marker} — {html.escape(hint)}"


def screen_text(title: str, header: str = "", hidden=(), titles: dict | None = None, own=(), notes=()) -> str:
    """A screen's message (HTML): `header` (its title_line by default, with the view's data), then folded (fold)
    each of its buttons with what it does — its actions (`titles` in place of their own) and its functions, without
    the `hidden`, under their subheadings (registry.entries), its view's `own` buttons ((title, hint), as screen_kb's
    `own`), the screens opened from it, a blank line before each subheading and after the last subheading's
    buttons —, the view's `notes` (HTML) after them; the ⚠️ of its risky functions under the fold, never hidden."""
    blocks: list = []
    block: list = []
    group = ""
    for entry in entries(title, hidden, titles):
        if entry.group != group:
            group = entry.group
            blocks, block = blocks + [block], [f"<i>{html.escape(group)}</i>"] if group else []
        block.append(_line(entry.label, entry.hint, entry.marker))
    if group:
        blocks, block = blocks + [block], []
    block += [_line(label, hint) for label, hint in own]
    block += [_line(child, SCREENS[child].hint) for child in children(title)]
    blocks.append(block)
    risk = f"<i>{RISK_NOTE}</i>" if any(function.risk == RISKY for function in by_category(title)) else ""
    folded = fold(*("\n".join(block) for block in blocks), *notes)
    return "\n\n".join(part for part in (header or title_line(title), folded, risk) if part)
