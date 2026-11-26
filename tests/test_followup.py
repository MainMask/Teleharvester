"""🔁 Дожим: whom it writes to (outreach.followup_candidates, routers/followup.due), how (functions/followup.py:
the worker that mailed them, in its chat with them) and its flow, 🗓 Каждый день included."""
import asyncio
import contextlib
import json
from datetime import datetime, timedelta
from types import SimpleNamespace as ns

from telethon import types

import functions.followup as followup_func
import functions.pmmailing as pm
from bot.callbacks import ChoiceCB
from bot.routers import followup, mailing
from bot.states import FollowUp
from functions.followup import ANSWERED, NO_CHAT, FollowupFunc
from modules import autopilot, outreach, stop_list
from modules.rich_message import RichContent

from fakes import Callback, Message, State, button_texts, collect, go

NOW = datetime(2026, 11, 16, 12, 0, 0)


def _at(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime(outreach.TIME_FORMAT)


def _lines(path, entries):
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")


def _home(tmp_path):
    """Run 1 a mailing, run 2 a follow-up. w1 mailed: 5 (read, silent), 6 (not read), 7 (yesterday), 8 (answered),
    9 (followed up already); w2 mailed 5 too, at the same time (one follow-up a person: w1's, the first)."""
    home = str(tmp_path)
    outreach.add_run(home, None, "📚 Вся база", "Привет", 0, 10)
    outreach.add_run(home, None, "🔁 Дожим", "Ну что?", 0, 1, kind=outreach.FOLLOWUP)

    def send(run, worker, user, days, msg=10, username=None):
        return {"run": run, "worker": worker, "user": user, "username": username, "at": _at(days), "msg": msg}

    _lines(tmp_path / outreach.SENDS_NAME, [
        send(1, "w1.jsession", 6, 5), send(1, "w1.jsession", 5, 4, username="ann"), send(1, "w1.jsession", 7, 1),
        send(1, "w1.jsession", 8, 4), send(1, "w1.jsession", 9, 9), send(2, "w1.jsession", 9, 5),
        send(1, "w2.jsession", 5, 4)])
    _lines(tmp_path / outreach.DIALOGS_NAME, [{"worker": "w1.jsession", "user": 8, "at": _at(3.5), "text": "да"}])
    _lines(tmp_path / outreach.READS_NAME, [{"worker": "w1.jsession", "user": 5, "max_id": 10, "at": _at(3.9)}])
    return home


def test_due_are_the_silent_once_their_days_passed_one_follow_up_each(tmp_path):
    home = _home(tmp_path)
    due = lambda days, who: outreach.pick(outreach.followup_candidates(home, days, NOW), who)
    pairs = lambda who: [(p["worker"], p["user_id"]) for p in due(3, who)]
    # the earliest mailed first; 7 too fresh, 8 answered, 9 followed up already; 5 once, by w1
    assert pairs(outreach.FOLLOW_ALL) == [("w1.jsession", 6), ("w1.jsession", 5)]
    assert pairs(outreach.FOLLOW_READ) == [("w1.jsession", 5)]
    assert pairs(outreach.FOLLOW_UNREAD) == [("w1.jsession", 6)]
    assert due(3, outreach.FOLLOW_READ)[0]["username"] == "ann"
    assert [p["user_id"] for p in due(0.5, outreach.FOLLOW_ALL)] == [6, 5, 7]


def test_one_follow_up_a_person_from_the_worker_that_wrote_last_none_once_they_answered_any(tmp_path):
    home = str(tmp_path)
    outreach.add_run(home, None, "📚 Вся база", "Привет", 0, 10)
    outreach.add_run(home, None, "🔁 Дожим", "Ну что?", 0, 1, kind=outreach.FOLLOWUP)
    send = lambda run, worker, user, days: {"run": run, "worker": worker, "user": user, "username": None,
                                            "at": _at(days), "msg": 10}
    # 5: w1, then w2 later; 6: w1 and w2, answered w2; 7: w1 and w2, w2 followed up already
    _lines(tmp_path / outreach.SENDS_NAME, [
        send(1, "w1.jsession", 5, 9), send(1, "w1.jsession", 6, 9), send(1, "w1.jsession", 7, 9),
        send(1, "w2.jsession", 5, 6), send(1, "w2.jsession", 6, 6), send(1, "w2.jsession", 7, 8),
        send(2, "w2.jsession", 7, 4)])
    _lines(tmp_path / outreach.DIALOGS_NAME, [{"worker": "w2.jsession", "user": 6, "at": _at(5), "text": "нет"}])
    found = outreach.followup_candidates(home, 3, NOW)
    assert [(p["worker"], p["user_id"]) for p in found] == [("w2.jsession", 5)]
    # w2's send too fresh: no follow-up for 5 yet, not w1's in its place
    assert outreach.followup_candidates(home, 7, NOW) == []


def test_the_flow_s_due_leaves_out_the_stopped_and_a_worker_gone(tmp_path, monkeypatch):
    home = _home(tmp_path)
    monkeypatch.setattr(outreach, "datetime", ns(now=lambda: NOW, strptime=datetime.strptime))
    stop_list.add(6, None, stop_list.AUTO)
    pool = ns(storage=ns(home=home, full_sessions={f"{home}/sessions/w1.jsession": object()}))  # w2 gone
    people, assigned = followup.due(home, followup.worker_files(pool), 3, outreach.FOLLOW_ALL)
    assert [p["user_id"] for p in people] == [5] and assigned == {"5": "w1.jsession"}  # by its file: any worker


def test_the_flow_s_due_leaves_out_who_refused_in_another_project(tmp_path, monkeypatch):
    import os

    from modules import projects

    home = _home(tmp_path)
    monkeypatch.setattr(outreach, "datetime", ns(now=lambda: NOW, strptime=datetime.strptime))
    other = os.path.join(projects.PROJECTS_DIR, "2")
    os.makedirs(other)
    outreach.log_refusal(other, "w9.jsession", 6)  # «не интересно» to another project's worker
    pool = ns(storage=ns(home=home, full_sessions={f"{home}/sessions/w1.jsession": object()}))
    people, _ = followup.due(home, followup.worker_files(pool), 3, outreach.FOLLOW_ALL)
    assert [p["user_id"] for p in people] == [5]


# --- functions/followup.py ---------------------------------------------------------------------------------------

def _dialog(user, out=True, msg=10, read_up_to=0):
    return ns(entity=types.User(id=user), message=ns(out=out, id=msg), dialog=ns(read_outbox_max_id=read_up_to),
              input_entity=f"peer{user}")


class _Worker:
    def __init__(self, user_id, dialogs):
        self.me, self.dialogs, self.sent = ns(id=user_id, first_name=f"W{user_id}", premium=False), dialogs, []

    async def get_me(self):
        return self.me

    async def iter_dialogs(self):
        for dialog in self.dialogs:
            yield dialog

    async def send_message(self, peer, text, **kwargs):
        self.sent.append((peer, text))
        return ns(id=50 + len(self.sent))


def _func(tmp_path, monkeypatch, workers, own_cap=10, cap=30, cross_days=0):
    monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "limits.json"))
    monkeypatch.setattr(followup_func, "LIMITS_PATH", str(tmp_path / "followup_limits.json"))

    async def no_check(self, report):
        pass

    monkeypatch.setattr(pm.PmMailingFunc, "check_workers", no_check)
    paths = {id(w): f"{tmp_path}/sessions/w{i + 1}.session" for i, w in enumerate(workers)}  # no .json: no user id

    @contextlib.asynccontextmanager
    async def ctx(session):
        yield

    storage = ns(sessions=list(workers), get_session_path=lambda s: paths.get(id(s)), ainitialize_session=ctx,
                 jsessions_paths={}, home=str(tmp_path))
    return FollowupFunc(storage, ns(delay=[0], per_account_daily=[cap], followup_per_account_daily=[own_cap],
                                    pm_gap=[0], cross_project_days=cross_days))


