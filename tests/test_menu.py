"""Offline tests for the bot menu navigation (bot/keyboards/menu.py, bot/services/screens.py, bot/routers/menu.py)."""

import asyncio
import html
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import ChoiceCB, FunctionCB, MenuAction, MenuCB, NavCB
from bot.keyboards.menu import back_kb, main_menu, screen_kb
from bot.routers import accounts, menu
from bot.routers._common import STALE_BUTTON
from bot.services.jobs import JobManager
from bot.services.screens import screen_text
from bot.states import Invite, Reactions
from modules import projects
from modules.registry import (
    ACCOUNT_LIST,
    ACCOUNTS,
    AUTOPILOT,
    ACTIVITY,
    ADD,
    AUTOREPLY,
    BASE,
    MAILING,
    BOT_FUNCTIONS,
    BOT_FUNCTIONS_BY_KEY,
    CARD,
    COLLECT,
    HYPOTHESES,
    FUNNEL,
    INBOX,
    MANAGE,
    PROFILE,
    PROJECTS,
    PROXIES,
    RESULTS,
    SCREENS,
    SECURITY,
    SETTINGS,
    STOP_LIST,
    TASKS,
    WARMUP,
    WARMUP_STEPS,
    by_category,
    in_project,
)

import conftest
from fakes import Bot, Callback, Message, Pool, State, button_texts, worker_pool

# ⚙️ Настройки' daily caps: 0 is no limit
CAPS = dict(per_account_daily=40, invite_per_account_daily=0, contacts_per_account_daily=0,
            comments_per_account_daily=0, followup_per_account_daily=10, cross_project_days=30)


class _StateData(State):
    """A state that keeps its data (the projects' list stores its buttons' names)."""

    def __init__(self, data=None):
        super().__init__()
        self.data = dict(data or {})

    async def update_data(self, **kw):
        self.data.update(kw)

    async def get_data(self):
        return dict(self.data)


def _buttons(markup):
    return [button for row in markup.inline_keyboard for button in row]


def test_main_menu_is_one_row_the_projects_the_jobs_the_settings():
    rows = [[button.text for button in row] for row in main_menu().keyboard]
    # all the work is a project's: its accounts and their activity are on its card
    assert rows == [[PROJECTS, TASKS, SETTINGS]]
    assert SCREENS[ACCOUNTS].parent == SCREENS[ACTIVITY].parent == CARD and SCREENS[CARD].parent == PROJECTS


def test_every_function_has_one_place_and_the_work_on_a_base_is_a_project_s():

    # a project's card's screens on its files: a group's members as its base, then the check of the scrape's
    # files; the base's actions only; the mailings — the contacts first, a mailing then writes from that worker
    assert [f.key for f in by_category(COLLECT)] == ["members", "verify", "analysis"]
    assert by_category(BASE) == []
    assert [f.key for f in by_category(MAILING)] == ["addcontacts", "pmmailing", "followup"]
    assert by_category(PROJECTS) == []
    assert [f.key for f in by_category(ACTIVITY)][:5] == ["pm", "comments", "watch", "instant", "chat"]  # one target
    assert "invite" in [f.key for f in by_category(ACTIVITY)]  # chat to chat: no base, no project
    assert by_category(ACCOUNTS) == []  # its actions and screens only: the checks are 📋 Список's
    assert [f.key for f in by_category(ACCOUNT_LIST)] == ["status"]
    assert "scrape" not in BOT_FUNCTIONS_BY_KEY  # ▶️ on a project's card only


def test_screen_kb_lists_its_functions_in_order_then_the_way_back():
    buttons = _buttons(screen_kb("🪪 Профиль"))
    keys = [FunctionCB.unpack(b.callback_data).key for b in buttons if b.callback_data.startswith("fn:")]
    assert keys == [f.key for f in by_category("🪪 Профиль")]
    assert buttons[-1].text == "⬅️ Назад"  # the screen opens from the accounts'
    assert NavCB.unpack(buttons[-1].callback_data).screen == ACCOUNTS


def test_sections_explain_their_groups():
    from modules.registry import IN_CHATS, ONE_TARGET, REPORTS

    activity = screen_text(ACTIVITY)
    assert activity.index(f"<i>{ONE_TARGET}</i>") < activity.index("✉️ ЛС человеку") \
        < activity.index(f"<i>{IN_CHATS}</i>") < activity.index("🗳 Голосовать") < activity.index("🤝 Инвайтинг") \
        < activity.index(f"<i>{REPORTS}</i>") < activity.index("🚩 На пост")
    assert "<i>" not in screen_text(SECURITY).split("\n\n<i>⚠️")[0]  # no groups: no subheadings, only the note


def test_hub_screens_pair_only_short_buttons_and_mark_the_submenus():
    from bot.keyboards.menu import SHORT

    rows = [[b.text for b in row] for row in screen_kb(ACCOUNTS).inline_keyboard]
    # only the screens opened from it: the move and the batches are 📋 Список's
    assert rows == [["➕ Добавить ›", "📋 Список ›"], ["🌐 Прокси ›", "🔥 Прогрев ›"],
                    ["🪪 Профиль ›", "🔐 Безопасность ›"], ["⬅️ Назад"]]
    assert all(len(text) <= SHORT for row in rows if len(row) == 2 for text in row)
    submenus = [NavCB.unpack(b.callback_data).screen for b in _buttons(screen_kb(ACCOUNTS))
                if b.callback_data.startswith("nav:") and b.text.endswith(" ›")]
    assert submenus == [ADD, ACCOUNT_LIST, PROXIES, WARMUP, "🪪 Профиль", SECURITY]
    # the pauses and the daily caps on one screen (its view: their values on them)
    assert [[b.text for b in row] for row in screen_kb(SETTINGS).inline_keyboard] == [
        ["⏱ Задержка", "⏳ Пауза профиля"], ["🔀 Между проектами"], ["📨 ЛС", "🤝 Инвайты"],
        ["📇 Контакты", "🗨 Комменты"], ["🔁 Дожим"]]


def test_the_card_holds_its_screens_two_in_a_row_each_acting_on_its_project():
    rows = [[b.text for b in row] for row in screen_kb(CARD, 7).inline_keyboard]
    # in the order of the work: the accounts, collect, the base, its mailings, the answers, what they brought; then
    # the workers' activity, the project
    assert rows == [["🤖 Аккаунты ›", "📥 Сбор ›"], ["🎯 База ›", "📣 Рассылки ›"], ["📮 Входящие ›", "📈 Итоги ›"],
                    ["💬 Активность ›", "🛠 Управление ›"], ["⬅️ Назад"]]
    *screens, back = _buttons(screen_kb(CARD, 7))
    assert {NavCB.unpack(b.callback_data).project for b in screens} == {7}
    assert NavCB.unpack(back.callback_data) == NavCB(screen=PROJECTS)  # the list: no project's
    # a screen's own buttons carry it too: they act on the project they were shown for
    assert {MenuCB.unpack(b.callback_data).project for b in _buttons(screen_kb(COLLECT, 7))
            if b.callback_data.startswith("menu:")} == {7}
    assert {FunctionCB.unpack(b.callback_data).project for b in _buttons(screen_kb(ACTIVITY, 7))
            if b.callback_data.startswith("fn:")} == {7}


