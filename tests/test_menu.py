"""Offline tests for the bot menu navigation (bot/keyboards/menu.py, bot/services/screens.py, bot/routers/menu.py)."""

import asyncio
import html
from types import SimpleNamespace as ns

import importlib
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
    CAPS as CAPS_SCREEN,
    FILTERS,
    IN_CHATS,
    PAUSES,
    REPORTS,
    WRITE,
    MAILING,
    BOT_FUNCTIONS,
    BOT_FUNCTIONS_BY_KEY,
    CARD,
    COLLECT,
    DIAGNOSTICS,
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
CAPS = {"per_account_daily": [40], "invite_per_account_daily": [0], "contacts_per_account_daily": [0],
            "comments_per_account_daily": [0], "followup_per_account_daily": [10], "cross_project_days": 30,
            "inactive_days": 0}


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
    # 💬 Активность: its screens only — every worker on one target, the actions in chats, the reports
    assert by_category(ACTIVITY) == []
    assert [f.key for f in by_category(WRITE)] == ["pm", "comments", "watch", "instant", "chat"]
    assert [f.key for f in by_category(IN_CHATS)] == ["join", "reactions", "poll", "invite"]  # chat to chat too
    assert [f.key for f in by_category(REPORTS)] == ["report", "reportuser"]
    assert by_category(ACCOUNTS) == []  # its actions and screens only: the checks are 📋 Все аккаунты's
    assert [f.key for f in by_category(ACCOUNT_LIST)] == ["status"]
    assert "scrape" not in BOT_FUNCTIONS_BY_KEY  # ▶️ on a project's card only


def test_screen_kb_lists_its_functions_in_order_then_the_way_back():
    buttons = _buttons(screen_kb("🪪 Профиль"))
    keys = [FunctionCB.unpack(b.callback_data).key for b in buttons if b.callback_data.startswith("fn:")]
    assert keys == [f.key for f in by_category("🪪 Профиль")]
    assert buttons[-1].text == "⬅️ Назад"  # the screen opens from the accounts'
    assert NavCB.unpack(buttons[-1].callback_data).screen == ACCOUNTS


def test_activity_and_settings_are_hubs_of_their_screens():
    # 💬 Активность and ⚙️ Настройки: their screens only, each explained, two in a row
    activity = screen_text(ACTIVITY)
    assert activity.index(WRITE) < activity.index(IN_CHATS) < activity.index(REPORTS)
    assert all(f"<b>{child}</b> — {SCREENS[child].hint}" in activity for child in (WRITE, IN_CHATS, REPORTS))
    assert [[b.text for b in row] for row in screen_kb(ACTIVITY).inline_keyboard] == [
        [f"{WRITE} ›", f"{IN_CHATS} ›"], [f"{REPORTS} ›"], ["⬅️ Назад"]]
    assert [[b.text for b in row] for row in screen_kb(SETTINGS).inline_keyboard] == [
        [f"{PAUSES} ›", f"{CAPS_SCREEN} ›"], [f"{FILTERS} ›", f"{DIAGNOSTICS} ›"]]
    assert "<i>" not in screen_text(SECURITY).split("\n\n<i>⚠️")[0]  # no groups: no subheadings, only the note


