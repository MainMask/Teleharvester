from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import ChoiceCB


def button(text: str, callback_data) -> InlineKeyboardButton:
    """One inline button of a keyboard built by hand (a screen's own: its CallbackData)."""
    return InlineKeyboardButton(text=text, callback_data=callback_data.pack())


def choice_kb(scope: str, options: list[tuple[str, str]], widths: tuple[int, ...] = (1,)) -> InlineKeyboardMarkup:
    """An inline keyboard of (label, value) choices, all tagged with `scope`; `widths`: buttons per row
    (builder.adjust: the last one repeats)."""
    builder = InlineKeyboardBuilder()

    for label, value in options:
        builder.button(text=label, callback_data=ChoiceCB(scope=scope, value=value))

    builder.adjust(*widths)
    return builder.as_markup()


PAGE_SIZE = 20  # choices per page of paged_kb: Telegram takes at most 100 buttons under a message


def page_nav(page: int, pages: int) -> list[tuple[str, int]]:
    """◀️ · 📄 · ▶️ of a list's `page` of `pages`, each with the page it shows (round; 📄 this one anew); none for a
    list of one page."""
    if pages <= 1:
        return []
    return [("◀️", (page - 1) % pages), (f"📄 стр. {page + 1}/{pages}", page), ("▶️", (page + 1) % pages)]


def paged_kb(scope: str, options: list[tuple[str, str]], page: int, suffix: str = "") -> InlineKeyboardMarkup:
    """choice_kb of one page of `options`, one per row; with more than a page, ◀️ · 📄 · ▶️ under it, their
    values "pg.<page>" + `suffix` (◀️/▶️ the next page round, 📄 this one): the handler redraws that page."""
    pages = max(1, -(-len(options) // PAGE_SIZE))
    page %= pages
    shown = options[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    nav = [(label, f"pg.{to}{suffix}") for label, to in page_nav(page, pages)]
    return choice_kb(scope, shown + nav, widths=(*[1] * len(shown), 3))


def page_of(value: str) -> int | None:
    """The page a paged_kb's ◀️ · 📄 · ▶️ asks for (its value "pg.<page>" + suffix); None for another button."""
    if not value.startswith("pg."):
        return None
    page = value[3:].split(".")[0]
    return int(page) if page.isdigit() else None


TICKS = [("☑️ Отметить все", "all"), ("🔲 Снять все", "none")]  # a marks_kb's presets (move.py, profile.py)


def marks_kb(scope: str, labels: list[str], picked: list[int], page: int, actions: list[tuple[str, str]],
             widths: tuple[int, ...]) -> InlineKeyboardMarkup:
    """A list to tick, a page of it: each label ✅ or ⬜ (`picked`, by index), its value its index; with more
    than a page, ◀️ · 📄 · ▶️ ("prev", "page", "next") under it; then the `actions` (title, value), in rows of
    `widths`. The handler: marks_step."""
    pages = max(1, -(-len(labels) // PAGE_SIZE))
    shown = range(page * PAGE_SIZE, min((page + 1) * PAGE_SIZE, len(labels)))
    nav = [(label, value) for (label, _), value in zip(page_nav(page, pages), ("prev", "page", "next"), strict=False)]
    options = [(f"{'✅' if index in picked else '⬜'} {labels[index]}", str(index)) for index in shown]
    return choice_kb(scope, options + nav + actions, widths=(*[1] * len(options), *([3] if nav else []), *widths))


def cancel_kb(step, markup: InlineKeyboardMarkup | None = None) -> InlineKeyboardMarkup:
    """✖️ Отмена under a step's prompt (a State, or its name, waiting for text or a file): as
    /cancel, while the chat is still at that step (callback data can't hold ':', so the state's
    name has '.'). `markup`: the prompt's own buttons, the cancel goes last."""
    name = getattr(step, "state", step)
    cancel = choice_kb("cancel", [("✖️ Отмена", name.replace(":", "."))])
    if markup is None:
        return cancel
    return InlineKeyboardMarkup(inline_keyboard=[*markup.inline_keyboard, *cancel.inline_keyboard])


def yes_no_kb(scope: str) -> InlineKeyboardMarkup:
    return choice_kb(scope, [("✅ Да", "yes"), ("❌ Нет", "no")], (2,))  # one row; the form's ✖️ Отмена under it


def stop_kb(slot: int, stop: str = "job_stop") -> InlineKeyboardMarkup:
    """📊 and ⏹ of the job in the slot (JobManager.key); `stop` "scrape_stop": a scraper's job (a scrape,
    members, a verify), whose ⏹ keeps what is collected."""
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Прогресс", callback_data=ChoiceCB(scope="job_progress", value=str(slot)))
    builder.button(text="⏹ Стоп", callback_data=ChoiceCB(scope=stop, value=str(slot)))
    return builder.as_markup()