def test_a_main_menu_button_closes_a_sign_in_waiting_for_its_code(monkeypatch):
    from bot.services import login as logins

    disconnected = []

    async def disconnect():
        disconnected.append(True)

    monkeypatch.setattr(logins, "_logins", {1: ns(timer=None, client=ns(disconnect=disconnect))})
    state = State()
    asyncio.run(menu.open_from_menu(Message(SETTINGS), state, settings=ns(delay=[1], profile_pause=[60], **CAPS)))
    assert logins._logins == {} and disconnected and state.cleared  # as /cancel: now, not after its timeout


def test_a_button_nothing_takes_is_answered():
    from bot.app import ROUTERS
    from bot.routers import stale

    assert ROUTERS[-1] is stale  # after every other handler
    alerts = []

    async def answer(text=None, **kwargs):
        alerts.append(text)

    asyncio.run(stale.stale_button(ns(answer=answer)))
    assert alerts == ["Кнопка устарела — откройте раздел заново."]


def test_a_message_outside_any_step_gets_the_menu():
    from aiogram.filters import StateFilter

    from bot.routers import stale

    msg = Message("привет")
    asyncio.run(stale.no_step(msg))
    assert msg.answers == [("Выберите раздел в меню ниже 👇", main_menu())]
    [handler] = [h for h in stale.router.message.handlers if h.callback is stale.no_step]
    # in a step (one waiting for a button or a file) the message is not answered with the menu
    assert [f.callback for f in handler.filters if isinstance(f.callback, StateFilter)][0].states == (None,)


def test_a_message_in_a_step_that_waits_for_a_button_is_answered():
    """Every step's message handler comes before it, so only a step with none (a button's) gets here."""
    from bot.routers import stale

    msg = Message("да")
    asyncio.run(stale.button_step(msg))
    assert msg.answers == [("Нажмите кнопку выше — или /cancel, чтобы выйти.", None)]
    handlers = [h.callback for h in stale.router.message.handlers]
    assert handlers.index(stale.no_step) < handlers.index(stale.button_step)  # outside a step: the menu


def test_the_bot_s_commands_are_set_and_a_failure_does_not_stop_the_start():
    from bot.app import set_commands

    class _Bot:
        def __init__(self, fail=False):
            self.fail, self.commands, self.deleted = fail, {}, False

        async def delete_my_commands(self):
            if self.fail:
                raise RuntimeError("Bad Gateway")
            self.deleted = True

        async def set_my_commands(self, commands, scope=None):
            if self.fail:
                raise RuntimeError("Bad Gateway")
            self.commands[scope.chat_id] = [command.command for command in commands]

    bot = _Bot()
    asyncio.run(set_commands(bot, {1, 2}))
    # the admins' chats only: anyone else gets no answer, so no commands either
    assert bot.deleted and bot.commands == {1: ["start", "status", "cancel"], 2: ["start", "status", "cancel"]}
    asyncio.run(set_commands(_Bot(fail=True), {1}))  # only logged


def test_no_workers_names_where_to_add_them():
    from bot.routers._common import ensure_workers
    from modules.registry import menu_path

    alerts = []

    async def answer(text=None, show_alert=False):
        alerts.append((text, show_alert))

    callback = Callback()
    callback.answer = answer
    assert asyncio.run(ensure_workers(callback, ns(count=lambda: 0))) is False
    [(text, popup)] = alerts  # over the screen: no message piled up under it
    assert popup and menu_path(ADD) in text and not callback.message.answers


def test_a_main_menu_button_leaves_any_form():
    """The menu's router opens every screen and comes before any other's input steps, so a main-menu
    button opens its screen instead of being taken as input."""
    from bot.app import ROUTERS
    from bot.routers import projects, settings

    assert ROUTERS[:4] == (menu, accounts, projects, settings)


class _OfflineBot:
    """A Bot whose API calls go nowhere: the handlers' answers are not what is tested."""

    def __new__(cls):
        from aiogram import Bot

        class Offline(Bot):
            async def __call__(self, method, request_timeout=None):
                return None

        return Offline("42:TEST")


def test_a_main_menu_button_in_any_step_opens_its_screen(monkeypatch):
    """Through the real dispatcher: in every step of every flow — those of the first routers too
    (a project's name, a tdata 2FA password) — a main-menu button opens its screen, never is the input."""
    import datetime

    from aiogram import Dispatcher
    from aiogram.fsm.state import State
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.types import Chat, Message, Update, User

    from bot import states
    from bot.app import ROUTERS

    left = []

    def leave(module):
        async def leave_form(message, state):
            left.append(module)
            await state.clear()
        return leave_form

    monkeypatch.setattr(menu, "leave_form", leave(menu.__name__))

    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    dp["workspaces"] = conftest.Workspaces()
    dp["settings"] = ns(delay=[1], profile_pause=[60], trigger="go", messages_count=0, **CAPS)
    for module in ROUTERS:
        monkeypatch.setattr(module.router, "_parent_router", None)  # included again, in this dispatcher
    dp.include_routers(*(module.router for module in ROUTERS))
    bot = _OfflineBot()
    key = StorageKey(bot_id=bot.id, chat_id=1, user_id=1)

    steps = [value for group in vars(states).values() if isinstance(group, type)
             for value in vars(group).values() if isinstance(value, State)]
    # one handler opens them all; 📊 Задачи only shows: the form stays (as /status)
    screens = {**{title: [menu.__name__] for title in (PROJECTS, SETTINGS)}, TASKS: []}

    async def press(step, button):
        await storage.set_state(key, step)
        left.clear()
        message = Message(message_id=1, date=datetime.datetime.now(), chat=Chat(id=1, type="private"),
                          from_user=User(id=1, is_bot=False, first_name="x"), text=button)
        try:
            await dp.feed_update(bot, Update(update_id=1, message=message))
        except Exception:  # a step's handler took it (and missed its other dependencies): asserted below
            pass
        return list(left)

    async def press_all():
        return [(step.state, button) for step in steps for button, screen in screens.items()
                if await press(step, button) != screen]

    try:
        wrong = asyncio.run(press_all())
    finally:
        for module in ROUTERS:
            module.router._parent_router = None
    assert wrong == []


def test_back_button_leads_to_the_parent_and_only_off_the_main_menu():
    for title, screen in SCREENS.items():
        back = [b for b in _buttons(screen_kb(title)) if "Назад" in b.text]
        if screen.parent:
            assert back == [_buttons(screen_kb(title))[-1]], title
            assert NavCB.unpack(back[0].callback_data).screen == screen.parent
        else:  # a main-menu screen
            assert back == [], title