def test_hub_screens_pair_only_short_buttons_and_mark_the_submenus():
    from bot.keyboards.menu import SHORT

    rows = [[b.text for b in row] for row in screen_kb(ACCOUNTS).inline_keyboard]
    # only the screens opened from it: the move and the batches are 📋 Все аккаунты's
    assert rows == [["➕ Добавить ›", "📋 Все аккаунты ›"], ["🌐 Прокси ›", "🔥 Прогрев ›"],
                    ["🪪 Профиль ›", "🔐 Безопасность ›"], ["🔄 Обновить", "⬅️ Назад"]]
    assert all(len(text) <= SHORT for row in rows if len(row) == 2 for text in row)
    submenus = [NavCB.unpack(b.callback_data).screen for b in _buttons(screen_kb(ACCOUNTS))
                if b.callback_data.startswith("nav:") and b.text.endswith(" ›")]
    assert submenus == [ADD, ACCOUNT_LIST, PROXIES, WARMUP, "🪪 Профиль", SECURITY]
    # the pauses, the daily caps and whom not to write to, each a screen of ⚙️ Настройки (their views: the values on
    # them); the stop list right under whom not to write to
    rows = {title: [[b.text for b in row] for row in screen_kb(title).inline_keyboard]
            for title in (PAUSES, CAPS_SCREEN, FILTERS)}
    assert rows == {PAUSES: [["⏱ Общая пауза", "⏲ Пауза воркера"], ["🐢 Между ЛС", "⏳ Смена профиля"], ["⬅️ Назад"]],
                    CAPS_SCREEN: [["📨 ЛС", "🤝 Инвайты"], ["📇 Контакты", "🗨 Комменты"], ["🔁 Дожим"], ["⬅️ Назад"]],
                    FILTERS: [["🔀 Писал другой проект"], ["💤 Давно не в сети"], ["🚫 Стоп-лист ›"], ["⬅️ Назад"]]}


def test_the_card_holds_its_screens_two_in_a_row_each_acting_on_its_project():
    rows = [[b.text for b in row] for row in screen_kb(CARD, 7).inline_keyboard]
    # in the order of the work: the accounts, collect, the base, its mailings, the answers, what they brought; then
    # the workers' activity, the project
    assert rows == [["🤖 Аккаунты ›", "📥 Сбор ›"], ["🎯 База ›", "📣 Рассылки ›"], ["📮 Входящие ›", "📈 Итоги ›"],
                    ["💬 Активность ›", "🛠 Управление ›"], ["🔄 Обновить", "⬅️ Назад"]]
    *screens, back = _buttons(screen_kb(CARD, 7))
    assert {NavCB.unpack(b.callback_data).project for b in screens} == {7}
    assert NavCB.unpack(back.callback_data) == NavCB(screen=PROJECTS)  # the list: no project's
    # a screen's own buttons carry it too: they act on the project they were shown for
    assert {MenuCB.unpack(b.callback_data).project for b in _buttons(screen_kb(COLLECT, 7))
            if b.callback_data.startswith("menu:")} == {7}
    assert {FunctionCB.unpack(b.callback_data).project for b in _buttons(screen_kb(IN_CHATS, 7))
            if b.callback_data.startswith("fn:")} == {7}
    assert {NavCB.unpack(b.callback_data).project for b in _buttons(screen_kb(ACTIVITY, 7))} == {7}


def test_a_main_menu_button_closes_a_sign_in_waiting_for_its_code(monkeypatch):
    from bot.services import login as logins

    disconnected = []

    async def disconnect():
        disconnected.append(True)

    monkeypatch.setattr(logins, "_logins", {1: ns(timer=None, client=ns(disconnect=disconnect))})
    state = State()
    settings = ns(delay=[1], worker_gap=[60], pm_gap=[600, 1200], profile_pause=[60], **CAPS)
    asyncio.run(menu.open_from_menu(Message(SETTINGS), state, settings=settings))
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
    assert msg.answers == [("Нажмите кнопку выше — или «✖️ Отмена», чтобы выйти.", None)]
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
    dp["settings"] = ns(delay=[1], worker_gap=[60], pm_gap=[600, 1200], profile_pause=[60], trigger="go",
                        messages_count=0, **CAPS)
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
    rows = [[b.text for b in row] for row in screen_kb(WRITE).inline_keyboard]
    assert rows == [["✉️ Написать человеку"], ["🗨 Коммент к посту"], ["🆕 Комменты к новым постам"],
                    ["⚡ В чат сразу"], ["🔔 В чат по сигналу"], ["⬅️ Назад"]]  # past SHORT: a row of its own
    rows = [[b.text for b in row] for row in screen_kb(IN_CHATS).inline_keyboard]
    assert rows == [["🚪 Вступить в чат", "❤️ Реакции"], ["🗳 Голосовать"], ["🤝 Пригласить в чат"], ["⬅️ Назад"]]
    rows = [[b.text for b in row] for row in screen_kb(SECURITY).inline_keyboard]
    assert rows[-1] == ["⬅️ Назад"]  # the way back on a row of its own


