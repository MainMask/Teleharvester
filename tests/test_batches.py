"""🏷 Партии (modules/batches.py): the workers by the batch they were bought in, and the batch step of 📎 Из файлов."""
import asyncio
import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as ns

from bot.routers.accounts import upload
from bot.states import ImportFiles
from modules import batches, costs, outreach, paused_workers, projects, restricted_workers

from fakes import Callback, Message, State

NOW = datetime(2026, 11, 16, 12, 0, 0)


def _account(directory, phone, user_id, days_ago, dead=False):
    folder = os.path.join(directory, "inactive") if dead else directory
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{phone}.jsession")
    with open(path, "w", encoding="utf-8") as fileobj:
        json.dump({"account": {"user_id": user_id, "phone_number": phone,
                               "added_at": (NOW - timedelta(days=days_ago)).timestamp()}}, fileobj)
    return path


def _ago(days) -> str:
    return (NOW - timedelta(days=days)).strftime(batches.TIME_FORMAT)


def test_a_batch_s_accounts_sends_leads_and_what_they_cost():
    project = projects.add("Green", [])
    home = projects.home(project)
    directory = projects.sessions_dir(project)
    for user_id in (1, 2, 3, 4):
        _account(directory, f"7900{user_id}", user_id, 40, dead=user_id == 4)
    restricted = _account(directory, "79005", 5, 40)
    restricted_workers.save([restricted])
    _account(directory, "79006", 6, 3)  # no batch: the day it was added
    batches.add_batch("Seller", 3000)
    batches.add_batch("Seller", 1000)  # another delivery of it
    for user_id in (1, 2, 3, 4, 5):
        batches.tag(user_id, "Seller")
    data = json.load(open(batches.PATH, encoding="utf-8"))
    data["accounts"]["4"]["died"] = _ago(15)  # dead on its 25th day
    data["accounts"]["5"]["restricted"] = _ago(38)  # restricted on its 2nd
    json.dump(data, open(batches.PATH, "w", encoding="utf-8"))
    sends = [{"run": 1, "worker": "79001.jsession", "user": u, "at": _ago(5)} for u in range(100, 108)]
    replies = [{"worker": "79001.jsession", "user": 100, "at": _ago(4), "text": "да"},
               {"worker": "79001.jsession", "user": 101, "at": _ago(4), "text": "не интересно"}]
    for name, entries in ((outreach.SENDS_NAME, sends), (outreach.DIALOGS_NAME, replies)):
        with open(os.path.join(home, name), "w", encoding="utf-8") as fileobj:
            fileobj.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))
    outreach.log_refusal(home, "79001.jsession", 101)
    with open(os.path.join(home, paused_workers.NAME), "w", encoding="utf-8") as fileobj:
        json.dump({"79001.jsession": {"at": _ago(1), "why": "отказались"}}, fileobj)

    seller, untagged = batches.report(NOW)[::-1]
    assert untagged["name"] == f"{batches.NONE} · {NOW - timedelta(days=3):%d.%m.%Y}" and untagged["count"] == 1
    assert untagged["spans"] == {7: (0, 0), 30: (0, 0)}  # too young for either
    assert (seller["count"], seller["alive"], seller["restricted"], seller["dead"]) == (5, 4, 1, 1)
    assert (seller["sent"], seller["leads"], seller["price"]) == (8, 1, 4000)
    assert (seller["refused"], seller["aged"], seller["paused"]) == (1, 0, 1)  # its sends are 5 days old: too young
    assert seller["spans"] == {7: (4, 5), 30: (3, 5)}  # ⛔ on its 2nd day; 💀 on its 25th

    block = batches.lines([seller])[0]
    assert "🏷 Seller — 5 шт · 💸 4000" in block and "✅ работают 3 · ⛔ 1 · 💀 1" in block
    assert "через 7 дн. работают 4/5 · через 30 дн. работают 3/5" in block
    assert "800 ₽ за аккаунт · CPM 500000 ₽ · CPL 4000 ₽" in block
    assert "🙅 Not interested 12.5% · ⏸ на паузе 1" in block


def test_a_death_before_deaths_were_kept_is_counted_but_left_out_of_the_spans():
    _account(projects.FREE_DIR, "79001", 1, 40, dead=True)
    _account(projects.FREE_DIR, "79002", 2, 40)
    batches.tag(1, "Old")
    batches.tag(2, "Old")
    row, = batches.report(NOW)
    assert (row["dead"], row["spans"][30], row["price"]) == (1, (1, 1), None)
    assert "💸" not in batches.lines([row])[0] and "за аккаунт" not in batches.lines([row])[0]


def test_death_and_restriction_are_kept_the_first_time_only_and_a_new_tag_drops_them():
    batches.mark_dead(7)
    first = json.load(open(batches.PATH, encoding="utf-8"))["accounts"]["7"]["died"]
    batches.mark_dead(7)
    batches.mark_restricted(7)
    batches.mark_dead(None)  # a .session worker: no user id, nothing kept
    entry = json.load(open(batches.PATH, encoding="utf-8"))["accounts"]
    assert entry["7"]["died"] == first and "restricted" in entry["7"] and list(entry) == ["7"]
    batches.tag(7, "Again")
    assert json.load(open(batches.PATH, encoding="utf-8"))["accounts"]["7"] == {"batch": "Again"}


