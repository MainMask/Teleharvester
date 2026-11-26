"""⏸ A worker paused by its own numbers (modules/paused_workers.py, outreach.worker_verdicts): the mailing leaves it
out, its card says why and ▶️ takes it back, its numbers counted afresh."""
import asyncio
import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as ns

from functions.pmmailing import PmMailingFunc
from modules import flood_quarantine, json_file, outreach, paused_workers, stop_list
from modules.registry import ACCOUNT_LIST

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


def test_taking_a_worker_back_ramps_it_again(tmp_path, monkeypatch):
    """▶️ Вернуть: the worker writes again, slowly at first (account_limits.restart by its Telegram id)."""
    from bot.callbacks import ChoiceCB
    from bot.routers.accounts import card
    from modules import account_limits

    from fakes import Callback

    home = _home(tmp_path)
    paused_workers.check(home)
    path = f"{home}/sessions/bad.jsession"
    pool = ns(storage=ns(home=home, jsessions_paths={path: ns(account=ns(account=ns(user_id=42)))}))

    async def account_at(state, pool, personal, key):
        return ns(personal=False, path=path)

    monkeypatch.setattr(card, "_account_at", account_at)
    monkeypatch.setattr(card, "_card", lambda pool, personal, account, key: ("card", None))
    asyncio.run(card.account_action(Callback(), ChoiceCB(scope="acc_act", value="resume.0.t"), None, pool, None))

    assert paused_workers.paused(home) == {}
    assert account_limits.restarted_at(42) is not None


class _Bot:
    def __init__(self):
        self.sent, self.markups = [], []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text))
        self.markups.append(kwargs.get("reply_markup"))


def _opens(markup) -> list:
    """The screens a notice's buttons open: (screen, project), each opened as a new message."""
    from bot.callbacks import NavCB

    found = [NavCB.unpack(b.callback_data) for row in markup.inline_keyboard for b in row]
    assert all(cb.fresh for cb in found)  # the notice stays
    return [(cb.screen, cb.project) for cb in found]


def test_every_admin_is_told_of_a_new_pause_once(tmp_path):
    from bot.services import pause_alert

    home = _home(tmp_path)
    workspaces, bot = ns(all=lambda: [ns(project_id=3, pool=ns(storage=ns(home=home, full_sessions={})))]), _Bot()
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert bot.sent == []  # none paused yet
    paused_workers.check(home)
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert [chat for chat, _ in bot.sent] == [7, 8]
    assert "• bad.jsession — попросили не писать 3.0%" in bot.sent[0][1] and "▶️" in bot.sent[0][1]
    assert _opens(bot.markups[0]) == [(ACCOUNT_LIST, 3)]  # where its ▶️ Вернуть is
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert len(bot.sent) == 2  # once
    assert paused_workers.paused(home)["bad.jsession"]["told"] is True



def test_every_admin_is_told_of_a_new_quarantine_once(tmp_path):
    from bot.services import pause_alert

    mine, other = str(tmp_path / "w.jsession"), str(tmp_path / "elsewhere.jsession")
    storage = ns(home=str(tmp_path / "project"), full_sessions={mine: object()})
    workspaces, bot = ns(all=lambda: [ns(project_id=3, pool=ns(storage=storage))]), _Bot()
    for _ in range(flood_quarantine.COUNT):
        flood_quarantine.record(mine)
        flood_quarantine.record(other)  # another project's worker: not this project's message
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert [chat for chat, _ in bot.sent] == [7, 8]
    text = bot.sent[0][1]
    assert text.startswith("🧊") and "• w.jsession — до " in text and "elsewhere" not in text
    assert _opens(bot.markups[0]) == [(ACCOUNT_LIST, 3)]
    asyncio.run(pause_alert.run_due(bot, workspaces, {7, 8}))
    assert len(bot.sent) == 2  # once
    end = flood_quarantine.until(mine)
    for _ in range(flood_quarantine.COUNT):  # its next quarantine, once this one is over: told again
        flood_quarantine.record(mine, now=end + 1)
    assert flood_quarantine.untold(flood_quarantine.active()[mine])


def _stopped(users, at: datetime, reason=stop_list.AUTO):
    """These people put on the stop list at `at` (stop_list.add says now)."""
    stopped = stop_list.load()
    for user in users:
        stopped[str(user)] = {"username": None, "at": at.strftime(outreach.TIME_FORMAT), "reason": reason}
    json_file.save(stop_list.PATH, stopped)


def test_a_worker_is_paused_by_two_people_asking_to_stop_among_its_last_30_sends(tmp_path):
    """outreach.WORKER_STOPS of WORKER_WINDOW: long before GUARD_MIN sends; one person written to twice (a follow-up)
    is one."""
    home = str(tmp_path / "project")
    _sends(home, "w.jsession", range(20))
    _sends(home, "w.jsession", [5])  # its follow-up
    _stopped([5], NOW)
    assert outreach.worker_verdicts(home, {}) == {}
    _stopped([7], NOW)
    assert outreach.worker_verdicts(home, {}) == {
        "w.jsession": "попросили не писать 2 из 21 последних отправок (порог 2)"}
    # one put on it by a list sent to the bot says nothing of the worker
    _stopped([7], NOW, stop_list.LIST)
    assert outreach.worker_verdicts(home, {}) == {}


def test_a_worker_rests_the_day_a_person_it_wrote_to_asks_to_stop(tmp_path):
    """outreach.resting: today's ask only — yesterday's is the pause's to judge; another worker's person is not its."""
    home = str(tmp_path / "project")
    _sends(home, "w.jsession", range(10))
    _sends(home, "other.jsession", range(100, 110))
    _stopped([3], NOW - timedelta(days=1))
    assert outreach.resting(home, "w.jsession", NOW) is None
    _stopped([3], NOW)
    assert "отдыхает до завтра" in outreach.resting(home, "w.jsession", NOW)
    assert outreach.resting(home, "other.jsession", NOW) is None


def test_a_resting_worker_is_out_for_today_and_its_people_wait(tmp_path):
    from modules.account_limits import AccountLimited

    home = str(tmp_path / "project")
    _sends(home, "w.jsession", range(10))
    _stopped([3], NOW)
    worker, other = object(), object()
    paths = {id(worker): f"{home}/sessions/w.jsession", id(other): f"{home}/sessions/other.jsession"}
    fn = PmMailingFunc(ns(home=home, sessions=[worker], get_session_path=lambda s: paths[id(s)]), ns(delay=[0]))
    fn._capped = set()
    asyncio.run(fn.rest_today(other))  # no one of its asked: it writes on
    try:
        asyncio.run(fn.rest_today(worker))
    except AccountLimited as err:
        assert "отдыхает до завтра" in str(err)
    else:
        raise AssertionError("not out")
    assert fn._capped == {id(worker)}  # as for a daily cap: its own people are not handed to the others