def test_risky_functions_are_marked_in_the_screen_s_text_not_on_their_buttons():
    texts = {b.text for b in _buttons(screen_kb(SECURITY))}
    assert "🧨 Стереть диалоги" in texts and "🔒 Пароль 2FA" in texts
    assert "<b>🧨 Стереть диалоги</b> ⚠️" in screen_text(SECURITY)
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
    assert text.startswith("<b>💬 Активность</b>\n")  # its screens: none of them a worker's action
    assert f"\n<b>{IN_CHATS}</b> — {SCREENS[IN_CHATS].hint}" in text  # each one explained
    assert [b.text for b in _buttons(markup)][0] == f"{WRITE} ›"
    assert state.cleared

    text = screen_text(IN_CHATS)
    assert text.startswith(f"<b>{IN_CHATS}</b> ⚠️\n")  # every function risky: marked once, on the title
    assert "<blockquote expandable><b>🚪 Вступить в чат</b> — воркеры вступают" in text  # each explained, folded


def test_a_mixed_section_marks_only_its_risky_functions():

    text = screen_text(SECURITY)
    assert text.startswith("<b>🔐 Безопасность</b>\n")
    assert "<b>🧨 Стереть диалоги</b> ⚠️" in text and "\n<b>📴 Выйти с устройств</b>" in text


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
    settings = ns(delay=[2, 5], worker_gap=[60, 180], pm_gap=[600, 1200], profile_pause=[60, 180], **CAPS)
    asyncio.run(menu.cancel_button(callback, ChoiceCB.unpack(button.callback_data), state, manager=ns(active=False),
                                   settings=settings))
    # one tap: the screen the form was started from, in the prompt's place; «Отменено» in a pop-up
    [(text, _)] = callback.message.edits
    assert state.cleared and text.startswith(f"<b>{SETTINGS}</b>") and callback.answers == [("Отменено.", False)]


def test_a_form_opens_in_its_screen_s_place_and_its_cancel_brings_the_screen_back_there():
    """No screen is left above a prompt: ✖️ would make it a second copy of that screen."""
    from bot.routers import _common
    from bot.states import StopListAdd

    callback, state = Callback(), State()
    assert asyncio.run(_common.start_form(callback, state, StopListAdd.input, "<b>🚫 Стоп-лист</b> — пришлите список"))
    assert callback.message.edits and not callback.message.answers  # the prompt: in the screen's place
    [cancel] = _buttons(callback.message.edits[-1][1])
    asyncio.run(menu.cancel_button(callback, ChoiceCB.unpack(cancel.callback_data), state, manager=ns(active=False)))
    assert not callback.message.answers and callback.message.edits[-1][0].startswith(f"<b>{STOP_LIST}</b>")


def test_a_question_asked_again_has_its_step_s_cancel():
    """A wrong answer is asked again with the step's ✖️ Отмена (the step: StepMiddleware's, for its handler's
    time), so the way out is under the last message; outside a step's handler, without it."""
    from bot.middlewares.step import StepMiddleware
    from bot.routers._common import ask_again
    from bot.states import SetSetting

    message = Message("abc")

    async def handler(event, data):
        await ask_again(event, "Нужно число. Пришлите ещё раз:")

    asyncio.run(StepMiddleware()(handler, message, {"raw_state": SetSetting.value.state}))
    [(text, markup)] = message.answers
    assert text == "Нужно число. Пришлите ещё раз:" and button_texts(markup) == ["✖️ Отмена"]
    assert ChoiceCB.unpack(markup.inline_keyboard[0][0].callback_data).value == "SetSetting.value"

    outside = Message("abc")
    asyncio.run(ask_again(outside, "Пришлите ещё раз:"))
    assert outside.answers == [("Пришлите ещё раз:", None)]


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
    asyncio.run(menu.cancel_button(callback, ChoiceCB.unpack(button.callback_data), state, manager=ns(active=False)))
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
    assert "📡 Опрос профилей" not in text and "🩺 Ограничения" not in text  # 📋 Все аккаунты's
    for child in (ACCOUNT_LIST, "🪪 Профиль", SECURITY):
        assert f"<b>{child}</b> — {SCREENS[child].hint}" in text
    assert "Задержка" not in text  # a setting: ⚙️ Настройки


