"""Projects (modules/projects.py): the file, its backups and names, a project's files, and the
bot's projects screens on the same model, a project's scrape included."""

import asyncio
import json
import os
import types
from types import SimpleNamespace as ns

import pandas as pd
import pytest

from bot.callbacks import ChoiceCB, FunctionCB, MenuAction, MenuCB, NavCB
from bot.services.jobs import JobManager
from functions.pmmailing import SKIP_ASK
from modules import json_file, project_card, projects, scraped_files
from modules.registry import BASE, BOT_FUNCTIONS_BY_KEY, CARD, COLLECT, MAILING, MANAGE, PROJECTS, RISK_NOTE, SCREENS

import conftest
from fakes import Callback, Message, State, button_texts, record_scrapes, worker_pool

NO_WORKERS = "🤖 Воркеров нет — добавьте их: «🤖 Аккаунты» → «➕ Добавить» (по номеру, из файлов или из свободных)."


@pytest.fixture(autouse=True)
def _bases_dir(tmp_path, monkeypatch):
    """The bases folder is the test's own: no test reads the real assets/databases."""
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))


def _posts(folder, name, mtime, channels=None, groups=("@a",)):
    """A finished scrape's posts file; channels: as the scrape stores them in the file."""
    df = pd.DataFrame({"Group": list(groups), "Message ID": range(len(groups))}) if groups else pd.DataFrame({"x": [1]})
    if channels is not None:
        df.attrs["channels"] = channels
    path = folder / f"{name}_posts_01.01.2024-31.01.2024.parquet"
    df.to_parquet(path)
    os.utime(path, (mtime, mtime))
    return path


def _write_parquet(path, rows=2):
    pd.DataFrame({"a": range(rows)}).to_parquet(path)


def _checkpoint(folder, name, t_index=7):
    ckpt = folder / f"{name}_partial" / "checkpoint"
    ckpt.mkdir(parents=True)
    (ckpt / "resume.json").write_text(json.dumps({
        "name": name, "channels": ["@a", "@b"], "t_index": t_index,
        "date_min": "2024-01-01T00:00:00+00:00", "date_max": "2024-01-31T23:59:59+00:00"}))


# --- the file -----------------------------------------------------------------------------

def test_no_file_means_no_projects_and_nothing_is_written():
    assert projects.load() == []
    assert not os.path.exists(projects.PATH)  # merely reading never creates it


def test_add_change_remove_round_trip():
    projects.add("  GreenBase ", ["@a", "t.me/b"])
    projects.add("Neo", ["@n"])
    assert projects.load() == [projects.Project("GreenBase", ["@a", "t.me/b"], id=1),
                               projects.Project("Neo", ["@n"], id=2)]

    projects.set_channels("Neo", ["@x", "@y"])
    projects.remove("GreenBase")
    assert projects.load() == [projects.Project("Neo", ["@x", "@y"], id=2)]
    with open(projects.PATH, encoding="utf-8") as file:
        assert json.load(file) == [{"name": "Neo", "channels": ["@x", "@y"], "chats": {}, "id": 2, "icon": "📁"}]


def test_a_new_project_never_takes_a_deleted_one_s_folder():
    projects.add("A", [])
    old = projects.add("B", [])
    os.makedirs(projects.home(old))  # its proxies, mailing stats, contacts ledger: kept after a delete
    projects.remove("B")

    new = projects.add("C", [])
    assert new.id != old.id and not os.path.exists(projects.home(new))


def test_a_project_with_accounts_says_so_before_its_deletion_is_asked():
    """🗑 on a project with accounts: why it can't go, in a pop-up over 🛠 — no «Да, удалить» to fail after."""
    project = projects.add("A", [])
    assert projects.missing(project, "delete") is None
    os.makedirs(projects.sessions_dir(project))
    open(os.path.join(projects.sessions_dir(project), "1.jsession"), "w").close()
    why = projects.missing(project, "delete")
    assert why.startswith("Проект с аккаунтами не удалить: их 1") and "↪️ Перенести" in why


def test_every_write_backs_up_the_previous_file_first():
    projects.add("A", ["@a"])
    assert not os.path.exists(projects.PATH + ".bak")  # nothing to back up before the first write
    with open(projects.PATH, encoding="utf-8") as file:
        first = file.read()

    projects.add("B", ["@b"])
    with open(projects.PATH + ".bak", encoding="utf-8") as file:
        assert file.read() == first
    projects.remove("B")
    with open(projects.PATH + ".bak", encoding="utf-8") as file:
        assert [p["name"] for p in json.load(file)] == ["A", "B"]


@pytest.mark.parametrize("content", ["{broken", '{"name": "A"}', '[{"channels": []}]'])
def test_an_unreadable_file_is_reported_and_never_overwritten(content):
    with open(projects.PATH, "w", encoding="utf-8") as file:
        file.write(content)
    with pytest.raises(ValueError, match="не читается"):
        projects.load()
    with pytest.raises(ValueError):
        projects.add("A", ["@a"])
    with open(projects.PATH, encoding="utf-8") as file:
        assert file.read() == content


@pytest.mark.parametrize("name, problem", [
    ("", "пустое"), ("x" * (projects.MAX_NAME + 1), "длиннее"), ("a/b", "без /"), ("a\\b", "без /"),
    ("..", "без /"), ("greenbase", "уже есть"), ("my_posts_x", "«_posts»"), ("a_partial", "«_partial»"),
    ("a_combined", "«_combined»"),
])
def test_bad_names_are_refused(name, problem):
    projects.add("GreenBase", ["@a"])
    assert problem in projects.name_problem(name, projects.load())
    with pytest.raises(ValueError, match=problem):
        projects.add(name, ["@a"])


def test_a_project_may_have_no_channels():
    """Its base comes from groups' members or a list; the scrape waits for channels."""
    assert projects.add("A", []).channels == []
    assert projects.set_channels("A", ["@a"]).channels == ["@a"]
    assert projects.set_channels("A", []).channels == [] and projects.load()[0].channels == []
    with pytest.raises(ValueError, match="уже нет"):
        projects.set_channels("gone", ["@a"])


# --- a project's files ----------------------------------------------------------------------

def test_project_files_are_its_own_by_exact_name(tmp_path, monkeypatch):
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    span = "01.01.2024-31.01.2024"
    for stem in (f"Green_posts_{span}", f"Green_participants_{span}", f"Green_reactors_{span}",
                 "Green_participants_members", f"Green_posts_{span}_missed",   # a verify result: not its
                 f"Green2_posts_{span}", f"Green_links_{span}"):                # another project's; an analysis
        _write_parquet(tmp_path / f"{stem}.parquet")

    labels = sorted(label for _, label in scraped_files.project_files("Green"))
    assert labels == [f"participants · {span} · 2", "participants · members · 2",
                      f"posts · {span} · 2", f"reactors · {span} · 2"]
    assert [label for _, label in scraped_files.project_files("Green2")] == [f"posts · {span} · 2"]
    assert scraped_files.project_files("Gr[e]en") == []  # glob characters match literally


def test_card_shows_channels_an_interrupted_scrape_and_files(tmp_path, monkeypatch):
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    project = projects.add("Green", ["@a", "@b"])
    assert "📂 Файлов парсинга пока нет." in project_card.collect_text(project)
    assert project_card.label(project) == "📁 Green · каналов: 2"

    _write_parquet(tmp_path / "Green_posts_01.01.2024-31.01.2024.parquet", rows=3)
    _checkpoint(tmp_path, "Green", t_index=1240)
    summary = project_card.summary(project, 0)
    assert summary.startswith(
        f"📁 <b>Green</b>\n\n{NO_WORKERS}\n\n{project_card.base_line(project)}\n\n📢 Каналы — 2\n\n")
    assert "собрано постов 1240" in summary
    collect = project_card.collect_text(project)
    assert collect.startswith("1. @a\n❔ название — при «▶️ Начать парсинг»\n\n2. @b\n")
    assert f"📂 Файлы в {tmp_path} — 1\n• posts · 01.01.2024-31.01.2024 · 3" in collect
    assert project_card.label(project) == "📁 Green · каналов: 2 ⏯"


def test_card_lists_at_most_max_card_files(tmp_path):
    project = projects.add("Green", ["@a"])
    for day in range(1, project_card.MAX_CARD_FILES + 6):
        _write_parquet(tmp_path / f"Green_posts_{day:02}.01.2024-31.01.2024.parquet")
    card = project_card.collect_text(project)
    assert card.count("\n• posts · ") == project_card.MAX_CARD_FILES and card.endswith("… и ещё 5")


def test_bot_card_fits_a_message_with_long_channel_titles(tmp_path):
    from scraper.channels import ChatInfo

    channels = [f"@chan{i:02}" for i in range(project_card.MAX_CARD_CHANNELS)]
    projects.add("Green", channels)
    projects.remember("Green", [ChatInfo(raw, "Т" * 128 + " › " + "Т" * 100, None, -1001234567890 - i, raw[1:])
                                for i, raw in enumerate(channels)])
    for day in range(1, project_card.MAX_CARD_FILES + 1):
        _write_parquet(tmp_path / f"Green_posts_{day:02}.01.2024-31.01.2024.parquet")
    [project] = projects.load()
    card = project_card.collect_text(project)
    assert len(card) <= project_card.MAX_CARD_TEXT and "\n\n… и ещё " in card
    assert card.count("\n• posts · ") == project_card.MAX_CARD_FILES  # the files stay whole


def test_importable_offers_the_finished_scrapes_with_no_project_yet(tmp_path):
    _posts(tmp_path, "Old", 1_000, channels=["@o"])
    _posts(tmp_path, "Green", 1_500, channels=["@a"]).rename(tmp_path / "Green_posts_2023.parquet")  # older, same name
    _posts(tmp_path, "Green", 2_000, channels=["@a", "t.me/+inv"])
    _posts(tmp_path, "Mute", 3_000, groups=())       # no channels in the file: a project without them
    _posts(tmp_path, "Taken", 4_000, channels=["@t"])
    club = tmp_path / "Club_participants_members.parquet"  # a members base alone: a project without channels
    _write_parquet(club)
    os.utime(club, (5_000, 5_000))
    projects.add("taken", ["@t"])
    assert projects.importable() == [("Club", []), ("Mute", []), ("Green", ["@a", "t.me/+inv"]),
                                     ("Old", ["@o"])]  # newest first


# --- the bot ----------------------------------------------------------------------------------

def _router():
    """The projects' handlers and views, as one module (bot/routers/projects/)."""
    from bot.routers.projects import card, listing, manage, views
    return types.SimpleNamespace(**{**vars(views), **vars(listing), **vars(manage), **vars(card)})