def test_screen_kb_rows_follow_the_subheadings():
    # two short ones in a row, each subheading on a new row
    rows = [[b.text for b in row] for row in screen_kb(ACTIVITY).inline_keyboard]
    assert rows == [["✉️ ЛС человеку", "🗨 Под пост"], ["🆕 Под новые посты"],
                    ["⚡ В чат сразу", "🔔 В чат по слову"],
                    ["🚪 Вступить", "❤️ Реакции"], ["🗳 Голосовать", "🤝 Инвайтинг"],
                    ["🚩 На пост", "📛 На аккаунт"], ["⬅️ Назад"]]
    rows = [[b.text for b in row] for row in screen_kb(SECURITY).inline_keyboard]
    assert rows[-1] == ["⬅️ Назад"]  # the way back on a row of its own


def test_risky_functions_are_marked_in_the_screen_s_text_not_on_their_buttons():
    texts = {b.text for b in _buttons(screen_kb(SECURITY))}
    assert "🧹 Очистить диалоги" in texts and "🔒 Пароль 2FA" in texts
    assert "<b>🧹 Очистить диалоги</b> ⚠️" in screen_text(SECURITY)
    assert not any("⚠️" in b.text for title in SCREENS for b in _buttons(screen_kb(title)))


def test_every_screen_opens_from_its_parent():
    for title, screen in SCREENS.items():
        if screen.parent:
            opens = [NavCB.unpack(b.callback_data).screen for b in _buttons(screen_kb(screen.parent))
                     if b.text == f"{title} ›"]
            assert opens == [title]


def test_activity_button_answers_with_its_functions():
    msg, state = Message("💬 Активность"), State()
    asyncio.run(menu.open_from_menu(msg, state))  # no project opened: none of its work
    assert msg.answers == [("⛔ Сначала откройте проект: 📁 Проекты → проект.", back_kb(PROJECTS))]
    assert not state.cleared

    msg = Message("💬 Активность")
    asyncio.run(menu.open_from_menu(msg, state, workspace=conftest.Workspaces().workspace))
    text, markup = msg.answers[0]
    assert text.startswith("<b>💬 Активность</b> ⚠️\n")  # every function risky: marked once, on the title
    assert "\n<b>🚪 Вступить</b> — воркеры вступают" in text  # each item explained
    assert [b.text for b in _buttons(markup)][0] == "✉️ ЛС человеку"
    assert state.cleared


def test_a_mixed_section_marks_only_its_risky_functions():

    text = screen_text(SECURITY)
    assert text.startswith("<b>🔐 Безопасность</b>\n")
    assert "<b>🧹 Очистить диалоги</b> ⚠️" in text and "\n<b>📴 Чужие сессии</b>" in text


def test_add_account_is_a_screen_offering_phone_for_both_roles_files_and_the_free_ones(monkeypatch):
    from bot.services import screens

    monkeypatch.setattr(screens, "project_name", lambda project: "Green")
    callback, state = Callback(), State()
    asyncio.run(menu.open_by_button(callback, NavCB(screen=ADD, project=4), state, workspace=ns(project_id=4)))
    text, markup = callback.message.edits[0]  # in 🤖 Аккаунты' place, ⬅️ back to it
    assert state.cleared and [[b.text for b in row] for row in markup.inline_keyboard] == [
        ["🤖 Воркер по номеру"], ["👤 Личный по номеру"], ["📎 Из файлов", "🆓 Из свободных"], ["⬅️ Назад"]]
    assert NavCB.unpack(_buttons(markup)[-1].callback_data) == NavCB(screen=ACCOUNTS, project=4)
    files = _buttons(markup)[2]
    assert MenuCB.unpack(files.callback_data) == MenuCB(action=MenuAction.FILES, project=4)  # into its project
    # titled with its path, as every screen, and each choice described
    assert text.split("\n")[0] == "📁 <b>Green</b> › <b>🤖 Аккаунты</b> › <b>➕ Добавить</b>"
    for button in SCREENS[ADD].buttons:
        assert f"<b>{button.title}</b> — {button.hint}" in text


class _StepState(State):
    def __init__(self, step):
        super().__init__()
        self.step = step

    async def get_state(self):
        return None if self.cleared else self.step


def test_cancel_button_leaves_its_own_step():
    from bot.keyboards.common import cancel_kb
    from bot.states import SetSetting

    [button] = _buttons(cancel_kb(SetSetting.value))
    assert button.text == "✖️ Отмена"
    callback, state = Callback(), _StepState(SetSetting.value.state)
    asyncio.run(menu.cancel_button(callback, ChoiceCB.unpack(button.callback_data), state, ns(active=False)))
    # in the prompt's place, back to the screen the form was started from
    assert state.cleared and callback.message.edits == [("Отменено.", back_kb(SETTINGS))]


def test_a_prompt_with_its_own_buttons_has_the_cancel_last():
    from bot.keyboards.common import cancel_kb, choice_kb
    from bot.states import PmMailing

    markup = cancel_kb(PmMailing.path, choice_kb("mail_base", [("📄 A", "0"), ("📄 B", "1")]))
    assert [[b.text for b in row] for row in markup.inline_keyboard] == [["📄 A"], ["📄 B"], ["✖️ Отмена"]]
    assert ChoiceCB.unpack(markup.inline_keyboard[-1][0].callback_data).value == "PmMailing.path"
    assert cancel_kb("PmMailing:path") == cancel_kb(PmMailing.path)  # a step by its name: _check_chats'


def test_cancel_button_of_an_old_prompt_leaves_another_step_alone():
    from bot.keyboards.common import cancel_kb
    from bot.states import SetAutoreplyText, SetSetting

    [button] = _buttons(cancel_kb(SetSetting.value))
    alerts = []

    async def answer(text=None, **kwargs):
        alerts.append(text)

    callback, state = Callback(), _StepState(SetAutoreplyText.input.state)
    callback.answer = answer
    asyncio.run(menu.cancel_button(callback, ChoiceCB.unpack(button.callback_data), state, ns(active=False)))
    assert not state.cleared and callback.message.answers == []
    assert alerts == ["Кнопка устарела — откройте раздел заново."]


def test_a_screen_opens_in_place_of_the_message():
    from bot.services.screens import VIEWS

    for title in SCREENS.keys() - VIEWS.keys():  # as the registry has it
        callback = Callback()
        workspace = conftest.Workspaces().workspace
        project = {"workspace": workspace} if in_project(title) else {}
        asyncio.run(menu.open_by_button(callback, NavCB(screen=title), State(), **project))
        assert callback.message.answers == []  # no new message
        shown = (screen_text(title), screen_kb(title, workspace.project_id if project else 0))
        assert callback.message.edits == [shown]
        assert callback.answered
    assert "облачный пароль" in screen_text(SECURITY)


def test_the_projects_list_has_no_work_without_a_project():
    """All the work on a base is a project's: its card's (bot/routers/projects/)."""
    from bot.routers.projects import listing

    msg = Message(PROJECTS)
    asyncio.run(listing.projects_screen(msg, _StateData(), False))
    text, markup = msg.answers[0]
    assert "Без проекта" not in text and not any("Без проекта" in b.text for b in _buttons(markup))
    assert "🧰 Без проекта" not in SCREENS

