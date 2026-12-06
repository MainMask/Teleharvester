"""✈️ Автопилот: a project's mailing and follow-up run by themselves once a day (modules/autopilot.py,
bot/services/autopilot_daily.py), switched on at the end of their flows and off on its screen
(bot/routers/autopilot.py)."""
import asyncio
import datetime
import json
import os
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import AutopilotCB, NavCB
from bot.routers import autopilot as screen
from bot.routers import mailing
from bot.services import autopilot_daily as daily
from modules import autopilot, outreach, project_base, stop_list
from modules.registry import MAILING

from fakes import Callback, State, button_texts, go

NOON = datetime.datetime(2026, 11, 16, 12, 0)
TODAY = NOON.date().isoformat()
# no cap: a run may start until LAST_HOUR (daily.last_start)
SETTINGS = ns(per_account_daily=[0], followup_per_account_daily=[0], pm_gap=[0])


@pytest.fixture(autouse=True)
def _at_ten(monkeypatch):
    """Every run's time today: 10:00 — due at NOON."""
    monkeypatch.setattr(daily, "_planned", {})
    monkeypatch.setattr(daily.random, "randint", lambda low, high: low)  # FIRST_HOUR, minute 0


class _Bot:
    def __init__(self):
        self.sent, self.markups = [], []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text))
        self.markups.append(kwargs.get("reply_markup"))


def _workspace(tmp_path, active=False, workers=1):
    return ns(project_id=3, pool=ns(storage=ns(home=str(tmp_path), full_sessions={}), count=lambda: workers),
              manager=ns(active=active), functions={"PmMailingFunc": lambda: "mailer", "FollowupFunc": lambda: "fu"})


def _mailing(home, **kw):
    autopilot.turn_on(home, autopilot.MAILING, {"chat": 7, "sources": [{"chat": 7, "ids": [1]}], "hypothesis": 2,
                                                "path": project_base.WHOLE, "per_day": 40, **kw})
    autopilot.mark_day(home, autopilot.MAILING, "2026-11-15")  # yesterday's


def _followup(home):
    autopilot.turn_on(home, autopilot.FOLLOWUP, {"chat": 7, "sources": [{"chat": 7, "ids": [2]}], "hypothesis": None,
                                                 "days": 3.0, "who": "all"})
    autopilot.mark_day(home, autopilot.FOLLOWUP, "2026-11-15")


def _round(workspace, now=NOON, bot=None, admins=(), settings=SETTINGS):
    bot = bot or _Bot()
    asyncio.run(daily.run_due(bot, ns(all=lambda: [workspace], settings=settings), now, admins))
    return bot


def _content():
    return ns(cleanup=lambda: None)


@pytest.fixture
def mailing_run(monkeypatch):
    """The mailing's day with its people found and its message forwarded: what it launched, if it did."""
    launched = []

    async def pick(data, instance, pool, say):
        return ["@a", "@b"], None

    async def refetch(bot, chat, source):
        return ["msg"], _content()

    async def launch(bot, chat, pool, manager, instance, bot_function, data, recipients, content, content_b=None,
                     source_b=None, started=None, admins=()):
        launched.append((chat, data, recipients, content_b))
        return True

    monkeypatch.setattr(daily.screens, "project_name", lambda project: "Green")
    monkeypatch.setattr(daily.mailing, "pick_recipients", pick)
    monkeypatch.setattr(daily, "refetch", refetch)
    monkeypatch.setattr(daily.mailing, "launch", launch)
    return launched


def test_the_mailing_goes_on_once_a_day_at_its_time(tmp_path, mailing_run):
    home = str(tmp_path)
    _mailing(home)
    workspace = _workspace(tmp_path)

    _round(workspace, NOON.replace(hour=9))  # before its time
    assert mailing_run == []

    bot = _round(workspace)
    (chat, data, recipients, content_b), = mailing_run
    # the base's next people (the mailed skipped), its daily number, under its hypothesis, in this project
    assert chat == 7 and recipients == ["@a", "@b"] and content_b is None
    # no run under it yet: its pilot (outreach.pilot), as a flow's first run
    assert data == {"path": project_base.WHOLE, "project": "Green", "skip": True, "limit": 40, "hypothesis": 2,
                    "pilot": True}
    assert autopilot.load(home)[autopilot.MAILING]["auto_day"] == TODAY
    assert "рассылка дня" in bot.sent[0][1]

    _round(workspace)  # not twice a day
    assert len(mailing_run) == 1


