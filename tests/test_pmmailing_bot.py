"""Offline tests for the PM-mailing recipient step accepting a .txt file or an
inline pasted list (bot/routers/mailing.py)."""

import asyncio
import datetime
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import ChoiceCB
from bot.routers import mailing
from bot.services.jobs import JobManager

from fakes import Callback, Message, Pool, State, button_texts, go

# --- mail_path: recipient source ---------------------------------------

def test_txt_document_becomes_recipient_list():
    body = "@alice\n\n+79990001122\n@bob\n"
    msg = Message(document=ns(file_id="f", file_name="list.txt", file_size=len(body)), file=body.encode())
    state = State()
    asyncio.run(mailing.mail_path(msg, state))
    assert state.data["recipients"] == ["@alice", "+79990001122", "@bob"]
    assert state.data.get("path") is None  # the list replaces a path chosen before


@pytest.mark.parametrize("text, recipients", [
    pytest.param("@alice\n@bob\n@carol", ["@alice", "@bob", "@carol"], id="multiline"),
    pytest.param("@onlyone", ["@onlyone"], id="single_username"),
])
def test_inline_text_becomes_a_list(text, recipients):
    state = State()
    asyncio.run(mailing.mail_path(Message(text=text), state))
    assert state.data["recipients"] == recipients


@pytest.mark.parametrize("text, path", [
    pytest.param("-", mailing.DEFAULT_TARGETS, id="dash_default_targets"),
    pytest.param("assets/targets.txt", "assets/targets.txt", id="single_path_kept"),
])
def test_a_path_is_kept_as_a_path(text, path):
    state = State()
    asyncio.run(mailing.mail_path(Message(text=text), state))
    assert state.data["path"] == path
    assert state.data.get("recipients") is None


def test_parquet_document_is_rejected_with_hint():
    msg = Message(document=ns(file_name="db.parquet", file_size=10), file=b"x")
    state = State()
    asyncio.run(mailing.mail_path(msg, state))
    assert "recipients" not in state.data and "path" not in state.data
    assert any(".parquet" in r for r in msg.texts)


# --- mail_run: inline recipients bypass load_recipients ----------------

def test_mail_run_uses_inline_recipients(monkeypatch):
    captured = {}

    class _Inst:
        settings = ns(cross_project_days=0, inactive_days=0)
        stopped = None

        def load_recipients(self, *a):
            raise AssertionError("must not load from file when recipients are inline")

        def load_stats(self):
            pass

        def drop_gone(self, recipients):
            return recipients

        async def run(self, recipients, content, reporter, run_id=None, content_b=None):
            captured["recipients"] = recipients

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, bot, chat_id, pool, instance, bot_function, job, header, **kw):
            await job(instance, lambda text: asyncio.sleep(0))  # execute the job factory; its reports: none
            return True

    class _Content:
        text = "hi"
        media = None

        def cleanup(self):
            pass

    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Inst(), ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", lambda message, album: _fake_content(_Content()))

    msg = Message()
    state = State({"recipients": ["@a", "@b"], "skip": False, "limit": None})

    asyncio.run(mailing.mail_run(msg, state, None, ns(storage=ns(home=None)), {}, _Manager(), ns(delay=[0])))
    go()  # ▶️ Запустить under its summary

    assert captured["recipients"] == ["@a", "@b"]


def test_a_run_is_not_started_at_night(monkeypatch):
    """▶️ at night: no job, no analytics' run (it would lock its hypothesis with nothing sent), what it holds let go."""
    jobs, cleaned = [], []

    class _Inst:
        settings = ns(cross_project_days=0, inactive_days=0)

        def load_stats(self):
            pass

        def drop_gone(self, recipients):
            return recipients

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, *args, **kw):
            jobs.append(args)
            return True

    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Inst(), ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", lambda message, album: _fake_content(
        ns(text="hi", media=None, cleanup=lambda: cleaned.append(True))))
    monkeypatch.setattr(mailing, "daytime", lambda: False)
    monkeypatch.setattr(mailing, "start_run", lambda *a, **kw: pytest.fail("no analytics' run at night"))

    msg = Message()
    state = State({"recipients": ["@a"], "skip": False, "limit": None})
    asyncio.run(mailing.mail_run(msg, state, None, ns(storage=ns(home=None)), {}, _Manager(), ns(delay=[0])))
    go()

    assert jobs == [] and cleaned == [True]
    assert msg.texts[-1].startswith("🌙 Ночная пауза") and "Запустите с" in msg.texts[-1]