def test_settings_screens_show_the_values_on_their_buttons_and_explain_them():
    importlib.import_module("bot.routers.settings")  # registers the views
    from bot.services.screens import VIEWS

    settings = ns(delay=[2, 5], worker_gap=[60, 180], pm_gap=[600, 1200], profile_pause=[60, 180], **CAPS)
    values = {PAUSES: ["⏱ Общая пауза: 2–5 с", "⏲ Пауза воркера: 60–180 с", "🐢 Между ЛС: 600–1200 с",
                       "⏳ Смена профиля: 60–180 с"],
              CAPS_SCREEN: ["📨 ЛС: 40", "🤝 Инвайты: ♾", "📇 Контакты: ♾", "🗨 Комменты: ♾", "🔁 Дожим: 10"],
              FILTERS: ["🔀 Писал другой проект: 30 дн.", "💤 Давно не в сети: ⭕ выкл"]}
    for title, shown in values.items():
        msg = Message(title)
        asyncio.run(VIEWS[title](msg, State(), False, settings=settings))
        text, markup = msg.answers[0]
        assert text.startswith(f"<b>{title}</b> — общие для всех проектов")
        assert [b.text for b in _buttons(markup)] == [*shown, *(["🚫 Стоп-лист ›"] if title == FILTERS else []),
                                                      "⬅️ Назад"]
        for button, label in zip(SCREENS[title].buttons, shown, strict=True):
            assert f"<b>{label}</b> — {html.escape(button.hint)}" in text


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
                                                                                INBOX, FUNNEL, STOP_LIST, CARD,
                                                                                ACCOUNTS, COLLECT, BASE, DIAGNOSTICS}


def test_a_saved_setting_brings_back_the_settings_screen_with_the_new_value():
    from bot.routers import settings as screen

    settings = ns(delay=[2, 5], worker_gap=[60, 180], pm_gap=[600, 1200], profile_pause=[60, 180], **CAPS)
    settings.set_delay = lambda value: setattr(settings, "delay", value)
    settings.set_limit = lambda key, value: setattr(settings, key, value)

    msg = Message("3-6")
    asyncio.run(screen.setting_typed(msg, _StateData({"setting": "delay"}), settings))
    text, markup = msg.answers[0]
    assert text.startswith("✅ Общая пауза: 3–6 с.") and "<b>⏱ Общая пауза: 3–6 с</b>" in text
    assert "⏱ Общая пауза: 3–6 с" in [b.text for b in _buttons(markup)]

    msg = Message("120")
    asyncio.run(screen.setting_typed(msg, _StateData({"setting": "ppause"}), settings))
    text, markup = msg.answers[0]
    assert text.startswith("✅ Смена профиля: 120 с.") and "<b>⏳ Смена профиля: 120 с</b>" in text
    assert "⏳ Смена профиля: 120 с" in [b.text for b in _buttons(markup)]

    msg = Message("90-240")
    asyncio.run(screen.setting_typed(msg, _StateData({"setting": "worker_gap"}), settings))
    text, markup = msg.answers[0]
    assert text.startswith("✅ Пауза воркера: 90–240 с. Действует сразу, и в идущих задачах.")
    assert settings.worker_gap == [90, 240]
    assert "⏲ Пауза воркера: 90–240 с" in [b.text for b in _buttons(markup)]

    # back on the screen of the value set, not another's: a cap's on 📏 Лимиты в день, its ⬅️ to ⚙️ Настройки
    settings.set_daily_cap = lambda key, value: setattr(settings, key, value)
    msg = Message("25")
    asyncio.run(screen.setting_typed(msg, _StateData({"setting": "cap_pm"}), settings))
    text, markup = msg.answers[0]
    assert text.startswith("✅ ЛС: 25.") and f"<b>{CAPS_SCREEN}</b>" in text
    assert [b.text for b in _buttons(markup)] == ["📨 ЛС: 25", "🤝 Инвайты: ♾", "📇 Контакты: ♾", "🗨 Комменты: ♾",
                                                  "🔁 Дожим: 10", "⬅️ Назад"]
    assert NavCB.unpack(_buttons(markup)[-1].callback_data) == NavCB(screen=SETTINGS)