CARD_BUTTONS = ["🤖 Аккаунты ›", "📥 Сбор ›", "🎯 База ›", "📣 Рассылки ›", "📮 Входящие ›", "📈 Итоги ›",
                "💬 Активность ›", "🛠 Управление ›", "🔄 Обновить", "⬅️ Назад"]
OLD_KEYS = {"collect": COLLECT, "base": BASE, "mailing": MAILING, "manage": MANAGE, "contacts": "addcontacts",
            "mail": "pmmailing", "clear": "clearbase"}


def _in(name=None, pool=None, **slots):
    """conftest.Workspaces with the chat (id 1) in the project `name` — by default the one a state made by hand
    names ("project_name"), else the last made —, as its card's or its screen's button makes it
    (ProjectMiddleware)."""
    workspaces = conftest.Workspaces(pool or worker_pool(), **slots)
    items = projects.load()
    project = next((p for p in items if p.name == name), items[-1] if items else None)
    if project is not None:
        workspaces.open(1, project)
    return workspaces


def _press(callback, action, state, workspaces=None, personal=None):
    """A tap on the shown project's button, as the dispatcher has it, in the chat's current project
    (`workspaces`, by default _in the state's project): ⬅️ to the list (`back`) or to the card (`card`), one
    of the card's screens (📥 Сбор…), or a screen's button (its action or function key)."""
    from bot.services import screens

    router = _router()
    action = OLD_KEYS.get(action, action)
    workspaces = workspaces or _in(state.data.get("project_name"))
    workspace = workspaces.of_chat(1)
    if action == "back":
        return router.projects_screen(callback.message, state, True)
    if action == "card":
        return router.card_screen(callback.message, state, True, workspaces=workspaces)
    if action in SCREENS:
        return screens.open_screen(action, callback.message, state, True,
                                   {"workspace": workspace, "workspaces": workspaces})
    if action in BOT_FUNCTIONS_BY_KEY:
        return router.card_function(callback, FunctionCB(key=action), state, workspace, workspaces, personal)
    return router.card_action(callback, MenuCB(action=MenuAction(action)), state, workspace, workspaces, personal)


def test_bot_with_no_projects_offers_a_new_one():
    router = _router()
    start = Callback()
    asyncio.run(router.projects_screen(start.message, State(), False))
    text, markup = start.message.answers[0]
    assert text.startswith("<b>📁 Проекты</b> — пока ни одного") and "Без проекта" not in text
    assert button_texts(markup) == ["➕ Новый проект"]  # all the work is a project's


def test_bot_lists_projects_a_page_at_a_time():
    """Telegram takes at most 100 buttons under a message: the projects come 20 a page."""
    router = _router()
    for i in range(25):
        projects.add(f"P{i:02}", ["@a"])
    state, start = State(), Callback()
    asyncio.run(router.projects_screen(start.message, state, False))
    first = button_texts(start.message.answers[0][1])
    assert first[:20] == [f"📁 P{i:02} · каналов: 1" for i in range(20)]
    assert first[20:] == ["◀️", "📄 стр. 1/2", "▶️", "➕ Новый проект"]

    page = Callback()
    asyncio.run(router.project_pick(page, ChoiceCB(scope="prj", value="pg.1"), state, conftest.Workspaces()))
    second = button_texts(page.message.edits[0][1])  # in the list's place
    assert second == [*(f"📁 P{i:02} · каналов: 1" for i in range(20, 25)), "◀️", "📄 стр. 2/2", "▶️",
                      "➕ Новый проект"]

    card = Callback()  # a button of the second page opens its project
    asyncio.run(router.project_pick(card, ChoiceCB(scope="prj", value="22"), state, conftest.Workspaces()))
    assert card.message.edits[0][0].startswith("📁 <b>P22</b>")


def test_bot_creates_a_project_and_shows_its_card():
    from bot.states import Projects

    router = _router()
    state = State()
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="new"), state, conftest.Workspaces()))
    assert state.state == Projects.name

    bad = Message(text="a/b")
    asyncio.run(router.project_name(bad, state))
    assert "Не подходит" in bad.shown[0][0] and state.state == Projects.name
    asyncio.run(router.project_name(Message(text="Green"), state))
    assert state.state == Projects.channels

    empty = Message(text=" , ")
    asyncio.run(router.project_channels(empty, state, conftest.Workspaces()))
    assert "ни одного канала" in empty.shown[0][0] and projects.load() == []

    done = Message(text="@a, t.me/b")
    asyncio.run(router.project_channels(done, state, conftest.Workspaces()))
    assert projects.load() == [projects.Project("Green", ["@a", "t.me/b"], id=1)]
    text, markup = done.shown[0]
    # its screens in the order of the work: its accounts first, then on its files, then 🛠 to the project itself
    assert text.startswith("✅ Проект «Green» создан.\n\n📁 <b>Green</b>") and button_texts(markup) == CARD_BUTTONS
    assert [len(row) for row in markup.inline_keyboard] == [2, 2, 2, 2, 2]  # 🔄 Обновить by ⬅️ Назад
    assert state.data == {"project_names": []}
    # every screen it opens is Green's, whichever project the chat is in when it is tapped
    *screens, back = [NavCB.unpack(button.callback_data) for row in markup.inline_keyboard for button in row]
    assert {nav.project for nav in screens} == {1} and back == NavCB(screen=PROJECTS)


def test_bot_lists_projects_and_opens_one_by_its_button():
    router = _router()
    projects.add("A", ["@a"])
    projects.add("B", ["@b", "@c"])
    state = State()
    start = Callback()
    asyncio.run(router.projects_screen(start.message, state, False))
    assert button_texts(start.message.answers[0][1]) == ["📁 A · каналов: 1", "📁 B · каналов: 2", "➕ Новый проект"]

    pick = Callback()
    asyncio.run(router.project_pick(pick, ChoiceCB(scope="prj", value="1"), state, conftest.Workspaces()))
    # the list becomes the card
    assert pick.message.answers == [] and pick.message.edits[0][0].startswith("📁 <b>B</b>")

    back = Callback()
    asyncio.run(_press(back, "back", state))
    assert back.message.answers == [] and button_texts(back.message.edits[0][1])[:2] == ["📁 A · каналов: 1",
                                                                                      "📁 B · каналов: 2"]


def test_bot_list_buttons_still_work_after_a_card_is_opened():
    router = _router()
    projects.add("A", ["@a"])
    projects.add("B", ["@b"])
    state = State()
    asyncio.run(router.projects_screen(Message(), state, False))
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="0"), state, conftest.Workspaces()))
    again = Callback()  # the list's message above, its other button
    asyncio.run(router.project_pick(again, ChoiceCB(scope="prj", value="1"), state, conftest.Workspaces()))
    assert again.message.edits[0][0].startswith("📁 <b>B</b>")


def test_bot_makes_a_project_from_a_finished_scrape(tmp_path):
    router = _router()
    _posts(tmp_path, "Green", 1_000, channels=["@a", "@b"])
    state = State()
    start = Callback()
    asyncio.run(router.projects_screen(start.message, state, False))
    assert button_texts(start.message.answers[0][1]) == ["➕ Новый проект", "📥 Из готового парсинга"]

    offer = Callback()
    asyncio.run(router.project_pick(offer, ChoiceCB(scope="prj", value="import"), state, conftest.Workspaces()))
    assert offer.message.answers == []  # in the list's place
    assert button_texts(offer.message.edits[0][1]) == ["📁 Green · каналов: 2", "⬅️ Назад"]

    back = Callback()
    asyncio.run(router.project_import(back, ChoiceCB(scope="prj_imp", value="back"), state, conftest.Workspaces()))
    assert back.message.edits[0][0].startswith("<b>📁 Проекты</b>") and projects.load() == []

    # again
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="import"), state, conftest.Workspaces()))
    pick = Callback()
    asyncio.run(router.project_import(pick, ChoiceCB(scope="prj_imp", value="0"), state, conftest.Workspaces()))
    assert projects.load() == [projects.Project("Green", ["@a", "@b"], id=1)]
    card = pick.message.edits[0][0]
    assert card.startswith("✅ Проект «Green» создан.\n\n📁 <b>Green</b>")
    assert "📂 Файлов парсинга: 1 — список в «📥 Сбор»" in card
    collect = Callback()  # its files are listed in 📥 Сбор
    asyncio.run(_press(collect, "collect", state))
    assert "• posts · 01.01.2024-31.01.2024 · 1" in collect.message.edits[0][0]

    nothing = Callback()  # Green has its project now
    asyncio.run(router.project_pick(nothing, ChoiceCB(scope="prj", value="import"), state, conftest.Workspaces()))
    # in the list's place, with ⬅️
    assert nothing.message.edits[0][0].startswith("<b>📥 Из готового парсинга</b> — не из чего сделать проект")
    assert button_texts(nothing.message.edits[0][1]) == ["⬅️ Назад"]


def test_bot_makes_a_project_without_channels_by_its_button():
    from bot.routers._common import STALE_BUTTON

    router = _router()
    state = State()
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="new"), state, conftest.Workspaces()))
    asked = Message(text="Clients")
    asyncio.run(router.project_name(asked, state))
    text, markup = asked.shown[0]
    assert "Нет каналов? Нажмите «📭 Без каналов»" in text and button_texts(markup) == ["📭 Без каналов", "✖️ Отмена"]
    none = ChoiceCB.unpack(markup.inline_keyboard[0][0].callback_data)

    tap = Callback()
    asyncio.run(router.project_without_channels(tap, none, state, _in(state.data.get("project_name"))))
    assert projects.load() == [projects.Project("Clients", [], id=1)]
    text, markup = tap.message.edits[0]  # in the prompt's place
    # ⚙️'s button says what to do now
    assert "📢 Каналов нет" in text and "«➕ Добавить каналы»" in text and button_texts(markup) == CARD_BUTTONS
    collect = Callback()  # 📢 Каналы is 📥 Сбор's, named for what there is to do
    asyncio.run(_press(collect, "collect", state))
    assert button_texts(collect.message.edits[0][1])[0] == "➕ Добавить каналы"
    assert "📢 У проекта нет каналов — добавьте их: «➕ Добавить каналы»." in collect.message.edits[0][0]

    listed = Callback()
    asyncio.run(router.projects_screen(listed.message, state, False))
    assert button_texts(listed.message.answers[0][1])[0] == "📁 Clients · без каналов"

    again = Callback()  # the prompt's button once the chat has left its step: nothing is made
    asyncio.run(router.project_without_channels(again, none, state, _in(state.data.get("project_name"))))
    assert again.answers == [(STALE_BUTTON, True)] and not again.message.answers and len(projects.load()) == 1


