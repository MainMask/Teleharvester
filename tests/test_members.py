"""Offline tests for scraper.members: a group's member list into a participants base."""

import asyncio
import types
from types import SimpleNamespace as ns

import pytest
from telethon.errors import ChatAdminRequiredError, FloodWaitError
from telethon.sessions import StringSession
from telethon.sync import TelegramClient
from telethon.tl.types import InputPeerUser, User

import scraper.members as members
import scraper.scrape as scrape
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from modules import parquet_db, scraped_files
from scraper.config import Credentials
from scraper.members import MembersParams
from scraper.errors import ScrapeError

import conftest
from fakes import Bot, Message, State, button_texts

_HASH = 2**60 + 3  # beyond float64's exact range


def _user(uid, **kw):
    return User(id=uid, access_hash=_HASH + uid, username=kw.get("username"),
                first_name=kw.get("first_name", f"U{uid}"), last_name=None,
                bot=kw.get("bot", False), deleted=kw.get("deleted", False))


class _Listing:
    """What iter_participants returns: an async iterator whose .total is set once iterated."""

    def __init__(self, users, total):
        self._users, self._total, self.total = users, total, None

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        self.total = self._total
        for user in self._users:
            yield user


class FakeClient:
    chats: dict = {}       # chat arg -> (plain listing, total, {search char: users}) or an exception
    instances: list = []

    def __init__(self, *a, **k):
        type(self).instances.append(self)

    async def connect(self):
        pass

    async def is_user_authorized(self):
        return True

    async def get_me(self):
        return types.SimpleNamespace(id=4242)

    async def disconnect(self):
        pass

    async def get_input_entity(self, arg):
        return arg

    def iter_participants(self, entity, search=None):
        spec = self.chats[entity]
        if isinstance(spec, Exception):
            raise spec
        plain, total, by_char = spec
        return _Listing(plain if search is None else by_char.get(search, []), total)


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(scrape, "TelegramClient", FakeClient)
    FakeClient.instances = []
    return FakeClient


def _run(tmp_path, chats, **kw):
    return members.run(Credentials(1, "h", ""),
                       MembersParams(chats=chats, name="grp", out_dir=tmp_path, **kw))


def test_lists_members_skipping_bots_deleted_and_self(fake, tmp_path):
    fake.chats = {"@grp": ([_user(1, username="ann"), _user(2, bot=True), _user(3, deleted=True),
                            _user(4242), _user(5)], 5, {})}
    path, problems = _run(tmp_path, ["@grp"])

    rows = {r["user_id"]: r for r in parquet_db.load(str(path))}  # what the mailing reads
    assert set(rows) == {1, 5} and problems == []
    assert rows[1]["access_hash"] == _HASH + 1 and rows[1]["username"] == "ann"
    assert rows[1]["owner_id"] == 4242 and rows[1]["group"] == "@grp"
    assert path.name == "grp_participants_members.parquet"


def test_a_member_s_premium_is_kept(fake, tmp_path):
    premium = _user(1)
    premium.premium = True
    fake.chats = {"@grp": ([premium, _user(5)], 2, {})}
    path, _ = _run(tmp_path, ["@grp"])
    rows = {r["user_id"]: r for r in parquet_db.load(str(path))}
    assert rows[1]["premium"] is True and rows[5]["premium"] is False


def test_name_search_fills_in_past_the_listing_limit(fake, tmp_path):
    # the plain listing stops at 2 of 4; searching names reaches the rest (dupes ignored)
    fake.chats = {"@big": ([_user(1), _user(2)], 4,
                           {"a": [_user(2), _user(3)], "b": [_user(4)], "c": [_user(9)]})}
    calls = []
    path, problems = _run(tmp_path, ["@big"], on_progress=lambda d, t: calls.append((d, t)))

    assert {r["user_id"] for r in parquet_db.load(str(path))} == {1, 2, 3, 4}
    assert problems == []  # all 4 found: the search stopped before "c"
    assert calls[-1] == (4, 4)


def test_incomplete_listing_is_reported(fake, tmp_path):
    fake.chats = {"@big": ([_user(1)], 3, {})}
    _, problems = _run(tmp_path, ["@big"])
    assert problems == [("@big", "Telegram отдал 1 из 3 участников")]


def test_hidden_list_is_reported_and_the_next_chat_still_runs(fake, tmp_path):
    fake.chats = {"@chan": ChatAdminRequiredError(request=None), "@grp": ([_user(1)], 1, {})}
    path, problems = _run(tmp_path, ["@chan", "@grp"])

    assert {r["user_id"] for r in parquet_db.load(str(path))} == {1}
    assert problems[0][0] == "@chan" and "только админам" in problems[0][1]


