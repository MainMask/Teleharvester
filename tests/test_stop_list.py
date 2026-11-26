"""🚫 The stop list (modules/stop_list.py): who asked not to be written to, the mailing leaving them out, the replies'
check putting them on it, 🚫 / ↩️ under a forwarded reply."""
import asyncio

import pytest
from aiogram.types import InlineKeyboardMarkup

from bot.callbacks import StopCB
from bot.routers import replies
from bot.services import autoreply
from fakes import Callback
from modules import stop_list


@pytest.mark.parametrize("text", [
    "Не пишите мне больше", "отпишите меня", "Отстаньте", "это спам", "не беспокойте",
    "хватит мне писать", "удалите меня из базы", "STOP", "please unsubscribe", "иди на ...", "нахер",
])
def test_asking_to_stop_is_told(text):
    assert stop_list.wants_out(text)


@pytest.mark.parametrize("text", [
    "а что за предложение?", "сколько стоит?", "пошёл оформлять", "хватит ли места?", "интересно, пишите", "",
    "мне пишите в личку", "Мне пишут многие",  # «мне пиш…» holds «не пиш…»
])
def test_an_ordinary_answer_is_not_taken_for_one(text):
    assert not stop_list.wants_out(text)


def test_add_remove_and_drop_by_id_or_username():
    stop_list.add(5, "Ann", stop_list.AUTO)
    stop_list.add(6, None, stop_list.MANUAL)
    stopped = stop_list.load()
    assert stopped["5"]["reason"] == "auto" and stopped["6"]["username"] is None

    rows = [{"user_id": 5, "username": None}, {"user_id": 6}, {"user_id": 7, "username": "ann"},
            {"user_id": 8, "username": "bob"}, "@ANN", "@bob", "+79990000000"]
    kept, dropped = stop_list.drop(rows, stopped)
    # by id; by the username they had (a base row with another id, a list's @name)
    assert kept == [{"user_id": 8, "username": "bob"}, "@bob", "+79990000000"] and dropped == 4

    stop_list.remove(5)
    stop_list.remove(99)  # not on it: nothing
    assert list(stop_list.load()) == ["6"]


def test_a_broken_file_stops_no_one(tmp_path):
    with open(stop_list.PATH, "w", encoding="utf-8") as fileobj:
        fileobj.write("{oops")
    assert stop_list.load() == {}


def _pool(tmp_path):
    from types import SimpleNamespace as ns
    return ns(storage=ns(home=str(tmp_path / "project")))


def test_the_button_keeps_the_username_the_mailing_knew_so_a_list_s_line_is_left_out_too(tmp_path):
    """🚫 under a reply: the person's @username as the project's sends logged it — a .txt list and ✉️ Написать человеку
    name people by it alone."""
    from modules import outreach

    pool = _pool(tmp_path)
    outreach.log_send(pool.storage.home, 1, "w1.jsession", 5, "ann")
    callback = Callback()
    callback.message.reply_markup = InlineKeyboardMarkup(inline_keyboard=[[autoreply.stop_button(2, 5, True)]])
    asyncio.run(replies.stop_toggle(callback, StopCB(project=2, user=5, on=True), pool))
    assert stop_list.load()["5"]["username"] == "ann"
    assert stop_list.drop(["@Ann", "@bob"], stop_list.load()) == (["@bob"], 1)


def test_the_button_toggles_the_person_and_turns_into_the_other(tmp_path):
    callback = Callback()
    callback.message.markups = []
    callback.message.reply_markup = InlineKeyboardMarkup(inline_keyboard=[
        [autoreply.stop_button(2, 5, True)]])
    asyncio.run(replies.stop_toggle(callback, StopCB(project=2, user=5, on=True), _pool(tmp_path)))
    assert stop_list.load()["5"]["reason"] == "manual"
    assert [b.text for row in callback.message.markups[-1].inline_keyboard for b in row] == [autoreply.UNSTOP]
    assert "В стоп-листе" in callback.alert

    callback.message.reply_markup = callback.message.markups[-1]
    asyncio.run(replies.stop_toggle(callback, StopCB(project=2, user=5, on=False), _pool(tmp_path)))
    assert stop_list.load() == {}
    assert [b.text for row in callback.message.markups[-1].inline_keyboard for b in row] == [autoreply.STOP]