def test_bot_drops_all_the_channels_by_its_button():
    router = _router()
    projects.add("A", ["@a"])
    state = State({"project_name": "A"})
    ask = Callback()
    asyncio.run(_press(ask, "channels", state))
    markup = ask.message.answers[0][1]
    assert button_texts(markup) == ["📭 Убрать все каналы", "✖️ Отмена"]

    ask = Callback()  # every channel dropped: asked first, in the prompt's buttons' place
    asyncio.run(router.project_without_channels(ask, ChoiceCB.unpack(markup.inline_keyboard[0][0].callback_data), state,
                                                _in(state.data.get("project_name"))))
    assert projects.load()[0].channels == ["@a"]
    markup = ask.message.markups[-1]
    assert button_texts(markup) == ["📭 Да, убрать все", "✖️ Отмена"]

    tap = Callback()
    asyncio.run(router.project_without_channels(tap, ChoiceCB.unpack(markup.inline_keyboard[0][0].callback_data), state,
                                                _in(state.data.get("project_name"))))
    # back on 📥 Сбор, where the change was started, the result above it
    assert projects.load()[0].channels == [] and tap.message.edits[0][0].startswith(
        f"✅ Каналы убраны.\n\n📁 <b>A</b> › <b>{COLLECT}</b>")

    ask = Callback()  # none left: nothing to drop, only to add
    asyncio.run(_press(ask, "channels", state))
    text, markup = ask.message.answers[0]
    assert text.startswith("<b>➕ Добавить каналы</b> — у проекта нет каналов") and button_texts(markup) == ["✖️ Отмена"]


def test_a_project_s_label_says_it_has_no_channels():
    assert project_card.label(projects.Project("A", ["@a", "@b"])) == "📁 A · каналов: 2"
    assert project_card.label(projects.Project("B", [])) == "📁 B · без каналов"


def test_bot_edits_channels_and_deletes_a_project_keeping_its_files(tmp_path, monkeypatch):
    router = _router()
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    posts = tmp_path / "A_posts_01.01.2024-31.01.2024.parquet"
    _write_parquet(posts)
    projects.add("A", ["@a"])
    state = State({"project_name": "A"})

    asyncio.run(_press(Callback(), "channels", state))
    edited = Message(text="@x @y")
    asyncio.run(router.project_edit(edited, state, _in(state.data.get("project_name"))))
    assert projects.load()[0].channels == ["@x", "@y"] and edited.shown[0][0].startswith(
        f"✅ Каналы сохранены: 2.\n\n📁 <b>A</b> › <b>{COLLECT}</b>")
    collect = Callback()  # named in 📥 Сбор
    asyncio.run(_press(collect, "collect", state))
    assert "\n\n1. @x\n" in collect.message.edits[0][0]

    asked = Callback()
    asyncio.run(_press(asked, "delete", state))
    keep = Callback()
    asyncio.run(router.project_delete(keep, ChoiceCB(scope="prj_del", value=_cancel_value(asked)), state, _in("A")))
    assert projects.load() and keep.message.edits[0][0].startswith("📁 <b>A</b> › <b>🛠 Управление</b>")  # back

    confirm = Callback()
    asyncio.run(_press(confirm, "delete", state))
    gone = Callback()
    asyncio.run(router.project_delete(gone, ChoiceCB(scope="prj_del", value=_delete_value(confirm)), state,
                                      conftest.Workspaces()))
    assert projects.load() == [] and posts.exists()
    assert "удалён, файлы парсинга на месте" in gone.message.edits[0][0]


def test_bot_an_older_card_s_button_acts_on_its_own_project():
    """Each button of a project's screens carries its project: one of A's, tapped after B's card was opened,
    acts on A (ProjectMiddleware makes A the chat's again: test_workspaces.py), never on B."""
    router = _router()
    a, b = projects.add("A", ["@a"]), projects.add("B", ["@b"])
    state = State()
    asyncio.run(router.projects_screen(Message(), state, False))
    card_a = Callback()
    asyncio.run(router.project_pick(card_a, ChoiceCB(scope="prj", value="0"), state, conftest.Workspaces()))
    asyncio.run(_press(card_a, "manage", state, _in("A")))  # its ⚙️
    rename_a = next(MenuCB.unpack(button.callback_data) for row in card_a.message.edits[1][1].inline_keyboard
                    for button in row if button.text == "✏️ Переименовать")
    assert rename_a.project == a.id != b.id
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="1"), state, conftest.Workspaces()))

    old = Callback()  # 🏷 on A's screen above: in A, as its button says
    asyncio.run(_press(old, "rename", state, _in("A")))
    assert "«A»" in old.message.edits[0][0]


def test_bot_card_s_manage_screen_takes_its_place_and_goes_back_to_it():
    router = _router()
    a = projects.add("A", ["@a"])
    state = State()
    asyncio.run(router.projects_screen(Message(), state, False))
    card = Callback()
    asyncio.run(router.project_pick(card, ChoiceCB(scope="prj", value="0"), state, conftest.Workspaces()))
    asyncio.run(_press(card, "manage", state))
    text, markup = card.message.edits[1]  # in the card's place
    # each button with what it does, as on the other screens; 🧹 neither shown nor described: nothing to clear
    assert text == ("📁 <b>A</b> › <b>🛠 Управление</b>\n\n<blockquote expandable>"
                    "<b>🇷🇺 Регион: СНГ (RU)</b> — нажатие переключает язык и страну имён, username, bio, фото и "
                    "прогрева\n"
                    "<b>🎨 Значок: 📁</b> — эмодзи проекта вместо 📁 в списке, заголовках и уведомлениях\n"
                    "<b>✏️ Переименовать</b> — новое имя проекта, его файлы переименуются вместе с ним\n"
                    "<b>🗑 Удалить</b> — проект удаляется, файлы парсинга остаются; воркеров сначала перенесите"
                    "</blockquote>") \
        and card.message.answers == []
    assert button_texts(markup) == ["🇷🇺 Регион: СНГ (RU)", "🎨 Значок: 📁", "✏️ Переименовать", "🗑 Удалить",
                                    "⬅️ Назад"]
    assert [len(row) for row in markup.inline_keyboard] == [1, 2, 1, 1]
    *own, back = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert {MenuCB.unpack(data).project for data in own} == {a.id}  # they act on A
    assert NavCB.unpack(back) == NavCB(screen=CARD, project=a.id)  # ⬅️: A's card

    # 🌍: the project's next region, the screen anew in its place; 🪪 Профиль's lists take it (warmup.region)
    from modules import warmup
    asyncio.run(_press(card, "region", state))
    assert "🌍 Регион: Global (EN)" in button_texts(card.message.edits[-1][1]) and card.message.answers == []
    assert warmup.region(projects.home(a)) == "en"

    asyncio.run(_press(card, "card", state))
    text, markup = card.message.edits[-1]
    assert text.startswith("📁 <b>A</b>") and button_texts(markup) == CARD_BUTTONS


def _delete_value(confirm):
    """The «🗑 Удалить» button's value on the confirmation that took the card's place."""
    return ChoiceCB.unpack(confirm.message.edits[-1][1].inline_keyboard[0][0].callback_data).value


def _cancel_value(confirm):
    """The «✖️ Отмена» button's value on the confirmation that took the card's place."""
    return ChoiceCB.unpack(confirm.message.edits[-1][1].inline_keyboard[0][1].callback_data).value


def test_bot_an_old_delete_confirmation_s_cancel_never_opens_another_project():
    """✖️ under A's old confirmation, B's asked since: stale, as its 🗑 — not B's 🛠 Управление in A's message."""
    router = _router()
    projects.add("A", ["@a"])
    projects.add("B", ["@b"])
    state = State()
    asyncio.run(router.projects_screen(Message(), state, False))
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="0"), state, conftest.Workspaces()))
    confirm_a = Callback()
    asyncio.run(_press(confirm_a, "delete", state))
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="1"), state, conftest.Workspaces()))
    asyncio.run(_press(Callback(), "delete", state))  # «Удалить проект «B»?»

    old = Callback()
    asyncio.run(router.project_delete(old, ChoiceCB(scope="prj_del", value=_cancel_value(confirm_a)), state,
                                      conftest.Workspaces()))
    assert old.answers == [("Кнопка устарела — откройте 📁 Проекты заново.", True)]
    assert not old.message.edits and not old.message.answers


def test_bot_an_old_delete_confirmation_does_not_delete_the_project_opened_since():
    router = _router()
    projects.add("A", ["@a"])
    projects.add("B", ["@b"])
    state = State()
    asyncio.run(router.projects_screen(Message(), state, False))
    # A's card
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="0"), state, conftest.Workspaces()))
    confirm_a = Callback()
    # «Удалить проект «A»?»
    asyncio.run(_press(confirm_a, "delete", state))
    # B's card
    asyncio.run(router.project_pick(Callback(), ChoiceCB(scope="prj", value="1"), state, conftest.Workspaces()))

    old = Callback()  # 🗑 on A's confirmation above: said in a pop-up over it
    asyncio.run(router.project_delete(old, ChoiceCB(scope="prj_del", value=_delete_value(confirm_a)), state,
                                      conftest.Workspaces()))
    assert [p.name for p in projects.load()] == ["A", "B"]
    assert old.answers == [("Кнопка устарела — откройте 📁 Проекты заново.", True)] and not old.message.answers

    # B's own confirmation shown meanwhile: still not A's button that deletes B
    # «Удалить проект «B»?»
    asyncio.run(_press(Callback(), "delete", state))
    old = Callback()
    asyncio.run(router.project_delete(old, ChoiceCB(scope="prj_del", value=_delete_value(confirm_a)), state,
                                      conftest.Workspaces()))
    assert [p.name for p in projects.load()] == ["A", "B"]
    assert old.answers == [("Кнопка устарела — откройте 📁 Проекты заново.", True)]


def test_bot_reports_an_unreadable_file():
    router = _router()
    with open(projects.PATH, "w", encoding="utf-8") as file:
        file.write("{broken")
    start = Callback()
    asyncio.run(router.projects_screen(start.message, State(), False))
    assert "не читается" in start.message.answers[0][0]


def test_bot_project_scrape_skips_name_and_channels_and_runs_on_them(monkeypatch, tmp_path):
    from bot.routers import scraping
    from bot.states import Scrape

    monkeypatch.setattr(scraping.common, "DEFAULT_OUT", str(tmp_path))
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    calls = record_scrapes(monkeypatch)
    projects.add("Green", ["@a", "t.me/b"])
    state = State({"project_name": "Green"})

    go = Callback()
    asyncio.run(_press(go, "scrape", state, _in(state.data.get("project_name"), worker_pool(), scrapes=JobManager())))
    # one account: taken at once; the channels as if typed and named (no lookup here) -> the dates
    assert state.state == Scrape.date_min and go.message.answers[-1][0].startswith("Пришлите дату «с»")
    assert state.data["name"] == "Green" and state.data["out_dir"] == str(tmp_path)

    asyncio.run(scraping.scrape.scrape_dmin(Message(text="01.01.2024"), state))
    asyncio.run(scraping.scrape.scrape_run(Message(text="31.01.2024"), state))
    asyncio.run(scraping.scrape.scrape_go(Callback(), ChoiceCB(scope="scrape_go", value="run"), state,
                                          worker_pool(), None, JobManager()))
    [params] = calls
    assert (params.name, params.channels, params.resume) == ("Green", ["@a", "t.me/b"], False)