def test_flood_wait_keeps_what_was_listed(fake, tmp_path):
    fake.chats = {"@a": ([_user(1)], 1, {}), "@b": FloodWaitError(request=None, capture=900),
                  "@c": ([_user(3)], 1, {})}
    path, problems = _run(tmp_path, ["@a", "@b", "@c"])

    assert {r["user_id"] for r in parquet_db.load(str(path))} == {1}  # @c skipped after the wait
    assert problems == [("@b", "FLOOD_WAIT 900 с — остановлено, остальное пропущено")]


def test_nobody_listed_writes_no_file(fake, tmp_path):
    fake.chats = {"@chan": ChatAdminRequiredError(request=None)}
    path, problems = _run(tmp_path, ["@chan"])
    assert path is None and len(problems) == 1 and not list(tmp_path.iterdir())


def test_the_base_is_offered_to_the_mailing(fake, tmp_path, monkeypatch):
    fake.chats = {"@grp": ([_user(1), _user(2)], 2, {})}
    path, _ = _run(tmp_path, ["@grp"])
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    # the project's base, named after it
    assert scraped_files.project_files("grp", kinds=("participants",)) == [(str(path), "participants · members · 2")]


# --- the bot flow -------------------------------------------------------------------------


def test_bot_flow_runs_with_progress_and_sends_the_base(monkeypatch, tmp_path):
    import asyncio

    from bot.routers import scraping as router
    from bot.services import scraping
    from bot.services.jobs import JobManager

    base = tmp_path / "grp_participants_members.parquet"
    base.write_bytes(b"x")
    manager, seen = JobManager(), []

    async def do_members(creds, params):
        params.on_progress(1, 2)
        seen.append((params.chats, params.name, manager.progress.render(manager.label)))
        return base, [("@chan", "the member list is hidden or admins-only")]

    monkeypatch.setattr(scraping, "do_members", do_members)
    monkeypatch.setattr(router.members, "build_credentials", lambda client: None)
    pool = WorkerPool(types.SimpleNamespace(  # one worker: the account
        sessions=[object()], jsessions_paths={}, get_session_path=lambda c: "sessions/w.jsession"))

    bot, state = Bot(), State()
    state.data.update(account="sessions/w.jsession", only_project="grp")
    msg = Message("@grp, @chan", bot=bot)
    asyncio.run(router.members.members_chats(msg, state, pool, None, manager))  # manager: the scraper slot

    [(chats, name, popup)] = seen
    assert chats == ["@grp", "@chan"] and name == "grp" and "1 / 2" in popup
    button = msg.answers[0][1].inline_keyboard[0][0]
    assert button.text == "📊 Прогресс" and button.callback_data.endswith(f":{manager.key}")  # this slot's
    assert msg.sent[0].markups[-1] is None and not manager.active and manager.progress is None
    assert [document.path for document in bot.documents] == [str(base)]
    assert any("@chan" in text for text, _ in msg.answers)  # the problem is shown


def test_a_project_s_members_are_its_base(monkeypatch, tmp_path):
    import asyncio

    from bot.routers import scraping as router
    from bot.services import scraping
    from bot.services.jobs import JobManager

    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    base = tmp_path / "Green_participants_members.parquet"
    base.write_bytes(b"x")  # collected before: replaced, and the operator is told so
    manager, seen = JobManager(), []

    async def do_members(creds, params):
        seen.append(params.name)
        return base, []

    monkeypatch.setattr(scraping, "do_members", do_members)
    monkeypatch.setattr(router.members, "build_credentials", lambda client: None)
    pool = WorkerPool(types.SimpleNamespace(  # one worker: the account, taken at once
        sessions=[object()], jsessions_paths={}, get_session_path=lambda c: "sessions/w.jsession"))

    bot, state = Bot(), State()
    card = Message("", bot=bot)
    project = types.SimpleNamespace(name="Green")
    deps = {"pool": pool, "personal": None, "scrapes": manager}
    asyncio.run(router.members.members_project(card, state, project, deps))
    # collected before: the new members are added to it
    assert "База ляжет в проект «Green» — новые участники добавятся к его базе, повторы не дублируются." \
        in card.answers[-1][0]

    msg = Message("@grp", bot=bot)
    asyncio.run(router.members.members_chats(msg, state, pool, None, manager))
    assert seen == ["Green"]  # no name asked: the project's
    assert "База — в проекте «Green»" in msg.answers[-1][0]