def test_each_goes_from_its_own_worker_in_its_chat_skipping_who_answered_or_has_no_chat(tmp_path, monkeypatch):
    w1 = _Worker(101, [_dialog(5), _dialog(7, out=False)])  # 7 answered meanwhile; 8: no chat
    w2 = _Worker(102, [_dialog(6), _dialog(5)])
    fn = _func(tmp_path, monkeypatch, [w1, w2])
    people = [{"user_id": 5, "username": "ann"}, {"user_id": 6, "username": None}, {"user_id": 7, "username": None},
              {"user_id": 8, "username": None}]
    lines, report = collect()
    asyncio.run(fn.run(people, RichContent(text="Ну что?"), report, 3,
                       assigned={"5": "w1.session", "6": "w2.session", "7": "w1.session", "8": "w1.session"}))

    assert w1.sent == [("peer5", "Ну что?")] and w2.sent == [("peer6", "Ну что?")]  # 5 not from w2: not its person
    assert any(ANSWERED in line and "7" in line for line in lines)
    assert any(NO_CHAT in line and "8" in line for line in lines)
    # no chat: deleted, or they blocked the worker — on the stop list, no project writes to them again
    assert {user: entry["reason"] for user, entry in stop_list.load().items()} == {"8": stop_list.CLOSED}
    logged = [json.loads(line) for line in (tmp_path / outreach.SENDS_NAME).read_text().splitlines()]
    assert [(e["run"], e["worker"], e["user"]) for e in logged] == [(3, "w1.session", 5), (3, "w2.session", 6)]
    assert json.loads((tmp_path / "limits.json").read_text())["101"]["count"] == 1  # the mailing's daily cap
    assert json.loads((tmp_path / "followup_limits.json").read_text())["101"]["count"] == 1  # and its own