def _pool(workers: int, tmp_path):
    """A project's pool with `workers` and no account files (no category to show)."""
    return ns(count=lambda: workers, storage=ns(directory=str(tmp_path)))


def test_back_returns_to_accounts_screen_in_place(tmp_path):
    callback = Callback()
    asyncio.run(menu.open_by_button(callback, NavCB(screen=ACCOUNTS, project=7), State(), pool=_pool(5, tmp_path),
                                    workspace=ns(project_id=7), personal=None))

    text, markup = callback.message.edits[0]
    assert f"<b>{ACCOUNTS}</b>\n\nВоркеров: <b>5</b>" in text
    # its buttons act on its own project, whichever is current later
    assert markup == screen_kb(ACCOUNTS, 7)


def test_accounts_screen_with_no_workers_explains_how_to_add(tmp_path):
    msg = Message(ACCOUNTS)
    asyncio.run(menu.open_from_menu(msg, State(), pool=_pool(0, tmp_path), workspace=ns(project_id=7),
                                    personal=None))

    text, markup = msg.answers[0]
    # the button on this very screen, not a path to it
    assert "Воркеров нет — добавьте их кнопкой «➕ Добавить»." in text and "→" not in text
    assert markup == screen_kb(ACCOUNTS, 7)  # import stays reachable


def test_every_function_is_explained_in_its_section():
    from modules.registry import RISK_NOTE

    assert all(function.hint for function in BOT_FUNCTIONS)
    for category in SCREENS:
        text = screen_text(category)
        risky = any(f.risk == "risky" for f in BOT_FUNCTIONS if f.category == category)
        assert all(f.hint.replace("«", "").split()[0] in text.replace("«", "")
                   for f in BOT_FUNCTIONS if f.category == category)
        assert (RISK_NOTE in text) == risky


def test_accounts_screen_explains_its_buttons(tmp_path):
    msg = Message(ACCOUNTS)
    asyncio.run(accounts.base.accounts_screen(msg, State(), False, _pool(3, tmp_path), ns(project_id=7)))
    text = msg.answers[0][0]
    # each button in the text where it is in the keyboard: the actions, the screens it opens
    for button in SCREENS[ACCOUNTS].buttons:
        assert f"<b>{button.title}</b> — {button.hint}" in text
    assert "📡 Опросить" not in text and "🩺 SpamBot" not in text  # 📋 Список's
    for child in (ACCOUNT_LIST, "🪪 Профиль", SECURITY):
        assert f"<b>{child}</b> — {SCREENS[child].hint}" in text
    assert "Задержка" not in text  # a setting: ⚙️ Настройки


def test_settings_screen_shows_the_values_on_its_buttons_and_explains_them():
    from bot.routers import settings as screen

    settings = ns(delay=[2, 5], profile_pause=[60, 180], **CAPS)
    msg = Message(SETTINGS)
    asyncio.run(screen.settings_screen(msg, State(), False, settings))
    text, markup = msg.answers[0]
    values = ["⏱ Задержка: 2–5 с", "⏳ Пауза профиля: 60–180 с", "🔀 Между проектами: 30 дн.", "📨 ЛС: 40",
              "🤝 Инвайты: ♾", "📇 Контакты: ♾", "🗨 Комменты: ♾", "🔁 Дожим: 10"]
    assert [b.text for b in _buttons(markup)] == values
    for button, shown in zip(SCREENS[SETTINGS].buttons, values):
        assert f"<b>{shown}</b> — {html.escape(button.hint)}" in text
    # the pauses, then the daily caps, each under its subheading
    assert text.index("<i>Паузы</i>") < text.index("⏱ Задержка") < text.index("🔀 Между проектами") \
        < text.index("<i>Дневные лимиты на аккаунт</i>") < text.index("📨 ЛС")


def test_a_live_screen_s_refresh_is_on_its_last_row_by_its_back():
    for title, screen in SCREENS.items():
        last = [b.text for b in screen_kb(title, 7).inline_keyboard[-1]]
        assert ("🔄 Обновить" in last) == screen.refresh
        if screen.refresh:  # anew in its place, in its project
            assert last == ["🔄 Обновить", "⬅️ Назад"] if screen.parent else ["🔄 Обновить"]
            refresh = NavCB.unpack(screen_kb(title, 7).inline_keyboard[-1][0].callback_data)
            assert refresh == NavCB(screen=title, project=7)
    assert {title for title, screen in SCREENS.items() if screen.refresh} == {TASKS, WARMUP, AUTOREPLY, ACCOUNT_LIST,
                                                                                RESULTS, HYPOTHESES, PROXIES, AUTOPILOT,
                                                                                INBOX, FUNNEL, STOP_LIST}


def test_a_saved_setting_brings_back_the_settings_screen_with_the_new_value():
    from bot.routers import settings as screen

    settings = ns(delay=[2, 5], profile_pause=[60, 180], **CAPS)
    settings.set_delay = lambda value: setattr(settings, "delay", value)
    settings.set_profile_pause = lambda value: setattr(settings, "profile_pause", value)

    msg = Message("3-6")
    asyncio.run(screen.setting_typed(msg, _StateData({"setting": "delay"}), settings))
    text, markup = msg.answers[0]
    assert text.startswith("✅ Задержка: 3–6 с.") and "<b>⏱ Задержка: 3–6 с</b>" in text
    assert "⏱ Задержка: 3–6 с" in [b.text for b in _buttons(markup)]

    msg = Message("120")
    asyncio.run(screen.setting_typed(msg, _StateData({"setting": "ppause"}), settings))
    text, markup = msg.answers[0]
    assert text.startswith("✅ Пауза профиля: 120 с.") and "<b>⏳ Пауза профиля: 120 с</b>" in text
    assert "⏳ Пауза профиля: 120 с" in [b.text for b in _buttons(markup)]


def test_start_names_every_main_menu_button():
    from modules.registry import MAIN_MENU

    text = menu.welcome("Ann", 1, 2)
    assert "📁 Проектов: <b>1</b> · 🤖 воркеров: <b>2</b>" in text
    assert MAIN_MENU == (PROJECTS, TASKS, SETTINGS)
    for label in MAIN_MENU:
        assert f"<b>{label}</b> — {SCREENS[label].hint}" in text  # bold, its emoji too: as a screen's title


def test_photo_folder_button_works_only_in_its_step():
    from bot.routers import profile
    from bot.states import ChangePhoto

    [handler] = [h for h in profile.router.callback_query.handlers if h.callback is profile.photo_folder]
    # an old message's button starts nothing
    assert ChangePhoto.photo in [f.callback for f in handler.filters]