def test_a_flow_started_on_a_screen_leaves_its_other_buttons_working(monkeypatch, tmp_path):
    """A screen's buttons need nothing a flow clears (they carry their project): ✏️ Переименовать begun and
    left, ▶️ Начать парсинг on the same 📥 Сбор… screen still runs."""
    from bot.routers import scraping
    from bot.states import Projects, Scrape

    monkeypatch.setattr(scraping.common, "DEFAULT_OUT", str(tmp_path))
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    projects.add("Green", ["@a"])
    state = State()
    asyncio.run(_press(Callback(), "rename", state))
    assert state.state == Projects.rename
    go = Callback()
    asyncio.run(_press(go, "scrape", state, _in("Green", worker_pool(), scrapes=JobManager())))
    assert state.state == Scrape.date_min and go.answers == [(None, False)]  # no stale pop-up


def test_bot_project_scrape_offers_to_continue_and_fresh_keeps_the_channels(monkeypatch, tmp_path):
    from bot.routers import scraping
    from bot.states import Scrape

    monkeypatch.setattr(scraping.common, "DEFAULT_OUT", str(tmp_path))
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    _checkpoint(tmp_path, "Green")
    projects.add("Green", ["@new"])
    state = State({"project_name": "Green"})

    go = Callback()
    asyncio.run(_press(go, "scrape", state, _in(state.data.get("project_name"), worker_pool(), scrapes=JobManager())))
    # in 📥 Сбор's place, as the account's question
    assert state.state == Scrape.resume and "незавершённый парсинг «Green»" in go.message.edits[0][0]

    fresh = Callback()
    asyncio.run(scraping.scrape.scrape_resume(fresh, ChoiceCB(scope="scrape_resume", value="fresh"), state,
                                              worker_pool(), None, JobManager()))
    assert state.state == Scrape.date_min and state.data["channels"] == "@new"  # not asked again


def test_bot_project_without_channels_continues_its_scrape_but_never_starts_it_afresh(monkeypatch, tmp_path):
    """Its channels all removed after the scrape stopped: «▶️ Продолжить» only; a fresh scrape would have
    no channel to read (and an old «🆕» button says why, instead of an empty message Telegram refuses)."""
    from bot.routers import scraping

    async def lookup(message, pool, personal, path, chats):  # as lookup_on on a live account: [] for []
        return []

    monkeypatch.setattr(scraping.common, "DEFAULT_OUT", str(tmp_path))
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    monkeypatch.setattr(scraping.common, "lookup", lookup)
    _checkpoint(tmp_path, "Green")
    projects.add("Green", [])
    state = State({"project_name": "Green"})

    go = Callback()
    asyncio.run(_press(go, "scrape", state, _in(state.data.get("project_name"), worker_pool(), scrapes=JobManager())))
    text, markup = go.message.edits[0]
    assert button_texts(markup) == ["▶️ Продолжить", "✖️ Отмена"]
    assert text.endswith(f"🆕 Начать заново нельзя. {projects.NO_CHANNELS_TEXT}")

    stale = Callback()
    asyncio.run(scraping.scrape.scrape_resume(stale, ChoiceCB(scope="scrape_resume", value="fresh"), state,
                                              worker_pool(), None, JobManager()))
    assert [answer for answer, _ in stale.message.answers] == [projects.NO_CHANNELS_TEXT]
    assert state.state is None and projects.unfinished("Green") is not None  # the checkpoint is kept


# --- the top-up (⏩ Собрать новое) ------------------------------------------------------------------

def _scraped(folder, name, mtime=1_000, window=("2024-01-01", "2024-01-31"), channels=("@a",), keyword=None):
    """A finished scrape's posts file with what the scrape stores in it."""
    df = pd.DataFrame({"Group": ["@a"], "Message ID": ["1"]})
    if window:
        df.attrs["scrape_window"] = {"date_min": window[0], "date_max": window[1]}
    if channels:
        df.attrs["channels"] = list(channels)
    if keyword:
        df.attrs["keyword"] = keyword
    path = folder / f"{name}_posts_01.01.2024-31.01.2024.parquet"
    df.to_parquet(path)
    os.utime(path, (mtime, mtime))
    return path


def _today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date()


def test_topup_continues_the_newest_scrape_from_a_week_before_its_end(tmp_path):
    from datetime import date

    project = projects.add("Green", ["@a"])
    assert projects.topup(project) is None  # nothing scraped yet
    _scraped(tmp_path, "Green", window=None)
    assert projects.topup(project) is None  # an older file: no window to continue from

    path = _scraped(tmp_path, "Green", channels=("@a", "@b"), keyword="war")
    newer = tmp_path / "Green_posts_combined.parquet"  # 🧩's file, written since: no scrape to continue
    pd.DataFrame({"Group": ["@a"], "Message ID": ["1"]}).to_parquet(newer)
    os.utime(newer, (5_000, 5_000))
    plan = projects.topup(project)
    assert (plan.posts, plan.channels, plan.keyword) == (str(path), ["@a", "@b"], "war")
    assert (plan.date_min, plan.date_max) == (date(2024, 1, 24), _today())


def test_card_offers_the_top_up_and_says_when_its_channels_differ(tmp_path):
    project = projects.add("Green", ["@a"])
    _scraped(tmp_path, "Green", channels=("@old",))
    card = project_card.summary(project, 0)
    assert f"⏩ Дособор: с 24.01.2024 по {_today():%d.%m.%Y}" in card
    # one block each, as the card lists its own channels
    assert ("Каналы дособора — как в прошлом парсинге (новому каналу нужна вся история: «▶️ Начать парсинг»):"
            "\n\n1. @old") in card

    _checkpoint(tmp_path, "Green")  # unfinished: continuing it comes first
    assert "🔄" not in project_card.summary(project, 0)


def test_bot_top_up_goes_from_the_card_to_the_summary_and_runs_on_the_files_data(monkeypatch, tmp_path):
    from bot.routers import scraping
    from bot.states import Scrape

    router = _router()
    monkeypatch.setattr(scraping.common, "DEFAULT_OUT", str(tmp_path))
    calls = record_scrapes(monkeypatch)
    project = projects.add("Green", ["@new"])
    path = _scraped(tmp_path, "Green", channels=("@a",), keyword="war")
    state = State()

    card = Callback()
    asyncio.run(router.show_card(card.message, state, conftest.Workspaces(), project))
    asyncio.run(_press(card, "collect", state))
    assert "⏩ Собрать новое" in button_texts(card.message.edits[0][1])

    go = Callback()
    asyncio.run(_press(go, "topup", state, _in(state.data.get("project_name"), worker_pool(), scrapes=JobManager())))
    text, markup = go.message.answers[-1]
    assert state.state == Scrape.confirm
    assert text.startswith("<b>⏩ Собрать новое</b> — каналы:\n\n1. @a\n\nПериод: 24.01.2024")
    assert f"Дособор к {path.name}" in text and button_texts(markup) == ["▶️ Запустить", "🎛 Дополнительно", "✖️ Отмена"]

    more = Callback()
    asyncio.run(scraping.scrape.scrape_go(more, ChoiceCB(scope="scrape_go", value="more"), state, worker_pool(), None,
                                   JobManager()))
    assert not any(b.startswith("🔎") for b in button_texts(more.message.edits[0][1]))  # the keyword is fixed

    asyncio.run(scraping.scrape.scrape_option(Callback(), ChoiceCB(scope="scrape_opt", value="run"), state,
                                       worker_pool(), None, JobManager()))
    [params] = calls
    assert (params.name, params.channels, params.keyword, params.extend) == ("Green", ["@a"], "war", str(path))
    assert (params.date_min.date().isoformat(), params.date_max.date()) == ("2024-01-24", _today())


def test_bot_offers_no_top_up_while_a_scrape_is_unfinished(tmp_path):
    router = _router()
    project = projects.add("Green", ["@a"])
    _scraped(tmp_path, "Green")
    _checkpoint(tmp_path, "Green")
    card = Callback()
    asyncio.run(router.show_card(card.message, State(), conftest.Workspaces(), project))
    assert "⏩ Собрать новое" not in button_texts(card.message.answers[0][1])


# --- the card runs the sections' flows on the project's files only ------------------------------

def _pool_of(*paths):
    """A worker pool with these session paths (none: no workers)."""
    import types

    from bot.services.delegation import WorkerPool

    clients = [object() for _ in paths]
    by_client = dict(zip(map(id, clients), paths, strict=True))
    return WorkerPool(types.SimpleNamespace(sessions=clients, jsessions_paths={}, home=conftest.home(),
                                            directory=f"{conftest.home()}/sessions",
                                            get_session_path=lambda c: by_client[id(c)]))


def _scraped_files(tmp_path):
    """Green has a base (2 people) and a posts file; Other's files sit in the same folder."""
    for stem in ("Green_posts_01.01.2024-31.01.2024", "Other_posts_01.01.2024-31.01.2024"):
        _write_parquet(tmp_path / f"{stem}.parquet")
    for stem in ("Green_participants_01.01.2024-31.01.2024", "Other_participants_01.01.2024-31.01.2024"):
        pd.DataFrame({"ID": [1, 2], "Access Hash": [10, 20]}).to_parquet(tmp_path / f"{stem}.parquet")


def _two_projects(tmp_path):
    _scraped_files(tmp_path)
    return projects.add("Green", ["@a"])


def _card_action(action, state, pool=None):
    callback = Callback()
    asyncio.run(_press(callback, action, state, _in(state.data.get("project_name"), pool or worker_pool(),
                                                    scrapes=JobManager())))
    return callback


def test_the_top_up_button_reads_the_posts_file_off_the_event_loop(tmp_path, monkeypatch):
    # projects.topup reads the posts file's footer: a slow disk must not hold up the bot
    import threading

    projects.add("Green", ["@a"])
    threads = []

    def topup(project):
        threads.append(threading.current_thread())
        return None  # its posts file gone meanwhile

    monkeypatch.setattr(projects, "topup", topup)
    callback = _card_action("topup", State({"project_name": "Green"}))
    assert threads and threads[0] is not threading.main_thread()
    # in a pop-up over 📥 Сбор, nothing run
    assert callback.answers == [("Дособирать не к чему: у проекта нет готового файла постов.", True)]
    assert callback.message.answers == []