def test_not_at_night_nor_while_the_slot_is_busy_or_with_no_worker(tmp_path, mailing_run):
    home = str(tmp_path)
    _mailing(home)
    _round(_workspace(tmp_path), NOON.replace(hour=21))
    _round(_workspace(tmp_path, active=True))
    _round(_workspace(tmp_path, workers=0))
    assert mailing_run == [] and autopilot.load(home)[autopilot.MAILING]["auto_day"] != TODAY  # tried again later


def test_the_last_start_leaves_a_run_s_pms_time_to_be_over_by_evening():
    settings = ns(per_account_daily=[15], followup_per_account_daily=[5], pm_gap=[600, 1200])  # 15 min apart on average
    assert daily.last_start(settings, autopilot.MAILING) == 17  # 15 PMs: 3.75 h
    assert daily.last_start(settings, autopilot.FOLLOWUP) == 19  # 5: 1.25 h
    settings.followup_per_account_daily = [0]  # the follow-up within the mailing's cap alone
    assert daily.last_start(settings, autopilot.FOLLOWUP) == 17
    settings.per_account_daily = [0]  # no cap: no telling how long
    assert daily.last_start(settings, autopilot.MAILING) == daily.LAST_HOUR
    settings.per_account_daily, settings.pm_gap = [100], [3600]
    assert daily.last_start(settings, autopilot.MAILING) == daily.FIRST_HOUR + 1  # its first hour at least


def test_a_run_past_its_last_start_waits_for_tomorrow(tmp_path, mailing_run):
    home = str(tmp_path)
    _mailing(home)
    settings = ns(per_account_daily=[15], followup_per_account_daily=[5], pm_gap=[600, 1200])
    _round(_workspace(tmp_path), NOON.replace(hour=17), settings=settings)  # its slot was busy till now
    assert mailing_run == [] and autopilot.load(home)[autopilot.MAILING]["auto_day"] != TODAY
    _round(_workspace(tmp_path), NOON.replace(hour=16, minute=59), settings=settings)
    assert len(mailing_run) == 1


def test_an_a_b_run_goes_on_with_both_its_texts(tmp_path, mailing_run):
    _mailing(str(tmp_path), sources=[{"chat": 7, "ids": [1]}, {"chat": 7, "ids": [2]}])
    _round(_workspace(tmp_path))
    assert mailing_run[0][3] is not None