def test_status_shows_every_running_job_in_one_message_with_its_stop_and_a_refresh():
    import html

    from bot.services.jobs import JobManager
    from bot.services.progress import Progress

    manager, scrapes, analyses = JobManager(), JobManager(), JobManager()
    workspaces = conftest.Workspaces(scrapes=scrapes, manager=manager, analyses=analyses)
    msg = Message("/status")
    asyncio.run(menu.status(msg, workspaces))
    [(text, markup)] = msg.answers
    assert text == "<b>📊 Задачи</b> — сейчас ничего не выполняется."
    assert [b.text for b in _buttons(markup)] == ["🔄 Обновить"]
    assert NavCB.unpack(_buttons(markup)[0].callback_data) == NavCB(screen=TASKS)  # in place: the screen's view

    manager.acquire("Рассылка", timeout=0)
    manager.progress = Progress()
    scrapes.acquire("Скрап", cancelable=False, timeout=0)
    scrapes.soft_stop()  # a scrape stops by itself: its ⏹ keeps what it collected
    scrapes.progress = Progress()
    analyses.acquire("Анализ", cancelable=False, timeout=0)  # can't be stopped: no ⏹
    msg = Message("/status")
    asyncio.run(menu.status(msg, workspaces))  # no state: a form under way is not left
    # one message: each job with its project's name (none in the file here), a ⏹ for each that can be stopped
    [(text, markup)] = msg.answers
    assert text == "\n\n".join(["<b>📊 Задачи</b> — выполняется: 3",
                                 html.escape(manager.progress.render("📁 ? · Рассылка")),
                                 html.escape(scrapes.progress.render("📁 ? · Скрап")), "▶️ 📁 ? · Анализ"])
    assert [b.text for b in _buttons(markup)] == ["⏹ 📁 ? · Рассылка", "⏹ 📁 ? · Скрап", "🔄 Обновить"]
    stops = [ChoiceCB.unpack(b.callback_data) for b in _buttons(markup)[:2]]
    assert stops == [ChoiceCB(scope="job_stop", value=str(manager.key)),
                     ChoiceCB(scope="scrape_stop", value=str(scrapes.key))]


def test_screen_navigation_closes_a_sign_in_waiting_for_its_code(monkeypatch, tmp_path):
    from bot.routers import _common

    closed = []

    async def close(chat_id):
        closed.append(chat_id)

    monkeypatch.setattr(_common.logins, "close", close)
    asyncio.run(menu.open_by_button(Callback(), NavCB(screen=SECURITY), State(), workspace=ns(project_id=0)))
    asyncio.run(menu.open_by_button(Callback(), NavCB(screen=ACCOUNTS), State(), pool=_pool(1, tmp_path),
                                    workspace=ns(project_id=0), personal=None))
    assert closed == [1, 1]  # as a main-menu button: not left open until its timeout


def test_an_old_navigation_button_is_stale_and_a_new_one_opens_its_screen(monkeypatch):
    """Through the real dispatcher: the buttons of the menu before the screens' tree (a group by its
    index, ⬅️ to a hub) reach the last router only; a screen's button opens it."""
    import datetime

    from aiogram import Bot, Dispatcher
    from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
    from aiogram.types import CallbackQuery, Chat, Message, Update, User

    from bot.app import ROUTERS
    from bot.routers._common import STALE_BUTTON

    calls = []

    class Offline(Bot):
        async def __call__(self, method, request_timeout=None):
            calls.append(method)

    dp = Dispatcher()
    for module in ROUTERS:
        monkeypatch.setattr(module.router, "_parent_router", None)  # included again, in this dispatcher
    dp.include_routers(*(module.router for module in ROUTERS))
    bot = Offline("42:TEST")
    user = User(id=1, is_bot=False, first_name="x")
    message = Message(message_id=1, date=datetime.datetime.now(), chat=Chat(id=1, type="private"), from_user=user,
                      text="…")

    async def tap(data):
        calls.clear()
        callback = CallbackQuery(id="1", from_user=user, chat_instance="1", data=data, message=message)
        await dp.feed_update(bot, Update(update_id=1, callback_query=callback))
        return [type(call) for call in calls], [call.text for call in calls if isinstance(call, AnswerCallbackQuery)]

    try:
        # and those of 🧰 Без проекта, gone: its screen; a card's buttons by its token, before its screens;
        # the chat campaign's settings, now asked by its flow only
        old = ("cat:0", "cat:3", "menu:workers", "menu:projects", "menu:settings", "menu:trigger", "menu:count",
               NavCB(screen="🧰 Без проекта").pack(), NavCB(screen="🤖 Воркеры").pack(),  # renamed: 🤖 Аккаунты
               ChoiceCB(scope="prj_act", value="scrape.t0ken").pack())
        for data in old:
            assert asyncio.run(tap(data)) == ([AnswerCallbackQuery], [STALE_BUTTON]), data
        # a project's screen: in the chat's current project only (bot/services/workspaces.ProjectMiddleware)
        assert asyncio.run(tap(NavCB(screen=SECURITY).pack()))[0] == [SendMessage, AnswerCallbackQuery]
        dp["workspace"] = conftest.Workspaces().workspace
        assert asyncio.run(tap(NavCB(screen=SECURITY).pack()))[0] == [EditMessageText, AnswerCallbackQuery]
    finally:
        for module in ROUTERS:
            module.router._parent_router = None


def test_the_screens_with_live_values_or_of_their_own_kind_register_their_views():
    import bot.app  # noqa: F401 — every router imported, as at the bot's start
    from bot.services.screens import VIEWS

    # the rest: as the registry has them (a project's: with its name)
    assert set(VIEWS) == {PROJECTS, CARD, COLLECT, BASE, MAILING, MANAGE, ACCOUNTS, ACCOUNT_LIST, SETTINGS, AUTOREPLY,
                          TASKS, WARMUP, WARMUP_STEPS, RESULTS, HYPOTHESES, PROXIES, AUTOPILOT, INBOX, FUNNEL,
                          STOP_LIST}


def test_the_tasks_button_shows_what_runs_and_keeps_the_form():

    msg, state = Message(TASKS), State()
    asyncio.run(menu.open_from_menu(msg, state, workspaces=conftest.Workspaces()))
    assert msg.answers[0][0] == "<b>📊 Задачи</b> — сейчас ничего не выполняется."  # as /status
    assert not state.cleared


def test_the_tasks_button_in_a_form_s_step_is_not_its_input(monkeypatch):
    """Through the real dispatcher: 📊 Задачи in a step that takes any text answers with the jobs, and
    the chat stays at that step."""
    import datetime

    from aiogram import Bot, Dispatcher
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.methods import SendMessage
    from aiogram.types import Chat, Message, Update, User

    from bot.app import ROUTERS
    from bot.states import Projects

    sent = []

    class Offline(Bot):
        async def __call__(self, method, request_timeout=None):
            if isinstance(method, SendMessage):
                sent.append(method.text)

    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    dp["workspaces"] = conftest.Workspaces()
    for module in ROUTERS:
        monkeypatch.setattr(module.router, "_parent_router", None)  # included again, in this dispatcher
    dp.include_routers(*(module.router for module in ROUTERS))
    bot = Offline("42:TEST")
    key = StorageKey(bot_id=bot.id, chat_id=1, user_id=1)
    message = Message(message_id=1, date=datetime.datetime.now(), chat=Chat(id=1, type="private"),
                      from_user=User(id=1, is_bot=False, first_name="x"), text=TASKS)

    async def tap():
        await storage.set_state(key, Projects.name)  # a project's name: any text
        await dp.feed_update(bot, Update(update_id=1, message=message))
        return await storage.get_state(key)

    try:
        assert asyncio.run(tap()) == Projects.name.state
    finally:
        for module in ROUTERS:
            module.router._parent_router = None
    assert sent == ["<b>📊 Задачи</b> — сейчас ничего не выполняется."]