async def _fake_content(obj):
    return obj


_TEXT = ns(text="hi", media=None, cleanup=lambda: None)  # a captured message: its text only


def test_mail_run_drops_the_gone_before_the_limit(monkeypatch):
    """The gone take no place in the limit, and none left alive starts no job."""
    from functions.pmmailing import PmMailingFunc

    captured = {}

    class _Inst(PmMailingFunc):
        settings = ns(cross_project_days=0, inactive_days=0)

        def __init__(self):
            pass

        def load_stats(self):
            self.stats = {"@a": {"count": 0, "gone": "2026-01-01 00:00:00"}}

        async def run(self, recipients, content, reporter, run_id=None, content_b=None):
            captured["recipients"] = recipients

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, bot, chat_id, pool, instance, bot_function, job, header, **kw):
            await job(instance, lambda text: asyncio.sleep(0))
            return True

    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Inst(), ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", lambda message, album: _fake_content(_TEXT))

    msg = Message()
    state = State({"recipients": ["@a", "@b", "@c"], "skip": False, "limit": 1})
    asyncio.run(mailing.mail_run(msg, state, None, ns(storage=ns(home=None)), {}, _Manager(), ns(delay=[0])))
    go()  # ▶️ Запустить under its summary
    assert captured["recipients"] == ["@b"]  # @a gone: the limit's place goes to @b
    assert any("Пропущено недоступных" in r and ": 1" in r for r in msg.texts)

    captured.clear()
    msg = Message()
    state = State({"recipients": ["@a"], "skip": False, "limit": None})
    asyncio.run(mailing.mail_run(msg, state, None, ns(storage=ns(home=None)), {}, _Manager(), ns(delay=[0])))
    assert captured == {} and any("Некому писать" in r for r in msg.texts)  # no empty job, and why


def test_mail_run_drops_the_stopped_before_the_limit(monkeypatch):
    """Who asked not to be written to (modules/stop_list.py) takes no place in the limit either, and it is said."""
    from functions.pmmailing import PmMailingFunc
    from modules import stop_list

    captured = {}

    class _Inst(PmMailingFunc):
        settings = ns(cross_project_days=0, inactive_days=0)

        def __init__(self):
            pass

        def load_stats(self):
            self.stats = {}

        async def run(self, recipients, content, reporter, run_id=None, content_b=None):
            captured["recipients"] = recipients

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, bot, chat_id, pool, instance, bot_function, job, header, **kw):
            await job(instance, lambda text: asyncio.sleep(0))
            return True

    stop_list.add(5, "a", stop_list.AUTO)
    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Inst(), ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", lambda message, album: _fake_content(_TEXT))
    msg = Message()
    state = State({"recipients": ["@a", "@b", "@c"], "skip": False, "limit": 1})
    asyncio.run(mailing.mail_run(msg, state, None, ns(storage=ns(home=None)), {}, _Manager(), ns(delay=[0])))
    go()  # ▶️ Запустить under its summary
    assert captured["recipients"] == ["@b"]
    assert any(mailing.STOPPED_SKIPPED in r and ": 1" in r for r in msg.texts)


def _sent_by(project_home, *sends):
    """Sends of another project (its outreach log): (user, username, days ago)."""
    import datetime
    import json
    import os

    from modules import outreach

    os.makedirs(project_home, exist_ok=True)
    now = datetime.datetime.now()
    with open(os.path.join(project_home, outreach.SENDS_NAME), "w", encoding="utf-8") as file:
        for user, username, days in sends:
            at = (now - datetime.timedelta(days=days)).strftime(outreach.TIME_FORMAT)
            file.write(json.dumps({"run": 1, "worker": "w.jsession", "user": user, "username": username, "at": at})
                       + "\n")