def test_card_shows_every_function_and_says_what_to_collect_first(tmp_path):
    router = _router()
    project = projects.add("Green", ["@a"])
    card = Callback()
    asyncio.run(router.show_card(card.message, State(), conftest.Workspaces(), project))
    assert button_texts(card.message.answers[0][1]) == CARD_BUTTONS
    # no files yet: every function in its section; the mailings' risky ones marked (the base's upload and
    # clearing are not), and the mark explained
    state = State({"project_name": "Green"})
    collect, base = Callback(), Callback()
    asyncio.run(_press(collect, "collect", state))
    assert button_texts(collect.message.edits[0][1]) == [
        "📢 Каналы", "▶️ Начать парсинг", "👥 Участники групп", "🔍 Найти пропуски", "🔬 Анализ файлов", "🔄 Обновить",
        "⬅️ Назад"]
    assert RISK_NOTE not in collect.message.edits[0][0]
    asyncio.run(_press(base, "base", state))
    text, markup = base.message.edits[0]
    assert button_texts(markup) == ["➕ Добавить людей", "📦 Скачать базу", "🔄 Обновить", "⬅️ Назад"]  # no 🧹
    assert text.startswith("📁 <b>Green</b> › <b>🎯 База</b>\n\n🎯 Базы пока нет — сначала") and RISK_NOTE not in text
    mailings = Callback()
    asyncio.run(_press(mailings, "mailing", state))
    text, markup = mailings.message.edits[0]
    assert button_texts(markup) == ["📇 Добавить в контакты", "📨 Рассылка в ЛС", "🔁 Дожим", "✈️ Автопилот ›",
                                    "⬅️ Назад"]
    # its screens are no workers' actions: each risky function marked, not the title
    assert text.startswith("📁 <b>Green</b> › <b>📣 Рассылки</b>\n\n🎯 Базы пока нет — сначала") and \
        "<b>📨 Рассылка в ЛС</b> ⚠️" in text and text.endswith(f"<i>{RISK_NOTE}</i>")

    no_base = "У проекта ещё нет базы — сначала «▶️ Начать парсинг», «👥 Участники групп» или «➕ Добавить людей»."
    for action, why in (("verify", "У проекта ещё нет файла постов — сначала «▶️ Начать парсинг»."), ("mail", no_base),
                        ("exportbase", no_base)):
        tap = Callback()
        asyncio.run(_press(tap, action, state))
        assert tap.answers == [(why, True)] and tap.message.answers == []  # a pop-up over the card, nothing run
        assert state.state is None

    _scraped_files(tmp_path)  # a base and a posts file: they run
    tap = Callback()
    asyncio.run(_press(tap, "verify", state))
    assert tap.answers == [(None, False)] and tap.message.answers


def test_the_scraper_s_functions_of_a_project_without_accounts_say_so_in_a_pop_up(tmp_path, monkeypatch):
    """Neither a worker nor a personal account: as the card's other checks, nothing asked, nothing run."""
    from bot.routers import scraping

    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    projects.add("Green", ["@a"])
    _scraped_files(tmp_path)  # a posts file: the verify has what to check
    state = State({"project_name": "Green"})
    for action in ("scrape", "members", "verify"):
        tap = _card_action(action, state, _pool_of())
        assert tap.answers == [(scraping.common.NO_ACCOUNTS, True)], action
        assert tap.message.answers == [] and tap.message.edits == [] and state.state is None, action


def test_card_mailing_offers_the_project_s_bases_only(tmp_path):
    from bot.routers import mailing
    from bot.states import PmMailing

    _two_projects(tmp_path)
    state = State({"project_name": "Green"})
    callback = _card_action("mail", state)
    # in 📣 Рассылки' place, as every form's first prompt: its ✖️ brings the screen back there, none left above
    text, markup = callback.message.edits[-1]
    assert not callback.message.answers
    assert button_texts(markup) == ["📚 Вся база · 2", "📄 participants · 01.01.2024-31.01.2024 · 2",
                                "📄 targets.txt", "✖️ Отмена"]
    assert state.state == PmMailing.path

    pick = Callback()
    asyncio.run(mailing.mail_base(pick, ChoiceCB(scope="mail_base", value="0"), state))
    assert state.data["path"] == str(tmp_path / "Green_participants_01.01.2024-31.01.2024.parquet")
    assert pick.message.edits[0][0] == SKIP_ASK  # the mailing goes on as usual


def test_card_contacts_offer_the_project_s_bases_only_and_need_workers(tmp_path, monkeypatch):
    from bot.routers import audience

    _two_projects(tmp_path)
    no_workers = _card_action("contacts", State({"project_name": "Green"}), pool=_pool_of())
    [(text, popup)] = no_workers.answers  # over the screen, nothing asked
    assert popup and text.startswith("У проекта нет воркеров. Добавьте: ") and not no_workers.message.answers

    launched = []

    async def confirm(message, state, path, *rest, **kwargs):  # the summary before ▶️: what it would run on
        launched.append(path)

    monkeypatch.setattr(audience, "_confirm", confirm)
    state = State({"project_name": "Green"})
    callback = _card_action("contacts", state)
    assert button_texts(callback.message.edits[-1][1]) == [  # in 📣 Рассылки' place
        "📚 Вся база · 2", "📄 participants · 01.01.2024-31.01.2024 · 2", "📄 contacts.parquet", "✖️ Отмена"]
    asyncio.run(audience.run_base(Callback(), ChoiceCB(scope="contacts_base", value="0"), state, worker_pool(),
                                  {}, ns(active=False)))
    assert launched == [str(tmp_path / "Green_participants_01.01.2024-31.01.2024.parquet")]


def test_card_verify_offers_the_project_s_posts_only(tmp_path):
    _two_projects(tmp_path)
    callback = _card_action("verify", State({"project_name": "Green"}))  # one account: taken at once
    assert button_texts(callback.message.answers[-1][1]) == ["📄 posts · 01.01.2024-31.01.2024 · 2", "✖️ Отмена"]


def test_card_analysis_offers_the_project_s_files_only(tmp_path):
    from bot.routers import scraping

    _two_projects(tmp_path)
    state = State({"project_name": "Green"})
    menu = _card_action("analysis", state).message.edits[-1][1]
    links = Callback()
    asyncio.run(scraping.analysis.analysis_tool(links, _tap(menu, "🔗 Ссылки на другие каналы"), state))
    assert button_texts(links.message.edits[0][1]) == ["📄 posts · 01.01.2024-31.01.2024 · 2", "⬅️ К утилитам",
                                                       "✖️ Отмена"]  # in the menu's place
    read = Callback()
    asyncio.run(scraping.analysis.analysis_tool(read, _tap(menu, "👀 Посмотреть файл"), state))
    assert sorted(button_texts(read.message.edits[0][1])[:-2]) == ["📄 participants · 01.01.2024-31.01.2024 · 2",
                                                                "📄 posts · 01.01.2024-31.01.2024 · 2"]


def _tap(markup, label):
    """The callback data of a keyboard's button."""
    return ChoiceCB.unpack(next(b for row in markup.inline_keyboard for b in row if b.text == label).callback_data)


def test_project_analysis_menu_keeps_its_project(tmp_path):
    """A project's analysis menu works on that project's files after a run too; once another
    project's menu is opened, its buttons are stale — never the other project's files."""
    from bot.routers import scraping
    from bot.routers._common import STALE_BUTTON

    _two_projects(tmp_path)
    other = projects.add("Other", ["@o"])
    state = State({"project_name": "Green"})
    menu = _card_action("analysis", state).message.edits[-1][1]

    read = Callback()  # a run: 👀 the project's posts file
    asyncio.run(scraping.analysis.analysis_tool(read, _tap(menu, "👀 Посмотреть файл"), state))
    asyncio.run(scraping.analysis.analysis_file_pick(read, ChoiceCB(scope="an_file", value="0"), state, JobManager()))
    assert read.message.answers[-1][0] == "✅ Готово: 👀 Посмотреть файл"

    links = Callback()  # the same menu after the run: still the project's files only
    asyncio.run(scraping.analysis.analysis_tool(links, _tap(menu, "🔗 Ссылки на другие каналы"), state))
    assert button_texts(links.message.edits[0][1]) == ["📄 posts · 01.01.2024-31.01.2024 · 2", "⬅️ К утилитам",
                                                       "✖️ Отмена"]

    asyncio.run(scraping.analysis.analysis_project(Callback().message, state, other))  # Other's menu since
    alerts, stale = [], Callback()
    stale.answer = lambda text=None, **kwargs: alerts.append(text) or asyncio.sleep(0)
    asyncio.run(scraping.analysis.analysis_tool(stale, _tap(menu, "🔗 Ссылки на другие каналы"), state))
    assert alerts == [STALE_BUTTON] and stale.message.answers == []


def test_project_files_by_kind(tmp_path):
    _two_projects(tmp_path)
    assert [label.split(" · ")[0] for _, label in scraped_files.project_files("Green", kinds=("posts",))] == ["posts"]
    assert len(scraped_files.project_files("Green")) == 2


# --- renaming a project with its files ---------------------------------------------------------------

SPAN = "01.01.2024-31.01.2024"
GREEN = [f"Green_posts_{SPAN}.parquet", f"Green_reactors_{SPAN}.parquet", f"Green_participants_{SPAN}.parquet",
         "Green_participants_members.parquet", f"Green_posts_{SPAN}_missed.parquet",
         f"Green_links_{SPAN}.xlsx", f"Green_summary_{SPAN}_monthly.xlsx", "Green_sample.xlsx",
         # 🧩's file of the project's posts, and what the analysis made of it
         "Green_posts_combined.parquet", "Green_links_combined.xlsx", "Green_keywords_combined_unique.xlsx"]
NOT_GREEN = [f"Green_x_posts_{SPAN}.parquet",        # the project Green_x's
             f"Green_links_posts_{SPAN}.parquet",    # a one-off scrape named Green_links
             "Green_notes.txt", "Greenish_posts.parquet"]


def _green_on_disk(tmp_path):
    for name in GREEN + NOT_GREEN:
        (tmp_path / name).write_bytes(b"x")
    ckpt = tmp_path / "Green_partial" / "checkpoint"
    ckpt.mkdir(parents=True)
    (ckpt / "resume.json").write_text(json.dumps({"name": "Green", "channels": ["@a"],
                                                  "extend": str(tmp_path / GREEN[0])}))
    (tmp_path / "Green_previous").mkdir()
    (tmp_path / "Green_previous" / GREEN[0]).write_bytes(b"x")
    projects.add("Green", ["@a"])
    projects.add("Green_x", ["@b"])