def test_no_function_nor_action_is_lost_from_the_menu():
    """Every function and every screen's action has its screen, and that screen is reached from the main menu."""
    from modules.registry import MAIN_MENU, screen_of, trail

    keys = [f.key for f in BOT_FUNCTIONS] + [b.action for screen in SCREENS.values() for b in screen.buttons]
    assert (len(BOT_FUNCTIONS), len(keys)) == (32, 63) and len(set(keys)) == len(keys)
    assert all(trail(screen_of(key))[0] in MAIN_MENU for key in keys)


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
    scrapes.acquire("Парсинг", cancelable=False, timeout=0)
    scrapes.soft_stop()  # a scrape stops by itself: its ⏹ keeps what it collected
    scrapes.progress = Progress()
    analyses.acquire("Анализ", cancelable=False, timeout=0)  # can't be stopped: no ⏹
    msg = Message("/status")
    asyncio.run(menu.status(msg, workspaces))  # no state: a form under way is not left
    # one message: each job with its project's name (none in the file here), a ⏹ for each that can be stopped
    [(text, markup)] = msg.answers
    assert text == "\n\n".join(["<b>📊 Задачи</b> — выполняется: 3",
                                 html.escape(manager.progress.render("📁 ? · Рассылка")),
                                 html.escape(scrapes.progress.render("📁 ? · Парсинг")), "▶️ 📁 ? · Анализ"])
    assert [b.text for b in _buttons(markup)] == ["⏹ 📁 ? · Рассылка", "⏹ 📁 ? · Парсинг", "🔄 Обновить"]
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
    importlib.import_module("bot.app")  # every router imported, as at the bot's start
    from bot.services.screens import VIEWS

    # the rest: as the registry has them (a project's: with its name)
    assert set(VIEWS) == {PROJECTS, CARD, COLLECT, BASE, MAILING, MANAGE, ACCOUNTS, ACCOUNT_LIST, PAUSES, CAPS_SCREEN,
                          FILTERS, AUTOREPLY,
                          TASKS, WARMUP, WARMUP_STEPS, RESULTS, HYPOTHESES, PROXIES, AUTOPILOT, INBOX, FUNNEL,
                          STOP_LIST, DIAGNOSTICS}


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
            manager.acquire("Парсинг", cancelable=False, timeout=0)
            await menu.cancel(ns(answer=answer), _State(), manager=manager)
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
                                manager=ns(stop=stop, active=True, label="Рассылка")))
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


def test_the_worker_picker_s_last_button_says_whether_it_runs_or_asks_on(tmp_path, monkeypatch):
    """A function with nothing more to ask runs on the picker's last button: ▶️ Запустить, not ▶️ Далее."""
    from bot.routers import profile

    monkeypatch.chdir(tmp_path)  # the picker reads stats/ (empty here)
    for key, go in (("bio", "▶️ Далее"), ("terminate", "▶️ Запустить"), ("lastseen", "▶️ Запустить")):
        callback = Callback()
        asyncio.run(profile._ask_workers(callback.message, State(), key, worker_pool()))
        assert go in [b.text for row in callback.message.edits[-1][1].inline_keyboard for b in row], key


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
    assert button_texts(markup) == [f"⬅️ {IN_CHATS}"]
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
    assert screen["reactions"] == IN_CHATS and screen["2fa"] == SECURITY and screen["name"] == PROFILE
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
    assert markup.inline_keyboard[0][0].text == f"⬅️ {IN_CHATS}"
    assert _nav(markup) == NavCB(screen=IN_CHATS, project=7, fresh=True)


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