def test_written_elsewhere_is_another_project_s_people_of_the_last_days():
    import os

    from modules import projects

    own, other = os.path.join(projects.PROJECTS_DIR, "1"), os.path.join(projects.PROJECTS_DIR, "2")
    _sent_by(own, (1, "own", 1))  # this project's own: «пропустить тех, кому уже писали» is for those
    _sent_by(other, (2, "fresh", 3), (3, None, 29), (4, "old", 31))
    assert projects.written_elsewhere(own, 30) == {"2": {"username": "fresh"}, "3": {"username": None}}
    assert projects.written_elsewhere(own, 0) == {}  # off


def _refused_in(project_home, *marks):
    """Refusal marks of a project's worker w.jsession (its outreach log): (user, on)."""
    import json
    import os

    from modules import outreach

    os.makedirs(project_home, exist_ok=True)
    with open(os.path.join(project_home, outreach.REFUSALS_NAME), "a", encoding="utf-8") as file:
        for user, on in marks:
            file.write(json.dumps({"worker": "w.jsession", "user": user, "at": "2026-11-01 10:00:00", "on": on}) + "\n")


def test_refused_anywhere_is_every_project_s_refusals_but_the_taken_off():
    import os

    from modules import projects

    first, second = os.path.join(projects.PROJECTS_DIR, "1"), os.path.join(projects.PROJECTS_DIR, "2")
    _sent_by(first, (1, "ann", 3))
    _refused_in(first, (1, True))
    _refused_in(second, (2, True), (3, True), (3, False))  # 3: ↩️ taken off
    at = "2026-11-01 10:00:00"
    assert projects.refused_anywhere() == {"1": {"username": "ann", "at": at}, "2": {"username": None, "at": at}}


def test_unrefuse_takes_the_person_s_refusals_off_in_every_project():
    import os

    from modules import outreach, projects

    first, second = os.path.join(projects.PROJECTS_DIR, "1"), os.path.join(projects.PROJECTS_DIR, "2")
    _refused_in(first, (1, True), (2, True))
    _refused_in(second, (1, True))
    projects.unrefuse("1")
    assert list(projects.refused_anywhere()) == ["2"]
    assert outreach.refused_pairs(second) == set()


def test_the_message_step_suggests_a_phrase_the_bot_takes_for_a_refusal():
    """💡 in the PM prompt: the answer it suggests is a refusal (outreach.refuses) — a bare «нет» would not be."""
    from bot.routers._common import SEND_PM_PROMPT
    from modules import outreach

    assert "<code>" in SEND_PM_PROMPT and "«неактуально»" in SEND_PM_PROMPT
    assert outreach.refuses("неактуально") and not outreach.refuses("нет")


def test_mail_run_drops_who_refused_in_any_project_before_the_limit(monkeypatch):
    """Who answered «не интересно» to any project's worker is not written to again, and it is said."""
    import os

    from functions.pmmailing import PmMailingFunc
    from modules import projects

    captured = {}

    class _Inst(PmMailingFunc):
        settings = ns(cross_project_days=0, inactive_days=0)

        def __init__(self):
            pass

        def load_stats(self):
            self.stats = {}

        async def run(self, recipients, content, reporter, run_id=None, content_b=None):
            captured["recipients"] = recipients

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, bot, chat_id, pool, instance, bot_function, job, header, **kw):
            await job(instance, lambda text: asyncio.sleep(0))
            return True

    other = os.path.join(projects.PROJECTS_DIR, "2")
    _sent_by(other, (5, "a", 100))
    _refused_in(other, (5, True))
    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Inst(), ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", lambda message, album: _fake_content(_TEXT))
    msg = Message()
    state = State({"recipients": ["@a", "@b", "@c"], "skip": False, "limit": 1})
    own = os.path.join(projects.PROJECTS_DIR, "1")
    asyncio.run(mailing.mail_run(msg, state, None, ns(storage=ns(home=own)), {}, _Manager(), ns(delay=[0])))
    go()  # ▶️ Запустить under its summary
    assert captured["recipients"] == ["@b"]
    assert any(mailing.REFUSED_SKIPPED + ": 1" in r for r in msg.texts)