# --- the other ways to reach a person: 📇 Добавить в контакты, 🤝 Пригласить в чат, ✉️ Написать человеку --------

def test_the_contacts_leave_out_the_stopped(tmp_path):
    from types import SimpleNamespace as ns

    from functions.add_contacts import STOPPED, AddContactsFunc

    stop_list.add(20, None, stop_list.AUTO)
    settings = ns(delay=[0], worker_gap=[0], contacts_per_account_daily=[0])
    fn = AddContactsFunc(ns(sessions=[], home=str(tmp_path)), settings)
    seen, lines = [], []

    async def check_workers(report):
        seen.append("checked")

    async def report(text):
        lines.append(text)

    fn.check_workers = check_workers
    fn.sessions, fn.on_hold = [], []
    asyncio.run(fn.run([{"user_id": 10, "access_hash": 1}, {"user_id": 20, "access_hash": 2}], report))
    assert f"{STOPPED}: 1" in lines


def test_the_inviting_leaves_out_the_stopped():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace as ns

    from functions.inviting import InvitingFunc

    stop_list.add(2, None, stop_list.MANUAL)
    stop_list.add(99, "carl", stop_list.AUTO)
    people = [ns(id=i, username=u, bot=False, deleted=False, is_self=False) for i, u in ((1, "ann"), (2, None),
                                                                                         (3, "Carl"))]

    async def get_participants(source):
        return people

    @asynccontextmanager
    async def ctx(session):
        yield

    session = ns(get_participants=get_participants)
    fn = InvitingFunc(ns(sessions=[session], ainitialize_session=ctx), ns(delay=[0]))

    async def resolve_source(session, link):
        return "chat"

    fn.resolve_source = resolve_source
    lines = []

    async def report(text):
        lines.append(text)

    assert asyncio.run(fn.parse_targets("t.me/chat", report)) == [1]  # 2 by id, 3 by the username they had
    assert any("стоп-листа" in line and ": 2" in line for line in lines)


def test_a_pm_to_a_stopped_person_is_refused_and_the_step_stays():
    from bot.routers import pm_broadcast
    from bot.states import PmBroadcast
    from fakes import Message, State

    stop_list.add(5, "durov", stop_list.AUTO)
    state = State(state=PmBroadcast.peer)
    message = Message(text="https://t.me/Durov")
    asyncio.run(pm_broadcast.got_peer(message, state))
    assert message.shown[0][0] == pm_broadcast.STOPPED and state.state == PmBroadcast.peer and state.data == {}


def test_the_screen_lists_the_latest_first_and_takes_one_off():
    """🚫 Стоп-лист (⚙️ Настройки): who is on it, the latest first, why; ↩️ N takes them off, the screen anew in place."""

    from bot.callbacks import StopListCB
    from bot.routers import stopped
    from fakes import button_texts

    stop_list.add(5, "ann", stop_list.AUTO)
    stop_list.add(7, None, stop_list.MANUAL)
    entries = stop_list.load()
    entries["5"]["at"] = "2026-01-01 10:00:00"  # ann before 7
    stop_list.json_file.save(stop_list.PATH, entries)
    screen = Callback()
    asyncio.run(stopped.stop_list_screen(screen.message, None, True))
    (text, markup), = screen.message.shown
    assert "В стоп-листе: <b>2</b>" in text
    assert text.index("1. 🆔 7") < text.index("2. @ann · с 01.01.2026 · сам попросил")
    assert f"«{autoreply.STOP}»" in text and button_texts(markup)[:3] == ["➕ Добавить", "↩️ 1", "↩️ 2"]

    ask = Callback()  # asked first: the mailings would write to them again
    asyncio.run(stopped.take_off(ask, StopListCB(key="5")))
    text, markup = ask.message.shown[0]
    assert "Убрать из стоп-листа</b> @ann?" in text and len(stop_list.load()) == 2
    assert button_texts(markup) == ["↩️ Да, убрать", "✖️ Отмена"]
    assert StopListCB.unpack(markup.inline_keyboard[0][0].callback_data) == StopListCB(key="5", ok=True)
    callback = Callback()
    asyncio.run(stopped.take_off(callback, StopListCB(key="5", ok=True)))
    assert list(stop_list.load()) == ["7"] and callback.alerts == ["↩️ Убран из стоп-листа."]
    text, markup = callback.message.shown[0]
    assert "@ann" not in text and button_texts(markup)[1] == "↩️ 1"

    stop_list.remove(7)
    empty = Callback()
    asyncio.run(stopped.stop_list_screen(empty.message, None, True))
    text, markup = empty.message.shown[0]
    assert "Стоп-лист пуст." in text and not any("↩️" in label for label in button_texts(markup))