def test_bot_rejects_an_empty_group_list():
    import asyncio

    from bot.routers import scraping as router
    from bot.states import Members

    state = State()
    state.state = Members.chats
    msg = Message(" , ")
    asyncio.run(router.members.members_chats(msg, state, None, None, None))
    assert state.state == Members.chats and "Не вижу ни одного канала или группы" in msg.answers[0][0]

    junk = Message("@grp, —")  # never asked on an account: typed again
    asyncio.run(router.members.members_chats(junk, state, None, None, None))
    assert junk.answers[0][0].startswith("Не похоже на канал: «—»") and "chats" not in state.data


# --- ⏹: a stop keeps what is listed -----------------------------------------------------------

class _SlowListing(_Listing):
    """Lists one member, then a long wait: a stop must not wait for it."""

    async def _gen(self):
        import asyncio

        self.total = self._total
        yield self._users[0]
        await asyncio.sleep(3600)


def test_a_stop_keeps_the_members_listed_so_far(fake, tmp_path, monkeypatch):
    import threading

    slow = _SlowListing([_user(1)], 5)
    fake.chats = {"@slow": None, "@next": ([_user(2)], 1, {})}
    monkeypatch.setattr(FakeClient, "iter_participants",
                        lambda self, entity, search=None: slow if entity == "@slow" else
                        _Listing(*fake.chats[entity][:2]))
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()

    path, problems = _run(tmp_path, ["@slow", "@next"], stop=stop)  # ~1 s, not an hour
    assert {r["user_id"] for r in parquet_db.load(str(path))} == {1}  # @next not reached
    assert problems == [("@slow", "остановлено — собранные участники сохранены")]


def test_bot_members_stop_says_the_base_is_saved(monkeypatch, tmp_path):
    import asyncio

    from bot.callbacks import ChoiceCB
    from bot.routers import menu
    from bot.routers import scraping as router
    from bot.services import scraping
    from bot.services.jobs import JobManager

    base = tmp_path / "grp_participants_members.parquet"
    base.write_bytes(b"x")

    scrapes = JobManager()

    async def do_members(creds, params):
        await menu.stop_job(types.SimpleNamespace(answer=_noop),  # the operator's ⏹
                               ChoiceCB(scope="scrape_stop", value=str(scrapes.key)),
                                                                       conftest.Workspaces(scrapes=scrapes))
        assert params.stop.is_set()
        return base, [("@grp", "остановлено — собранные участники сохранены")]

    monkeypatch.setattr(scraping, "do_members", do_members)
    monkeypatch.setattr(router.members, "build_credentials", lambda client: None)
    pool = WorkerPool(types.SimpleNamespace(
        sessions=[object()], jsessions_paths={}, get_session_path=lambda c: "sessions/w.jsession"))
    bot, state = Bot(), State()
    state.data.update(account="sessions/w.jsession", chats="@grp")
    msg = Message("grp", bot=bot)
    state.data["only_project"] = "grp"
    asyncio.run(router.members._members_go(msg, state, "grp", pool, None, scrapes))

    assert button_texts(msg.answers[0][1]) == ["📊 Прогресс", "⏹ Стоп"]
    assert [document.path for document in bot.documents] == [str(base)]
    assert msg.answers[-1][0].startswith("⏹ Сбор участников остановлен")
    assert not scrapes.active  # the slot (and its ⏹) is free


async def _noop(*a, **k):
    pass


def test_bot_members_on_a_logged_out_account_reports_instead_of_exiting(monkeypatch):
    """connect() raises ScrapeError on a dead session: reported, the slot freed."""
    import asyncio

    from bot.routers import scraping as router
    from bot.services import scraping
    from bot.services.jobs import JobManager

    async def do_members(creds, params):
        raise ScrapeError("the worker's session is no longer authorized - re-add the account")

    monkeypatch.setattr(scraping, "do_members", do_members)
    monkeypatch.setattr(router.members, "build_credentials", lambda client: None)
    pool = WorkerPool(types.SimpleNamespace(
        sessions=[object()], jsessions_paths={}, get_session_path=lambda c: "sessions/w.jsession"))
    bot, state, manager = Bot(), State(), JobManager()
    state.data.update(account="sessions/w.jsession", chats="@grp")
    msg = Message("grp", bot=bot)
    state.data["only_project"] = "grp"
    asyncio.run(router.members._members_go(msg, state, "grp", pool, None, manager))

    assert "no longer authorized" in msg.answers[-1][0]
    assert not manager.active