def test_mail_run_drops_another_project_s_recent_people_before_the_limit(monkeypatch):
    """A person another project wrote to within [limits] cross_project_days takes no place in the limit; it is said."""
    import os

    from functions.pmmailing import PmMailingFunc
    from modules import projects

    captured = {}

    class _Inst(PmMailingFunc):
        settings = ns(cross_project_days=30, inactive_days=0)

        def __init__(self):
            pass

        def load_stats(self):
            self.stats = {}

        async def run(self, recipients, content, reporter, run_id=None, content_b=None):
            captured["recipients"] = recipients

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, bot, chat_id, pool, instance, bot_function, job, header, **kw):
            await job(instance, lambda text: asyncio.sleep(0))
            return True

    own = os.path.join(projects.PROJECTS_DIR, "1")
    _sent_by(os.path.join(projects.PROJECTS_DIR, "2"), (5, "a", 2), (6, "c", 40))  # @c: too long ago
    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Inst(), ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", lambda message, album: _fake_content(_TEXT))
    msg = Message()
    state = State({"recipients": ["@a", "@b", "@c"], "skip": False, "limit": 2})
    asyncio.run(mailing.mail_run(msg, state, None, ns(storage=ns(home=own)), {}, _Manager(), ns(delay=[0])))
    go()  # ▶️ Запустить under its summary
    assert captured["recipients"] == ["@b", "@c"]
    assert any(mailing.ELSEWHERE_SKIPPED.format(days=30) + ": 1" in r for r in msg.texts)


def test_the_better_sources_people_take_the_limit_and_it_is_said(tmp_path):
    """The sources whose people answer more first (modules/outreach.rank), before the limit; the best named."""
    import json
    from datetime import datetime, timedelta

    from functions.pmmailing import PmMailingFunc
    from modules import outreach

    class _Inst(PmMailingFunc):
        settings = ns(cross_project_days=0, inactive_days=0)

        def __init__(self):
            pass

        def load_stats(self):
            self.stats = {}

    old = (datetime.now() - timedelta(days=5)).strftime(outreach.TIME_FORMAT)
    sends = [{"run": 1, "worker": "w.jsession", "user": i, "at": old, "source": "@cats" if i < 40 else "@dogs"}
             for i in range(80)]
    replies = [{"worker": "w.jsession", "user": i, "at": old, "text": "да"} for i in range(10)]  # @cats' people
    for name, entries in ((outreach.SENDS_NAME, sends), (outreach.DIALOGS_NAME, replies)):
        (tmp_path / name).write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")

    said = []

    async def say(text):
        said.append(text)

    people = [{"user_id": 100 + i, "access_hash": 1, "group": group} for i, group in enumerate(["@dogs", "@cats"] * 2)]
    data = {"recipients": people, "skip": False, "limit": 2}
    picked, why = asyncio.run(mailing.pick_recipients(data, _Inst(), ns(storage=ns(home=str(tmp_path))), say))
    assert why is None and [p["user_id"] for p in picked] == [101, 103]
    assert any(text.startswith(mailing.SOURCES_ORDER[outreach.LEADS]) and "@cats" in text for text in said)

    # no analytics yet: the order as it came
    picked, _ = asyncio.run(mailing.pick_recipients(dict(data), _Inst(), ns(storage=ns(home=str(tmp_path / "new"))),
                                                    say))
    assert [p["user_id"] for p in picked] == [100, 101]


def test_premium_people_take_the_limit_and_it_is_said():
    """Premium first (modules/outreach.rank) even with no analytics yet, before the limit; how many of the run's."""
    from functions.pmmailing import PmMailingFunc

    class _Inst(PmMailingFunc):
        settings = ns(cross_project_days=0, inactive_days=0)

        def __init__(self):
            pass

        def load_stats(self):
            self.stats = {}

    said = []

    async def say(text):
        said.append(text)

    people = [{"user_id": 100 + i, "access_hash": 1, "premium": i in (1, 2, 3)} for i in range(5)]
    data = {"recipients": people, "skip": False, "limit": 2}
    picked, why = asyncio.run(mailing.pick_recipients(data, _Inst(), ns(storage=ns(home="/nonexistent")), say))
    assert why is None and [p["user_id"] for p in picked] == [101, 102]
    assert f"{mailing.PREMIUM_FIRST}: 2" in said