def test_a_notice_s_buttons_stay_once_one_is_tapped():
    """📋 Итоги дня's › to each project's card: one opened as a new message, the notice keeps them all."""
    from bot.keyboards.menu import open_kb
    from bot.routers import menu

    green = projects.add("Green", ["@g"])
    workspaces = conftest.Workspaces()
    workspaces.open(1, green)
    callback = Callback()
    callback.message.reply_markup = open_kb((CARD, green.id, "Green"), (CARD, 9, "Blue"))
    asyncio.run(menu.open_by_button(callback, NavCB(screen=ACTIVITY, project=green.id, fresh=True), State(),
                                    workspaces=workspaces, workspace=workspaces.workspace))
    assert callback.message.markups == [] and callback.message.answers  # the notice untouched, the screen new

    lone = Callback()  # ⏸'s or 🛑's notice: its one › stays too
    lone.message.reply_markup = open_kb((ACTIVITY, green.id, ""))
    lone.data = lone.message.reply_markup.inline_keyboard[0][0].callback_data
    asyncio.run(menu.open_by_button(lone, NavCB.unpack(lone.data), State(), workspaces=workspaces,
                                    workspace=workspaces.workspace))
    assert lone.message.markups == [] and lone.message.answers

    report = Callback()  # a report's ⬅️: it goes, the report stays
    report.message.reply_markup = back_kb(ACTIVITY, green.id)
    report.data = report.message.reply_markup.inline_keyboard[0][0].callback_data
    asyncio.run(menu.open_by_button(report, NavCB.unpack(report.data), State(), workspaces=workspaces,
                                    workspace=workspaces.workspace))
    assert report.message.markups == [None] and report.message.answers


@pytest.mark.parametrize("step, data, screen", [
    ("Reactions:link", {}, IN_CHATS), ("ChatPost:mode", {}, WRITE), ("ReportUser:username", {}, REPORTS),
    ("SetProxy:input", {}, PROXIES),
    ("MoveWorkers:out", {}, ACCOUNT_LIST),
    ("PickWorkers:marks", {"pick_key": "2fa"}, SECURITY), ("PickWorkers:marks", {"pick_key": "bio"}, PROFILE),
    ("SetSetting:value", {"setting": "delay"}, PAUSES), ("SetSetting:value", {"setting": "cap_pm"}, CAPS_SCREEN),
    ("SetSetting:value", {"setting": "cross_days"}, FILTERS), ("SetSetting:value", {"setting": "gone"}, SETTINGS),
    ("Scrape:date_min", {}, COLLECT), ("Projects:edit", {}, COLLECT),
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
                                   manager=ns(active=False), workspace=conftest.Workspaces().workspace))
    [(text, markup)] = callback.message.edits
    assert f"<b>{IN_CHATS}</b>" in text and state.state is None and callback.alerts == ["Отменено."]
    assert NavCB.unpack(markup.inline_keyboard[-1][0].callback_data) == NavCB(screen=ACTIVITY, project=1)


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
    run, 🩺 the restrictions' check (@SpamBot), a switch-off ⏸ (⏹ stops a job)."""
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
        "▶️": {"▶️ Вернуть", "▶️ Включить", "▶️ Прогреть сейчас", "▶️ Начать парсинг"},  # a start
        "✏️": {"✏️ Изменить текст", "✏️ Имя", "✏️ Переименовать"},  # an edit
        "➕": {"➕ Добавить", "➕ Добавить людей", "➕ Новый проект"},  # an add
        "🆕": {"🆕 Комменты к новым постам", "🆕 Новые", "🆕 New"},
        "👤": {"👤 Личные", "👤 Личный по номеру"}, "💰": {"💰 Won", "💰 Отметить оплату"},
        "📁": {"📁 Проект", "📁 Проекты"},
        "📅": {"📅 Дней", "📅 Срок оплаты"},
        "📥": {"📥 Из готового парсинга", "📥 Сбор"},
        "📦": {"📦 Скачать все (ZIP)", "📦 Скачать ZIP", "📦 Скачать базу"},
        "🚪": {"🚪 Вступить в чат", "🚪 Вступления"}, "🤖": {"🤖 Аккаунты", "🤖 Воркер по номеру"},
        # a function and its daily cap (⚙️ Настройки)
        "📇": {"📇 Добавить в контакты", "📇 Контакты"}, "📨": {"📨 ЛС", "📨 Рассылка в ЛС"},
        "🗨": {"🗨 Комменты", "🗨 Коммент к посту"},
        "🤝": {"🤝 Пригласить в чат", "🤝 Инвайты"},
        "📺": {"📺 Канал в профиль", "📺 Убрать канал"},  # the profile's channel: set and taken off
    }
    by = {}
    for label in labels:
        by.setdefault(label.split(" ")[0], set()).add(label)
    assert {emoji: found for emoji, found in by.items() if len(found) > 1} == families
    assert by["🔄"] == {REFRESH} and by["🔁"] == {"🔁 Дожим"} and by["🩺"] == {"🩺 Ограничения"}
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
    children = [title for title, screen in SCREENS.items() if screen.parent == CARD]
    lines = [f"<b>{title}</b> — {html.escape(SCREENS[title].hint)}" for title in children]
    assert text.split("\n\n", 2)[2] == f"<blockquote expandable>{chr(10).join(lines)}</blockquote>"  # folded
    # the summary keeps its room: a top-up's channels alone may take 1500 (project_card.MAX_CHANNELS_TEXT)
    assert len("\n".join(lines)) < 1000