def test_a_person_whose_worker_is_gone_is_written_to_by_no_one_else(tmp_path, monkeypatch):
    w1 = _Worker(101, [_dialog(5)])
    fn = _func(tmp_path, monkeypatch, [w1])
    asyncio.run(fn.run([{"user_id": 5, "username": None}], RichContent(text="?"), collect()[1], None,
                       assigned={"5": "gone.jsession"}))
    assert w1.sent == []


def test_a_worker_dead_mid_run_hands_its_people_to_no_one(tmp_path, monkeypatch):
    """The follow-up has no shared queue: a worker gone mid-run leaves its people unsent, said so — not «handed to
    the other workers» —, and out of the progress's total."""
    w1 = _Worker(101, [_dialog(5), _dialog(6)])

    async def dead(peer, text, **kwargs):
        raise followup_func.AccountLimited("deactivated")

    async def gone(self, session, report):
        return True  # @SpamBot: dead

    w1.send_message = dead
    fn = _func(tmp_path, monkeypatch, [w1])
    monkeypatch.setattr(FollowupFunc, "worker_gone", gone)
    fn.progress = ns(prepare=lambda: None, start=lambda total: None, step=lambda: None, ok=0, failed=0,
                     dropped=[], drop=lambda n: fn.progress.dropped.append(n))
    lines, report = collect()
    people = [{"user_id": 5, "username": None}, {"user_id": 6, "username": None}]
    asyncio.run(fn.run(people, RichContent(text="?"), report, None, assigned={"5": "w1.session", "6": "w1.session"}))
    assert "Воркер выбыл: 2 его получателей в этом запуске не отправлены." in lines
    assert not any("переданы другим воркерам" in line or "воркеры исчерпали лимиты" in line for line in lines)
    assert fn.progress.dropped == [2]


def test_one_worker_s_chats_not_listed_stops_that_worker_only(tmp_path, monkeypatch):
    from telethon.errors import FloodWaitError

    w1, w2 = _Worker(101, [_dialog(5)]), _Worker(102, [_dialog(6)])

    async def flood():
        raise FloodWaitError(request=None, capture=600)
        yield

    async def alive(self, session, report):
        return False

    w1.iter_dialogs = flood
    fn = _func(tmp_path, monkeypatch, [w1, w2])
    monkeypatch.setattr(FollowupFunc, "worker_gone", alive)
    lines, report = collect()
    people = [{"user_id": 5, "username": None}, {"user_id": 6, "username": None}]
    asyncio.run(fn.run(people, RichContent(text="?"), report, None, assigned={"5": "w1.session", "6": "w2.session"}))
    assert w1.sent == [] and w2.sent == [("peer6", "?")]
    assert "1 получателей ждут своего воркера до следующего запуска." in lines