def _bases(tmp_path):
    """The bases folder's own entries (the test's projects file and bot marker sit there too)."""
    return sorted(p.name for p in tmp_path.iterdir() if not p.name.endswith((".json", ".bak")))


def test_project_entries_are_its_files_and_folders_only(tmp_path):
    _green_on_disk(tmp_path)
    assert sorted(p.name for p in scraped_files.project_entries("Green")) == sorted(
        GREEN + ["Green_partial", "Green_previous"])


def test_rename_moves_everything_of_the_project_and_its_checkpoint(tmp_path):
    _green_on_disk(tmp_path)
    project, moved = projects.rename("Green", " Blue ")

    assert (project.name, moved) == ("Blue", len(GREEN) + 2)
    assert all((tmp_path / name.replace("Green", "Blue", 1)).exists() for name in GREEN)
    assert all((tmp_path / name).exists() for name in NOT_GREEN)  # nobody else's file taken
    assert (tmp_path / "Blue_previous" / GREEN[0]).exists()       # a folder's own files keep their names
    meta = json.loads((tmp_path / "Blue_partial" / "checkpoint" / "resume.json").read_text())
    assert meta["name"] == "Blue" and meta["extend"] == str(tmp_path / f"Blue_posts_{SPAN}.parquet")
    assert projects.unfinished("Blue")["name"] == "Blue" and projects.unfinished("Green") is None  # continued as Blue
    assert [p.name for p in projects.load()] == ["Blue", "Green_x"]
    assert [p["name"] for p in json.loads(open(projects.PATH + ".bak").read())] == ["Green", "Green_x"]


def test_rename_refuses_and_changes_nothing(tmp_path):
    _green_on_disk(tmp_path)
    before = _bases(tmp_path)
    with pytest.raises(ValueError, match="уже есть"):  # another project's name
        projects.rename("Green", "green_x")
    with pytest.raises(ValueError, match="не изменилось"):
        projects.rename("Green", "Green")
    (tmp_path / f"Blue_links_{SPAN}.xlsx").write_bytes(b"other")  # the new name is taken on disk
    with pytest.raises(ValueError, match=f"на диске уже есть Blue_links_{SPAN}.xlsx"):
        projects.rename("Green", "Blue")
    (tmp_path / f"Blue_links_{SPAN}.xlsx").unlink()
    green = next(project for project in projects.load() if project.name == "Green")
    # the bot scrapes it
    json_file.save(scraped_files.SCRAPE_MARKER, {projects.home(green): {"name": "Green", "out_dir": str(tmp_path)}})
    with pytest.raises(ValueError, match="парсинг бота"):
        projects.rename("Green", "Blue")
    assert _bases(tmp_path) == before
    assert [p.name for p in projects.load()] == ["Green", "Green_x"]


def test_rename_undoes_a_move_that_fails_midway(tmp_path, monkeypatch):
    import os

    _green_on_disk(tmp_path)
    before = _bases(tmp_path)
    real, calls = os.replace, []

    def flaky(source, target):
        calls.append(source)
        if len(calls) == 3:
            raise OSError("disk full")
        real(source, target)

    monkeypatch.setattr(projects.os, "replace", flaky)
    with pytest.raises(ValueError, match="всё возвращено как было"):
        projects.rename("Green", "Blue")
    assert _bases(tmp_path) == before
    assert projects.load()[0].name == "Green"


def test_rename_may_change_the_case_only(tmp_path):
    _green_on_disk(tmp_path)
    assert projects.rename("Green", "GREEN")[0].name == "GREEN"
    assert (tmp_path / f"GREEN_posts_{SPAN}.parquet").exists()


def test_bot_renames_a_project_from_its_card(tmp_path):
    from bot.states import Projects

    router = _router()
    _green_on_disk(tmp_path)
    state = State({"project_name": "Green", "project_names": ["Green", "Green_x"]})
    _card_action("rename", state)
    assert state.state == Projects.rename

    bad = Message(text="Green_x")
    asyncio.run(router.project_rename(bad, state, _in("Green", scrapes=JobManager(), analyses=JobManager())))
    assert "Не подходит: проект с таким именем уже есть" in bad.shown[0][0] and state.state == Projects.rename

    done = Message(text="Blue")
    asyncio.run(router.project_rename(done, state, _in("Green", scrapes=JobManager(), analyses=JobManager())))
    [(screen, _)] = done.shown  # 🛠 Управление, the result above it
    assert screen.startswith(f"✅ Проект «Green» теперь «Blue». Переименовано файлов и папок: {len(GREEN) + 2}."
                             f"\n\n📁 <b>Blue</b> › <b>{MANAGE}</b>")
    assert state.data["project_names"] == ["Blue", "Green_x"]  # the list's buttons follow the rename


@pytest.mark.parametrize("text, ok", [("🦊", True), (" 🦊 ", True), ("👍🏽", True), ("🇮🇩", True), ("👨‍👩‍👧", True),
                                      ("📁", True),  # the default: back as it was
                                      ("🔥", False), ("⚙", False), ("⚙️", False),  # the bot's sections'
                                      ("⚠️", False), ("⏸", False), ("⏸️", False),  # the bot's markers
                                      ("🦊🦊", False), ("🇮🇩🇷🇺", False), ("ab", False), ("🦊 a", False), ("", False),
                                      ("🇷", False), ("🇷🦊", False),  # half a flag
                                      ("1️⃣", False)])
def test_a_project_s_icon_is_one_emoji_not_a_section_s(text, ok):
    assert (projects.icon_problem(text) is None) == ok


def test_a_project_without_an_icon_has_the_folder_and_keeps_one_set():
    with open(projects.PATH, "w", encoding="utf-8") as file:  # as written before icons
        json.dump([{"name": "Green", "channels": [], "chats": {}, "id": 1}], file)
    assert projects.load()[0].icon == "📁"
    assert projects.set_icon("Green", " 🦊 ").icon == "🦊" and projects.load()[0].icon == "🦊"
    assert os.path.exists(projects.PATH + ".bak")  # the operator's change: undone once
    with pytest.raises(ValueError):
        projects.set_icon("Gone", "🦊")


def test_bot_sets_a_project_s_icon_from_its_card(tmp_path):
    from bot.states import Projects
    from bot.services import screens

    router = _router()
    _green_on_disk(tmp_path)
    state = State({"project_name": "Green"})
    _card_action("icon", state)
    assert state.state == Projects.icon

    bad = Message(text="🔥")
    asyncio.run(router.project_icon(bad, state, _in("Green")))
    assert "Не подходит: 🔥 — эмодзи раздела бота" in bad.shown[0][0] and state.state == Projects.icon

    done = Message(text="🦊")
    asyncio.run(router.project_icon(done, state, _in("Green")))
    [(screen, markup)] = done.shown  # 🛠 Управление, the result above it
    assert screen.startswith(f"✅ Значок проекта «Green»: 🦊\n\n🦊 <b>Green</b> › <b>{MANAGE}</b>")
    assert "🎨 Значок: 🦊" in button_texts(markup)
    green = projects.load()[0]
    assert project_card.label(green).startswith("🦊 Green · ") and screens.project_label(green.id) == "🦊 Green"
    assert screens.project_label(99) == "📁 99"  # a project gone: still named


@pytest.mark.parametrize("slot", ["scrapes", "analyses"])
def test_bot_wont_rename_while_a_scraper_or_analysis_job_runs(tmp_path, slot):
    """A members list, a verify or an analysis writes its file under the name it started with: a
    rename meanwhile would leave that file outside the project (they set no scrape marker)."""
    from bot.states import Projects

    router = _router()
    _green_on_disk(tmp_path)
    before = _bases(tmp_path)
    jobs = {"scrapes": JobManager(), "analyses": JobManager()}
    assert jobs[slot].acquire("👥 Участники групп", cancelable=False, timeout=0)
    state = State({"project_name": "Green", "project_names": ["Green", "Green_x"]})
    state.state = Projects.rename

    msg = Message(text="Blue")
    asyncio.run(router.project_rename(msg, state, _in("Green", scrapes=jobs["scrapes"], analyses=jobs["analyses"])))

    assert msg.shown[0][0] == ("⛔ Занято: идёт «👥 Участники групп». Дождитесь окончания или остановите в "
                                 "📊 Задачи.\nКогда она закончится, пришлите имя ещё раз.")
    assert state.state == Projects.rename  # the name can be sent again
    assert _bases(tmp_path) == before and [p.name for p in projects.load()] == ["Green", "Green_x"]


def test_every_analysis_output_is_renamed_with_its_project():
    """The analysis names its files with output_path(<posts>, "<suffix>"): a suffix project_entries
    doesn't know would stay behind with the old name."""
    import re

    from modules import analysis_tools

    suffixes = set(analysis_tools.MULTI_FILE.values())
    source = open("modules/analysis_tools.py", encoding="utf-8").read()
    suffixes |= set(re.findall(r'output_path\(\w+, "(\w+)"\)', source))
    assert suffixes and suffixes <= set(scraped_files.ANALYSIS_SUFFIXES) | {"participants"}


# --- the channels' names on the card ----------------------------------------------------------

def _info(raw, title=None, problem=None, chat_id=None, username=None):
    from scraper.channels import ChatInfo

    return ChatInfo(raw, title, problem, chat_id, username)


def test_names_from_a_check_keep_the_operator_s_last_change_undoable():
    """projects.json.bak is the undo of the operator's last change (README): the names a check writes
    on its own after it must not replace it."""
    projects.add("Green", ["@a", "@b"])
    projects.set_channels("Green", ["@a"])  # a change the operator may want to undo
    projects.remember("Green", [_info("@a", "«Канал А»", None, -1001, "a")])

    assert projects.load()[0].chats == {"@a": {"title": "«Канал А»", "id": -1001, "username": "a"}}
    with open(projects.PATH + ".bak", encoding="utf-8") as file:
        assert [p["channels"] for p in json.load(file)] == [["@a", "@b"]]


def test_a_check_names_every_chat_of_the_project_s_work_and_writes_only_a_change():
    projects.add("Green", ["@a", "-1001629147115", "t.me/+join", "@x"])
    projects.remember("Green", [
        _info("@a", "«Канал А»", None, -1001, "a"),
        _info("-1001629147115", "«Цитадель»", None, -1001629147115),
        _info("t.me/+join", "«Клуб»", "аккаунт не состоит в чате — вступите"),  # an invite: its title
        _info("@other", "«Чужой»", None, -1009, "other"),  # a list corrected for one run, a group of 👥
        _info("@x", None, "нет такого username"),  # not named: nothing kept
    ])
    [project] = projects.load()
    assert project.chats == {
        "@a": {"title": "«Канал А»", "id": -1001, "username": "a"},
        "-1001629147115": {"title": "«Цитадель»", "id": -1001629147115, "username": None},
        "t.me/+join": {"title": "«Клуб»", "id": None, "username": None},
        "@other": {"title": "«Чужой»", "id": -1009, "username": "other"},  # shown by name in the flows too
    }
    assert project_card.chat_list(project, ["@other", "@x"]) == "1. «Чужой»\n👤 @other · 🆔 <code>-1009</code>\n\n2. @x"
    mtime = os.stat(projects.PATH).st_mtime_ns
    projects.remember("Green", [_info("@a", "«Канал А»", None, -1001, "a")])  # nothing new
    projects.remember("Nope", [_info("@a", "«Канал А»")])  # no such project
    assert os.stat(projects.PATH).st_mtime_ns == mtime


