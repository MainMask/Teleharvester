"""💰 Payments from Toolsy synced (bot/services/toolsy_sync.py): the hourly round's messages, the screen's lines."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as ns

import pytest

from bot.services import toolsy_sync
from modules import outreach, toolsy

NOW = datetime.now()


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(toolsy_sync, "_failing", False)
    monkeypatch.setattr(toolsy_sync, "_last", {})
    monkeypatch.setattr(toolsy_sync, "project_label", lambda project: "📁 Проект")


def _change(user, amount, was, username=None, hypothesis=3, variant="B"):
    return {"user": user, "username": username, "amount": amount, "was": was, "hypothesis": hypothesis,
            "variant": variant}


def test_a_payment_new_renewed_and_refunded_each_in_a_line():
    text = toolsy_sync.changes_text([_change(1, 1500, 0, "anna"), _change(2, 2000, 1500, hypothesis=None,
                                                                          variant=None),
                                     _change(3, 0, 990)])
    assert text.splitlines() == ["💰 @anna оплатил 1500 ₽ · гипотеза #3, вариант B",
                                 "💰 🆔 2 доплатил 500 ₽, всего 2000 ₽ · без гипотезы",
                                 "↩️ 🆔 3: оплата 990 ₽ снята — возврат или она больше не этого проекта · гипотеза #3, "
                                 "вариант B"]
    many = toolsy_sync.changes_text([_change(n, 10, 0) for n in range(toolsy_sync.SHOWN_CHANGES + 5)])
    assert many.endswith("…и ещё 5")


def test_the_round_tells_the_changes_and_a_failure_once_then_that_it_works_again(monkeypatch):
    results = {"fail": True}

    async def fetch(key):
        if results["fail"]:
            raise ValueError("Toolsy: Unauthorized")
        return [{"user": 1, "amount": 1500.0, "currency": "RUB", "project": "t1"}]

    async def fetch_projects(key):
        return [{"id": "t1", "name": "Курс", "bot": ""}]

    monkeypatch.setattr(toolsy_sync.toolsy, "fetch", fetch)
    monkeypatch.setattr(toolsy_sync.toolsy, "fetch_projects", fetch_projects)
    monkeypatch.setattr(toolsy_sync.outreach, "claims", lambda home, payments: {1: "2026-11-01 10:00:00"})
    monkeypatch.setattr(toolsy_sync.outreach, "sync_payments", lambda home, payments: (1, [_change(1, 1500, 0)]))
    workspaces, bot = ns(all=lambda: [ns(pool=ns(storage=ns(home="/p")), project_id=7)]), _Bot()

    def round_():
        asyncio.run(toolsy_sync.run_round(bot, workspaces, {9, 5}))

    round_()
    round_()
    failed = ("⚠️ Оплаты из Toolsy не получены: Toolsy: Unauthorized.\n\n<blockquote expandable>Пробую каждый час; "
              "ключ — TOOLSY_API_KEY в .env.</blockquote>")  # what is done about it folded
    assert bot.sent == [(5, failed), (9, failed)]  # once, to every admin
    assert toolsy_sync.last("/p").endswith("не удалась: Toolsy: Unauthorized")
    results["fail"] = False
    round_()
    back, paid = "✅ Оплаты из Toolsy снова подтягиваются.", ("💰 <b>📁 Проект</b>: оплаты Toolsy\n"
                                                         "💰 🆔 1 оплатил 1500 ₽ · гипотеза #3, вариант B")
    assert bot.sent[2:] == [(5, back), (9, back), (5, paid), (9, paid)]
    assert toolsy_sync.last("/p").startswith("сверено в ")


def test_an_unreadable_project_is_left_out_and_said(monkeypatch):
    def sync_payments(home, payments):
        raise ValueError("bad json")

    monkeypatch.setattr(toolsy_sync.outreach, "claims", lambda home, payments: {})
    monkeypatch.setattr(toolsy_sync.outreach, "sync_payments", sync_payments)
    assert toolsy_sync._sync_all(["/p"], [], [{"id": "t1"}]) == {}
    assert "не читается (bad json)" in toolsy_sync.last("/p") and toolsy_sync.last("/other") == ""


def _toolsy(user, amount, hours_ago, project):
    return {"user": user, "amount": amount, "currency": "RUB", "project": project,
            "at": (NOW - timedelta(hours=hours_ago)).astimezone(timezone.utc)}


def _mailed(path, *sends):
    """A project's folder whose mailing wrote to (user, hours ago) each."""
    path.mkdir()
    outreach.add_run(str(path), None, "список", "Привет!", 0, 10)
    (path / outreach.SENDS_NAME).write_text("".join(
        json.dumps({"run": 1, "worker": "w1.jsession", "user": user, "username": None,
                    "at": (NOW - timedelta(hours=hours_ago)).strftime(outreach.TIME_FORMAT)}) + "\n"
        for user, hours_ago in sends))
    return str(path)


def test_each_project_takes_its_toolsy_projects_payments_and_a_person_two_would_take_goes_to_the_later_send(tmp_path):
    reels, ads, idle = (_mailed(tmp_path / "reels", (1, 100), (2, 100)), _mailed(tmp_path / "ads", (1, 50), (3, 100)),
                        _mailed(tmp_path / "idle", (3, 100)))
    toolsy.toggle(reels, "t1")
    toolsy.toggle(ads, "t1")
    toolsy.toggle(ads, "t2")  # idle: none chosen of two
    payments = [_toolsy(1, 1000, 40, "t1"), _toolsy(2, 500, 40, "t1"), _toolsy(3, 700, 40, "t2"),
                _toolsy(2, 300, 40, "t3")]  # t3: no one's
    results = toolsy_sync._sync_all([reels, ads, idle], payments, [{"id": "t1"}, {"id": "t2"}, {"id": "t3"}])
    assert sorted((c["user"], c["amount"]) for c in results[reels][2]) == [(2, 500)]  # 1's: to ads, written later
    assert sorted((c["user"], c["amount"]) for c in results[ads][2]) == [(1, 1000), (3, 700)]
    assert len(results[reels][0]) == 2 and idle not in results and "выберите" in toolsy_sync.last(idle)


def test_the_projects_screen_marks_the_chosen_and_says_what_none_chosen_means():
    from bot.routers import results

    seen = [{"id": "t1", "name": "Курс", "bot": "pay_bot"}, {"id": "t2", "name": "", "bot": ""}]
    text, markup = results._projects_view(seen, ["t2"], 4)
    assert [b.text for row in markup.inline_keyboard for b in row] == ["⬜ Курс (@pay_bot)", "✅ t2", "⬅️ Назад"]
    assert "Ничего не отмечено" not in text
    assert "не сверяются" in results._projects_view(seen, [], 4)[0]
    assert "берётся единственный" in results._projects_view(seen[:1], [], 4)[0]