def test_bot_members_wont_run_on_a_worker_in_a_bot_job(monkeypatch):
    import asyncio

    from bot.routers import scraping as router
    from bot.services import scraping
    from bot.services.jobs import JobManager

    calls = []

    async def do_members(creds, params):
        calls.append(params)
        return None, []

    monkeypatch.setattr(scraping, "do_members", do_members)
    monkeypatch.setattr(router.members, "build_credentials", lambda client: None)
    pool = WorkerPool(types.SimpleNamespace(
        sessions=[object()], jsessions_paths={}, get_session_path=lambda c: "sessions/w.jsession"))
    pool.in_job = pool.workers  # a mailing runs on it
    bot, state, scrapes = Bot(), State(), JobManager()
    state.data.update(account="sessions/w.jsession", chats="@grp")
    msg = Message("grp", bot=bot)
    state.data["only_project"] = "grp"
    asyncio.run(router.members._members_go(msg, state, "grp", pool, None, scrapes))

    assert calls == [] and msg.answers[-1][0] == router.common.WORKER_BUSY and not scrapes.active


def test_private_chat_has_no_member_list(fake, tmp_path, monkeypatch):
    class UserClient(FakeClient):
        async def get_input_entity(self, arg):
            return InputPeerUser(5, 1)

    monkeypatch.setattr(scrape, "TelegramClient", UserClient)
    path, problems = _run(tmp_path, ["@bob"])
    assert path is None and problems == [("@bob", "у личного чата нет списка участников")]


def test_stop_works_while_connecting(fake, tmp_path, monkeypatch):
    import asyncio
    import threading

    class Hanging(FakeClient):
        async def connect(self):
            await asyncio.sleep(60)  # a dead proxy: Telethon retries for hours

    monkeypatch.setattr(scrape, "TelegramClient", Hanging)
    stop = threading.Event()
    threading.Timer(0.1, stop.set).start()
    path, problems = _run(tmp_path, ["@grp"], stop=stop)
    assert path is None and problems == [("@grp", "остановлено до начала сбора")]


def test_an_unknown_chat_is_reported_in_the_operator_s_words(fake, tmp_path, monkeypatch):
    class UnknownClient(FakeClient):
        async def get_input_entity(self, arg):
            raise ValueError(f'No user has "{arg[1:]}" as username')

    monkeypatch.setattr(scrape, "TelegramClient", UnknownClient)
    path, problems = _run(tmp_path, ["@nope"])
    assert path is None and problems == [("@nope", "нет такого username")]


def test_bot_report_names_the_chats_by_their_titles(monkeypatch, tmp_path):
    import asyncio

    from bot.routers import scraping as router
    from bot.services import scraping
    from bot.services.jobs import JobManager

    base = tmp_path / "grp_participants_members.parquet"
    base.write_bytes(b"x")

    async def do_members(creds, params):
        return base, [("@chan", "список участников скрыт")]

    monkeypatch.setattr(scraping, "do_members", do_members)
    monkeypatch.setattr(router.members, "build_credentials", lambda client: None)
    pool = WorkerPool(types.SimpleNamespace(
        sessions=[object()], jsessions_paths={}, get_session_path=lambda c: "sessions/w.jsession"))
    from modules import projects
    from scraper.channels import ChatInfo

    projects.add("grp", [])  # the groups' check named them on the project
    projects.remember("grp", [ChatInfo("@grp", "«Группа»", None), ChatInfo("@chan", "«Канал»", None, -1007, "chan")])
    state = State()
    state.data.update(account="sessions/w.jsession", chats="@grp, @chan", only_project="grp")
    msg = Message("grp", bot=Bot())
    asyncio.run(router.members._members_go(msg, state, "grp", pool, None, JobManager()))
    # one block each, as on the project's card, with why
    assert ("⚠️ Не всё удалось собрать:\n\n1. «Канал»\n👤 @chan · 🆔 <code>-1007</code>\n⚠️ список участников скрыт"
            in [t for t, _ in msg.answers])


# --- collected again: added to the base, never in its place ------------------------------------