def test_its_own_cap_leaves_the_rest_of_the_day_to_the_new_people(tmp_path, monkeypatch):
    w1 = _Worker(101, [_dialog(5), _dialog(6), _dialog(7)])
    fn = _func(tmp_path, monkeypatch, [w1], own_cap=2)
    people = [{"user_id": u, "username": None} for u in (5, 6, 7)]
    lines, report = collect()
    asyncio.run(fn.run(people, RichContent(text="?"), report, None, assigned={str(u): "w1.session" for u in (5, 6, 7)}))
    assert [peer for peer, _ in w1.sent] == ["peer5", "peer6"]  # 2 of the mailing's 30
    assert json.loads((tmp_path / "limits.json").read_text())["101"]["count"] == 2

    w1.sent.clear()  # the mailing's own cap reached first: none either
    fn = _func(tmp_path, monkeypatch, [w1], own_cap=0, cap=2)
    asyncio.run(fn.run(people, RichContent(text="?"), report, None, assigned={str(u): "w1.session" for u in (5, 6, 7)}))
    assert w1.sent == []


def test_one_another_project_wrote_to_lately_is_not_followed_up(tmp_path, monkeypatch):
    import os

    from modules import projects

    other = os.path.join(projects.PROJECTS_DIR, "2")
    os.makedirs(other)
    with open(os.path.join(other, outreach.SENDS_NAME), "w", encoding="utf-8") as file:
        file.write(json.dumps({"run": 1, "worker": "x.jsession", "user": 6, "username": None,
                               "at": (datetime.now() - timedelta(days=5)).strftime(outreach.TIME_FORMAT)}) + "\n")
    w1 = _Worker(101, [_dialog(5), _dialog(6)])
    fn = _func(tmp_path, monkeypatch, [w1], cross_days=30)
    lines, report = collect()
    asyncio.run(fn.run([{"user_id": 5, "username": None}, {"user_id": 6, "username": None}], RichContent(text="?"),
                       report, None, assigned={"5": "w1.session", "6": "w1.session"}))
    assert w1.sent == [("peer5", "?")]
    assert any("писал другой проект за 30 дн.: 1" in line for line in lines)


def test_read_or_not_is_checked_again_in_the_chat(tmp_path, monkeypatch):
    w1 = _Worker(101, [_dialog(5, read_up_to=10), _dialog(6, read_up_to=9)])
    fn = _func(tmp_path, monkeypatch, [w1])
    people = [{"user_id": 5, "username": None}, {"user_id": 6, "username": None}]
    asyncio.run(fn.run(people, RichContent(text="?"), collect()[1], None,
                       assigned={"5": "w1.session", "6": "w1.session"}, who=outreach.FOLLOW_UNREAD))
    assert w1.sent == [("peer6", "?")]  # 5 has read it since


# --- the flow ---------------------------------------------------------------------------------------------------

