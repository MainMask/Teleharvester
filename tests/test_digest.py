"""📋 Итоги дня (bot/services/digest.py): every project's day in one message to the admins, once a day."""
import asyncio
import json
import os
from datetime import datetime, timedelta

from bot.services import digest
from modules import autopilot, batches, costs, outreach

import conftest

NOW = datetime.now().replace(hour=21, minute=45, second=0, microsecond=0)  # today: the marks are


def _at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime(outreach.TIME_FORMAT)


def _log(home, name, entries):
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, name), "a", encoding="utf-8") as fileobj:
        fileobj.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None):
        self.sent.append((chat_id, text))


def test_a_project_s_day_its_sends_answers_payments_autopilot_workers_and_money():
    home = conftest.home()
    _log(home, outreach.SENDS_NAME, [{"run": 1, "worker": "w.jsession", "user": u, "at": _at(2)} for u in (1, 2, 3)]
         + [{"run": 1, "worker": "w.jsession", "user": 4, "at": _at(30)}])  # yesterday's send
    _log(home, outreach.DIALOGS_NAME, [{"worker": "w.jsession", "user": 1, "at": _at(1), "text": "да"},
                                       {"worker": "w.jsession", "user": 2, "at": _at(1), "text": "не интересно"},
                                       {"worker": "w.jsession", "user": 4, "at": _at(1), "text": "а сколько?"}])
    outreach.log_refusal(home, "w.jsession", 2)
    outreach.log_payment(home, "w.jsession", 1, 3000, at=NOW - timedelta(hours=1))
    costs.add(home, 1000, "аккаунты")
    autopilot.turn_on(home, autopilot.MAILING, {"chat": 1, "sources": []})  # ran today, by its own flow
    state = autopilot.load(home)
    state[autopilot.FOLLOWUP] = {"auto_day": (NOW - timedelta(days=1)).date().isoformat()}
    json.dump(state, open(os.path.join(home, autopilot.NAME), "w"))
    directory = os.path.join(home, "sessions")
    os.makedirs(os.path.join(directory, "inactive"))
    json.dump({"account": {"user_id": 9}}, open(os.path.join(directory, "inactive", "9.jsession"), "w"))
    batches.mark_dead(9)

    lines = digest.project_lines(home, directory, NOW)
    text = "\n".join(lines)
    assert "📨 отправлено 3 · 💬 ответили 2 · 🙅 отказов 1 · 💰 оплат 1 на 3000" in text  # the answers of the day
    assert "✈️ Автопилот: дожим ⚠️ сегодня не было · рассылка ✅" in text
    assert "💀 умерли 1 · ⛔ ограничены бессрочно 0" in text
    assert "потрачено 1000 · выручка 3000 · ROI +200%" in text


def test_a_day_with_nothing_is_one_line_and_a_quiet_project_is_left_out():
    assert digest.project_lines(conftest.home(), os.path.join(conftest.home(), "sessions"), NOW) == []
    message, = digest.text_blocks(conftest.Workspaces(), NOW)
    assert f"Итоги дня — {NOW:%d.%m.%Y}" in message and "За день ничего" in message


def test_it_goes_to_every_admin_once_a_day_from_its_time_on(monkeypatch):
    monkeypatch.setattr(digest, "text_blocks", lambda workspaces, now: ["итоги"])
    bot = Bot()
    asyncio.run(digest.run_due(bot, None, [1, 2], NOW.replace(hour=20)))
    assert bot.sent == []  # before its time
    asyncio.run(digest.run_due(bot, None, [1, 2], NOW))
    assert bot.sent == [(1, "итоги"), (2, "итоги")]
    asyncio.run(digest.run_due(bot, None, [1, 2], NOW + timedelta(minutes=30)))  # a restart: not twice
    assert len(bot.sent) == 2
    asyncio.run(digest.run_due(bot, None, [1, 2], NOW + timedelta(days=1)))
    assert len(bot.sent) == 4


def test_a_long_summary_is_split_between_messages(monkeypatch):
    class Many:
        def all(self):
            return [conftest.Workspaces().workspace] * 40

    monkeypatch.setattr(digest, "project_lines", lambda home, directory, now: ["x" * 300])
    messages = digest.text_blocks(Many(), NOW)
    assert len(messages) > 1 and all(len(m) <= digest.MAX_MESSAGE for m in messages)
    assert sum(m.count("x" * 300) for m in messages) == 40


def test_an_autopilot_its_guard_switched_off_today_is_said_with_why():
    home = conftest.home()
    autopilot.turn_on(home, autopilot.MAILING, {"chat": 1, "sources": []})
    autopilot.brake(home, autopilot.MAILING, "попросили не писать 3.0% из 300 последних отправок (порог 2%)")
    text = "\n".join(digest.project_lines(home, os.path.join(home, "sessions"), NOW))
    assert "🛑 Автопилот: рассылка выключен — попросили не писать 3.0%" in text
    assert "🛑" not in "\n".join(digest.project_lines(home, os.path.join(home, "sessions"), NOW + timedelta(days=1)))


def test_a_worker_paused_today_and_the_leads_marked_and_due_are_said():
    from modules import inbox, paused_workers

    home = conftest.home()
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, paused_workers.NAME), "w", encoding="utf-8") as fileobj:
        json.dump({"w.jsession": {"at": _at(1), "why": "отказались 6.0% из 100 последних отправок (порог 5%)"},
                   "old.jsession": {"at": _at(30), "why": "давно"}}, fileobj)
    outreach.log_stage(home, "w.jsession", 1, outreach.INTEREST)
    outreach.log_stage(home, "w.jsession", 2, outreach.LOST, "💸 дорого")
    inbox.remind(home, "w.jsession", 1, 0, now=NOW - timedelta(hours=1))
    text = "\n".join(digest.project_lines(home, os.path.join(home, "sessions"), NOW))
    assert "⏸ На паузе рассылки: w.jsession — отказались 6.0%" in text and "old.jsession" not in text
    assert "🔖 Лиды за день: 💡 Интерес 1 · ❌ Потерян 1" in text
    assert "⏰ Напоминаний о лидах на сегодня: 1" in text


def test_a_summary_no_admin_got_is_sent_again_on_the_next_round(monkeypatch):
    monkeypatch.setattr(digest, "text_blocks", lambda workspaces, now: ["итоги"])

    class Down(Bot):
        async def send_message(self, chat_id, text, parse_mode=None):
            raise ConnectionError("Bot API down")

    asyncio.run(digest.run_due(Down(), None, [1, 2], NOW))
    bot = Bot()
    asyncio.run(digest.run_due(bot, None, [1, 2], NOW + timedelta(minutes=5)))
    assert bot.sent == [(1, "итоги"), (2, "итоги")]