def test_mail_start_drops_stale_recipients_from_an_abandoned_run():
    class _ClearingState(State):
        async def clear(self):
            self.data = {}

    state = _ClearingState({"recipients": ["@old"]})

    asyncio.run(mailing.ask_recipients(Message(), state, "P", 0, []))  # a project's card's 📨
    asyncio.run(mailing.mail_path(Message(text="-"), state))

    assert state.data.get("recipients") is None
    assert state.data["path"] == mailing.DEFAULT_TARGETS


async def _noop(*args, **kwargs):
    pass


def test_photo_is_not_taken_as_default_targets():
    """A photo / sticker (no text, no document) must re-prompt, not pick assets/targets.txt."""
    msg = Message()
    state = State()
    asyncio.run(mailing.mail_path(msg, state))
    assert "path" not in state.data and "recipients" not in state.data
    assert msg.texts  # re-prompted


# --- mail_run: a stale «Пропускать?» button leaves no recipients behind -------------

def test_mail_run_without_recipients_says_the_flow_is_stale():
    """mail_skip isn't tied to a state: tapped after a /cancel it leads here with neither a path
    nor a list. The operator is told, nothing starts (no KeyError swallowed by aiogram)."""
    runs = []

    class _Manager:
        active, label, project_id = False, "", 1

        async def run(self, *args, **kwargs):
            runs.append(args)

    msg = Message()
    asyncio.run(mailing.mail_run(msg, State({"skip": True, "limit": None}), None, ns(), {},
                                    _Manager(), ns(delay=[0])))
    assert msg.texts == ["Действие устарело — откройте раздел заново."] and not runs


class TestMailLimit:
    def _run(self, text):
        from bot.routers import mailing

        state, msg = State(), Message(text)
        asyncio.run(mailing.mail_limit(msg, state, ns(storage=ns(home="/nonexistent"))))
        return msg.texts, state.data, state.state

    @pytest.mark.parametrize("typed", ["1O0", "²"], ids=["typo", "superscript"])
    def test_not_a_number_is_asked_again(self, typed):
        replies, data, step = self._run(typed)
        assert data == {} and step is None and "положительное" in replies[0]

    def test_number(self):
        _, data, _ = self._run("100")
        assert data == {"limit": 100}


class TestMailRunStats:
    def _run(self, active_after_load, load_stats):
        from bot.routers import mailing

        replies = []

        async def answer(text, **k):
            replies.append(text)

        class _Manager:
            label = "Рассылка"
            checks, project_id = 0, 1

            @property
            def active(self):
                type(self).checks += 1
                return active_after_load and type(self).checks > 1  # busy only after the await

        instance = ns(load_recipients=lambda p: ["a"], load_stats=load_stats,
                      filter_unsent=lambda r: r)
        functions = {"PmMailingFunc": lambda: instance}
        message = ns(answer=answer, text="{a|b}", entities=None, caption_entities=None)
        asyncio.run(mailing.mail_run(message, State({"path": "x", "skip": True}), None, None, functions, _Manager(),
                                     None))
        return replies

    def test_broken_stats_is_reported(self):
        def broken():
            raise ValueError("bad json")

        replies = self._run(False, broken)
        assert any("Статистика не прочитана" in r for r in replies)