class TestCancelNonCancelable:
    def test_reports_job_keeps_running(self):
        from bot.routers import menu
        from bot.services.jobs import JobManager

        replies = []

        async def answer(text, **k):
            replies.append(text)

        class _State:
            async def get_state(self):
                return None

            async def clear(self):
                return None

        async def scenario():
            manager = JobManager()
            manager.acquire("Скрапинг", cancelable=False, timeout=0)
            await menu.cancel(ns(answer=answer), _State(), manager)
            return manager

        manager = asyncio.run(scenario())
        assert manager.active and "не прерывается" in replies[0]


class TestCancelInsideForm:
    def test_form_cancel_keeps_job(self):
        from bot.routers import menu

        stopped = []
        replies = []

        class _State:
            async def get_state(self):
                return "ProfileText:text"

            async def get_data(self):
                return {}

            async def clear(self):
                return None

        async def stop():
            stopped.append(1)
            return True

        async def answer(text, **k):
            replies.append(text)

        asyncio.run(menu.cancel(ns(answer=answer, chat=ns(id=1)), _State(),
                                ns(stop=stop, active=True, label="Рассылка")))
        assert stopped == [] and replies[0].startswith("Отменено.") and "/cancel ещё раз" in replies[0]


class _EmptyState:
    async def get_data(self):
        return {}

    async def get_state(self):
        return None

    async def clear(self):
        return None


class TestStaleFlowGuards:
    def test_reactions_run_stale(self):
        from bot.routers.activity import reactions_run

        answered = []

        class _Cb:
            bot = Bot()
            message = ns(chat=ns(id=1), answer=lambda t, **k: _append(answered, t))

            async def answer(self, text=None, **k):  # a stale tap: said in a pop-up over its message
                if text:
                    answered.append(text)

        async def scenario():
            m = JobManager()
            await reactions_run(_Cb(), ns(value="🔥"), _EmptyState(), Pool(),
                                {}, m)  # empty state -> no data["link"]
            return m.active

        active = asyncio.run(scenario())
        assert active is False and any("устарел" in t for t in answered)

    def test_an_old_reaction_button_in_another_flow_runs_nothing(self):
        from bot.routers.activity import reactions_run
        from bot.states import ChatPost

        answered, cleared = [], []

        class _CommentsState:  # the comments flow, its post link already typed
            async def get_data(self):
                return {"link": "https://t.me/chan/5"}

            async def get_state(self):
                return ChatPost.message.state

            async def clear(self):
                cleared.append(True)

        class _Cb:
            bot = Bot()
            message = ns(chat=ns(id=1), answer=lambda t, **k: _append(answered, t))

            async def answer(self, text=None, **k):  # a stale tap: said in a pop-up over its message
                if text:
                    answered.append(text)

        async def scenario():
            m = JobManager()
            await reactions_run(_Cb(), ns(value="🔥"), _CommentsState(), Pool(), {}, m)
            return m.active

        assert asyncio.run(scenario()) is False  # no reactions on the comments' post
        assert cleared == [] and any("устарел" in t for t in answered)  # nor its flow dropped

    def test_ru_run_stale(self):
        from bot.routers.moderation import ru_run

        async def scenario():
            m = JobManager()
            msg = Message("spam comment")
            await ru_run(msg, _EmptyState(), Pool(), {}, m)  # no username/reason_index
            return msg.texts, m.active

        replies, active = asyncio.run(scenario())
        assert active is False and any("устарел" in r for r in replies)


def _append(bucket, text):
    bucket.append(text)
    return _noop_coro()


async def _noop_coro():
    return None


class TestRequireText:
    class _Msg:
        def __init__(self, text):
            self.text = text
            self.replies = []

        async def answer(self, text, **kwargs):
            self.replies.append(text)

    def test_rejects_non_text(self):
        from bot.routers._common import require_text
        m = self._Msg(None)  # e.g. a sticker/photo on a text step
        assert asyncio.run(require_text(m)) is None
        assert m.replies  # the operator is re-prompted

    def test_returns_stripped_text(self):
        from bot.routers._common import require_text
        m = self._Msg("  hello  ")
        assert asyncio.run(require_text(m)) == "hello"
        assert m.replies == []


@pytest.mark.parametrize("module, handler, key", [("chat_broadcasts", "start", "comments"),
                                                  ("activity", "reactions_start", None),
                                                  ("activity", "poll_start", None), ("moderation", "ru_start", None),
                                                  ("moderation", "rm_start", None)])
def test_a_flow_starts_without_another_flow_s_leftovers(module, handler, key):
    import importlib

    router = importlib.import_module(f"bot.routers.{module}")
    state = State({"trigger": "go!", "link": "https://t.me/old/1"})  # a trigger flow left midway
    args = (FunctionCB(key=key),) if key else ()
    extra = {"workspaces": conftest.Workspaces()} if module == "chat_broadcasts" else {}
    asyncio.run(getattr(router, handler)(Callback(), *args, state, worker_pool(), **extra))
    # the comments run would write that trigger to config.toml (_save_options)
    assert not {"trigger", "link"} & state.data.keys()


def test_the_contacts_and_profile_flows_start_without_leftovers(tmp_path, monkeypatch):
    from bot.routers import audience, profile

    monkeypatch.chdir(tmp_path)  # the profile picker reads stats/ (empty here)
    leftovers = {"trigger": "go!", "path": "assets/databases/G_posts.parquet"}
    state = State(dict(leftovers))
    asyncio.run(audience.ask_base(Message(), state, "G", 0, []))
    assert not leftovers.keys() & state.data.keys()

    state = State(dict(leftovers))
    pool = worker_pool()
    asyncio.run(profile._ask_workers(Callback().message, state, "bio", pool))
    assert not leftovers.keys() & state.data.keys()


# (router, handler, button value, the step its keyboard is shown at, extra handler args)
_MID_FLOW = [
    ("mailing", "mail_skip", "yes", "PmMailing.path", ()),
    ("chat_broadcasts", "mode_pick", "0", "ChatPost.mode", ()),
    ("chat_broadcasts", "mention_pick", "yes", "ChatPost.mode", ("settings",)),
    ("chat_broadcasts", "mmode_pick", "admins", "ChatPost.mode", ("settings",)),
    ("join", "pick_mode", "1", "Join.mode", ()),
    ("join", "pick_captcha", "yes", "Join.mode", ()),
    ("moderation", "ru_reason", "0", "ReportUser.username", ()),
]