def test_the_flow_asks_days_then_whom_with_how_many_then_the_hypothesis(tmp_path, monkeypatch):
    home = _home(tmp_path)
    monkeypatch.setattr(outreach, "datetime", ns(now=lambda: NOW, strptime=datetime.strptime))
    pool = ns(storage=ns(home=home, full_sessions={f"{home}/sessions/w1.jsession": object(),
                                                   f"{home}/sessions/w2.jsession": object()}))
    message, state = Message(), State()
    asyncio.run(followup.ask(message, state))
    assert state.state == FollowUp.days
    assert button_texts(message.shown[0][1])[:4] == ["2 дн.", "3 дн.", "5 дн.", "7 дн."]

    wrong = Message("0")
    asyncio.run(followup.followup_days_typed(wrong, state, pool))
    assert "от 1 до 365" in wrong.shown[0][0] and state.state == FollowUp.days

    sticker = Message()  # no text: asked for text once, the step stays
    asyncio.run(followup.followup_days_typed(sticker, state, pool))
    assert sticker.texts == ["Нужен текст. Пришлите ещё раз:"] and state.state == FollowUp.days

    stale = Callback()  # a day's button of another version's message: said, the step stays
    asyncio.run(followup.followup_days(stale, ChoiceCB(scope="fu_days", value="abc"), state, pool))
    assert stale.alerts and state.state == FollowUp.days

    callback = Callback()
    asyncio.run(followup.followup_days(callback, ChoiceCB(scope="fu_days", value="3"), state, pool))
    assert state.data["days"] == 3 and state.state == FollowUp.who
    assert button_texts(callback.message.shown[-1][1]) == ["👁 Прочитали и молчат · 1", "📪 Не прочитали · 1",
                                                           "📭 Все без ответа · 2", "✖️ Отмена"]
    asyncio.run(followup.followup_who(callback, ChoiceCB(scope="fu_who", value="read"), state, pool))
    assert state.data["who"] == "read" and state.state == FollowUp.hypothesis
    asyncio.run(followup.followup_hypothesis(callback, ChoiceCB(scope="fu_hyp", value="none"), state))
    assert state.state == FollowUp.daily
    asyncio.run(followup.followup_daily(callback, ChoiceCB(scope="fu_daily", value="yes"), state))
    assert state.data["daily"] is True and state.state == FollowUp.message


class _Manager:
    active, label, project_id = False, "", 1

    def __init__(self, instance):
        self.instance, self.headers = instance, []

    async def run(self, bot, chat_id, pool, instance, bot_function, job, header, **kw):
        self.headers.append(header)
        await job(self.instance, collect()[1])
        return True


async def _content(message, album):
    return ns(text="Ну что?", media=[], entities=[], cleanup=lambda: None)


def test_its_run_is_a_follow_up_s_and_every_day_keeps_it_on(tmp_path, monkeypatch):
    home = str(tmp_path)
    people = [{"user_id": 5, "username": "ann", "worker": "w1.jsession"}]
    monkeypatch.setattr(followup, "due", lambda home, workers, days, who: (people, {"5": 101}))
    monkeypatch.setattr(followup, "build_content", _content)
    ran = {}

    class _Func:
        stopped = None

        async def run(self, recipients, content, report, run_id=None, assigned=None, who="all"):
            ran.update(recipients=recipients, run_id=run_id, assigned=assigned, who=who)

    manager = _Manager(_Func())
    state = State({"days": 3.0, "who": "read", "hypothesis": None, "hypothesis_text": "Дожим даст +3%",
                   "daily": True}, FollowUp.message)
    message = Message("{Ну что|Как вам}?", chat_id=7)
    asyncio.run(followup.followup_run(message, state, None, ns(storage=ns(home=home, full_sessions={})),
                                      {"FollowupFunc": _Func}, manager))
    go(7)  # ▶️ Запустить under its summary
    assert ran == {"recipients": people, "run_id": 1, "assigned": {"5": 101}, "who": "read"}
    run, = outreach.load(home)["runs"]
    assert run["kind"] == outreach.FOLLOWUP and run["segment"] == "🔁 Дожим: прочитали, через 3 дн."
    assert outreach.load(home)["hypotheses"][0]["text"] == "Дожим даст +3%" and run["hypothesis"] == 1
    entry = autopilot.load(home)[autopilot.FOLLOWUP]
    assert (entry["chat"], entry["hypothesis"], entry["days"], entry["who"]) == (7, 1, 3.0, "read")
    assert entry["auto_day"] == datetime.now().date().isoformat()  # today's was this run
    assert manager.headers == ["🔁 Дожим (1)…"]