def test_a_busy_slot_s_answer_keeps_its_form_s_cancel_under_it():
    """The form's step stays (what was sent can be sent again): its ✖️ under the answer, not a ⬅️ that would read as
    the form left."""
    from bot.middlewares.step import STEP
    from bot.routers._common import busy_step

    msg = Message("текст")

    async def typed():
        STEP.set("PmBroadcast:message")
        await busy_step(msg, ns(active=True, label="Рассылка", project_id=3), ACTIVITY)

    asyncio.run(typed())
    text, markup = msg.answers[0]
    assert "Когда она закончится, пришлите сообщение ещё раз." in text
    assert ChoiceCB.unpack(markup.inline_keyboard[0][0].callback_data) == ChoiceCB(scope="cancel",
                                                                                   value="PmBroadcast.message")


def _well_formed(text: str) -> bool:
    """Every tag closed in order, no quote in a quote: Telegram refuses a message otherwise."""
    from html.parser import HTMLParser

    class Tags(HTMLParser):
        def __init__(self):
            super().__init__()
            self.open, self.ok = [], True

        def handle_starttag(self, tag, attrs):
            self.ok &= not (tag == "blockquote" and "blockquote" in self.open)
            self.open.append(tag)

        def handle_endtag(self, tag):
            self.ok &= bool(self.open) and self.open.pop() == tag

    parser = Tags()
    parser.feed(text)
    return parser.ok and not parser.open


def test_fold_quotes_the_reference_collapsed_and_nothing_without_it():
    from bot.services.screens import fold

    assert fold() == fold("", "") == ""
    assert fold("a", "", "b") == "<blockquote expandable>a\n\nb</blockquote>"


def test_every_screen_folds_what_its_buttons_do_once_and_keeps_its_warning_seen():
    from modules.registry import RISK_NOTE, children, entries

    for title in SCREENS:
        text = screen_text(title)
        assert _well_formed(text), title
        # one fold, with what the buttons do (a view adds its own: ✈️'s, 🧩's — none here without them)
        assert text.count("<blockquote expandable>") == (1 if entries(title) or children(title) else 0), title
        assert text.startswith(f"<b>{title}</b>"), title  # its title above the fold
        if RISK_NOTE in text:  # ⚠️ never hidden: under the fold
            assert text.index(RISK_NOTE) > text.index("</blockquote>"), title
    welcome = menu.welcome("<Ann>", 1, 2)
    assert _well_formed(welcome) and welcome.count("<blockquote expandable>") == 1
    assert welcome.index("📁 Проектов") < welcome.index("<blockquote")  # the counts seen, the sections folded


def test_every_prompt_with_a_fold_is_well_formed():
    """The bot's texts made once (its modules' constants) with a folded part: Telegram refuses one broken."""
    import sys

    importlib.import_module("bot.app")  # every router imported, as at the bot's start

    folded = {f"{name}.{attr}": value for name, module in list(sys.modules.items()) if name.startswith("bot.")
              for attr, value in vars(module).items() if isinstance(value, str) and "<blockquote" in value}
    assert len(folded) >= 15  # the prompts' and the notes' folds
    assert [name for name, text in folded.items() if not _well_formed(text)] == []
