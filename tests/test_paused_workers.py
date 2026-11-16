"""⏸ A worker paused by its own numbers (modules/paused_workers.py, outreach.worker_verdicts): the mailing leaves it
out, its card says why and ▶️ takes it back, its numbers counted afresh."""
import asyncio
import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as ns

from functions.pmmailing import PmMailingFunc
from modules import outreach, paused_workers, stop_list

from fakes import collect

NOW = datetime.now()


def _sends(home: str, worker: str, users: range, days_ago: float = 1):
    os.makedirs(home, exist_ok=True)
    at = (NOW - timedelta(days=days_ago)).strftime(outreach.TIME_FORMAT)
    with open(os.path.join(home, outreach.SENDS_NAME), "a", encoding="utf-8") as file:
        for user in users:
            file.write(json.dumps({"run": 1, "worker": worker, "user": user, "username": None, "at": at}) + "\n")


def _home(tmp_path) -> str:
    """bad.jsession: 3 of its 100 people asked to stop since (3% ≥ 2%); good.jsession: none of its 100."""
    home = str(tmp_path / "project")
    _sends(home, "bad.jsession", range(100))
    _sends(home, "good.jsession", range(1000, 1100))
    for user in (1, 2, 3):
        stop_list.add(user, None, stop_list.AUTO)
    return home


def test_a_worker_past_the_autopilot_s_bars_by_its_own_sends_is_found(tmp_path):
    home = _home(tmp_path)
    found = outreach.worker_verdicts(home, {})
    assert list(found) == ["bad.jsession"] and "попросили не писать 3.0% из 100" in found["bad.jsession"]
    # its sends before it was taken back are not its numbers any more: too few since
    assert outreach.worker_verdicts(home, {"bad.jsession": NOW.strftime(outreach.TIME_FORMAT)}) == {}


def test_a_paused_worker_is_paused_once_and_back_with_its_numbers_counted_afresh(tmp_path):
    home = _home(tmp_path)
    assert list(paused_workers.check(home)) == ["bad.jsession"]
    assert paused_workers.check(home) == {}  # paused already: not again
    assert list(paused_workers.paused(home)) == ["bad.jsession"]

    paused_workers.resume(home, "bad.jsession")
    assert paused_workers.paused(home) == {}
    assert paused_workers.check(home) == {}  # its old sends are not counted again


def test_the_mailing_leaves_a_paused_worker_out_and_says_why(tmp_path):
    home = _home(tmp_path)
    bad, good = object(), object()
    paths = {id(bad): f"{home}/sessions/bad.jsession", id(good): f"{home}/sessions/good.jsession"}
    fn = PmMailingFunc(ns(home=home, sessions=[bad, good], get_session_path=lambda s: paths[id(s)]), ns(delay=[0]))
    lines, report = collect()
    asyncio.run(fn.hold_paused(report))
    assert fn.sessions == [good] and fn.on_hold == [bad]  # its own people wait for it
    assert any(line.startswith("⏸ bad.jsession — на паузе рассылки: попросили не писать") for line in lines)
    assert any("Пропущено воркеров на паузе рассылки: 1" in line for line in lines)


def test_the_card_says_the_pause_and_offers_to_take_the_worker_back(tmp_path, monkeypatch):
    from bot.routers.accounts import card

    home = _home(tmp_path)
    paused_workers.check(home)
    account = ns(personal=False, path=f"{home}/sessions/bad.jsession")
    storage = ns(home=home, jsessions_paths={})
    pool = ns(storage=storage, scraped=lambda path: False)
    monkeypatch.setattr(card, "card_lines", lambda storage, account: ["🤖 Воркер"])
    text, markup = card._card(pool, None, account, "0.t")
    assert "⏸ на паузе рассылки" in text and "попросили не писать" in text
    assert [b.text for row in markup.inline_keyboard for b in row] == ["🔑 Код входа", card.RESUME, "⬅️ Назад"]


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text))


def test_every_admin_is_told_of_a_new_pause_once(tmp_path):
    from bot.services import pause_alert

    home = _home(tmp_path)
    workspaces, bot = ns(all=lambda: [ns(project_id=3, pool=ns(storage=ns(home=home)))]), _Bot()
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert bot.sent == []  # none paused yet
    paused_workers.check(home)
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert [chat for chat, _ in bot.sent] == [7, 8]
    assert "• bad.jsession — попросили не писать 3.0%" in bot.sent[0][1] and "▶️" in bot.sent[0][1]
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert len(bot.sent) == 2  # once
    assert paused_workers.paused(home)["bad.jsession"]["told"] is True