def test_none_due_now_says_so_or_with_every_day_keeps_it_on_for_tomorrow(tmp_path, monkeypatch):
    home = str(tmp_path)
    monkeypatch.setattr(followup, "due", lambda home, workers, days, who: ([], {}))
    monkeypatch.setattr(followup, "build_content", _content)
    data = {"days": 3.0, "who": "all", "hypothesis": None}

    message = Message("{x|y}")
    asyncio.run(followup.followup_run(message, State(data, FollowUp.message), None,
                                      ns(storage=ns(home=home, full_sessions={})), {}, _Manager(None)))
    assert message.shown[0][0] == followup.NONE_DUE and autopilot.load(home) == {}

    message = Message("{x|y}")
    asyncio.run(followup.followup_run(message, State({**data, "daily": True}, FollowUp.message), None,
                                      ns(storage=ns(home=home, full_sessions={})), {}, _Manager(None)))
    assert message.shown[0][0] == followup.NONE_TODAY and autopilot.FOLLOWUP in autopilot.load(home)


def test_a_link_is_warned_of_once_then_goes_and_a_stop_by_restrictions_tells_the_other_admins(tmp_path, monkeypatch):
    """A follow-up is still a cold message (they never answered): its link warned of as the mailing's. A run stopped by
    its workers' restrictions: every other admin told, the project named."""
    people = [{"user_id": 5, "username": "ann", "worker": "w1.jsession"}]
    monkeypatch.setattr(followup, "due", lambda home, workers, days, who: (people, {"5": 101}))
    monkeypatch.setattr(followup, "build_content", _content)
    monkeypatch.setattr(mailing, "project_label", lambda project: "Green")

    class _Func:
        stopped = None

        async def run(self, recipients, content, report, run_id=None, assigned=None, who="all"):
            self.stopped = "🛑 Рассылка остановлена: 2 воркеров получили ограничение Telegram"

    told = []

    class _Bot:
        async def send_message(self, chat_id, text, **kwargs):
            told.append((chat_id, text))

    manager = _Manager(_Func())
    state = State({"days": 3.0, "who": "all", "hypothesis": None}, FollowUp.message)
    message = Message("{Вот|Держите}: https://x.y", chat_id=7, bot=_Bot())
    message.entities = [ns(type="url")]
    pool = ns(storage=ns(home=str(tmp_path), full_sessions={}))
    asyncio.run(followup.followup_run(message, state, None, pool, {"FollowupFunc": _Func}, manager, {7, 8}))
    assert message.texts == [mailing.LINK_WARNING] and manager.headers == []  # the step stays

    asyncio.run(followup.followup_run(message, state, None, pool, {"FollowupFunc": _Func}, manager, {7, 8}))
    go(7)
    assert manager.headers == ["🔁 Дожим (1)…"]
    assert told == [(8, "<b>Green</b>: 🛑 Рассылка остановлена: 2 воркеров получили ограничение Telegram")]


def test_a_text_of_no_variants_is_warned_of_once_then_goes(tmp_path, monkeypatch):
    """A follow-up goes to many as the mailing does: one text for all warned of as the mailing's."""
    people = [{"user_id": 5, "username": "ann", "worker": "w1.jsession"}]
    monkeypatch.setattr(followup, "due", lambda home, workers, days, who: (people, {"5": 101}))
    monkeypatch.setattr(followup, "build_content", _content)

    class _Func:
        stopped = None

        async def run(self, recipients, content, report, run_id=None, assigned=None, who="all"):
            pass

    manager = _Manager(_Func())
    state = State({"days": 3.0, "who": "all", "hypothesis": None}, FollowUp.message)
    message = Message("Как вам?", chat_id=7)
    pool = ns(storage=ns(home=str(tmp_path), full_sessions={}))
    asyncio.run(followup.followup_run(message, state, None, pool, {"FollowupFunc": _Func}, manager, {7}))
    assert message.texts == [mailing.SPIN_WARNING] and manager.headers == []  # the step stays

    asyncio.run(followup.followup_run(message, state, None, pool, {"FollowupFunc": _Func}, manager, {7}))
    go(7)
    assert manager.headers == ["🔁 Дожим (1)…"]
