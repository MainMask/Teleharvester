"""Each project's own workers and state (modules/projects.py): its folder, an account moved between projects, and
one account in one place only."""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace as ns

import pytest

from modules import json_file, login, projects, restricted_workers, scraped_files, tdata_import

from fakes import write_jsession


def _project(name, channels=()):
    project = projects.add(name, list(channels))
    os.makedirs(projects.sessions_dir(project), exist_ok=True)
    return project


def test_a_new_project_gets_the_next_id_and_its_own_folder():
    green, blue = _project("Green"), _project("Blue")
    assert (green.id, blue.id) == (1, 2)
    assert projects.home(blue) == os.path.join(projects.PROJECTS_DIR, "2")
    assert projects.storage(blue, 1, "h").home == projects.home(blue)
    projects.rename("Blue", "Navy")
    assert projects.find("Navy").id == 2  # its folder stays: nothing of it on disk is moved


def test_a_moved_account_takes_its_restrictions_along(tmp_path):
    green, blue = _project("Green"), _project("Blue")
    write_jsession(Path(projects.sessions_dir(green)), "111", "w1")
    old = os.path.join(projects.sessions_dir(green), "111.jsession")
    restricted_workers.save([old])
    restricted_workers.save_released([old])
    restricted_workers.save_status({old: "12 Nov 2026"})

    new = projects.move_account(old, projects.sessions_dir(blue))

    assert new == os.path.join(projects.sessions_dir(blue), "111.jsession") and os.path.exists(new)
    assert not os.path.exists(old)
    assert restricted_workers.load() == [new] and restricted_workers.load_released() == [new]
    assert restricted_workers.load_status() == {new: "12 Nov 2026"}
    assert projects.account_files(projects.sessions_dir(blue)) == [new]
    assert projects.place(new) == "в проекте «Blue»"


def test_an_account_with_a_scrape_to_continue_is_not_moved():
    green, blue = _project("Green"), _project("Blue")
    write_jsession(Path(projects.sessions_dir(green)), "111", "w1")
    path = os.path.join(projects.sessions_dir(green), "111.jsession")
    json_file.save(scraped_files.SCRAPE_MARKER, {projects.home(green): {"account": path}})
    with pytest.raises(ValueError, match="незавершённый парсинг"):
        projects.move_account(path, projects.sessions_dir(blue))
    assert os.path.exists(path)


def test_an_account_already_there_in_another_file_is_not_moved():
    # a copy by hand: the same account under another name would be skipped by the project's pool
    green = _project("Green")
    os.makedirs(projects.FREE_DIR)
    write_jsession(Path(projects.sessions_dir(green)), "111", "w1")
    write_jsession(Path(projects.FREE_DIR), "111", "w1")
    copy = os.path.join(projects.FREE_DIR, "copy.jsession")
    os.replace(os.path.join(projects.FREE_DIR, "111.jsession"), copy)
    with pytest.raises(ValueError, match="этот аккаунт там уже есть: 111.jsession"):
        projects.move_account(copy, projects.sessions_dir(green))
    assert os.path.exists(copy) and len(projects.account_files(projects.sessions_dir(green))) == 1


def test_free_accounts_are_found_and_moved_into_a_project():
    os.makedirs(projects.FREE_DIR)
    write_jsession(Path(projects.FREE_DIR), "222", "free1")
    path = os.path.join(projects.FREE_DIR, "222.jsession")
    assert projects.account_files(projects.FREE_DIR) == [path]
    assert projects.account_label(path) == "@free1 · +222"
    assert projects.place(path) == f"среди свободных ({projects.FREE_DIR}/)"
    assert projects.taken(path).endswith(
        "возьмите его: 📁 Проекты → проект → 🤖 Аккаунты → ➕ Добавить → 🆓 Из свободных")
    green = _project("Green")
    assert projects.find_account(phone="+222") == path
    moved = projects.move_account(path, projects.sessions_dir(green))
    assert projects.find_account(user_id=222) == moved


def test_a_project_with_workers_is_not_deleted():
    green = _project("Green")
    write_jsession(Path(projects.sessions_dir(green)), "111", "w1")
    with pytest.raises(ValueError, match="аккаунтов: 1"):
        projects.remove("Green")
    projects.move_account(os.path.join(projects.sessions_dir(green), "111.jsession"), projects.FREE_DIR)
    projects.remove("Green")
    assert projects.load() == []


def test_another_project_s_worker_gets_no_code_in_this_one():
    green, blue = _project("Green"), _project("Blue")
    write_jsession(Path(projects.sessions_dir(green)), "111", "w1")
    workers = projects.storage(blue, 1, "h")
    assert "уже воркер в проекте «Green»" in login.refusal("worker", "111", workers, None)
    assert "личным аккаунтом он не станет" in login.refusal(login.PERSONAL, "111", workers, None)
    assert login.already_known(ns(id=111, phone="111"), workers, None)
    assert login.refusal("worker", "333", workers, None) is None


def test_a_tdata_of_another_project_s_worker_is_refused(monkeypatch):
    green, blue = _project("Green"), _project("Blue")
    write_jsession(Path(projects.sessions_dir(green)), "111", "w1")
    monkeypatch.setattr(tdata_import, "TDesktop", lambda path: ns(mainAccount=ns(UserId=111)))
    with pytest.raises(ValueError, match="уже воркер в проекте «Green»"):
        asyncio.run(tdata_import.convert("tdata", None, None, projects.sessions_dir(blue)))
    # in its own project: found offline, left as it is
    assert asyncio.run(tdata_import.convert("tdata", None, None, projects.sessions_dir(green))) == "111"


def test_the_mailing_stats_and_the_ledger_are_the_project_s_own():
    from functions.pmmailing import PmMailingFunc
    from modules import contacts_ledger

    green, blue = _project("Green"), _project("Blue")
    mailing = PmMailingFunc(projects.storage(green, 1, "h"), ns())
    mailing.load_stats()
    mailing.stats = {"5": {"count": 1}}
    mailing.save_stats()
    contacts_ledger.save(projects.home(green), {"5": 77})

    other = PmMailingFunc(projects.storage(blue, 1, "h"), ns())
    other.load_stats()
    assert other.stats == {} and contacts_ledger.load(projects.home(blue)) == {}
    assert other.filter_unsent([{"user_id": 5, "username": None}]) == [{"user_id": 5, "username": None}]


def test_cli_takes_a_free_account_into_the_project(monkeypatch):
    from sessions import cli

    green = _project("Green")
    os.makedirs(projects.FREE_DIR)
    write_jsession(Path(projects.FREE_DIR), "222", "free1")
    write_jsession(Path(projects.FREE_DIR), "223", "free2")
    write_jsession(Path(projects.FREE_DIR), "224", "free3")
    said, answers = [], iter(["4", "1,3"])  # ➕ Добавить → [4] из свободных → the first and the third
    monkeypatch.setattr(cli, "say", said.append)
    monkeypatch.setattr(cli.console, "input", lambda *a: next(answers))
    storage = projects.storage(green, 1, "h")
    asyncio.run(cli.AddAccount(storage, ns()).execute())
    assert said[-1] == "✅ Добавлено в проект: 2. Воркеров: 2."
    assert list(storage.full_sessions) == [os.path.join(projects.sessions_dir(green), f"{phone}.jsession")
                                           for phone in ("222", "224")]
    assert projects.account_files(projects.FREE_DIR) == [os.path.join(projects.FREE_DIR, "223.jsession")]