def test_members_collected_again_are_added_to_the_base(fake, tmp_path, monkeypatch):
    fake.chats = {"@one": ([_user(1, username="ann"), _user(2)], 2, {})}
    path, _ = _run(tmp_path, ["@one"])
    fake.chats = {"@two": ([_user(2, username="bob"), _user(3)], 2, {})}  # 2: in both groups
    again, _ = _run(tmp_path, ["@two"])

    assert again == path
    rows = {r["user_id"]: r for r in parquet_db.load(str(path))}
    assert sorted(rows) == [1, 2, 3]  # one row each
    assert rows[2]["username"] == "bob" and rows[2]["group"] == "@two"  # as listed now
    assert rows[1]["owner_id"] == rows[3]["owner_id"] == 4242  # Owner ID: each row's own
    monkeypatch.setattr(scraped_files, "BASES_DIR", str(tmp_path))
    assert scraped_files.row_count(path) == 3


def test_an_unreadable_base_is_replaced_by_the_new_members(fake, tmp_path):
    (tmp_path / "grp_participants_members.parquet").write_bytes(b"half-written")
    fake.chats = {"@one": ([_user(1)], 1, {})}
    path, problems = _run(tmp_path, ["@one"])
    assert [r["user_id"] for r in parquet_db.load(str(path))] == [1]
    assert any(where == "grp_participants_members.parquet" and "перенесена" in why for where, why in problems)
    # not lost: kept aside, as 🧹 Очистить базу keeps a cleared one
    assert (tmp_path / "grp_previous" / "grp_participants_members.parquet").read_bytes() == b"half-written"


def test_a_write_that_dies_midway_leaves_the_base_as_it_was(fake, tmp_path, monkeypatch):
    fake.chats = {"@one": ([_user(1, username="ann")], 1, {})}
    path, _ = _run(tmp_path, ["@one"])
    before = path.read_bytes()

    def killed(self, dest, *args, **kwargs):  # the process killed while writing the new base
        with open(dest, "wb") as fileobj:
            fileobj.write(b"half")
        raise MemoryError

    monkeypatch.setattr(members.pd.DataFrame, "to_parquet", killed)
    fake.chats = {"@two": ([_user(2, username="bob")], 1, {})}
    try:
        _run(tmp_path, ["@two"])
    except MemoryError:
        pass
    assert path.read_bytes() == before  # the members collected before are still there


class TestMembersStopLabel:
    def test_stopped_label_survives_next_job(self, monkeypatch):
        from bot.routers import scraping
        from bot.services import scraping as svc

        client = TelegramClient(StringSession(), 1, "x")
        path = "sessions/a.jsession"
        pool = WorkerPool(ns(sessions=[client], jsessions_paths={}, get_session_path=lambda c: path))

        scrapes = JobManager()

        async def stopped_members(creds, params):  # the operator pressed ⏹ mid-run
            await scrapes.stop()
            return "out/n_participants_members.parquet", []

        async def upload_while_next_job_starts(bot, chat_id, paths):
            # another scraper job takes the free slot meanwhile, with a ⏹ of its own
            assert scrapes.acquire("next", cancelable=False, timeout=0)
            scrapes.soft_stop()

        monkeypatch.setattr(svc, "do_members", stopped_members)
        monkeypatch.setattr(scraping.common, "send_files", upload_while_next_job_starts)

        m = Message()
        state = State({"account": path, "chats": "@g", "only_project": "n"})
        asyncio.run(scraping.members._members_go(m, state, "n", pool, None, scrapes))

        assert "остановлен" in m.texts[-1]


def test_a_member_s_last_online_as_far_as_their_privacy_shows_it():
    from datetime import datetime, timezone

    from telethon.tl.types import (UserStatusEmpty, UserStatusLastMonth, UserStatusLastWeek, UserStatusOffline,
                                   UserStatusRecently)

    from scraper.members import last_active

    now = datetime(2026, 11, 16, 12, 0, 0)
    was = datetime(2026, 11, 10, 8, 30, tzinfo=timezone.utc)
    # in UTC, as the scrape writes its dates: «📚 Вся база» sorts both kinds of base by them together
    assert last_active(types.SimpleNamespace(status=UserStatusOffline(was)), now) == "2026-11-10 08:30:00"
    assert last_active(types.SimpleNamespace(status=UserStatusOffline(was.astimezone())), now) == \
        "2026-11-10 08:30:00"
    assert last_active(types.SimpleNamespace(status=UserStatusRecently()), now) == "2026-11-16 12:00:00"
    assert last_active(types.SimpleNamespace(status=UserStatusLastWeek()), now) == "2026-11-09 12:00:00"
    assert last_active(types.SimpleNamespace(status=UserStatusLastMonth()), now) == "2026-10-17 12:00:00"
    assert last_active(types.SimpleNamespace(status=UserStatusEmpty()), now) is None  # hidden for long
    assert last_active(types.SimpleNamespace(status=None), now) is None