def test_new_channels_keep_the_names_checked_and_an_old_file_still_reads():
    with open(projects.PATH, "w", encoding="utf-8") as file:  # written before the names were kept
        json.dump([{"name": "Green", "channels": ["@a", "@b"]}], file)
    assert projects.load() == [projects.Project("Green", ["@a", "@b"])]
    projects.remember("Green", [_info("@a", "«Канал А»", None, -1001, "a"), _info("@b", "«Канал Б»")])
    # a channel dropped and added back, or shown in a flow, is still named
    assert set(projects.set_channels("Green", ["@b", "@c"]).chats) == {"@a", "@b"}


def test_the_card_lists_the_channels_as_the_accounts_list_does(tmp_path, monkeypatch):
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    projects.add("Green", ["@a", "-1001629147115", "t.me/+join", "@new"])
    projects.remember("Green", [_info("@a", "«Канал А»", None, -1001, "a"),
                                _info("-1001629147115", "«Цитадель»", None, -1001629147115),
                                _info("t.me/+join", "«Клуб»", "аккаунт не состоит в чате — вступите")])
    [project] = projects.load()
    assert project_card.collect_text(project) == (
        "1. «Канал А»\n👤 @a · 🆔 <code>-1001</code>\n\n"
        "2. «Цитадель»\n🆔 <code>-1001629147115</code>\n\n"
        "3. «Клуб»\n🔗 t.me/+join\n\n"  # no problem kept: it is the checking account's
        "4. @new\n❔ название — при «▶️ Начать парсинг»\n\n"
        "📂 Файлов парсинга пока нет.")


def test_a_card_lists_twenty_channels_then_counts_the_rest(tmp_path, monkeypatch):
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    project = projects.add("Big", [f"@c{i}" for i in range(25)])
    card = project_card.collect_text(project)
    assert "20. @c19\n" in card and "@c20" not in card and "… и ещё 5" in card


def test_the_bot_s_project_scrape_names_the_channels_on_its_card(monkeypatch, tmp_path):
    from bot.routers import scraping

    monkeypatch.setattr(scraping.common, "DEFAULT_OUT", str(tmp_path))
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))

    async def lookup(message, pool, personal, path, chats):
        return [_info("@a", "«Канал А»", None, -1001, "a"), _info("t.me/b", "«Канал Б»", None, -1002)]

    monkeypatch.setattr(scraping.common, "lookup", lookup)
    projects.add("Green", ["@a", "t.me/b"])
    state = State({"project_name": "Green"})
    go = Callback()
    asyncio.run(_press(go, "scrape", state, _in(state.data.get("project_name"), worker_pool(), scrapes=JobManager())))
    assert "1. «Канал А»\n👤 @a · 🆔 <code>-1001</code>" in go.message.answers[-2][0]  # as on the card
    card = project_card.collect_text(projects.load()[0])
    assert "1. «Канал А»\n👤 @a · 🆔 <code>-1001</code>\n\n2. «Канал Б»\n🔗 t.me/b · 🆔 <code>-1002</code>" in card


def test_the_bot_s_card_copies_ids_and_escapes_names(tmp_path, monkeypatch):
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    projects.add("A&B", ["-1001629147115", "@new"])
    projects.remember("A&B", [_info("-1001629147115", "«Берлога <1>»", None, -1001629147115)])
    [project] = projects.load()
    assert project_card.summary(project, 0).startswith(
        f"📁 <b>A&amp;B</b>\n\n{NO_WORKERS}\n\n{project_card.base_line(project)}\n\n📢 Каналы — 2")
    assert project_card.collect_text(project).startswith(
        "1. «Берлога &lt;1&gt;»\n🆔 <code>-1001629147115</code>\n\n2. @new\n")

    class Msg:
        def __init__(self):
            self.sent, self.chat = [], ns(id=1)

        async def edit_text(self, text, **kwargs):
            self.sent.append((text, kwargs.get("parse_mode")))

    msg = Msg()  # the bot lists them in the card's 📥 Сбор
    asyncio.run(_router().show_screen(msg, project, COLLECT))
    [(text, parse_mode)] = msg.sent
    assert parse_mode == "HTML" and "🆔 <code>-1001629147115</code>" in text


# --- ➕ Добавить людей: the project's list, a base for the mailing -----------------------------

def test_a_list_takes_usernames_links_and_numbers_once_each(tmp_path):
    added = projects.add_to_list("Green", ["@Anna_k", "https://t.me/bobby", "+7 (999) 123-45-67", "", "привет", "-",
                                           "anna_k", "79991234567"])
    assert added == (3, 3, 2)  # a blank line is no recipient; «ann» and the number again: the same people
    path = tmp_path / "Green_participants_list.txt"
    assert path.read_text(encoding="utf-8") == "@Anna_k\n@bobby\n+79991234567\n"
    assert projects.add_to_list("Green", ["@carlos", "@BOBBY"]) == (1, 4, 0)  # added to it, never in its place
    # the mailing takes it; the analysis and the contacts never see a text file
    assert scraped_files.project_files("Green", kinds=("participants", "list")) == [(str(path), "list · 4")]
    assert scraped_files.project_files("Green") == []


def test_a_project_s_list_follows_its_rename(tmp_path):
    projects.add("Green", [])
    projects.add_to_list("Green", ["@anna_k"])
    projects.rename("Green", "Blue")
    assert scraped_files.read_list(tmp_path / "Blue_participants_list.txt") == ["@anna_k"]


def test_bot_uploads_a_list_and_the_mailing_offers_it(tmp_path):
    from bot.routers import mailing
    from bot.states import Projects

    router = _router()
    projects.add("Clients", [])
    state = State({"project_name": "Clients"})
    ask = Callback()
    asyncio.run(_press(ask, "upload", state))
    assert state.state == Projects.upload and "по одному @username" in ask.message.answers[0][0]

    pasted = Message(text="@anna_k\n@bobby\nне имя")
    asyncio.run(router.project_upload(pasted, state, _in(state.data.get("project_name"))))
    [(screen, _)] = pasted.shown  # 🎯 База, where the list was uploaded from, the result above it
    assert screen.startswith("✅ В список проекта добавлено: 2, всего в нём: 2. Пропущено строк: 1 — не @username, "
                             f"не ссылка t.me и не номер.\n\n📁 <b>Clients</b> › <b>{BASE}</b>")
    assert "🎯 База: людей 2 (без повторов)" in screen and "• list · 2" in screen
    # a list has no IDs: the mailing, not the contacts, which say why
    contacts = Callback()
    asyncio.run(_press(contacts, "contacts", state))
    assert contacts.answers[0][0].endswith("Загруженный список для контактов не подходит: в нём нет ID.")

    asyncio.run(_press(Callback(), "upload", state))
    sent = Message(document=ns(file_id="f", file_name="more.TXT", file_size=20), file="@bobby\n@carlos\n".encode())
    asyncio.run(router.project_upload(sent, state, _in(state.data.get("project_name"))))
    assert sent.shown[0][0].startswith("✅ В список проекта добавлено: 1, всего в нём: 3.\n\n")

    mail = Callback()
    asyncio.run(_press(mail, "mail", state))
    assert button_texts(mail.message.edits[-1][1]) == ["📚 Вся база · 3", "📄 list · 3", "📄 targets.txt",
                                                   "✖️ Отмена"]
    asyncio.run(mailing.mail_base(Callback(), ChoiceCB(scope="mail_base", value="0"), state))
    assert state.data["path"] == str(tmp_path / "Clients_participants_list.txt")


def test_bot_asks_again_for_a_list_with_no_one_in_it():
    router = _router()
    projects.add("Clients", [])
    state = State({"project_name": "Clients"})
    nothing = Message(text="привет\n-")
    asyncio.run(router.project_upload(nothing, state, _in(state.data.get("project_name"))))
    assert nothing.shown == [("Ни одного @username, ссылки t.me или номера в списке. Пришлите ещё раз:", None)]
    other = Message(document=ns(file_name="list.csv", file_size=20))
    asyncio.run(router.project_upload(other, state, _in(state.data.get("project_name"))))
    assert other.shown == [("Нужен .txt файл или список текстом. Пришлите ещё раз:", None)]
    assert not scraped_files.list_path("Clients").exists()


# --- a typed channel that can't be one is caught as it is typed -------------------------------------

def test_what_can_t_be_a_channel_is_caught():
    from scraper.channels import bad_channels, parse_channels

    good = "@chan durov t.me/+AbC https://t.me/c/123/4 -1001629147115 telegram.me/x 123"
    assert bad_channels(parse_channels(good)) == []
    assert bad_channels(parse_channels("- — канал @x? 1abc @_a")) == ["-", "—", "канал", "@x?", "1abc", "@_a"]


def test_bot_asks_again_for_channels_that_can_t_be_ones():
    router = _router()
    state = State({"new_name": "Green"})
    typed = Message(text="@a, -, канал")
    asyncio.run(router.project_channels(typed, state, conftest.Workspaces()))
    assert typed.shown == [("Не похоже на канал: «-», «канал» — нужен @username, ссылка t.me или числовой id. "
                              "Пришлите список ещё раз:", None)]
    assert projects.load() == []

    projects.add("A", ["@a"])
    state = State({"project_name": "A"})
    edited = Message(text="@b —")
    asyncio.run(router.project_edit(edited, state, _in(state.data.get("project_name"))))
    assert edited.shown[0][0].startswith("Не похоже на канал: «—»") and projects.load()[0].channels == ["@a"]


# --- 🧹 Очистить: the bases only ever added to, moved out of the project's way -------------------------

def _members_base(tmp_path, name, rows=2):
    path = tmp_path / f"{name}_participants_members.parquet"
    pd.DataFrame({"ID": range(rows), "Access Hash": range(rows)}).to_parquet(path)
    return path


def test_bot_card_sums_up_the_workers_warmup_and_the_base():
    from pathlib import Path

    project = projects.add("Green", ["@a"])
    sessions = Path(conftest.home()) / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "w1.session").touch()
    card = Callback()
    asyncio.run(_router().show_card(card.message, State(), _in("Green", _pool_of(str(sessions / "w1.session"))),
                                    project))
    text = card.message.answers[0][0]
    assert "🤖 Воркеров: 1 · ✅ Прогрето 0 из 1\n\n🎯 Базы пока нет" in text