class TestMailingLastChoiceWins:
    """A list pasted at the recipients step, then a base picked there: the mailing goes to the base."""

    def test_a_base_picked_after_a_pasted_list(self, monkeypatch):
        from bot.routers import mailing

        class _State:
            def __init__(self):
                self.data = {}

            async def get_data(self):
                return dict(self.data)

            async def update_data(self, **kwargs):
                self.data.update(kwargs)

            async def set_state(self, value):
                return None

            async def clear(self):
                self.data = {}

        async def answer(*args, **kwargs):
            return None

        async def no_content(message, album):
            return None  # the run stops here: only which recipients were read matters

        monkeypatch.setattr(mailing, "build_content", no_content)
        state = _State()
        state.data["bases"] = ["assets/databases/G_participants.parquet"]
        asyncio.run(mailing.mail_path(ns(document=None, text="@a\n@b", answer=answer), state))
        callback = ns(answer=answer, message=ns(answer=answer, edit_text=answer))
        asyncio.run(mailing.mail_base(callback, ns(value="0"), state))

        read = []
        instance = ns(load_recipients=lambda path: read.append(path) or [{"user_id": 1}])
        manager = ns(active=False, project_id=1)
        asyncio.run(mailing.mail_run(ns(answer=answer, text="{a|b}", entities=None, caption_entities=None), state,
                                     None, None, {"PmMailingFunc": lambda: instance}, manager, None))
        assert read == ["assets/databases/G_participants.parquet"]


class TestMailRunBusyGuard:
    def test_busy_does_not_touch_instance(self):
        from bot.routers.mailing import mail_run

        class _Inst:
            settings = ns(cross_project_days=0, inactive_days=0)
            stopped = None

            def __init__(self):
                self.touched = False

            def load_recipients(self, *a):
                self.touched = True
                return []

            def load_stats(self):
                self.touched = True

        class _State:
            cleared = False

            async def get_data(self):
                raise AssertionError("get_data must not run while busy")

            async def clear(self):
                self.cleared = True

        inst = _Inst()
        m = JobManager()
        m.acquire("Другая задача", timeout=0)  # something else holds the slot
        msg = Message()

        asyncio.run(mail_run(msg, _State(), None, Pool(), {"PmMailingFunc": lambda: inst},
                             m, ns(delay=[0])))

        assert any("Занят" in r for r in msg.texts)
        assert inst.touched is False  # the shared instance's stats were never reloaded


def test_all_recipients_by_button_as_by_a_typed_dash(tmp_path):
    from bot.routers import mailing
    from bot.states import PmMailing

    pool = ns(storage=ns(home=str(tmp_path)))
    callback, state = Callback(), State({"path": "assets/targets.txt"}, PmMailing.limit)
    asyncio.run(mailing.mail_all(callback, state, pool))
    assert state.data["limit"] is None and state.state == PmMailing.hypothesis

    typed = State({"path": "assets/targets.txt"}, PmMailing.limit)
    asyncio.run(mailing.mail_limit(Message("-"), typed, pool))
    assert typed.data == state.data and typed.state == state.state


def test_the_default_list_by_button_as_by_a_typed_dash():
    from bot.routers import mailing

    callback, state = Callback(), State({"bases": []})
    asyncio.run(mailing.mail_base(callback, ChoiceCB(scope="mail_base", value="default"), state))
    assert state.data["path"] == mailing.DEFAULT_TARGETS


# --- a hypothesis's pilot takes PILOT_SIZE people at most; a link is warned of once ---

class _Plain:
    settings = ns(cross_project_days=0, inactive_days=0)

    def load_stats(self):
        pass

    def drop_gone(self, recipients):
        return recipients


@pytest.mark.parametrize("limit, taken", [(None, 100), (30, 30), (500, 100)])
def test_a_pilot_takes_its_size_at_most(tmp_path, limit, taken):
    from modules import outreach
    people = [f"@u{i}" for i in range(150)]
    data = {"recipients": people, "skip": False, "limit": limit, "pilot": True}

    async def say(text):
        pass

    picked, why = asyncio.run(mailing.pick_recipients(data, _Plain(), ns(storage=ns(home=str(tmp_path))), say))
    assert why is None and picked == people[:taken] and outreach.PILOT_SIZE == 100


def test_a_message_with_a_link_is_warned_of_then_goes_as_it_is(monkeypatch):
    launched = []

    async def launch(*args, **kwargs):
        launched.append(args)

    async def content(message, album):
        return ns(text="https://x.y", media=None, cleanup=lambda: None)

    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Plain(), None))
    monkeypatch.setattr(mailing, "build_content", content)
    monkeypatch.setattr(mailing, "launch", launch)
    state = State({"recipients": ["@a"], "skip": False, "limit": None}, mailing.PmMailing.message)
    manager = ns(active=False, project_id=1)
    pool = ns(storage=ns(home=None))

    message = Message("{Заходите|Ждём}: https://x.y")
    message.entities = [ns(type="url")]
    asyncio.run(mailing.mail_run(message, state, None, pool, {}, manager, ns()))
    assert message.texts == [mailing.LINK_WARNING] and launched == []
    assert state.data["link_ok"] is True and state.state == mailing.PmMailing.message  # the step stays

    asyncio.run(mailing.mail_run(message, state, None, pool, {}, manager, ns()))
    go()
    assert len(launched) == 1