def test_the_files_import_asks_the_batch_first_its_price_an_expense(tmp_path):
    pool = ns(storage=ns(home=str(tmp_path)))
    state = State(state=ImportFiles.batch)
    message = Message("3000 ПродавецX")
    asyncio.run(upload.batch_typed(message, state, pool))
    assert costs.load(str(tmp_path))[0]["amount"] == 3000
    assert costs.load(str(tmp_path))[0]["note"] == "аккаунты: ПродавецX"
    assert json.load(open(batches.PATH, encoding="utf-8"))["batches"]["ПродавецX"]["price"] == 3000
    assert state.state == ImportFiles.files and state.data["batch"] == "ПродавецX"
    assert "🏷 ПродавецX · 💸 3000" in message.texts[-1]

    state, message = State(state=ImportFiles.batch), Message("Только название")
    asyncio.run(upload.batch_typed(message, state, ns(storage=ns(home=str(tmp_path / "other")))))
    assert state.data["batch"] == "Только название" and costs.load(str(tmp_path / "other")) == []
    assert "🏷 Только название · 💸 без цены" in message.texts[-1]

    state, message = State(state=ImportFiles.batch), Message("-5 ошибка")
    asyncio.run(upload.batch_typed(message, state, pool))
    assert state.state == ImportFiles.batch and message.texts[-1] == batches.BAD_PRICE

    state, callback = State(state=ImportFiles.batch), Callback()
    asyncio.run(upload.batch_none(callback, state))
    assert state.state == ImportFiles.files and state.data["batch"] is None
    assert callback.message.answers == [] and callback.message.edits  # the files asked in the question's place


def test_the_batches_screen_lists_each_batch_with_back_to_the_accounts():
    from bot.routers.accounts import base

    _account(projects.FREE_DIR, "79001", 1, 2)
    batches.tag(1, "Seller <1>")
    callback = Callback()
    asyncio.run(base.batch_numbers(callback, ns(project_id=1)))
    (text, markup), = callback.message.shown
    assert "🏷 Seller &lt;1&gt; — 1 шт" in text and "🏷 Партии" in text
    assert [b.text for row in markup.inline_keyboard for b in row] == ["⬅️ 📋 Все аккаунты"]

    callback = Callback()
    os.remove(os.path.join(projects.FREE_DIR, "79001.jsession"))
    asyncio.run(base.batch_numbers(callback, ns(project_id=1)))
    assert "Аккаунтов пока нет." in callback.message.shown[0][0]


def test_a_name_that_starts_with_a_number_is_a_name_not_a_price():
    assert batches.parse("5sim") == ("5sim", None)
    assert batches.parse("1win аккаунты") == ("1win аккаунты", None)
    assert batches.parse("3000 ПродавецX") == ("ПродавецX", 3000.0)
    assert batches.parse("1500,50 5sim") == ("5sim", 1500.5)
    assert batches.parse("-500 X") is None


def test_a_price_is_in_rubles_its_sign_part_of_it_another_currency_refused():
    for text in ("50 ₽\nSeller", "₽50 Seller", "50р Seller", "50 руб. Seller", "50 Р\nSeller"):
        assert batches.parse(text) == ("Seller", 50.0), text
    for text in ("50$\nSeller", "$50 Seller", "50€ Seller", "50 USD\nSeller", "50 долларов Seller", "50 евро"):
        assert batches.parse(text) is None, text
    assert batches.parse("5 рынков") == ("рынков", 5.0)  # «р» of a word is no currency
    assert batches.parse("50 Рога и копыта") == ("Рога и копыта", 50.0)


def test_a_frozen_account_is_counted_apart_from_the_restricted_and_stops_working_on_its_day():
    restricted = _account(projects.FREE_DIR, "79001", 1, 40)
    frozen = _account(projects.FREE_DIR, "79002", 2, 40)
    _account(projects.FREE_DIR, "79003", 3, 40)
    for user_id in (1, 2, 3):
        batches.tag(user_id, "Seller")
    restricted_workers.save([restricted, frozen])
    restricted_workers.save_status({frozen: restricted_workers.FROZEN + "20.12.2026"})
    data = json.load(open(batches.PATH, encoding="utf-8"))
    data["accounts"]["2"]["frozen"] = _ago(38)  # frozen on its 2nd day
    json.dump(data, open(batches.PATH, "w", encoding="utf-8"))

    row, = batches.report(NOW)
    assert (row["alive"], row["restricted"], row["frozen"]) == (3, 1, 1)
    assert row["spans"][30] == (2, 3)  # the frozen one stopped working on its 2nd day
    assert "✅ работают 1 · ⛔ 1 · 🥶 1 · 💀 0" in batches.lines([row])[0]