def test_no_one_left_switches_the_mailing_off_and_says_so(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    _mailing(home)

    async def nobody(data, instance, pool, say):
        return [], "Некому писать: все уже получали рассылку или недоступны."

    monkeypatch.setattr(daily.mailing, "pick_recipients", nobody)
    bot = _round(_workspace(tmp_path))
    assert autopilot.MAILING not in autopilot.load(home) and "🏁 Автопилот рассылки выключен" in bot.sent[-1][1]


def test_an_unread_base_is_tried_again_tomorrow(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    _mailing(home)

    async def unread(data, instance, pool, say):
        return [], "⚠️ База не прочитана: oops"

    monkeypatch.setattr(daily.mailing, "pick_recipients", unread)
    _round(_workspace(tmp_path))
    assert autopilot.load(home)[autopilot.MAILING]["auto_day"] == TODAY


def test_its_message_gone_switches_it_off(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    _mailing(home)

    async def gone(bot, chat, source):
        return None, None

    monkeypatch.setattr(daily, "refetch", gone)
    bot = _round(_workspace(tmp_path))
    assert mailing_run == [] and autopilot.load(home) == {} and daily.GONE in bot.sent[-1][1]


def test_a_message_forwarded_but_not_captured_is_not_forwarded_again_every_round(tmp_path, mailing_run, monkeypatch):
    """Forwarded, its media not taken (build_content said why in the chat): tomorrow again — not a copy in the chat
    every round till the evening."""
    home = str(tmp_path)
    _mailing(home)
    forwarded = []

    async def not_captured(bot, chat, source):
        forwarded.append(source)
        return ["msg"], None

    monkeypatch.setattr(daily, "refetch", not_captured)
    _round(_workspace(tmp_path))
    _round(_workspace(tmp_path), NOON.replace(minute=5))
    assert len(forwarded) == 1 and mailing_run == []
    assert autopilot.load(home)[autopilot.MAILING]["auto_day"] == TODAY  # on still


def test_a_telegram_hiccup_while_forwarding_is_no_message_gone(tmp_path, mailing_run, monkeypatch):
    """Only a message Telegram can't find (or a chat the bot can't write to) is gone: a network error, a flood wait or
    Telegram's 5xx while forwarding leaves the autopilot on, tried again tomorrow."""
    from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError

    from bot.routers import _common

    home = str(tmp_path)
    _mailing(home)
    monkeypatch.setattr(daily, "refetch", _common.refetch)
    bot = _Bot()

    async def hiccup(chat, from_chat, message_id):
        raise TelegramNetworkError(method=None, message="Connection reset")

    bot.forward_message = hiccup
    _round(_workspace(tmp_path), bot=bot)
    assert mailing_run == [] and autopilot.load(home)[autopilot.MAILING]["auto_day"] == TODAY
    assert not any(daily.GONE in text for _, text in bot.sent)

    async def gone(chat, from_chat, message_id):
        raise TelegramBadRequest(method=None, message="message to forward not found")

    _mailing(home)
    bot.forward_message = gone
    _round(_workspace(tmp_path), bot=bot)
    assert autopilot.load(home) == {} and daily.GONE in bot.sent[-1][1]


def test_no_daily_number_and_no_worker_cap_is_never_the_whole_base_in_a_day(tmp_path, mailing_run):
    """«♾ Все» was allowed with a worker's daily cap; that cap set to 0 since: no run, said, tried again tomorrow."""
    home = str(tmp_path)
    _mailing(home, per_day=None)
    workspace = _workspace(tmp_path)
    workspace.functions["PmMailingFunc"] = lambda: ns(settings=ns(per_account_daily=[0]))
    bot = _round(workspace)
    assert mailing_run == [] and daily.NO_CAP in bot.sent[-1][1]
    assert autopilot.load(home)[autopilot.MAILING]["auto_day"] == TODAY  # on still: tomorrow again

    _mailing(home, per_day=None)  # with a cap per worker: it runs
    workspace.functions["PmMailingFunc"] = lambda: ns(settings=ns(per_account_daily=[30]))
    _round(workspace)
    assert len(mailing_run) == 1


def test_the_follow_up_first_then_the_mailing_on_a_later_round(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    _mailing(home)
    _followup(home)
    followed = []

    async def launch(bot, chat, pool, manager, functions, data, people, assigned, content, started=None, admins=()):
        followed.append((data, people, assigned))
        return True

    monkeypatch.setattr(daily.followup, "due", lambda home, workers, days, who: ([{"user_id": 5}], {"5": 101}))
    monkeypatch.setattr(daily.followup, "launch", launch)
    workspace = _workspace(tmp_path)
    _round(workspace)
    assert followed == [({"days": 3.0, "who": "all", "hypothesis": None}, [{"user_id": 5}], {"5": 101})]
    assert mailing_run == []  # one job a round: the slot is the follow-up's
    _round(workspace)
    assert len(mailing_run) == 1 and len(followed) == 1


def test_a_follow_up_day_with_no_one_due_is_quiet(tmp_path, monkeypatch):
    home = str(tmp_path)
    _followup(home)
    monkeypatch.setattr(daily.followup, "due", lambda home, workers, days, who: ([], {}))
    bot = _round(_workspace(tmp_path))
    assert bot.sent == [] and autopilot.load(home)[autopilot.FOLLOWUP]["auto_day"] == TODAY


def test_a_run_that_fails_is_not_tried_again_every_round(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    _mailing(home)

    async def broken(*args):
        raise RuntimeError("oops")

    monkeypatch.setattr(daily.mailing, "pick_recipients", broken)
    _round(_workspace(tmp_path))
    assert autopilot.load(home)[autopilot.MAILING]["auto_day"] == TODAY


# --- switched on at the end of the mailing's flow ---------------------------------------------------------------

def test_the_mailing_s_every_day_keeps_its_base_number_message_and_hypothesis(tmp_path, monkeypatch):
    from fakes import Message

    home = str(tmp_path)

    class _Inst(mailing.PmMailingFunc):
        settings = ns(cross_project_days=0, inactive_days=0)

        def __init__(self):
            pass

        def load_stats(self):
            self.stats = {}

        def load_recipients(self, path):
            return ["@a", "@b"]

        async def run(self, recipients, content, reporter, run_id=None, content_b=None):
            pass

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, bot, chat_id, pool, instance, bot_function, job, header, **kw):
            await job(instance, lambda text: asyncio.sleep(0))
            return True

    async def content(message, album):
        return ns(text="Привет", media=[], entities=[], cleanup=lambda: None)

    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Inst(), ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", content)
    state = State({"path": "bases/x.parquet", "skip": True, "limit": 25, "hypothesis": None,
                   "hypothesis_text": "Короче — лучше", "daily": True})
    message = Message("{Привет|Здравствуйте}", chat_id=7)
    asyncio.run(mailing.mail_run(message, state, None, ns(storage=ns(home=home)), {}, _Manager(), ns(delay=[0])))
    go(7)  # ▶️ Запустить under its summary
    entry = autopilot.load(home)[autopilot.MAILING]
    assert (entry["chat"], entry["path"], entry["per_day"], entry["hypothesis"]) == (7, "bases/x.parquet", 25, 1)
    assert entry["sources"] == [{"chat": 7, "ids": [message.message_id]}] and entry["auto_day"] == \
        datetime.date.today().isoformat()


# --- ✈️ Автопилот's screen --------------------------------------------------------------------------------------

def test_the_screen_shows_each_and_switches_it_off(tmp_path, monkeypatch):
    home = str(tmp_path)
    _mailing(home)
    monkeypatch.setattr(screen.screens, "project_name", lambda project: "Green")
    pool = ns(storage=ns(home=home))
    text, markup = screen._view(pool, 3)
    assert "📚 Вся база · в день: 40" in text and "🔁 Дожим</b> — автопилот ⭕ выключен" in text
    assert button_texts(markup)[0] == "⏸ Выключить: 📨 Рассылка в ЛС"

    ask = Callback()  # asked first: it is turned on again only by a whole run
    asyncio.run(screen.autopilot_off(ask, AutopilotCB(project=3, kind=autopilot.MAILING), pool, ns(project_id=3)))
    text, markup = ask.message.edits[-1]
    assert text.startswith("<b>⏸ Выключить</b> автопилот «📨 Рассылка в ЛС»?")
    assert autopilot.MAILING in autopilot.load(home)  # nothing off yet
    assert button_texts(markup) == ["⏸ Да, выключить", "✖️ Отмена"]

    callback = Callback()
    asyncio.run(screen.autopilot_off(callback, AutopilotCB(project=3, kind=autopilot.MAILING, ok=True), pool,
                                     ns(project_id=3)))
    assert autopilot.load(home) == {} and "⏹ Выключить" not in " ".join(button_texts(callback.message.shown[-1][1]))


# --- a hypothesis closed: its autopilot goes off ---------------------------------------------------------------

def test_closing_a_hypothesis_switches_off_its_autopilot_and_says_so(tmp_path):
    from bot.routers import hypotheses
    from bot.states import Hypotheses
    from fakes import Message
    from modules import outreach

    home = str(tmp_path)
    outreach.add_hypothesis(home, "Короткий оффер")
    outreach.add_hypothesis(home, "Другая")
    _mailing(home, hypothesis=1)
    autopilot.turn_on(home, autopilot.FOLLOWUP, {"chat": 7, "sources": [], "hypothesis": 2, "days": 3.0, "who": "all"})
    pool, workspace = ns(storage=ns(home=home, usernames={})), ns(project_id=3)
    state = State({"hypothesis": 1, "verdict": "yes"}, Hypotheses.insight)
    message = Message("работает")
    asyncio.run(hypotheses.close_with_insight(message, state, pool, workspace))
    assert list(autopilot.load(home)) == [autopilot.FOLLOWUP]  # another hypothesis's goes on
    assert "✈️ Автопилот выключен: 📨 Рассылка в ЛС." in message.shown[0][0]
    assert autopilot.turn_off_hypothesis(home, 5) == []


def _sends(home, users, hypothesis=2, kind=None, at="2026-11-10 12:00:00", msg=True):
    """`users` mailed under a run of `hypothesis` (`kind`: outreach.FOLLOWUP for a follow-up's) at `at`."""
    run = outreach.add_run(home, hypothesis, "seg", "text", 0, len(users), kind=kind)
    with open(os.path.join(home, outreach.SENDS_NAME), "a", encoding="utf-8") as fileobj:
        for user in users:
            entry = {"run": run, "worker": "w", "user": user, "username": None, "at": at}
            if msg:
                entry["msg"] = 10
            fileobj.write(json.dumps(entry) + "\n")


def _since(home, kind=autopilot.MAILING, since="2026-11-01 00:00"):
    state = autopilot.load(home)
    state[kind]["since"] = since
    with open(os.path.join(home, autopilot.NAME), "w", encoding="utf-8") as fileobj:
        json.dump(state, fileobj)


def _read_all(home, users):
    with open(os.path.join(home, outreach.READS_NAME), "a", encoding="utf-8") as fileobj:
        for user in users:
            fileobj.write(json.dumps({"worker": "w", "user": user, "max_id": 10, "at": "2026-11-10 13:00:00"}) + "\n")


def test_the_guard_waits_for_enough_sends_then_names_what_is_too_many(tmp_path):
    home = str(tmp_path)
    _sends(home, range(99))
    _read_all(home, range(99))
    for user in range(3):
        stop_list.add(user, None, stop_list.AUTO)
    assert outreach.guard(home, False, 2, "2026-11-01", NOON) is None  # 99 sends: too few to tell
    _sends(home, [99])
    _read_all(home, [99])
    assert outreach.guard(home, False, 2, "2026-11-01", NOON) == \
        "попросили не писать 3.0% из 100 последних отправок (порог 2%)"
    assert outreach.guard(home, False, 1, "2026-11-01", NOON) is None  # another hypothesis's
    assert outreach.guard(home, True, 2, "2026-11-01", NOON) is None  # the follow-up's
    assert outreach.guard(home, False, 2, "2026-11-11", NOON) is None  # before the autopilot was on


def test_the_guard_counts_refusals_with_the_stop_list_and_the_unread(tmp_path):
    home = str(tmp_path)
    _sends(home, range(100))
    _read_all(home, range(50, 100))
    with open(os.path.join(home, outreach.DIALOGS_NAME), "a", encoding="utf-8") as fileobj:
        for user in range(50, 55):
            fileobj.write(json.dumps({"worker": "w", "user": user, "at": "2026-11-10 14:00:00", "text": "нет"}) + "\n")
            outreach.log_refusal(home, "w", user)
    assert outreach.guard(home, False, 2, "2026-11-01", NOON).startswith("отказались или попросили не писать 5.0%")
    # no refusals, half of them never read in a week
    home = str(tmp_path / "unread")
    _sends(home, range(100))
    _read_all(home, range(50))
    assert outreach.guard(home, False, 2, "2026-11-01", NOON.replace(day=20)).startswith("не прочитали за 7 дн.")
    assert outreach.guard(home, False, 2, "2026-11-01", NOON.replace(day=11)) is None  # under 7 days: not unread yet


def test_a_guard_s_reason_switches_the_autopilot_off_and_says_why(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    _mailing(home)
    _since(home)
    pilot = range(1000, 1000 + outreach.PILOT_MIN)  # its pilot, passed before it was switched on: the guard's turn
    _sends(home, pilot, at="2026-10-20 12:00:00")
    _read_all(home, pilot)
    _sends(home, range(100))
    _read_all(home, range(100))
    for user in range(2):
        stop_list.add(user, None, stop_list.MANUAL)
    monkeypatch.setattr(daily.screens, "project_label", lambda project: "📁 Green")
    bot = _round(_workspace(tmp_path), admins={7, 8})  # 7: the autopilot's chat
    assert mailing_run == [] and autopilot.MAILING not in autopilot.load(home)
    assert autopilot.stopped_on(home, datetime.date.today().isoformat())[autopilot.MAILING].startswith(
        "попросили не писать 2.0%")  # for the evening's summary
    (chat, text), (other, told) = bot.sent
    # the project named in its chat too: one chat may run several
    assert chat == 7 and text.startswith("🛑 <b>📁 Green</b>: автопилот «📨 Рассылка в ЛС» выключен — "
                                         "попросили не писать 2.0%")
    assert other == 8 and told == text  # the other admin, once
    for markup in bot.markups:  # both: where it is switched on again
        [[button]] = markup.inline_keyboard
        assert NavCB.unpack(button.callback_data) == NavCB(screen=MAILING, project=3, fresh=True)


def test_an_a_b_run_with_a_winner_goes_on_with_it_alone(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    a, b = {"chat": 7, "ids": [1]}, {"chat": 7, "ids": [2]}
    _mailing(home, sources=[a, b])
    # the autopilot's earlier runs kept no A's place: its test is found by B's
    monkeypatch.setattr(daily.outreach, "stats", lambda home: {2: {"ab": [{"source": [None, b], "A": {}, "B": {}}]}})
    monkeypatch.setattr(daily.outreach, "winner", lambda test: "B")
    bot = _round(_workspace(tmp_path))
    assert autopilot.load(home)[autopilot.MAILING]["sources"] == [b]
    (_, data, _, content_b), = mailing_run
    assert content_b is None and "a_source" not in data
    assert any("Вариант B победил" in text for _, text in bot.sent)


def test_an_a_b_run_keeps_where_its_a_was_sent(tmp_path, mailing_run):
    a, b = {"chat": 7, "ids": [1]}, {"chat": 7, "ids": [2]}
    _mailing(str(tmp_path), sources=[a, b])
    _round(_workspace(tmp_path))
    assert mailing_run[0][1]["a_source"] == a


def _hour_sends(home, hour, users, answered):
    """`users` mailed at `hour` on 2026-11-10, the first `answered` of them answering within the hour."""
    _sends(home, users, at=f"2026-11-10 {hour:02d}:00:00")
    with open(os.path.join(home, outreach.DIALOGS_NAME), "a", encoding="utf-8") as fileobj:
        for user in list(users)[:answered]:
            fileobj.write(json.dumps({"worker": "w", "user": user, "at": f"2026-11-10 {hour:02d}:30:00",
                                      "text": "а сколько?"}) + "\n")


def test_hour_scores_are_the_hours_answer_rates_smoothed_like_the_sources(tmp_path):
    home = str(tmp_path)
    _hour_sends(home, 10, range(100), 0)
    _hour_sends(home, 14, range(100, 200), 20)
    scores, p0, by = outreach.hour_scores(home, NOON)
    assert by == outreach.LEADS and p0 == 0.1
    assert scores[10] == (pytest.approx(5 / 150), 100) and scores[14] == (pytest.approx(25 / 150), 100)


def test_the_hour_is_picked_by_the_answers_once_an_hour_has_enough_sends(tmp_path, monkeypatch):
    home = str(tmp_path)
    assert daily._weights(home, NOON) is None  # no sends: every hour alike
    _hour_sends(home, 10, range(outreach.TOP_MIN_SENDS - 1), 1)
    assert daily._weights(home, NOON) is None  # too few to tell
    _hour_sends(home, 14, range(100, 200), 20)
    weights = daily._weights(home, NOON)
    hours = list(range(daily.FIRST_HOUR, daily.LAST_HOUR))
    assert len(weights) == len(hours) and weights[hours.index(14)] == max(weights)
    assert min(weights) > 0  # an hour of no sends still has its chance

    picked = []
    monkeypatch.setattr(daily.random, "choices", lambda population, weights: picked.append(weights) or [14])
    assert daily.planned(3, autopilot.MAILING, NOON) is None  # not picked yet today
    time = asyncio.run(daily._plan(3, autopilot.MAILING, home, NOON))
    assert time.hour == 14 and picked == [weights]
    assert daily.planned(3, autopilot.MAILING, NOON) == time  # once a day

    monkeypatch.setattr(daily.random, "choices", lambda population, weights: picked.append((population, weights))
                        or [population[-1]])
    time = asyncio.run(daily._plan(3, autopilot.FOLLOWUP, home, NOON, last=17))
    assert time.hour == 16 and picked[-1] == (range(daily.FIRST_HOUR, 17), weights[:7])  # before its last start


# --- a hypothesis's pilot (outreach.pilot) ---

def _started(home, at: datetime.datetime):
    """Every run's start moved to `at`."""
    state = outreach.load(home)
    for run in state["runs"]:
        run["started"] = at.strftime(outreach.TIME_FORMAT)
    with open(os.path.join(home, outreach.STATE_NAME), "w", encoding="utf-8") as fileobj:
        json.dump(state, fileobj)


def test_a_hypothesis_s_first_mailing_is_its_pilot_then_waits_then_is_judged(tmp_path):
    home = str(tmp_path)
    assert outreach.pilot(home, 2) == (True, None, None)
    assert outreach.pilot(home, None) == (False, None, None)  # under none: no pilot
    _sends(home, range(100), kind=outreach.FOLLOWUP)  # a follow-up is no mailing
    assert outreach.pilot(home, 2) == (True, None, None)
    _sends(home, range(100, 200))
    _read_all(home, range(100, 200))
    _started(home, NOON)
    first, wait, why = outreach.pilot(home, 2, NOON + datetime.timedelta(hours=1))
    assert not first and why is None and wait == datetime.timedelta(hours=23)
    later = NOON + datetime.timedelta(hours=25)
    assert outreach.pilot(home, 2, later) == (False, None, None)  # no one asked to stop
    for user in (100, 101):
        stop_list.add(user, None, stop_list.AUTO)
    assert outreach.pilot(home, 2, later) == (
        False, None, "пробная рассылка: попросили не писать 2.0% из 100 последних отправок (порог 2%)")
    assert outreach.pilot(home, 1, later) == (True, None, None)  # another hypothesis's
    _sends(home, [])  # its second run: past its pilot, the guard's turn
    assert outreach.pilot(home, 2, later) == (False, None, None)


def _started_each(home, *starts: datetime.datetime):
    """The runs' starts, in their order."""
    state = outreach.load(home)
    for run, at in zip(state["runs"], starts, strict=True):
        run["started"] = at.strftime(outreach.TIME_FORMAT)
    with open(os.path.join(home, outreach.STATE_NAME), "w", encoding="utf-8") as fileobj:
        json.dump(state, fileobj)


def test_a_pilot_too_small_to_judge_goes_on_in_the_next_run_and_is_judged_with_it(tmp_path):
    """A day's run of few workers (15 a day each) sends fewer than PILOT_MIN: the next run is the pilot still."""
    home = str(tmp_path)
    _sends(home, range(45))
    _read_all(home, range(45))
    stop_list.add(0, None, stop_list.AUTO)
    _started(home, NOON)
    day = datetime.timedelta(hours=25)
    first, wait, why = outreach.pilot(home, 2, NOON + datetime.timedelta(hours=1))
    assert not first and why is None and wait == datetime.timedelta(hours=23)  # it waits all the same
    assert outreach.pilot(home, 2, NOON + day) == (True, None, None)  # too few to judge: the next is the pilot
    _sends(home, range(45, 90))
    _read_all(home, range(45, 90))
    _started_each(home, NOON, NOON + day)
    first, wait, why = outreach.pilot(home, 2, NOON + day + datetime.timedelta(hours=1))
    assert not first and why is None and wait == datetime.timedelta(hours=23)  # from the last run's start
    later = NOON + day * 2
    assert outreach.pilot(home, 2, later) == (False, None, None)  # 1 of 90 asked to stop: under the 2% bar
    stop_list.add(1, None, stop_list.AUTO)
    assert outreach.pilot(home, 2, later) == (
        False, None, "пробная рассылка: попросили не писать 2.2% из 90 последних отправок (порог 2%)")
    _sends(home, [])  # a run past its pilot: the guard's
    assert outreach.pilot(home, 2, later) == (False, None, None)


def test_a_small_pilot_stopped_by_restrictions_fails_and_a_run_after_it_is_past_it(tmp_path):
    home = str(tmp_path)
    _sends(home, range(10))
    _started(home, NOON)
    later = NOON + datetime.timedelta(hours=25)
    outreach.mark_stopped(home, 1, "2 воркеров получили ограничение Telegram")
    assert outreach.pilot(home, 2, later) == (False, None, "пробная рассылка: 2 воркеров получили ограничение Telegram")
    _sends(home, range(10, 20))  # a mailing under it all the same (🧪, warned)
    assert outreach.pilot(home, 2, later) == (False, None, None)


def test_workers_restricted_over_the_runs_of_a_small_pilot_fail_it(tmp_path):
    home = str(tmp_path)
    _sends(home, range(20))
    _sends(home, range(20, 40))
    _started(home, NOON)
    later = NOON + datetime.timedelta(hours=25)
    outreach.log_block(home, 1, "w")
    assert outreach.pilot(home, 2, later) == (True, None, None)
    outreach.log_block(home, 2, "w2")
    assert outreach.pilot(home, 2, later) == (False, None, "пробная рассылка: 2 воркеров получили ограничение Telegram")


def test_a_pilot_stopped_by_hand_before_it_could_be_judged_leaves_the_next_one_the_pilot(tmp_path):
    home = str(tmp_path)
    _sends(home, range(10))
    outreach.mark_cancelled(home, 1)
    _started(home, NOON)
    later = NOON + datetime.timedelta(hours=25)
    assert outreach.pilot(home, 2, later) == (True, None, None)
    _sends(home, range(10, 10 + outreach.PILOT_MIN))  # the pilot again, ⏹ only after PILOT_MIN: judged
    outreach.mark_cancelled(home, 2)
    _read_all(home, range(10, 10 + outreach.PILOT_MIN))
    _started(home, NOON)
    assert outreach.pilot(home, 2, later) == (False, None, None)

def test_restrictions_scattered_over_runs_brake_the_guard_though_none_stopped(tmp_path):
    """outreach.guard: BLOCKS_MAX of the workers' restrictions per send in its window — a worker a run, none of the
    runs stopped — and the hypothesis's text or base burns accounts all the same."""
    home = str(tmp_path)
    _sends(home, range(99))
    _read_all(home, range(99))
    outreach.log_block(home, 1, "w")
    assert outreach.guard(home, False, 2, "2026-11-01", NOON) is None  # 99 sends: too few to tell
    _sends(home, range(99, 150))
    _read_all(home, range(99, 150))
    assert outreach.guard(home, False, 2, "2026-11-01", NOON) is None  # 1 of 150: under the bar
    outreach.log_block(home, 2, "w")
    assert outreach.guard(home, False, 2, "2026-11-01", NOON) == (
        "ограничений Telegram 13.3 на 1000 из 150 последних отправок (порог 10)")
    assert outreach.guard(home, False, 1, "2026-11-01", NOON) is None  # another hypothesis
    assert outreach.guard(home, True, 2, "2026-11-01", NOON) is None  # its follow-up


def test_a_pilot_fails_with_two_workers_restricted_not_one(tmp_path):
    """One restricted may be its account's own fault (a weak one bought); two say the text or the base — the run not
    stopped either way."""
    home = str(tmp_path)
    _sends(home, range(outreach.PILOT_MIN))
    _read_all(home, range(outreach.PILOT_MIN))
    _started(home, NOON)
    later = NOON + datetime.timedelta(hours=25)
    outreach.log_block(home, 1, "w")
    outreach.log_block(home, 1, "w")  # the same worker again: still one
    assert outreach.pilot(home, 2, later) == (False, None, None)
    outreach.log_block(home, 1, "w2")
    assert outreach.pilot(home, 2, later) == (False, None, "пробная рассылка: 2 воркеров получили ограничение Telegram")
    _sends(home, [])  # a mailing under it all the same (🧪, warned): past its pilot, the guard's turn
    assert outreach.pilot(home, 2, later) == (False, None, None)


def test_the_mailing_waits_for_its_pilot_then_is_switched_off_if_it_failed(tmp_path, mailing_run, monkeypatch):
    home = str(tmp_path)
    _mailing(home)
    _since(home)
    _sends(home, range(100))
    _read_all(home, range(100))
    _started(home, NOON - datetime.timedelta(hours=1))
    _round(_workspace(tmp_path))
    # waiting: no run, not marked done today — a later round tries again
    assert mailing_run == [] and autopilot.load(home)[autopilot.MAILING]["auto_day"] == "2026-11-15"

    _started(home, NOON - datetime.timedelta(hours=25))
    for user in range(2):
        stop_list.add(user, None, stop_list.MANUAL)
    monkeypatch.setattr(daily.screens, "project_label", lambda project: "📁 Green")
    bot = _round(_workspace(tmp_path))
    assert mailing_run == [] and autopilot.MAILING not in autopilot.load(home)
    (chat, text), = bot.sent
    assert chat == 7 and "выключен — пробная рассылка: попросили не писать 2.0%" in text