def test_base_line_counts_the_people_whom_the_mailing_wrote_to_and_the_contacts(tmp_path):
    from modules import contacts_ledger, json_file

    project = projects.add("Clients", [])
    assert project_card.base_line(project) == ("🎯 Базы пока нет — сначала «▶️ Начать парсинг», «👥 Участники групп» "
                                           "или «➕ Добавить людей».")
    _members_base(tmp_path, "Clients", rows=3)
    projects.add_to_list("Clients", ["@anna_k", "@bobby"])
    # written to: a count; one no worker can reach is kept with none (pmmailing.record_gone)
    json_file.save(f"{projects.home(project)}/pm_mailing.json",
                   {"1": {"count": 1}, "2": {"count": 2}, "3": {"count": 0, "gone": "2026-01-01"}})
    contacts_ledger.save(projects.home(project), {"1": 111})
    assert project_card.base_line(project) == "🎯 База: людей 5 (без повторов) · написали 2 · в контактах 1"
    text = project_card.base_text(project)
    assert text.startswith("🎯 База: людей 5") and "• participants · members · 3" in text and "• list · 2" in text


def test_a_ledger_broken_by_hand_leaves_the_card_open_and_says_which(tmp_path):
    """The mailing's stats or the contacts ledger edited by hand into bad JSON: the card still opens (its tap must
    not do nothing), the base line says what can't be read."""
    project = projects.add("Clients", [])
    _members_base(tmp_path, "Clients", rows=3)
    os.makedirs(projects.home(project))
    for name in ("pm_mailing.json", "contacts.json"):
        path = f"{projects.home(project)}/{name}"
        with open(path, "w", encoding="utf-8") as file:
            file.write("{broken")
        line = project_card.base_line(project)
        assert line.startswith("🎯 База: людей 3 (без повторов) · ") and f"⚠️ {name} не читается" in line
        assert line in project_card.summary(project, 0)
        os.remove(path)


def test_clear_moves_the_file_to_previous_where_it_can_be_taken_back(tmp_path):
    projects.add_to_list("Green", ["@anna_k"])
    moved = projects.clear("Green", "list")
    assert moved == tmp_path / "Green_previous" / "Green_participants_list.txt"
    assert scraped_files.read_list(moved) == ["@anna_k"]
    assert scraped_files.project_files("Green", kinds=("participants", "list")) == []
    projects.add_to_list("Green", ["@bobby"])
    projects.clear("Green", "list")  # cleared again: the one moved before is replaced, nothing else
    assert scraped_files.read_list(moved) == ["@bobby"]
    with pytest.raises(ValueError, match="нечего"):
        projects.clear("Green", "list")


def test_bot_clears_a_list_after_its_confirmation(tmp_path):
    router = _router()
    projects.add("Clients", [])
    state = State({"project_name": "Clients"})
    base = Callback()
    asyncio.run(_press(base, "base", state))
    assert "🧹 Очистить базу" not in button_texts(base.message.edits[0][1])  # nothing to clear yet

    _members_base(tmp_path, "Clients", rows=3)
    projects.add_to_list("Clients", ["@anna_k", "@bobby"])
    ask = Callback()
    asyncio.run(_press(ask, "clear", state))
    text, offer = ask.message.edits[0]  # in 📨's place
    assert "<code>Clients_previous</code>" in text
    assert button_texts(offer) == ["🧹 Участники групп · 3", "🧹 Список · 2", "✖️ Отмена"]

    def tap(label):  # a button of the confirmation shown last
        return ChoiceCB.unpack(next(b for row in offer.inline_keyboard for b in row if b.text == label).callback_data)

    back = Callback()
    asyncio.run(router.project_clear(back, tap("✖️ Отмена"), state, conftest.Workspaces(scrapes=JobManager())))
    assert back.message.edits[0][0].startswith("📁 <b>Clients</b> › <b>🎯 База</b>")
    assert scraped_files.list_path("Clients").exists()

    asyncio.run(_press(ask, "clear", state))
    offer = ask.message.edits[-1][1]
    done = Callback()
    asyncio.run(router.project_clear(done, tap("🧹 Список · 2"), state, conftest.Workspaces(scrapes=JobManager())))
    text, markup = done.message.edits[0]
    assert text.startswith("✅ Очищено: список. Файл — в ") and "Clients_previous" in text
    assert not scraped_files.list_path("Clients").exists() and scraped_files.members_base("Clients").exists()
    assert f"› <b>{BASE}</b>" in text  # 🎯 База, under the note

    stale = Callback()  # the confirmation's button once another card is shown: nothing cleared
    asyncio.run(router.project_clear(stale, tap("🧹 Участники групп · 3"), state,
                                     conftest.Workspaces(scrapes=JobManager())))
    assert stale.answers[0][0].startswith("Кнопка устарела") and scraped_files.members_base("Clients").exists()
    base = Callback()
    asyncio.run(_press(base, "base", state))
    text, markup = base.message.edits[0]
    assert "🧹 Очистить базу" in button_texts(markup)  # the members' base is left
    assert "<b>🧹 Очистить базу</b> — участники групп или загруженный список уходят в " \
           "&lt;имя&gt;_previous/, оттуда их можно вернуть" in text


def test_bot_wont_clear_while_members_are_collected(tmp_path):
    router = _router()
    projects.add("Clients", [])
    _members_base(tmp_path, "Clients")
    state = State({"project_name": "Clients"})
    ask = Callback()
    asyncio.run(_press(ask, "clear", state))
    members = ChoiceCB.unpack(ask.message.edits[0][1].inline_keyboard[0][0].callback_data)
    scrapes = JobManager()
    scrapes.acquire("👥 Участники групп", cancelable=False, timeout=0)
    busy = Callback()
    asyncio.run(router.project_clear(busy, members, state, conftest.Workspaces(scrapes=scrapes)))
    # in a pop-up over the confirmation, which stays: it can be tapped again once the job is over
    assert busy.answers == [("⛔ Занято: идёт «👥 Участники групп». Дождитесь окончания или остановите в 📊 Задачи.",
                            True)]
    assert busy.message.answers == [] and busy.message.edits == []
    assert scraped_files.members_base("Clients").exists()


# --- the chats by name everywhere, as on the card ----------------------------------------------------

def test_the_channels_prompt_shows_them_by_name_and_as_a_list_to_copy():
    projects.add("Green", ["-1001629147115", "@b"])
    projects.remember("Green", [_info("-1001629147115", "«Берлога»", None, -1001629147115)])
    state = State({"project_name": "Green"})
    ask = Callback()
    asyncio.run(_press(ask, "channels", state))
    text = ask.message.answers[0][0]
    assert text.startswith("<b>📢 Каналы</b> — сейчас:\n\n1. «Берлога»\n🆔 <code>-1001629147115</code>\n\n2. @b\n\n")
    assert "Списком (нажмите, чтобы скопировать): <code>-1001629147115, @b</code>" in text


def test_a_chat_list_is_kept_within_its_limit():
    project = projects.Project("Green", [])
    raws = [f"@chan{i}" for i in range(25)]
    listed = project_card.chat_list(project, raws)
    assert listed.startswith("1. @chan0\n\n2. @chan1") and listed.endswith("20. @chan19\n\n… и ещё 5")
    assert project_card.chat_list(project, raws, budget=30) == "1. @chan0\n\n2. @chan1\n\n… и ещё 23"  # whole blocks
    assert project_card.chat_list(None, ["@x"], problems={"@x": "нет такого"}) == "1. @x\n⚠️ нет такого"


def test_the_groups_of_members_get_named_on_the_project(monkeypatch):
    from bot.routers import scraping
    from scraper.channels import ChatInfo

    async def lookup(message, pool, personal, account, chats):
        return [ChatInfo("@grp", "«Группа»", None, -1005, "grp")]

    monkeypatch.setattr(scraping.common, "lookup", lookup)
    projects.add("Green", [])
    state = State({"only_project": "Green", "account": "sessions/w.jsession"})
    went = []

    async def ready(message, state, deps):
        went.append(True)

    monkeypatch.setattr(scraping.members, "_members_ready", ready)
    asyncio.run(scraping.members.members_chats(Message(text="@grp"), state, worker_pool(), None, None))
    assert went and projects.find("Green").chat("@grp").title == "«Группа»"


def test_bot_a_delete_or_clear_confirmation_left_too_long_does_nothing(tmp_path):
    import datetime

    router = _router()
    projects.add("Clients", [])
    _members_base(tmp_path, "Clients")
    state = State({"project_name": "Clients"})
    long_ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)

    confirm = Callback()
    asyncio.run(_press(confirm, "delete", state))
    late = Callback()
    # asked an hour ago, in the screen's place (Telegram's edit_date: a unix time)
    late.message.date, late.message.edit_date = long_ago, int(long_ago.timestamp())
    asyncio.run(router.project_delete(late, ChoiceCB(scope="prj_del", value=_delete_value(confirm)), state,
                                      conftest.Workspaces()))
    assert late.answers == [("Подтверждение устарело — нажмите «🗑 Удалить» заново.", True)] and projects.load()

    ask = Callback()
    asyncio.run(_press(ask, "clear", state))
    members = ChoiceCB.unpack(ask.message.edits[0][1].inline_keyboard[0][0].callback_data)
    late = Callback()
    late.message.date, late.message.edit_date = long_ago, int(long_ago.timestamp())
    asyncio.run(router.project_clear(late, members, state, conftest.Workspaces(scrapes=JobManager())))
    assert late.answers == [("Подтверждение устарело — нажмите «🧹 Очистить базу» заново.", True)]
    assert scraped_files.members_base("Clients").exists()


def test_a_tool_s_prompt_goes_back_to_the_tools_in_its_place(tmp_path):
    from bot.routers import scraping
    from bot.states import Analysis

    _two_projects(tmp_path)
    state = State({"project_name": "Green"})
    menu = _card_action("analysis", state).message.edits[-1][1]
    links = Callback()
    asyncio.run(scraping.analysis.analysis_tool(links, _tap(menu, "🔗 Ссылки на другие каналы"), state))
    assert state.state == Analysis.file
    back = _tap(links.message.edits[-1][1], "⬅️ К утилитам")
    asyncio.run(scraping.analysis.analysis_file_pick(links, back, state, JobManager()))
    text, markup = links.message.edits[-1]  # the menu again, in the prompt's place; the tool's step left
    assert "Утилиты для файлов парсинга" in text and state.state is None
    assert "🔗 Ссылки на другие каналы" in button_texts(markup)