def test_a_text_of_no_variants_is_warned_of_then_goes_as_it_is(monkeypatch):
    launched = []

    async def launch(*args, **kwargs):
        launched.append(args)

    async def content(message, album):
        return ns(text="Добрый день", media=None, cleanup=lambda: None)

    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Plain(), None))
    monkeypatch.setattr(mailing, "build_content", content)
    monkeypatch.setattr(mailing, "launch", launch)
    state = State({"recipients": ["@a"], "skip": False, "limit": None}, mailing.PmMailing.message)
    manager, pool = ns(active=False, project_id=1), ns(storage=ns(home=None))

    message = Message("Добрый день")
    asyncio.run(mailing.mail_run(message, state, None, pool, {}, manager, ns()))
    assert message.texts == [mailing.SPIN_WARNING] and launched == []
    assert state.data["spin_ok"] is True and state.state == mailing.PmMailing.message  # the step stays

    asyncio.run(mailing.mail_run(message, state, None, pool, {}, manager, ns()))
    go()
    assert len(launched) == 1


def test_only_a_text_of_no_variants_is_the_same_for_everyone():
    photo = Message(None)
    photo.caption = "Добрый день"
    assert mailing._same_text(Message("Добрый день"), None) and mailing._same_text(photo, None)
    assert not mailing._same_text(Message("{Добрый день|Здравствуйте}"), None)
    assert not mailing._same_text(Message(None), None)  # a bare photo: no text to vary
    spun = Message(None)
    spun.caption = "{Добрый день|Здравствуйте}"
    assert not mailing._same_text(Message(None), [Message(None), spun])  # an album's caption counts


def test_a_link_under_a_media_s_caption_is_warned_of_too():
    message = Message("")
    message.entities, message.caption_entities = [], [ns(type="text_link")]  # an empty list: the caption's still read
    assert mailing._has_link(message, None)


def test_variant_b_s_link_is_warned_of_though_a_s_went_as_it_is(monkeypatch):
    async def content(message, album):
        return ns(text="https://x.y", media=None, cleanup=lambda: None)

    monkeypatch.setattr(mailing, "build_content", content)
    state = State({"recipients": ["@a"], "skip": False, "limit": None, "ab": "A", "link_ok": True},
                  mailing.PmMailing.message)
    manager = ns(active=False, project_id=1)
    a = Message("{A|a}: https://x.y", chat_id=8)
    a.entities = [ns(type="url")]
    asyncio.run(mailing.mail_run(a, state, None, ns(storage=ns(home=None)), {}, manager, ns()))
    assert state.data["ab"] == "B" and not state.data["link_ok"]

    b = Message("{B|b}: https://x.y", chat_id=8)
    b.entities = [ns(type="url")]
    asyncio.run(mailing.mail_run(b, state, None, ns(storage=ns(home=None)), {}, manager, ns()))
    assert b.texts == [mailing.LINK_WARNING] and state.data["link_ok"] is True
    assert button_texts(b.answers[0][1]) == ["✖️ Отмена"]  # no 🆎 while B is awaited: it would start A anew
    mailing._drop_a(8)


