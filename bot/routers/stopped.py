"""🚫 Стоп-лист (⚙️ Настройки → 🔕 Кому не писать → 🚫 Стоп-лист, its view; no project's): the people no
mailing nor follow-up of any project writes to (modules/stop_list.py; and, kept apart, those who refused:
projects.refused_anywhere), the latest first — ↩️ takes one off. Put on it by the replies' check or by 🚫 Не писать
under a forwarded reply (bot/routers/replies.py), or by ➕ here: a list, typed or a .txt."""
import asyncio
import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.callbacks import ChoiceCB, StopListCB
from bot.keyboards.common import button, cancel_kb, choice_kb, page_nav
from bot.keyboards.menu import screen_kb
from bot.routers._common import ask_again, list_text, message_of, start_form
from bot.services import screens
from bot.services.autoreply import STOP
from bot.states import StopListAdd
from modules import outreach, projects, stop_list
from modules.registry import STOP_LIST

router = Router()

SHOWN = 20  # people a page, each with its ↩️
REFUSED = projects.REFUSED
REASONS = {stop_list.AUTO: "сам попросил", stop_list.MANUAL: f"«{STOP}»", stop_list.LIST: "из списка",
           stop_list.CLOSED: "удалил чат / заблокировал", REFUSED: "🙅 отказался"}
# its own buttons, each with what it does (screens.screen_text's `own`): ➕, then a person's, by their number in the
# list
ADD = ("➕ Добавить", "список текстом или .txt: @username, ссылки t.me или номера, по одному на строку")
TAKE_OFF = ("↩️ N", "убрать из стоп-листа: рассылки и дожим снова могут ему писать")
ADD_PROMPT = (f"{screens.head(STOP_LIST)} — пришлите список сообщением или файлом .txt, по одному на строку: "
              "@username, ссылка t.me или номер телефона.\n\n" + screens.fold(
              "Длинный список — можно несколькими сообщениями. Им не напишут рассылки и дожим ни одного проекта."))
DONE = "✅ Готово"  # under each part's result: the list is over, the screen in its place


def everyone() -> list[tuple[str, dict]]:
    """Whom no mailing nor follow-up writes to (projects.never_write), the latest first."""
    return sorted(projects.never_write().items(), key=lambda item: item[1].get("at", ""), reverse=True)


def _who(user: str, entry: dict) -> str:
    return f"📞 {entry['phone']}" if entry.get("phone") else outreach.who({"username": entry.get("username"),
                                                                          "user": user})


def _view(page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    """A `page` of the list (everyone(); the last one past its end: one taken off may have emptied it), ◀️ · 📄 · ▶️
    with more than one."""
    stopped = everyone()
    pages = max(1, -(-len(stopped) // SHOWN))
    page = min(page, pages - 1)
    count = (f"В стоп-листе: <b>{len(stopped)}</b> — общий для всех проектов." if stopped else
             "Стоп-лист пуст.")
    header = f"{screens.title_line(STOP_LIST)}\n\n{count}"
    lines, buttons = [header], []  # the list, then what its buttons do (folded: screens.screen_text)
    if stopped:
        lines.append("")
    for number, (user, entry) in enumerate(stopped[page * SHOWN:(page + 1) * SHOWN], page * SHOWN + 1):
        who = _who(user, entry)
        reason = REASONS.get(entry.get("reason") or "", "")
        lines.append(f"{number}. {html.escape(who)} · с {outreach.shown_time(entry.get('at', '—'), with_time=False)}"
                     + (f" · {reason}" if reason else ""))
        buttons.append(button(f"↩️ {number}", StopListCB(key=user, page=page)))
    own = [[button(ADD[0], StopListCB(add=True))],
           *(buttons[i:i + 5] for i in range(0, len(buttons), 5))]
    if nav := page_nav(page, pages):
        own.append([button(label, StopListCB(page=to)) for label, to in nav])
    text = screens.screen_text(STOP_LIST, "\n".join(lines), own=(ADD, TAKE_OFF) if stopped else (ADD,))
    return text, screen_kb(STOP_LIST, own=own)


@screens.view(STOP_LIST)
async def stop_list_screen(message: Message, state: FSMContext, edit: bool, **_):
    text, markup = await asyncio.to_thread(_view)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(StopListCB.filter(F.add))
async def add_start(callback: CallbackQuery, state: FSMContext):
    await start_form(callback, state, StopListAdd.input, ADD_PROMPT)


@router.message(StopListAdd.input)
async def add_list(message: Message, state: FSMContext):
    """➕'s list, or a part of it (Telegram splits a long text into several messages): its @usernames, t.me links and
    numbers on the stop list; the step stays for the next part till ✅ Готово."""
    text = await list_text(message)
    if text is None:
        return
    lines = [line for line in text.splitlines() if line.strip()]
    people = [person for line in lines if (person := projects.recipient(line))]
    if not people:  # nothing it could take: asked again
        await ask_again(message, "Ни одного @username, ссылки t.me или номера в списке. Пришлите ещё раз:")
        return
    added, already = await asyncio.to_thread(stop_list.add_list, people)
    notes = [f"✅ Добавлено в стоп-лист: {added}."]
    if already:
        notes.append(f"Уже были в нём или повторяются: {already}.")
    if skipped := len(lines) - len(people):
        notes.append(f"Пропущено строк: {skipped} — не @username, не ссылка t.me и не номер.")
    total = len(await asyncio.to_thread(everyone))  # as the screen counts them
    await message.answer(" ".join(notes) + f"\nВсего в стоп-листе: {total}.\n\nПришлите ещё часть списка или нажмите "
                         f"«{DONE}».",
                         reply_markup=cancel_kb(StopListAdd.input, choice_kb("sl_done", [(DONE, "done")])))


@router.callback_query(ChoiceCB.filter(F.scope == "sl_done"))
async def add_done(callback: CallbackQuery, state: FSMContext):
    """✅ Готово: out of ➕'s step (if the chat is still at it), the screen in place of the last part's result."""
    if await state.get_state() == StopListAdd.input.state:
        await state.clear()
    text, markup = await asyncio.to_thread(_view)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer()


@router.callback_query(StopListCB.filter())
async def take_off(callback: CallbackQuery, callback_data: StopListCB):
    """↩️ N: asked first, in the screen's place — the mailings would write to them again —, then (`ok`) the person off
    the list and their refusals off (projects.unrefuse), the page anew in place; ◀️ · 📄 · ▶️ (and ✖️ of the question):
    a page (📄, the page shown: SafeEdit)."""
    if callback_data.key and not callback_data.ok:
        entry = dict(await asyncio.to_thread(everyone)).get(callback_data.key)
        if entry is None:  # taken off meanwhile
            callback_data = StopListCB(page=callback_data.page)
        else:
            await message_of(callback).edit_text(
                f"{screens.head('↩️ Убрать из стоп-листа')} {html.escape(_who(callback_data.key, entry))}? Рассылки и "
                "дожим всех проектов снова смогут ему писать.", parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    button("↩️ Да, убрать", StopListCB(key=callback_data.key, page=callback_data.page, ok=True)),
                    button("✖️ Отмена", StopListCB(page=callback_data.page))]]))
            await callback.answer()
            return
    if callback_data.key:
        await asyncio.to_thread(stop_list.remove, callback_data.key)
        if callback_data.key.isdigit():  # an id: a list's @username or number has no refusals
            await asyncio.to_thread(projects.unrefuse, callback_data.key)
    text, markup = await asyncio.to_thread(_view, callback_data.page)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer("↩️ Убран из стоп-листа." if callback_data.key else None)