def test_the_screen_shows_who_refused_in_a_project_and_takes_them_back():
    """🙅 refused in any project (projects.refused_anywhere): on the screen by its date, once if on the stop list too;
    ↩️ takes the refusal off in every project."""
    import os

    from bot.callbacks import StopListCB
    from bot.routers import stopped
    from modules import outreach, projects

    home = os.path.join(projects.PROJECTS_DIR, "1")
    os.makedirs(home)
    outreach.log_refusal(home, "w.jsession", 8)
    outreach.log_refusal(home, "w.jsession", 5)  # on the stop list too: shown once, by its entry
    stop_list.add(5, "ann", stop_list.AUTO)
    entries = stop_list.load()
    entries["5"]["at"] = "2020-01-01 10:00:00"
    stop_list.json_file.save(stop_list.PATH, entries)
    screen = Callback()
    asyncio.run(stopped.stop_list_screen(screen.message, None, True))
    text, _ = screen.message.shown[0]
    assert "В стоп-листе: <b>2</b>" in text
    assert "1. 🆔 8 · с " in text and "🙅 отказался" in text and "2. @ann · с 01.01.2020 · сам попросил" in text

    callback = Callback()
    asyncio.run(stopped.take_off(callback, StopListCB(key="8", ok=True)))
    assert "8" not in projects.refused_anywhere() and "🆔 8" not in callback.message.shown[0][0]


def test_the_screen_pages_past_twenty_and_keeps_its_page():
    """More than a page: ◀️ · 📄 · ▶️ under it (round, as the bot's other lists), the numbers go on; ↩️ on a later page
    shows that page anew, the last one if it emptied."""

    from bot.callbacks import StopListCB
    from bot.routers import stopped
    from fakes import button_texts

    entries = {str(user): {"username": f"u{user}", "at": f"2026-01-01 10:{user:02d}:00", "reason": stop_list.AUTO}
               for user in range(1, stopped.SHOWN + 2)}  # 21: the newest, u21, first
    stop_list.json_file.save(stop_list.PATH, entries)
    screen = Callback()
    asyncio.run(stopped.stop_list_screen(screen.message, None, True))
    text, markup = screen.message.shown[0]
    assert "1. @u21" in text and "20. @u2 " in text and "@u1 " not in text
    nav = markup.inline_keyboard[-2]  # over 🔄 Обновить · ⬅️ Назад
    assert [b.text for b in nav] == ["◀️", "📄 стр. 1/2", "▶️"]
    assert StopListCB.unpack(nav[0].callback_data) == StopListCB(page=1)  # round: the last page

    second = Callback()
    asyncio.run(stopped.take_off(second, StopListCB(page=1)))
    text, markup = second.message.shown[0]
    assert "21. @u1 " in text and button_texts(markup)[1] == "↩️ 21" and second.alerts == []

    gone = Callback()  # u1 off: page 2 is empty now, page 1 shown, with no paging
    asyncio.run(stopped.take_off(gone, StopListCB(key="1", page=1, ok=True)))
    text, markup = gone.message.shown[0]
    assert "1. @u21" in text and "стр." not in " ".join(button_texts(markup))