def _mid_flow_call(module, handler, value, state, extra):
    import importlib

    router = importlib.import_module(f"bot.routers.{module}")
    callback = Callback()
    extras = [ns(trigger="go", messages_count=0) for _ in extra]
    asyncio.run(getattr(router, handler)(callback, ChoiceCB(scope="x", value=value), state, *extras))
    return callback.alerts + [text for text, _ in callback.message.shown]  # a stale tap: in a pop-up


@pytest.mark.parametrize("module, handler, value, step, extra", _MID_FLOW)
def test_an_old_mid_flow_button_leaves_another_flow_alone(module, handler, value, step, extra):
    from bot.states import Analysis

    state = State({"path": "assets/databases/G_posts.parquet"})  # the analysis' file step
    state.state = Analysis.file
    replies = _mid_flow_call(module, handler, value, state, extra)
    # e.g. «Пропустить тех, кому уже писали?» would lead to a mailing to that posts file's people
    assert replies == ["Кнопка устарела — откройте раздел заново."]
    assert state.state is Analysis.file and state.data == {"path": "assets/databases/G_posts.parquet"}


@pytest.mark.parametrize("module, handler, value, step, extra", _MID_FLOW)
def test_a_mid_flow_button_works_at_its_own_step(module, handler, value, step, extra):
    import bot.states as states

    group, name = step.split(".")
    state = State()
    state.state = getattr(getattr(states, group), name)
    replies = _mid_flow_call(module, handler, value, state, extra)
    assert replies and "устарел" not in replies[0]


BUSY = ns(active=True, label="Рассылка", project_id=7)


def test_a_busy_slot_keeps_a_typed_last_step():
    from bot.routers import invite

    state = State({"source": "@from"})
    state.state = Invite.destination
    msg = Message(text="@to")
    asyncio.run(invite.got_destination(msg, state, None, {}, BUSY))
    (text, markup), = msg.shown
    assert text.startswith("⛔ Занято: идёт «Рассылка»") and text.endswith("пришлите ссылку ещё раз.")
    assert button_texts(markup) == [f"⬅️ {ACTIVITY}"]
    assert state.state == Invite.destination and state.data == {"source": "@from"}  # nothing typed is lost


def test_a_busy_slot_keeps_a_last_button_s_step():
    from bot.routers import activity

    state = State({"link": "https://t.me/c/1/2"})
    state.state = Reactions.link
    callback = Callback()
    asyncio.run(activity.reactions_run(callback, ChoiceCB(scope="reaction", value="🔥"), state, None, {}, BUSY))
    assert callback.alerts[0].startswith("⛔ Занято: идёт «Рассылка»") and callback.message.shown == []
    assert state.state == Reactions.link  # its buttons can be tapped again once that job is over


def test_the_last_router_says_a_stale_button_in_a_pop_up():
    from bot.routers import stale

    said = []
    asyncio.run(stale.stale_button(ns(answer=lambda text, **kw: said.append((text, kw)) or asyncio.sleep(0))))
    assert said == [(STALE_BUTTON, {"show_alert": True})]  # as every other stale tap (stale_tap)


def test_a_long_list_keeps_whole_lines_only_so_an_escaped_name_is_never_cut():
    from bot.routers._common import MAX_MESSAGE, fit_lines

    lines = [f"• @worker{i} — {'&quot;ошибка&quot; ' * 20}" for i in range(100)]  # each ~330 characters
    text = fit_lines(lines, more=5)
    shown = text.split("\n")
    assert len(text) <= MAX_MESSAGE and all(line in lines for line in shown[:-1])  # none cut midway
    assert shown[-1] == f"…и ещё {100 - (len(shown) - 1) + 5}"  # the ones left out, those before too
    assert fit_lines(["a", "b"]) == "a\nb" and fit_lines(["a"], more=3) == "a\n…и ещё 3"


def _nav(markup) -> NavCB:
    [[button]] = markup.inline_keyboard
    return NavCB.unpack(button.callback_data)


def test_a_function_is_run_from_its_screen():
    screen = {key: function.category for key, function in BOT_FUNCTIONS_BY_KEY.items()}
    assert screen["reactions"] == ACTIVITY and screen["2fa"] == SECURITY and screen["name"] == PROFILE
    assert screen["status"] == ACCOUNT_LIST
    assert screen["pmmailing"] == MAILING and screen["members"] == COLLECT  # the card's screens on its files


def test_a_job_s_report_leads_back_to_its_screen_in_its_project(monkeypatch):
    from bot.services import jobs
    from bot.services.workspaces import Workspace
    from modules.registry import BOT_FUNCTIONS_BY_KEY

    finals = []

    class _Reporter:
        def __init__(self, *args, final_markup=None, **kwargs):
            finals.append(final_markup)

        async def start(self):
            return None

        async def finish(self, text):
            return None

    async def pool_run(instance, bot_function, start, report, only=None):
        return None

    monkeypatch.setattr(jobs, "TelegramReporter", _Reporter)
    workspace = Workspace(7, ns(workers=[], run=pool_run), {})  # its slots know their project

    async def scenario():
        await workspace.manager.run(None, 1, workspace.pool, ns(), BOT_FUNCTIONS_BY_KEY["reactions"],
                                    lambda f, r: None, "Реакции…")
        await asyncio.sleep(0.01)

    asyncio.run(scenario())
    [markup] = finals
    assert markup.inline_keyboard[0][0].text == f"⬅️ {ACTIVITY}"
    assert _nav(markup) == NavCB(screen=ACTIVITY, project=7, fresh=True)


def test_back_to_the_card_says_so():
    assert back_kb(CARD, 3).inline_keyboard[0][0].text == "⬅️ К проекту"


def test_a_report_s_back_opens_its_project_s_screen_as_a_new_message(monkeypatch):
    from bot.routers import menu

    green = projects.add("Green", ["@g"])
    workspaces = conftest.Workspaces()
    workspaces.open(1, green)  # its project: ProjectMiddleware made it the chat's (test_workspaces.py)
    callback = Callback()
    asyncio.run(menu.open_by_button(callback, NavCB(screen=ACTIVITY, project=green.id, fresh=True), State(),
                                    workspaces=workspaces, workspace=workspaces.workspace))
    assert callback.message.markups == [None]  # the report stays, without its ⬅️
    text, markup = callback.message.answers[0]
    assert text.startswith(f"📁 <b>Green</b> › <b>{ACTIVITY}</b>")  # the screen says whose it is
    # ...and its buttons act on Green, whichever project the chat is in when they are tapped
    assert {NavCB.unpack(markup.inline_keyboard[-1][0].callback_data).project} == {green.id}