def test_the_inactive_take_no_place_in_the_limit_and_it_is_said(tmp_path):
    """[limits] inactive_days: a base's people offline longer (or hidden longer than a month) left out before the
    limit; a list's line kept."""
    from datetime import datetime, timedelta, timezone

    def ago(days):
        return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    people = [{"user_id": 1, "access_hash": 1, "last_active": ago(40)}, {"user_id": 2, "access_hash": 2,
              "last_active": None}, {"user_id": 3, "access_hash": 3, "last_active": ago(2)}, "@list"]
    said = []

    async def say(text):
        said.append(text)

    instance = _Plain()
    instance.settings = ns(cross_project_days=0, inactive_days=30)
    picked, why = asyncio.run(mailing.pick_recipients({"recipients": people, "skip": False, "limit": 1}, instance,
                                                      ns(storage=ns(home=str(tmp_path))), say))
    assert why is None and [p if isinstance(p, str) else p["user_id"] for p in picked] == [3]
    assert f"{mailing.INACTIVE_SKIPPED.format(days=30)}: 2" in said


def test_a_mailing_shows_its_summary_and_runs_only_on_its_go(monkeypatch):
    """The last step: whom, how many, the hypothesis, once or daily, the text — ▶️ Запустить runs it, once, only at its
    step and with the slot free (else said, the summary stays); ✖️ lets what it holds go."""
    from bot.routers import _common, menu
    from bot.states import PmMailing

    launched, cleaned = [], []

    async def launch(*args, **kwargs):
        launched.append(args)

    async def content(message, album):
        return ns(text="{Привет|Здравствуйте}", media=[1], cleanup=lambda: cleaned.append(1))

    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (_Plain(), None))
    monkeypatch.setattr(mailing, "build_content", content)
    monkeypatch.setattr(mailing, "launch", launch)
    pool, manager = ns(storage=ns(home=None)), ns(active=False, project_id=1, label="")

    def ask(chat):
        state = State({"recipients": ["@a", "@b"], "skip": False, "limit": None, "spin_ok": True, "link_ok": True},
                      PmMailing.message)
        message = Message("{Привет|Здравствуйте}", chat_id=chat)
        asyncio.run(mailing.mail_run(message, state, None, pool, {}, manager, ns()))
        return state, message

    state, message = ask(5)
    text, markup = message.answers[-1]
    assert text.startswith("<b>📨 Рассылка в ЛС</b> — проверьте и запустите:")
    assert "получателей <b>2</b>" in text and "🧪 Без гипотезы" in text and mailing.DAILY_NO in text
    assert "✉️ «{Привет|Здравствуйте}» + медиа: 1" in text
    assert button_texts(markup) == ["▶️ Запустить", "✖️ Отмена"] and state.state == PmMailing.confirm
    run = ChoiceCB.unpack(markup.inline_keyboard[0][0].callback_data)
    assert launched == []  # nothing goes before ▶️

    busy = Callback(message=Message(chat_id=5))
    asyncio.run(mailing.run_go(busy, run, state, ns(active=True, label="Прогрев", project_id=1)))
    assert busy.alert and launched == [] and state.state == PmMailing.confirm  # the slot busy: said, it waits

    elsewhere = Callback(message=Message(chat_id=5))
    asyncio.run(mailing.run_go(elsewhere, run, State(state=PmMailing.path), manager))
    assert elsewhere.alerts == [_common.STALE_BUTTON] and launched == []  # another step: an old summary's ▶️

    tap = Callback(message=Message(chat_id=5))
    asyncio.run(mailing.run_go(tap, run, state, manager))
    assert len(launched) == 1 and state.state is None and tap.message.markups == [None]  # one run, its ▶️ gone

    state, summary = ask(7)  # a summary left too long: its people were counted then — nothing runs, it is said
    old = Callback(message=Message(chat_id=7))
    old.message.date -= datetime.timedelta(minutes=11)
    cleaned.clear()
    asyncio.run(mailing.run_go(old, run, state, manager))
    assert old.alert == mailing.SUMMARY_STALE and len(launched) == 1 and cleaned == [1] and state.state is None
    assert _common.take_go(7) is None and button_texts(old.message.markups[-1]) == ["⬅️ 📣 Рассылки"]
    cleaned.clear()

    state, _ = ask(6)  # ✖️ under the summary: the form left, the content let go
    asyncio.run(menu.cancel_button(Callback(message=Message(chat_id=6)), ChoiceCB(scope="cancel",
                                   value="PmMailing.confirm"), state, manager=manager))
    assert cleaned == [1] and _common.take_go(6) is None and len(launched) == 1