def test_a_list_goes_on_by_username_or_number_and_the_mailing_leaves_them_out():
    """➕'s list: @usernames, t.me links and numbers on it without an id; one already on it (by its id's username too)
    or twice in the list, not again; the mailing's list lines and base rows drop them, ↩️ takes one off."""
    stop_list.add(5, "Ann", stop_list.AUTO)
    assert stop_list.add_list(["@ann", "@Bob", "@bob", "+79991234567"]) == (2, 2)
    stopped = stop_list.load()
    assert stopped["@bob"] == {"username": "Bob", "at": stopped["@bob"]["at"], "reason": stop_list.LIST}
    assert stopped["+79991234567"]["phone"] == "+79991234567"

    rows = [{"user_id": 1, "username": "BOB"}, {"user_id": 2, "username": None, "phone": "7 999 123-45-67"},
            {"user_id": 3, "username": "carl", "phone": ""}]
    assert stop_list.drop(rows, stopped) == ([rows[2]], 2)
    assert stop_list.drop(["@bob", "+79991234567", "@carl", "+70000000000"], stopped) == (["@carl", "+70000000000"], 2)

    stop_list.remove("@bob")
    assert "@bob" not in stop_list.load()


def test_one_who_answers_is_adopted_by_the_id_from_a_list_s_username_or_number():
    """adopt: a list's "@username" or "+number" entry turns into the person's id, its date and reason kept; one by the
    id already, or on no list, as it is."""
    stop_list.add_list(["@Annabel", "+79991234567"])
    at = stop_list.load()["@annabel"]["at"]
    assert stop_list.adopt(5, "ANNABEL", None) and stop_list.adopt(6, None, "79991234567")
    stopped = stop_list.load()
    assert set(stopped) == {"5", "6"} and stopped["5"]["at"] == at and stopped["5"]["reason"] == stop_list.LIST
    assert stopped["5"]["username"] == "ANNABEL" and stopped["6"]["phone"] == "+79991234567"
    assert stop_list.adopt(5, None, None) and not stop_list.adopt(7, "carlos", "+70000000000")
    assert set(stop_list.load()) == {"5", "6"}


def test_the_add_button_takes_a_list_in_parts_till_done():
    """🚫 Стоп-лист's ➕: the prompt, then a typed list — what was added, already on it, skipped, how many in all; the
    step stays for the next part (Telegram splits a long text); ✅ Готово: the screen in place, the step left. Nothing
    it could take: asked again."""

    from bot.routers import stopped
    from bot.states import StopListAdd
    from fakes import Message, State

    state = State(state=StopListAdd.input)
    bad = Message(text="привет\n123")
    asyncio.run(stopped.add_list(bad, state))
    assert "Ни одного @username" in bad.shown[0][0] and state.state == StopListAdd.input

    stop_list.add(5, "annabel", stop_list.AUTO)
    message = Message(text="@Annabel\nhttps://t.me/BobSmith\n+7 999 123 45 67\nне ник")
    asyncio.run(stopped.add_list(message, state))
    text = message.shown[0][0]
    assert text.startswith("✅ Добавлено в стоп-лист: 2. Уже были в нём или повторяются: 1. Пропущено строк: 1")
    assert "Всего в стоп-листе: 3." in text and state.state == StopListAdd.input

    more = Message(text="@CarlosJr")
    asyncio.run(stopped.add_list(more, state))
    assert "Всего в стоп-листе: 4." in more.shown[0][0]

    done = Callback()
    asyncio.run(stopped.add_done(done, state))
    text = done.message.shown[0][0]
    assert state.state is None and "В стоп-листе: <b>4</b>" in text
    assert "@BobSmith · с" in text and "📞 +79991234567" in text and "из списка" in text