@pytest.mark.parametrize("step, data, screen", [
    ("Reactions:link", {}, ACTIVITY), ("ChatPost:mode", {}, ACTIVITY), ("SetProxy:input", {}, PROXIES),
    ("MoveWorkers:out", {}, ACCOUNT_LIST),
    ("PickWorkers:marks", {"pick_key": "2fa"}, SECURITY), ("PickWorkers:marks", {"pick_key": "bio"}, PROFILE),
    ("SetSetting:value", {"setting": "delay"}, SETTINGS),
    ("SetSetting:value", {"setting": "cap_pm"}, SETTINGS), ("Scrape:date_min", {}, COLLECT),
    ("Projects:edit", {}, COLLECT),
    ("PmMailing:path", {}, MAILING), ("Projects:rename", {}, MANAGE), ("Projects:upload", {}, BASE),
    ("Projects:name", {}, PROJECTS), ("Unknown:step", {}, None),
])
def test_a_form_goes_back_to_where_it_was_started(step, data, screen):
    from bot.states import origin

    assert origin(step, data) == screen


def test_every_form_has_a_way_back():
    """A new StatesGroup is placed in bot/states.ORIGINS, or its ✖️ would lead to the main menu."""
    from aiogram.fsm.state import StatesGroup

    from bot import states

    groups = [name for name, value in vars(states).items()
              if isinstance(value, type) and issubclass(value, StatesGroup) and value is not StatesGroup]
    own = ("PickWorkers", "Projects", "SetSetting")  # by their data: bot/states.origin
    assert [name for name in groups if name not in states.ORIGINS and name not in own] == []


def test_cancel_in_a_project_s_form_goes_back_to_its_screen_in_place():
    from bot.routers import menu
    from bot.states import Reactions

    callback, state = Callback(), State(state=Reactions.link)
    asyncio.run(menu.cancel_button(callback, ChoiceCB(scope="cancel", value="Reactions.link"), state,
                                   ns(active=False), conftest.Workspaces().workspace))
    [(text, markup)] = callback.message.edits
    assert text == "Отменено." and state.state is None
    assert _nav(markup) == NavCB(screen=ACTIVITY, project=1, fresh=True)


def test_a_message_telegram_won_t_delete_is_left_quietly():
    """A password or a login code is deleted best effort: one Telegram refuses to delete is no error for the flow."""
    from aiogram.exceptions import TelegramBadRequest

    from bot.routers._common import delete_quietly

    class _Undeletable(Message):
        async def delete(self):
            raise TelegramBadRequest(method=None, message="Bad Request: message can't be deleted")

    message = _Undeletable("secret")
    asyncio.run(delete_quietly(message))
    assert not message.deleted


def test_one_emoji_starts_one_meaning_across_the_menu():
    """A button's emoji says what it is: two labels share one only as one meaning — a run, an edit, a download, a
    function and its daily cap… (FAMILIES); any other pair fails here. 🔄 is Обновить only, 🔁 the follow-up, 🗓 a daily
    run, 🩺 the SpamBot check, a switch-off ⏸ (⏹ stops a job)."""
    from bot.keyboards.menu import REFRESH
    from bot.routers import autopilot, autoreply, hypotheses, results, settings, warmup
    from bot.routers.accounts import base, card
    from bot.routers.projects import views
    from bot.services import toolsy_sync
    from modules import outreach
    from modules import warmup as warmup_data

    labels = [*SCREENS, *(b.title for s in SCREENS.values() for b in s.buttons), *(f.title for f in BOT_FUNCTIONS),
              *outreach.STAGES.values(), outreach.PAID_STAGE, *warmup_data.CATEGORIES.values(), REFRESH,
              results.PAY, results.JOINS, results.TOOLSY, results.COSTS, results.REPORT, hypotheses.CLOSE,
              hypotheses.EDIT, hypotheses.DELETE, toolsy_sync.PROJECTS, autopilot.OFF[0],
              *(label for label, _ in autoreply.TOGGLE.values()), autoreply.EDIT_TEXT[0], autoreply.ALL_WORKERS[0],
              warmup.RESET, *(name for name, _ in warmup.NUMBERS.values()), *(name for name, _ in warmup.OWN_BUTTONS),
              base.WHOLE_BASE, base.ZIP, card.PERSONAL_TITLE, card.CODES, card.AGE, card.DELETE, card.RESUME,
              views.NEW_PROJECT, views.FROM_SCRAPE, settings.UNLIMITED]
    families = {
        "▶️": {"▶️ Вернуть", "▶️ Включить", "▶️ Прогреть", "▶️ Скрап"},  # a start
        "✏️": {"✏️ Изменить текст", "✏️ Имя", "✏️ Переименовать"},  # an edit
        "➕": {"➕ Добавить", "➕ Новый проект"}, "🆕": {"🆕 Под новые посты", "🆕 Новые"},
        "👤": {"👤 Личные", "👤 Личный по номеру"}, "💰": {"💰 Оплатил", "💰 Отметить оплату"},
        "📁": {"📁 Проект", "📁 Проекты"}, "📄": {"📄 Отчёт .md", "📄 Свой список"}, "📅": {"📅 Дней", "📅 Срок"},
        "📥": {"📥 Из готового скрапа", "📥 Сбор"}, "📦": {"📦 Все аккаунты", "📦 Скачать ZIP", "📦 Скачать базу"},
        "🚪": {"🚪 Вступить", "🚪 Вступления"}, "🤖": {"🤖 Аккаунты", "🤖 Воркер по номеру"},
        "🧹": {"🧹 Очистить базу", "🧹 Очистить диалоги"},
        # a function and its daily cap (⚙️ Настройки)
        "📇": {"📇 В контакты", "📇 Контакты"}, "📨": {"📨 ЛС", "📨 Рассылка"}, "🗨": {"🗨 Комменты", "🗨 Под пост"},
        "🤝": {"🤝 Инвайтинг", "🤝 Инвайты"},
    }
    by = {}
    for label in labels:
        by.setdefault(label.split(" ")[0], set()).add(label)
    assert {emoji: found for emoji, found in by.items() if len(found) > 1} == families
    assert by["🔄"] == {REFRESH} and by["🔁"] == {"🔁 Дожим"} and by["🩺"] == {"🩺 SpamBot"}
    assert autopilot.OFF[0] == autoreply.TOGGLE[True][0] == "⏸ Выключить"


def test_the_card_lists_its_screens_with_what_each_holds(tmp_path, monkeypatch):
    from bot.routers.projects import views

    monkeypatch.setattr(views.project_card, "summary", lambda project, workers, warmup: "📁 <b>Green</b>\n\nсводка")
    monkeypatch.setattr(views.warmup, "summary", lambda storage: "")
    workspaces = ns(open=lambda chat, project: ns(pool=ns(count=lambda: 0, storage=None)))
    message = Message()
    asyncio.run(views.show_card(message, _StateData(), workspaces, projects.Project("Green", [], id=7)))
    text, markup = message.answers[0]
    assert text.startswith("📁 <b>Green</b>\n\nсводка\n\n")
    lines = text.split("\n\n", 2)[2].split("\n")
    children = [title for title, screen in SCREENS.items() if screen.parent == CARD]
    assert lines == [f"<b>{title}</b> — {html.escape(SCREENS[title].hint)}" for title in children]
    # the summary keeps its room: a top-up's channels alone may take 1500 (project_card.MAX_CHANNELS_TEXT)
    assert len("\n".join(lines)) < 1000
