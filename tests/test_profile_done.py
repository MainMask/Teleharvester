"""The profile / security ledger (modules/profile_done.py), the functions that mark it, the
avatar replacement, the picks without repeats and the CLI's worker picker."""

import asyncio
import contextlib
import datetime
import os
import types
from types import SimpleNamespace as ns

import pytest

from telethon.tl.functions.account import CheckUsernameRequest
from telethon.tl.functions.photos import DeletePhotosRequest, UploadProfilePhotoRequest
from telethon.tl.types import MessageActionChannelCreate, Photo

from bot.callbacks import ChoiceCB, FunctionCB
from bot.services.delegation import WorkerPool
from bot.states import ProfileText
from functions.base.telethon import TelethonFunction
from functions.changename import ChangeNameFunc
from functions.changeusername import ChangeUsernameFunc
from modules import content, json_file, profile_done

import conftest
from fakes import (Bot, Callback, Message, Session, State, Storage, button_texts, collect, full_user,
                   worker_pool)


def _jsession(user_id, first_name=None, last_name=None):
    return ns(account=ns(account=ns(user_id=user_id, first_name=first_name, last_name=last_name,
                                    username=None, phone_number="+1")))


def _storage(sessions, paths=None, names=None):
    """Workers as .jsessions: the one at path "w" is user id "w" (named names["w"], if given)."""
    @contextlib.asynccontextmanager
    async def ainitialize_session(session):
        yield

    paths, names = paths or {}, names or {}
    return ns(sessions=list(sessions), ainitialize_session=ainitialize_session,
              jsessions_paths={path: _jsession(path, *names.get(path, ())) for path in paths.values()},
              get_session_path=lambda session: paths.get(id(session)),
              remember_name=lambda session, first, last: None, home=conftest.home())


async def _quiet(text):
    pass


def _done():
    return profile_done.load()["done"]


# --- the ledger ------------------------------------------------------------------------------

def test_seed_marks_the_current_workers_once():
    profile_done.seed(["1", None, "2"])  # None: a StringSession, not tracked
    profile_done.seed(["3"])
    assert set(_done()) == {"1", "2"} and set(_done()["1"]) == set(profile_done.TRACKED)


def test_mark_dates_the_change_and_keeps_the_value():
    profile_done.mark("1", "ChangeBioFunc", "hi")
    profile_done.mark("2", "ClearPersonalChannelFunc")
    profile_done.mark(None, "ChangeBioFunc")
    assert _done() == {"1": {"ChangeBioFunc": datetime.date.today().isoformat()},
                       "2": {"ClearPersonalChannelFunc": datetime.date.today().isoformat()}}
    assert profile_done.used("ChangeBioFunc") == ["hi"]


def test_the_worker_is_its_user_id_not_its_file():
    storage = ns(jsessions_paths={"sessions/a.jsession": _jsession(42), "sessions/b.jsession": _jsession(42)})
    assert profile_done.worker_key(storage, "sessions/a.jsession") == "42"
    assert profile_done.worker_key(storage, "sessions/b.jsession") == "42"  # re-imported under another name
    assert profile_done.worker_key(storage, "sessions/x.session") is None
    assert profile_done.worker_key(storage, None) is None


def test_notes():
    ledger = {"done": {"1": {"ChangeBioFunc": "2026-10-07"}, "2": {"ChangeBioFunc": profile_done.SEEDED}}}
    status = {"b": "01.11.2026"}
    assert profile_done.notes("1", "a", "ChangeBioFunc", ledger, {"a"}, status) == ["✓ 07.10", "⛔"]
    assert profile_done.notes("2", "b", "ChangeBioFunc", ledger, set(), status) == ["✓", "🚫 до 01.11.2026"]
    assert profile_done.notes("1", "a", "ChangeNameFunc", ledger, set(), {"a": "active"}) == []
    assert profile_done.notes(None, "a", "ChangeBioFunc", ledger, set(), {}) == []


def test_pick_fresh_takes_the_least_used():
    assert profile_done.pick_fresh(["a", "b", "c"], ["a", "b"]) == "c"
    assert profile_done.pick_fresh(["a", "b"], ["a", "b", "a"]) == "b"
    assert profile_done.pick_fresh(["a"], ["a", "a"]) == "a"


# --- the functions mark it on success only ---------------------------------------------------

class _Session:
    """`bio`: the worker's; `channel`: the username of the channel in its profile (None: none)."""
    def __init__(self, error=None, bio="", channel=None):
        self.error, self.requests, self.bio, self.channel = error, [], bio, channel

    async def get_me(self):
        return ns(first_name="Acc", last_name=None)

    async def __call__(self, request):
        if self.error:
            raise self.error
        self.requests.append(request)
        if type(request).__name__ == "GetFullUserRequest":
            return full_user(self.bio, self.channel)


def test_bio_marks_the_changed_workers_only():
    from functions.changebio import ChangeBioFunc

    ok, failing = _Session(), _Session(error=RuntimeError("boom"))
    fn = ChangeBioFunc(_storage([ok, failing], {id(ok): "ok", id(failing): "failing"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, bio="hi"))
    assert set(_done()) == {"ok"}


@pytest.mark.parametrize("bio, channel, after", [
    pytest.param("old @chan123", "chan123", "hi @chan123", id="the-channel-s-link-kept"),
    pytest.param("old", "chan123", "hi", id="no-link-none-added"),
    pytest.param("old @chan123", None, "hi", id="no-channel"),
])
def test_a_new_bio_keeps_the_channel_s_username_at_its_end(bio, channel, after):
    """📺 put it there: a bio changed by 🪪 Профиль keeps it, as the warmup's does (📺 Убрать канал takes it out)."""
    from functions.changebio import ChangeBioFunc

    session = _Session(bio=bio, channel=channel)
    fn = ChangeBioFunc(_storage([session], {id(session): "ok"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, bio="hi"))
    assert session.requests[-1].about == after
    assert profile_done.used("ChangeBioFunc") == ["hi"]  # the text picked, not the link: a list's freshness


@pytest.mark.parametrize("bio, note", [
    pytest.param("x" * 61, "", id="fits"),
    pytest.param("x" * 62, " — обрезано до 61 симв.: в конце ссылка @chan123", id="cut"),
])
def test_a_bio_cut_to_fit_the_channel_s_link_is_said_so(bio, note):
    """A non-Premium bio is 70 characters: with « @chan123» (9) at its end, 61 are left for the text."""
    from functions.changebio import ChangeBioFunc

    session, reports = _Session(bio="old @chan123", channel="chan123"), []

    async def report(text):
        reports.append(text)

    fn = ChangeBioFunc(_storage([session], {id(session): "ok"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(report, bio=bio))
    assert session.requests[-1].about == f"{'x' * 61} @chan123"
    assert f"[Acc] bio изменено{note}" in reports
    assert profile_done.used("ChangeBioFunc") == [bio]  # the text picked: a list's freshness goes by it


class _Unreadable(_Session):
    """A worker whose profile can't be read (GetFullUser fails); its other requests go through."""
    async def __call__(self, request):
        if type(request).__name__ == "GetFullUserRequest":
            raise RuntimeError("no profile")
        return await super().__call__(request)


def test_a_bio_from_a_list_is_not_taken_by_a_worker_whose_profile_can_t_be_read(monkeypatch):
    from functions.changebio import ChangeBioFunc

    picks = []
    pick_fresh = profile_done.pick_fresh
    monkeypatch.setattr(profile_done, "pick_fresh", lambda values, taken: picks.append(1) or pick_fresh(values, taken))
    unreadable, ok = _Unreadable(), _Session()
    fn = ChangeBioFunc(_storage([unreadable, ok], {id(unreadable): "u", id(ok): "ok"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, bios=["a", "b"]))
    assert len(picks) == 1 and not unreadable.requests  # the readable worker's pick only


def test_the_channel_is_cleared_even_if_the_profile_can_t_be_read():
    from functions.clear_personal_channel import ClearPersonalChannelFunc

    session, reports = _Unreadable(), []

    async def report(text):
        reports.append(text)

    fn = ClearPersonalChannelFunc(_storage([session], {id(session): "w"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(report))
    assert [type(r).__name__ for r in session.requests] == ["UpdatePersonalChannelRequest"]
    assert "[Acc] канал убран из профиля, bio не проверено: no profile" in reports


def test_request_each_tells_success():
    ok, failing = _Session(), _Session(error=RuntimeError("boom"))
    fn = TelethonFunction(_storage([]), ns())
    assert asyncio.run(fn.request_each(ok, _quiet, object, "done", "failed")) is True
    assert asyncio.run(fn.request_each(failing, _quiet, object, "done", "failed")) is False


def test_request_each_counts_for_the_job_summary():
    from bot.services.progress import Progress

    ok, failing = _Session(), _Session(error=RuntimeError("boom"))
    fn = TelethonFunction(_storage([]), ns())
    fn.progress = Progress()
    for session in (ok, ok, failing):
        asyncio.run(fn.request_each(session, _quiet, object, "done", "failed"))
    assert (fn.progress.ok, fn.progress.failed) == (2, 1)


def test_request_each_goes_through_safe_call(monkeypatch):
    """A short FloodWait is waited out, a frozen worker is 🥶 at once — as any other job's request."""
    from telethon.errors import FloodWaitError, FrozenMethodInvalidError

    import functions.base.base as base

    async def no_sleep(seconds):
        pass

    monkeypatch.setattr(base.asyncio, "sleep", no_sleep)

    class Once(_Session):
        async def __call__(self, request):
            error, self.error = self.error, None
            return await (_Session(error=error) if error else super()).__call__(request)

    fn = TelethonFunction(_storage([]), ns())
    assert asyncio.run(fn.request_each(Once(error=FloodWaitError(request=None, capture=5)), _quiet, object,
                                       "done", "failed")) is True

    frozen = []

    async def mark_frozen(session):
        frozen.append(session)

    monkeypatch.setattr(fn, "_mark_frozen", mark_frozen)
    session = _Session(error=FrozenMethodInvalidError(request=None))
    assert asyncio.run(fn.request_each(session, _quiet, object, "done", "failed")) is False
    assert frozen == [session]


# --- no repeats: a list's / the folder's values go to the workers that do not have them -------

def test_bios_from_a_list_skip_the_ones_other_workers_have():
    from functions.changebio import ChangeBioFunc

    json_file.save(profile_done.PATH, {"done": {}, "values": {"ChangeBioFunc": {"old": "one"}}})
    b, c = _Session(), _Session()
    fn = ChangeBioFunc(_storage([b, c], {id(b): "b", id(c): "c"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, bios=["one", "two", "three"]))
    assert {b.requests[-1].about, c.requests[-1].about} == {"two", "three"}
    assert sorted(profile_done.used("ChangeBioFunc")) == ["one", "three", "two"]


def test_names_from_a_list_skip_the_ones_workers_have():
    from functions.changename import ChangeNameFunc

    old, new = _Session(), _Session()
    storage = _storage([new], {id(old): "old", id(new): "new"}, names={"old": ("Иван", "Петров")})
    fn = ChangeNameFunc(storage, ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, names=["Иван  Петров", "Анна"]))
    assert (new.requests[0].first_name, new.requests[0].last_name) == ("Анна", "")


def test_a_worker_that_can_t_be_polled_takes_no_name_from_the_list():
    from functions.changename import ChangeNameFunc

    class _Gone(_Session):
        async def get_me(self):
            raise ConnectionError("dead proxy")

    gone, ok = _Gone(), _Session()
    fn = ChangeNameFunc(_storage([gone, ok], {id(gone): "gone", id(ok): "ok"}), ns(profile_pause=[0]))
    fn.get_random_name = lambda names, taken: (next(n for n in names if n not in taken), None)  # the first free
    asyncio.run(fn.run(_quiet, names=["Анна", "Ольга"]))
    assert ok.requests[0].first_name == "Анна"  # not left to the one skipped


class _Gone(_Session):
    async def get_me(self):
        raise ConnectionError("dead proxy")


def _first_free(monkeypatch):
    """profile_done.pick_fresh as the first option nobody has: which worker takes which is then certain."""
    monkeypatch.setattr(profile_done, "pick_fresh", lambda options, taken: next(o for o in options if o not in taken))


def test_a_worker_that_can_t_be_polled_takes_no_bio_from_the_list(monkeypatch):
    from functions.changebio import ChangeBioFunc

    _first_free(monkeypatch)
    gone, ok = _Gone(), _Session()
    fn = ChangeBioFunc(_storage([gone, ok], {id(gone): "gone", id(ok): "ok"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, bios=["one", "two"]))
    assert ok.requests[-1].about == "one" and profile_done.used("ChangeBioFunc") == ["one"]


def test_a_worker_that_can_t_be_polled_takes_no_photo_from_the_folder(monkeypatch):
    from functions.change_profile_photo import ChangeProfilePhotoFunc

    os.makedirs(content.path("ru", "photos"))
    for name in ("a.jpg", "b.jpg"):
        with open(os.path.join(content.path("ru", "photos"), name), "wb") as fileobj:
            fileobj.write(b"x")
    _first_free(monkeypatch)

    class _GonePhoto(_PhotoSession):
        async def get_me(self):
            raise ConnectionError("dead proxy")

    gone, ok = _GonePhoto([]), _PhotoSession([])
    fn = ChangeProfilePhotoFunc(_storage([gone, ok], {id(gone): "gone", id(ok): "ok"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet))
    assert gone.requests == [] and profile_done.used("ChangeProfilePhotoFunc") == ["a.jpg"]


def test_photos_from_the_folder_skip_the_ones_other_workers_have(tmp_path, monkeypatch):
    from functions.change_profile_photo import ChangeProfilePhotoFunc

    os.makedirs(content.path("ru", "photos"))
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        with open(os.path.join(content.path("ru", "photos"), name), "wb") as fileobj:
            fileobj.write(b"x")
    json_file.save(profile_done.PATH, {"done": {}, "values": {"ChangeProfilePhotoFunc": {"old": "a.jpg"}}})

    set_to = []

    async def fake_set(session, pick, report):
        set_to.append(pick().rsplit("/", 1)[-1])

    fn = ChangeProfilePhotoFunc(_storage([object(), object()]), ns(profile_pause=[0]))
    fn.set_profile_photo = fake_set
    asyncio.run(fn.run(_quiet))
    assert sorted(set_to) == ["b.jpg", "c.jpg"]


# --- the avatar replaces the old ones -----------------------------------------------------------

class _PhotoSession(_Session):
    def __init__(self, photos, delete_error=None):
        super().__init__()
        self.photos, self.delete_error = photos, delete_error

    async def upload_file(self, path):
        return "file"

    async def get_profile_photos(self, entity):
        return [Photo(id=i, access_hash=0, file_reference=b"", date=None, sizes=[], dc_id=1) for i in self.photos]

    async def __call__(self, request):
        self.requests.append(request)
        if isinstance(request, UploadProfilePhotoRequest):
            self.photos.insert(0, 3)
            return ns(photo=ns(id=3))
        if self.delete_error:
            raise self.delete_error


def _set_photo(session, progress=None):
    from functions.change_profile_photo import ChangeProfilePhotoFunc

    fn = ChangeProfilePhotoFunc(_storage([session], {id(session): "w"}), ns(profile_pause=[0]))
    fn.progress = progress
    reports = []

    async def report(text):
        reports.append(text)

    asyncio.run(fn.run(report, photo_path="/x/avatar.jpg"))
    return reports


def test_new_avatar_first_then_the_old_ones_deleted():
    session = _PhotoSession([1, 2])
    reports = _set_photo(session)

    upload, delete = session.requests
    assert isinstance(upload, UploadProfilePhotoRequest) and isinstance(delete, DeletePhotosRequest)
    assert [photo.id for photo in delete.id] == [1, 2]
    assert reports == ["[Acc] фото загружено (/x/avatar.jpg), старых удалено: 2"]
    assert "ChangeProfilePhotoFunc" in _done()["w"]
    assert profile_done.used("ChangeProfilePhotoFunc") == ["avatar.jpg"]


def test_failed_deletion_is_reported_and_still_marked():
    from bot.services.progress import Progress

    progress = Progress()
    reports = _set_photo(_PhotoSession([1], delete_error=RuntimeError("flood")), progress)
    assert reports == ["[Acc] фото загружено (/x/avatar.jpg), старые не удалены: flood"]
    assert "ChangeProfilePhotoFunc" in _done()["w"]
    assert (progress.ok, progress.failed) == (1, 0)  # the avatar is set: a success, not an error


def test_no_old_avatar_nothing_deleted():
    session = _PhotoSession([])
    assert _set_photo(session) == ["[Acc] фото загружено (/x/avatar.jpg), старых удалено: 0"]
    assert len(session.requests) == 1


# --- the CLI picker ---------------------------------------------------------------------------

def test_parse_picks():
    from sessions import cli

    parse = cli.parse_picks
    assert parse("", 5) == [] and parse("  ", 5) == []  # Enter: back
    assert parse("all", 3) == [0, 1, 2]
    assert parse("1, 3,4-5", 5) == [0, 2, 3, 4]
    assert parse("6", 5) == [] and parse("0", 5) == [] and parse("x", 5) == [] and parse("new", 5) == []
    assert parse("3-2", 5) == []


class TestProfilePhotoSkipsHiddenFiles:
    def test_only_regular_visible_files(self, monkeypatch, tmp_path):
        from pathlib import Path

        from functions.change_profile_photo import ChangeProfilePhotoFunc
        from modules import content

        photos = Path(content.path("ru", "photos"))
        (photos / "sub").mkdir(parents=True)
        (photos / ".DS_Store").write_bytes(b"\x00")
        (photos / "a.jpg").write_bytes(b"jpg")

        fn = ChangeProfilePhotoFunc(Storage([object()] * 5), ns(delay=[0], worker_gap=[60], profile_pause=[0]))
        picked = []

        async def set_profile_photo(session, pick, report):
            picked.append(pick())

        fn.set_profile_photo = set_profile_photo
        _, report = collect()
        asyncio.run(fn.run(report))

        assert picked and all(p.endswith("a.jpg") for p in picked)


def test_changebio():
    from functions.changebio import ChangeBioFunc
    fn = ChangeBioFunc(Storage(), ns(delay=[0], worker_gap=[60], profile_pause=[0]))
    fn.sessions = [Session()]
    msgs, report = collect()
    asyncio.run(fn.run(report, bio="hello"))
    assert any("bio изменено" in m for m in msgs)


class TestChangePhotoFromChat:
    def test_photo_path_is_used_for_every_account(self, tmp_path, monkeypatch):
        from functions.change_profile_photo import ChangeProfilePhotoFunc

        monkeypatch.chdir(tmp_path)  # no photos folder here: none must be read
        storage = Storage()
        storage.sessions = [Session("A"), Session("B")]
        fn = ChangeProfilePhotoFunc(storage, ns(delay=[1], worker_gap=[60], profile_pause=[0]))
        used = []

        async def fake_set(session, pick, report):
            used.append((session.name, pick()))

        fn.set_profile_photo = fake_set
        msgs, report = collect()
        asyncio.run(fn.run(report, photo_path="/x/avatar.jpg"))

        assert used == [("A", "/x/avatar.jpg"), ("B", "/x/avatar.jpg")]
        assert not any("No photos" in m for m in msgs)

    def _upload(self, tmp_path, monkeypatch, message):
        from bot.routers import profile

        monkeypatch.setattr(profile, "PHOTO_TMP_DIR", str(tmp_path / "photo"))

        class _State:
            cleared = False

            async def get_data(self):
                return {}

            async def clear(self):
                _State.cleared = True

        class _Manager:
            active = False
            project_id = 0
            path_during_job = None

            async def run(self, bot, chat_id, pool, instance, bot_function, factory, *a, **kw):
                func = ns(run=None)

                async def fake_run(reporter, photo_path=None):
                    _Manager.path_during_job = photo_path
                    assert os.path.exists(photo_path)

                func.run = fake_run
                await factory(func, None)
                kw["cleanup"]()  # as JobManager: once the job is over
                return True

        state = _State()
        asyncio.run(profile.photo_upload(message, state, ns(), {"ChangeProfilePhotoFunc": object}, _Manager()))
        return state, _Manager

    def _msg(self, photo=None, document=None):
        class _DlBot(Bot):
            async def download(self, source, destination, timeout=None):
                with open(destination, "wb") as f:
                    f.write(b"img")

        msg = ns(photo=photo, document=document, chat=ns(id=1), bot=_DlBot(), replies=[])

        async def answer(text, **k):
            msg.replies.append(text)

        msg.answer = answer
        return msg

    def test_photo_is_downloaded_used_and_removed(self, tmp_path, monkeypatch):
        state, manager = self._upload(tmp_path, monkeypatch, self._msg(photo=[ns(), ns()]))

        assert state.cleared is True
        assert manager.path_during_job is not None
        assert not os.path.exists(manager.path_during_job)  # temp file cleaned after the job

    def test_a_download_cut_short_leaves_no_file(self, tmp_path, monkeypatch):
        msg = self._msg(photo=[ns()])

        async def download(source, destination, timeout=None):
            with open(destination, "wb") as f:
                f.write(b"im")  # a part, then the Bot API gives up
            raise TimeoutError("timed out")

        msg.bot.download = download
        state, manager = self._upload(tmp_path, monkeypatch, msg)
        assert manager.path_during_job is None and os.listdir(tmp_path / "photo") == []
        assert any("Не удалось скачать картинку" in r for r in msg.replies)

    def test_image_document_is_accepted(self, tmp_path, monkeypatch):
        _, manager = self._upload(tmp_path, monkeypatch, self._msg(document=ns(mime_type="image/png")))
        assert manager.path_during_job is not None

    def test_non_image_keeps_waiting(self, tmp_path, monkeypatch):
        msg = self._msg(document=ns(mime_type="application/pdf"))
        state, manager = self._upload(tmp_path, monkeypatch, msg)

        assert state.cleared is False
        assert manager.path_during_job is None
        assert any("Нужна картинка" in r for r in msg.replies)


def _launches(monkeypatch=None):
    """A JobManager stand-in: records the kwargs each launched run() got."""
    runs = []

    class _Manager:
        active = False

        async def run(self, bot, chat_id, pool, instance, bot_function, job, *labels, cleanup=None, only=None):
            async def run(report, **kwargs):
                runs.append(kwargs)

            await job(ns(run=run), None)

    return _Manager(), runs


@pytest.mark.parametrize("key, classname, file, launched", [
    pytest.param("name", "ChangeNameFunc", "Иван Петров\n\nАнна\n".encode(), {"names": ["Иван Петров", "Анна"]},
                 id="names"),
    pytest.param("username", "ChangeUsernameFunc", b"@one\ntwo\n", {"usernames": ["one", "two"]}, id="usernames"),
])
def test_a_list_from_a_sent_txt(key, classname, file, launched):
    from bot.routers import profile

    manager, runs = _launches()
    msg = Message(document=ns(file_id="f", file_size=20), file=file)
    asyncio.run(profile.text_list(msg, State({"pick_key": key}), ns(), {classname: object}, manager))
    assert runs == [launched]


def test_names_button_from_the_project_s_region_list(tmp_path, monkeypatch):
    from bot.routers import profile
    from modules import content

    os.makedirs(content.path("ru", ""))
    with open(content.path("ru", "names.txt"), "w", encoding="utf-8") as fileobj:
        fileobj.write("A\nB\nC\n")
    state = State()
    asyncio.run(profile.picker_start(Callback(), FunctionCB(key="name"), state, worker_pool()))
    _pick("all", state, worker_pool())
    callback = _pick("go", state, worker_pool())
    assert button_texts(callback.message.answers[0][1]) == ["📄 Из списка региона (3)", "✖️ Отмена"]

    manager, runs = _launches()
    asyncio.run(profile.text_from_file(Callback(), State({"pick_key": "name"}), worker_pool(),
                                       {"ChangeNameFunc": object}, manager))
    assert runs == [{"names": ["A", "B", "C"]}]


def test_typed_name_works_as_before():
    from bot.routers import profile

    manager, runs = _launches()
    asyncio.run(profile.text_typed(Message(text="Иван Петров"), State({"pick_key": "name"}), ns(),
                                   {"ChangeNameFunc": object}, manager))
    assert runs == [{"first_name": "Иван", "last_name": "Петров"}]


def test_empty_list_is_asked_again():
    from bot.routers import profile

    manager, runs = _launches()
    msg = Message(document=ns(file_id="f", file_size=2), file=b"\n\n")
    asyncio.run(profile.text_list(msg, State({"pick_key": "username"}), ns(), {"ChangeUsernameFunc": object}, manager))
    assert runs == [] and "нет ни одной строки" in msg.shown[0][0]


_A, _B = "sessions/a.session", "sessions/b.session"


def _pick(value, state, pool, manager=None, functions=None):
    from bot.routers import profile

    callback = Callback()
    asyncio.run(profile.workers_pick(callback, ChoiceCB(scope="wpick", value=value), state, pool,
                                     functions or {}, manager))
    return callback


def _seeded(*keys, **done):
    """A ledger already kept: these workers done by these functions ({key: [classnames]})."""
    from modules import json_file, profile_done

    json_file.save(profile_done.PATH, {"done": {key: dict.fromkeys(done.get(key, []), "2026-10-01") for key in keys},
                                       "values": {}})


def _jpool(*paths):
    """A pool of .jsession workers: sessions/a.session is user id "a", shown as @a."""
    pool = worker_pool(*paths)
    for path in paths:
        stem = os.path.basename(path).split(".")[0]
        pool.storage.jsessions_paths[path] = ns(account=ns(account=ns(
            user_id=stem, first_name=None, last_name=None, username=stem, phone_number="+1")))
    return pool


def test_picker_ticks_the_new_workers_and_toggles():
    from bot.routers import profile
    from bot.states import PickWorkers

    _seeded("a", "b", a=["ChangeNameFunc"])  # a: renamed before, b: new
    pool, state, callback = _jpool(_A, _B), State(), Callback()
    asyncio.run(profile.picker_start(callback, FunctionCB(key="name"), state, pool))
    text, markup = callback.message.shown[0]  # in the screen's place (Message keeps an edit as an answer)
    assert state.state == PickWorkers.marks and text.startswith("<b>✏️ Имя</b> — на каких воркерах? Отмечено: 1 из 2")
    assert button_texts(markup)[:2] == ["⬜ @a ✓ 01.10", "✅ @b"]
    assert "стр 1/1" not in button_texts(markup)  # one page: no paging

    edited = _pick("0", state, pool).message.edits[0]
    assert "Отмечено: 2 из 2" in edited[0] and button_texts(edited[1])[:2] == ["✅ @a ✓ 01.10", "✅ @b"]
    ASKED = "<b>✏️ Имя</b> — на каких воркерах? Отмечено:"
    assert _pick("none", state, pool).message.edits[0][0].startswith(f"{ASKED} 0 из 2")
    assert _pick("go", state, pool).alerts == ["Отметьте хотя бы одного воркера"]
    assert _pick("new", state, pool).message.edits[0][0].startswith(f"{ASKED} 1 из 2")
    assert _pick("all", state, pool).message.edits[0][0].startswith(f"{ASKED} 2 из 2")


def test_first_picker_marks_every_current_worker_done():
    from bot.routers import profile
    from modules import profile_done

    pool, callback = _jpool(_A, _B), Callback()
    asyncio.run(profile.picker_start(callback, FunctionCB(key="photo"), State(), pool))
    text, markup = callback.message.shown[0]
    assert "Все уже менялись" in text and button_texts(markup)[:2] == ["⬜ @a ✓", "⬜ @b ✓"]
    assert profile_done.load()["done"]["a"]["SetPasswordFunc"] == profile_done.SEEDED

    profile_done.seed(["c"])  # once only: a worker added later is new
    assert "c" not in profile_done.load()["done"]


def test_picker_notes_scraping_and_restricted_workers():
    from bot.routers import profile
    from modules import restricted_workers

    _seeded("a", "b")
    restricted_workers.save([_A])
    restricted_workers.save_status({_B: "01.11.2026"})
    pool, callback = _jpool(_A, _B), Callback()
    pool.scraping = ns(path=_B, label="B")
    asyncio.run(profile.picker_start(callback, FunctionCB(key="bio"), State(), pool))
    assert button_texts(callback.message.shown[0][1])[:2] == ["✅ @a ⛔", "✅ @b 🚫 до 01.11.2026 ⏳ занят парсингом"]


def test_picker_pages():
    from bot.routers import profile

    paths = [f"sessions/w{i:02}.session" for i in range(45)]
    _seeded(*[f"w{i:02}" for i in range(45)])
    pool, state, callback = _jpool(*paths), State(), Callback()
    asyncio.run(profile.picker_start(callback, FunctionCB(key="bio"), state, pool))
    buttons = button_texts(callback.message.shown[0][1])
    assert buttons[0] == "✅ @w00" and buttons[19] == "✅ @w19" and "📄 стр. 1/3" in buttons

    buttons = button_texts(_pick("next", state, pool).message.edits[0][1])
    assert buttons[0] == "✅ @w20" and "📄 стр. 2/3" in buttons
    _pick("prev", state, pool)
    buttons = button_texts(_pick("prev", state, pool).message.edits[0][1])  # wraps around to the last
    assert buttons[0] == "✅ @w40" and len([b for b in buttons if "@w" in b]) == 5
    assert _pick("page", state, pool).message.edits == []  # the page number is no button


def test_picked_workers_reach_the_job():
    from bot.routers import profile
    from bot.states import ProfileText

    _seeded("a", "b")
    pool, state = _jpool(_A, _B), State()
    asyncio.run(profile.picker_start(Callback(), FunctionCB(key="name"), state, pool))
    _pick("0", state, pool)
    callback = _pick("go", state, pool)
    assert state.state == ProfileText.text and "Пришлите имя" in callback.message.answers[0][0]

    seen = []

    class _Manager:
        active = False

        async def run(self, *args, only=None, **kw):
            seen.append(only)

    asyncio.run(profile.text_typed(Message(text="Иван"), state, pool, {"ChangeNameFunc": object}, _Manager()))
    assert seen == [[_B]]


def test_all_picked_runs_on_the_shown_workers_only():
    """«Все» is the workers the picker showed: one added meanwhile (by phone, tdata) was never picked."""
    from bot.routers import profile

    seen = []

    class _Manager:
        active = False

        async def run(self, *args, only=None, **kw):
            seen.append(only)

    _seeded("a", "b")
    pool, state = _jpool(_A, _B), State()
    functions = {"HideLastSeenFunc": object}
    asyncio.run(profile.picker_start(Callback(), FunctionCB(key="lastseen"), state, pool))
    _pick("go", state, pool, _Manager(), functions)
    assert seen == [[_A, _B]] and state.state is None


def test_delegate_keeps_only_the_picked_workers(monkeypatch):
    monkeypatch.setattr(WorkerPool, "_assert_workers", staticmethod(lambda sessions: None))
    pool = worker_pool("sessions/a.session", "sessions/b.session", "sessions/c.session")
    a, b, c = pool.workers
    pool.scraping = ns(path="sessions/c.session", label="C")  # not picked: no hold, no notice
    func, reports = ns(), []

    async def report(text):
        reports.append(text)

    async def job(f):
        pass

    ran = asyncio.run(pool.run(func, ns(risk="safe"), job, report, only=["sessions/b.session"]))
    assert ran is True and func.sessions == [b] and func.on_hold == [] and reports == []

    ran = asyncio.run(pool.run(func, ns(risk="safe", key="name"), job, report, only=["sessions/gone.session"]))
    assert ran is False and "недоступны" in reports[0]


def test_a_list_button_of_an_emptied_file_says_so(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from bot.routers import profile

    state = State({"pick_key": "name"})  # the region's names.txt: none (conftest's empty content folder)
    state.state = ProfileText.text
    manager, runs = _launches()
    callback = Callback()
    pool = SimpleNamespace(storage=SimpleNamespace(home=conftest.home()))
    asyncio.run(profile.text_from_file(callback, state, pool, {}, manager))
    assert runs == [] and "пуст или не найден" in callback.alerts[0]
    assert state.state == ProfileText.text  # a text or a .txt can still be sent


class TestGetRandomName:
    def test_single_token(self):
        assert ChangeNameFunc.get_random_name(["John"]) == ("John", None)

    def test_multi_token(self):
        assert ChangeNameFunc.get_random_name(["John Doe Smith"]) == ("John", "Doe Smith")


class TestChangeUsernameFileMode:
    def _run(self, sessions, usernames, held=None):
        storage = types.SimpleNamespace(sessions=list(sessions), usernames=held or {})
        settings = types.SimpleNamespace(delay=[1], profile_pause=[0])
        fn = ChangeUsernameFunc(storage, settings)

        reports, changed = [], []

        async def report(msg):
            reports.append(msg)

        async def fake_change(session, report_, username=None, base=None):
            changed.append(username)

        fn.change = fake_change
        asyncio.run(fn.run(report, usernames=usernames))
        return reports, changed

    @pytest.mark.parametrize("sessions, warned", [
        pytest.param(["s1", "s2", "s3"], True, id="fewer_usernames_warns_and_skips"),
        pytest.param(["s1", "s2"], False, id="counts_match_no_warning"),
    ])
    def test_usernames_against_accounts(self, sessions, warned):
        reports, changed = self._run(sessions, ["a", "b"])
        assert any("пропущен" in m for m in reports) == warned
        assert changed == ["a", "b"]

    def test_usernames_the_workers_hold_are_skipped(self):
        # the list sent again for new workers: the old ones hold its first lines (any case)
        reports, changed = self._run(["s1", "s2"], ["one", "TWO", "three", "four"],
                                     {"sessions/a": "One", "sessions/x": "two"})
        assert changed == ["three", "four"]
        assert "[i] пропущено username, уже занятых вашими воркерами: 2" in reports


class TestChangeUsernameBaseMode:
    class _Session:
        def __init__(self, taken, error=None):
            self.taken, self.error, self.set_to = taken, error, None

        async def get_me(self):
            return types.SimpleNamespace(first_name="Acc")

        async def __call__(self, request):
            if self.error:
                raise self.error
            if isinstance(request, CheckUsernameRequest):
                return request.username not in self.taken
            self.set_to = request.username  # UpdateUsernameRequest

    def _run(self, sessions, base):
        @contextlib.asynccontextmanager
        async def ainitialize_session(session):
            yield

        storage = types.SimpleNamespace(sessions=list(sessions), ainitialize_session=ainitialize_session,
                                        remember_username=lambda session, username: None,
                                        get_session_path=lambda session: None)
        fn = ChangeUsernameFunc(storage, types.SimpleNamespace(delay=[1], profile_pause=[0]))
        reports = []

        async def report(msg):
            reports.append(msg)

        asyncio.run(fn.run(report, base=base))
        return reports

    @staticmethod
    def _assert_suffixed(value, base):
        """value is base + a random 2-4 digit suffix (not the bare base, not sequential)."""
        assert value != base and value.startswith(base)
        suffix = value[len(base):]
        assert suffix.isdigit() and 2 <= len(suffix) <= 4

    @pytest.mark.parametrize("typed", ["CitadelCurator", " @CitadelCurator "], ids=["as_is", "leading_at_stripped"])
    def test_a_free_base_is_used(self, typed):
        s = self._Session(taken=set())
        self._run([s], typed)
        assert s.set_to == "CitadelCurator"

    def test_taken_base_gets_random_suffix(self):
        taken = {"CitadelCurator"}
        s = self._Session(taken=taken)
        self._run([s], "CitadelCurator")
        self._assert_suffixed(s.set_to, "CitadelCurator")
        assert s.set_to not in taken

    def test_accounts_get_distinct_names(self):
        sessions = [self._Session({"CitadelCurator"}) for _ in range(3)]
        self._run(sessions, "CitadelCurator")
        names = [s.set_to for s in sessions]
        assert len(set(names)) == 3  # distinct (the shared `used` set guarantees it)
        for name in names:
            self._assert_suffixed(name, "CitadelCurator")

    def test_base_on_sale_at_fragment_is_skipped(self):
        from telethon.errors import UsernamePurchaseAvailableError

        class OnSale(self._Session):
            async def __call__(self, request):
                if isinstance(request, CheckUsernameRequest) and request.username == "CitadelCurator":
                    raise UsernamePurchaseAvailableError(request)
                return await super().__call__(request)

        s = OnSale(taken=set())
        self._run([s], "CitadelCurator")
        self._assert_suffixed(s.set_to, "CitadelCurator")  # bare base on sale → a suffixed one

    def test_invalid_candidate_is_skipped(self):
        from telethon.errors import UsernameInvalidError

        class TooShort(self._Session):
            async def __call__(self, request):
                if isinstance(request, CheckUsernameRequest) and request.username == "abcd":
                    raise UsernameInvalidError(request)  # under 5 characters; a suffixed one is fine
                return await super().__call__(request)

        s = TooShort(taken=set())
        self._run([s], "abcd")
        self._assert_suffixed(s.set_to, "abcd")

    def test_check_error_is_reported(self):
        s = self._Session(taken=set(), error=RuntimeError("USERNAME_INVALID"))
        reports = self._run([s], "bad name")
        assert any("USERNAME_INVALID" in m for m in reports)
        assert not any("couldn't find" in m for m in reports)
        assert s.set_to is None


class TestClearPersonalChannel:
    class _Session:
        """`bio`: the worker's, `channel`: the username of the channel in its profile (None: none); the request named
        `fail` raises."""
        def __init__(self, error=None, bio="Hi @src24", channel="src24", fail=None):
            self.error, self.requests = error, []
            self.bio, self.channel, self.fail = bio, channel, fail

        async def get_me(self):
            return types.SimpleNamespace(first_name="Acc")

        async def __call__(self, request):
            if self.error:
                raise self.error
            self.requests.append(request)
            if type(request).__name__ == self.fail:
                raise RuntimeError("boom")
            if type(request).__name__ == "GetFullUserRequest":
                return types.SimpleNamespace(
                    chats=[types.SimpleNamespace(id=9, username="other"), types.SimpleNamespace(id=50,
                                                                                                username=self.channel)],
                    full_user=types.SimpleNamespace(about=self.bio, personal_channel_id=50 if self.channel else None))

        def names(self):
            return [type(request).__name__ for request in self.requests]

    def _run(self, sessions):
        @contextlib.asynccontextmanager
        async def ainitialize_session(session):
            yield

        storage = types.SimpleNamespace(sessions=list(sessions), ainitialize_session=ainitialize_session,
                                        get_session_path=lambda session: None)
        from functions.clear_personal_channel import ClearPersonalChannelFunc
        fn = ClearPersonalChannelFunc(storage, types.SimpleNamespace(delay=[1], profile_pause=[0]))
        reports = []

        async def report(msg):
            reports.append(msg)

        asyncio.run(fn.run(report))
        return reports

    def test_clears_every_account(self):
        sessions = [self._Session(), self._Session()]
        reports = self._run(sessions)

        assert all(s.names() == ["GetFullUserRequest", "UpdatePersonalChannelRequest", "UpdateProfileRequest"]
                   for s in sessions)
        assert all(s.requests[-1].about == "Hi" for s in sessions)  # its channel's @username out of the bio
        assert sum("канал убран из профиля, @src24 убран из bio" in m for m in reports) == 2

    @pytest.mark.parametrize("bio, channel", [
        pytest.param("Hi @src245", "src24", id="another-username"),
        pytest.param("Hi @src24", None, id="no-channel"),
        pytest.param(None, "src24", id="no-bio"),
        pytest.param("Hi\n", "src24", id="an-edge-s-space-only"),
        pytest.param("mail: info@src24", "src24", id="an-e-mail-s-end"),
    ])
    def test_a_bio_without_the_channel_is_left_alone(self, bio, channel):
        session = self._Session(bio=bio, channel=channel)
        reports = self._run([session])
        assert session.names() == ["GetFullUserRequest", "UpdatePersonalChannelRequest"]
        assert any(m.endswith("канал убран из профиля") for m in reports)

    def test_a_failed_bio_is_said_the_channel_is_off_all_the_same(self):
        reports = self._run([self._Session(fail="UpdateProfileRequest")])
        assert any("канал убран из профиля, bio не обновлено: boom" in m for m in reports)

    def test_error_is_reported(self):
        reports = self._run([self._Session(error=RuntimeError("boom"))])
        assert any("не удалось убрать канал: boom" in m for m in reports)


BIO_LAST = ["UpdatePersonalChannelRequest", "GetFullUserRequest", "UpdateProfileRequest"]  # the channel, its bio


class TestSetPersonalChannel:
    SOURCE = types.SimpleNamespace(id=7, title="Src", username="src", photo=types.SimpleNamespace(photo_id=11),
                                   noforwards=False)

    @staticmethod
    def message(id, action=None, forwarded=None, text="Пост"):
        """A channel's message as Telethon's: `forwarded` (channel id, post id) — a forward of that post."""
        fwd = types.SimpleNamespace(from_id=types.SimpleNamespace(channel_id=forwarded[0]), channel_post=forwarded[1]) \
            if forwarded else None
        return types.SimpleNamespace(id=id, action=action, fwd_from=fwd, message=text, photo=None, document=None,
                                     noforwards=False)

    class _Session:
        """Answers the flow's requests, each one logged; the request named `fail` raises. `owned`: the worker's public
        channels; `messages`: its channel's; `post`: get_messages' answer for the post (an exception: raised); `bio`:
        the worker's, `premium`: its Premium."""
        def __init__(self, source=None, fail=None, owned=(), messages=None, post=None, flood=None, bio="Hi",
                     premium=False):
            self.bio, self.premium = bio, premium
            self.source, self.fail, self.owned = source or TestSetPersonalChannel.SOURCE, fail, list(owned)
            self.flood = dict(flood or {})  # a request's FloodWait seconds, raised once
            self.messages = [TestSetPersonalChannel.message(1, MessageActionChannelCreate(title="x")),
                             TestSetPersonalChannel.message(2)] if messages is None else messages
            self.post = TestSetPersonalChannel.message(5) if post is None else post
            self.requests = []

        async def get_me(self):
            return types.SimpleNamespace(first_name="Acc")

        async def download_profile_photo(self, entity, file=None):
            return b"avatar" if getattr(entity.photo, "photo_id", None) else None

        async def upload_file(self, file):
            return types.SimpleNamespace(uploaded=file)

        async def get_messages(self, chat, limit=None, ids=None):
            if ids is not None:  # the post, asked before the run
                if isinstance(self.post, Exception):  # once: the check before the run fails, the run goes on
                    error, self.post = self.post, TestSetPersonalChannel.message(5)
                    raise error
                return self.post or None
            assert limit is None  # all of them
            return self.messages

        async def __call__(self, request):
            self.requests.append(request)
            name = type(request).__name__
            if name == self.fail:
                raise RuntimeError("boom")
            if name in self.flood:
                from telethon.errors import FloodWaitError
                raise FloodWaitError(request=None, capture=self.flood.pop(name))
            if name == "GetFullChannelRequest":
                chat = self.source if request.channel == "src" else request.channel
                about = "Src about" if chat is self.source else chat.about
                return types.SimpleNamespace(chats=[chat], full_chat=types.SimpleNamespace(id=chat.id, about=about))
            if name == "GetAdminedPublicChannelsRequest":
                return types.SimpleNamespace(chats=self.owned)
            if name == "CreateChannelRequest":
                return types.SimpleNamespace(chats=[types.SimpleNamespace(id=50, title=request.title, username=None)])
            if name == "GetFullUserRequest":
                return types.SimpleNamespace(users=[types.SimpleNamespace(premium=self.premium)],
                                             full_user=types.SimpleNamespace(about=self.bio))
            return True  # CheckUsernameRequest: free

        def names(self):
            return [type(request).__name__ for request in self.requests]

        def request(self, name):
            return next(r for r in self.requests if type(r).__name__ == name)

        def all(self, name):
            return [r for r in self.requests if type(r).__name__ == name]

    @pytest.fixture(autouse=True)
    def _worker(self, monkeypatch):
        monkeypatch.setattr(profile_done, "worker_key", lambda storage, path: "w")  # the ledger's key
        from modules import warmup
        monkeypatch.setattr(warmup, "unique_photo", lambda photo: ("unique", photo))  # no Pillow on fake bytes

    def _run(self, sessions, path=None, **kwargs):
        @contextlib.asynccontextmanager
        async def ainitialize_session(session):
            yield

        storage = types.SimpleNamespace(sessions=list(sessions), ainitialize_session=ainitialize_session,
                                        get_session_path=lambda session: path)
        from functions.set_personal_channel import SetPersonalChannelFunc
        fn = SetPersonalChannelFunc(storage, types.SimpleNamespace(delay=[1], profile_pause=[0]))
        reports = []

        async def report(msg):
            reports.append(msg)

        asyncio.run(fn.run(report, "https://t.me/src/5", **kwargs))
        return reports

    @staticmethod
    def _made(avatar="src:11", **fields):
        """The channel an earlier run made: in the ledger and the worker's."""
        profile_done.mark("w", "SetPersonalChannelFunc", {"id": 50, "avatar": avatar})
        return types.SimpleNamespace(**{"id": 50, "title": "Src", "about": "Src about", "username": "src24", **fields})

    def test_a_first_run_makes_the_channel_like_the_posts_one(self):
        session = self._Session()
        reports = self._run([session])

        assert session.names() == ["GetFullChannelRequest",  # the post checked once, before the run
                                   "GetFullChannelRequest", "CheckUsernameRequest", "CreateChannelRequest",
                                   "UpdateUsernameRequest", "EditPhotoRequest", "DeleteMessagesRequest",
                                   "ForwardMessagesRequest",
                                   "UpdatePersonalChannelRequest",  # the post last: the one a profile shows
                                   "GetFullUserRequest", "UpdateProfileRequest"]  # then the channel in the bio
        create = session.request("CreateChannelRequest")
        assert (create.title, create.about, create.broadcast) == ("Src", "Src about", True)
        assert session.request("UpdateUsernameRequest").username == "src"
        unique, photo = session.request("EditPhotoRequest").photo.file.uploaded
        assert unique == "unique" and photo.getvalue() == b"avatar"  # the source's, a little different per worker
        assert session.request("DeleteMessagesRequest").id == [2]  # «photo updated»; «channel created» can't go
        forward = session.request("ForwardMessagesRequest")
        assert (forward.from_peer, forward.id) == ("src", [5])
        assert profile_done.value("w", "SetPersonalChannelFunc") == {"id": 50, "avatar": "src:11", "username": "src"}
        assert session.request("UpdateProfileRequest").about == "Hi @src"
        assert any("канал @src создан и стоит в профиле, @src в bio" in m for m in reports)

    def test_own_values_win(self, tmp_path):
        picture = tmp_path / "a.jpg"
        picture.write_bytes(b"own")
        session = self._Session()
        self._run([session], title="Мой", about="", base="mine", photo_path=str(picture))

        create = session.request("CreateChannelRequest")
        assert (create.title, create.about) == ("Мой", "")  # "": no description
        assert session.request("UpdateUsernameRequest").username == "mine"
        assert session.request("EditPhotoRequest").photo.file.uploaded == ("unique", str(picture))
        assert profile_done.value("w", "SetPersonalChannelFunc")["avatar"].startswith("file:")

    def test_a_run_again_edits_the_channel_made_before(self):
        made = self._made(title="Old", about="old about")
        messages = [self.message(1, MessageActionChannelCreate(title="x")), self.message(4),
                    self.message(5, action=object())]
        session = self._Session(owned=[types.SimpleNamespace(id=9), made], messages=messages)
        reports = self._run([session])

        assert "CreateChannelRequest" not in session.names()
        assert session.request("EditTitleRequest").title == "Src"
        assert session.request("EditChatAboutRequest").about == "Src about"
        assert "UpdateUsernameRequest" not in session.names()  # src24: already on the post's channel's base
        assert "EditPhotoRequest" not in session.names()  # the same source photo as set before
        assert session.request("DeleteMessagesRequest").id == [4, 5]  # the old post, a «… changed»
        assert session.request("UpdatePersonalChannelRequest").channel is made
        assert any("канал @src24 обновлён и стоит в профиле" in m for m in reports)

    def test_the_same_post_unchanged_is_left_as_it_is(self):
        messages = [self.message(1, MessageActionChannelCreate(title="x")), self.message(8, forwarded=(7, 5))]
        session = self._Session(owned=[self._made()], messages=messages)
        reports = self._run([session])
        assert "ForwardMessagesRequest" not in session.names() and "DeleteMessagesRequest" not in session.names()
        assert session.names()[-3:] == BIO_LAST
        assert any("канал @src24 без изменений и стоит в профиле" in m for m in reports)  # nothing to do: said so

    def test_only_what_is_not_the_post_goes_when_the_post_is_the_same(self):
        messages = [self.message(1, MessageActionChannelCreate(title="x")), self.message(8, forwarded=(7, 5)),
                    self.message(9, action=object())]  # «title changed» after it: the post would not be the last
        session = self._Session(owned=[self._made(title="Old")], messages=messages)
        reports = self._run([session])
        assert session.request("DeleteMessagesRequest").id == [9] and "ForwardMessagesRequest" not in session.names()
        assert any("канал @src24 обновлён" in m for m in reports)  # its name was edited

    @pytest.mark.parametrize("copy", [
        pytest.param(dict(forwarded=(7, 5), text="Пост до правки"), id="the-original-edited-since"),
        pytest.param(dict(forwarded=(7, 4)), id="another-post"),
        pytest.param(dict(forwarded=(70, 5)), id="another-channel-s"),
    ])
    def test_a_post_not_the_same_is_forwarded_anew(self, copy):
        messages = [self.message(1, MessageActionChannelCreate(title="x")), self.message(8, **copy)]
        session = self._Session(owned=[self._made()], messages=messages)
        self._run([session])
        assert session.request("DeleteMessagesRequest").id == [8] and "ForwardMessagesRequest" in session.names()

    def test_another_source_photo_is_set_again(self):
        session = self._Session(owned=[self._made(avatar="src:99")])
        self._run([session])
        assert "EditPhotoRequest" in session.names()
        assert profile_done.value("w", "SetPersonalChannelFunc")["avatar"] == "src:11"

    def test_an_unchanged_name_and_description_are_left_alone_a_new_base_is_not(self):
        session = self._Session(owned=[self._made(username="other7")])
        self._run([session])

        assert "EditTitleRequest" not in session.names() and "EditChatAboutRequest" not in session.names()
        assert session.request("UpdateUsernameRequest").username == "src"  # another post's channel: its base

    def test_a_channel_gone_since_is_made_anew(self):
        self._made()  # in the ledger, but no longer the worker's
        session = self._Session(owned=[])
        self._run([session])
        assert "CreateChannelRequest" in session.names()
        assert "EditPhotoRequest" in session.names()  # a new channel: its avatar, whatever the old one had

    def test_names_and_descriptions_from_lists_differ_and_stay(self):
        sessions = [self._Session(), self._Session()]
        self._run(sessions, title=["A", "B"], about=["x", "y"])
        assert sorted(s.request("CreateChannelRequest").title for s in sessions) == ["A", "B"]
        assert sorted(s.request("CreateChannelRequest").about for s in sessions) == ["x", "y"]
        assert len([s.request("EditPhotoRequest") for s in sessions]) == 2  # each its own unique_photo

        again = self._Session(owned=[self._made(title="B", about="y")])
        self._run([again], title=["A", "B"], about=["x", "y"])
        assert "EditTitleRequest" not in again.names() and "EditChatAboutRequest" not in again.names()

    def test_a_source_without_a_photo_leaves_the_avatar_out(self):
        session = self._Session(source=types.SimpleNamespace(id=7, title="Src", username="src", photo=None,
                                                             noforwards=False))
        self._run([session])
        assert "EditPhotoRequest" not in session.names()
        assert session.names()[-3:] == BIO_LAST

    def test_a_source_without_a_username_needs_a_base(self):
        session = self._Session(source=types.SimpleNamespace(id=7, title="Src", username=None, photo=None,
                                                             noforwards=False))
        reports = self._run([session])
        assert "CreateChannelRequest" not in session.names()
        assert any("канал не установлен (канал поста): у канала поста нет username" in m for m in reports)

    @pytest.mark.parametrize("source, post, why", [
        pytest.param(types.SimpleNamespace(id=7, title="Src", username="src", photo=None, noforwards=True), None,
                     "в канале поста запрещена пересылка", id="channel-forbids"),
        pytest.param(None, types.SimpleNamespace(noforwards=True), "в канале поста запрещена пересылка",
                     id="post-forbids"),
        pytest.param(None, False, "такого поста нет", id="no-post"),
    ])
    def test_a_post_no_worker_could_forward_stops_the_run_at_once(self, source, post, why):
        sessions = [self._Session(source=source, post=post), self._Session(source=source, post=post)]
        reports = self._run(sessions)
        assert reports == [f"Каналы не установлены: {why} (https://t.me/src/5)"]  # said once
        assert not sessions[1].requests and "CreateChannelRequest" not in sessions[0].names()

    def test_a_check_that_failed_itself_holds_nothing_up(self):
        session = self._Session(post=ConnectionError("offline"))
        self._run([session])
        assert session.names()[-3:] == BIO_LAST

    @pytest.mark.parametrize("fail, step", [("UpdateUsernameRequest", "username"), ("EditPhotoRequest", "аватар"),
                                            ("ForwardMessagesRequest", "пересылка поста")])
    def test_a_half_made_channel_is_deleted(self, fail, step):
        failed, next_one = self._Session(fail=fail), self._Session()
        reports = self._run([failed, next_one])

        assert failed.names()[-2:] == [fail, "DeleteChannelRequest"]
        assert any(f"канал не установлен ({step}): boom" in m for m in reports)
        assert next_one.names()[-3:] == BIO_LAST  # the next worker still goes

    def test_a_worker_with_no_known_id_has_its_channel_edited_too(self, monkeypatch):
        monkeypatch.setattr(profile_done, "worker_key", lambda storage, path: None)  # a StringSession worker
        self._run([self._Session()], path="sessions/x.session")
        assert profile_done.value("sessions/x.session", "SetPersonalChannelFunc")["id"] == 50  # by its file

        again = self._Session(owned=[types.SimpleNamespace(id=50, title="Src", about="Src about", username="src")])
        self._run([again], path="sessions/x.session")
        assert "CreateChannelRequest" not in again.names()  # not another channel each run

    def test_a_short_flood_wait_is_waited_out_a_long_one_fails_the_worker(self, monkeypatch):
        import functions.base.base as base
        waits = []

        async def sleep(seconds):
            waits.append(seconds)

        monkeypatch.setattr(base.asyncio, "sleep", sleep)
        session = self._Session(flood={"CreateChannelRequest": 3})
        self._run([session])
        assert waits == [4] and session.names()[-3:] == BIO_LAST

        long_wait = self._Session(flood={"CreateChannelRequest": 9999})
        reports = self._run([long_wait])
        assert any("канал не установлен (создание канала): флуд-лимит 9999 с" in m for m in reports)

    @pytest.mark.parametrize("bio, old, limit, expected", [
        pytest.param(None, None, 70, "@src24", id="no-bio"),
        pytest.param("Hi", None, 70, "Hi @src24", id="appended"),
        pytest.param("Hi @SRC24", None, 70, "Hi @src24", id="there-already"),
        pytest.param("Hi @src7 there", "src7", 70, "Hi there @src24", id="an-earlier-username-out"),
        pytest.param("Hi @src245", None, 70, "Hi @src245 @src24", id="another-username-kept"),
        pytest.param("info@src24", None, 70, "info@src24 @src24", id="an-e-mail-kept"),
        pytest.param("x" * 70, None, 70, "x" * 63 + " @src24", id="cut-to-fit"),
        pytest.param("x" * 70, None, 140, "x" * 70 + " @src24", id="premium-s-room"),
    ])
    def test_the_bio_ends_with_the_channel(self, bio, old, limit, expected):
        from functions.set_personal_channel import bio_with
        assert bio_with(bio, "src24", old, limit) == expected

    def test_the_channel_s_username_goes_in_the_bio_once(self):
        there = self._Session(owned=[self._made()], bio="Hi @src24")
        reports = self._run([there])
        assert there.names()[-2:] == ["UpdatePersonalChannelRequest", "GetFullUserRequest"]  # nothing to change
        assert any(m.endswith("канал @src24 обновлён и стоит в профиле") for m in reports)  # no word of the bio

        renamed = self._Session(owned=[self._made(username="other7")], bio="Hi @other7", premium=True)
        self._run([renamed])
        assert renamed.request("UpdateProfileRequest").about == "Hi @src"  # the old one replaced

    def test_the_bio_is_left_alone_when_asked(self):
        session = self._Session()
        reports = self._run([session], bio=False)
        assert session.names()[-1] == "UpdatePersonalChannelRequest" and "GetFullUserRequest" not in session.names()
        assert any(m.endswith("канал @src создан и стоит в профиле") for m in reports)

    def test_a_channel_gone_since_has_its_username_out_of_the_bio(self):
        profile_done.mark("w", "SetPersonalChannelFunc", {"id": 50, "avatar": "src:11", "username": "old7"})
        session = self._Session(owned=[], bio="Hi @old7")  # deleted by hand: a new one is made
        self._run([session])
        assert session.request("UpdateProfileRequest").about == "Hi @src"

    def test_a_failed_bio_keeps_the_channel(self):
        session = self._Session(fail="UpdateProfileRequest")
        reports = self._run([session])
        assert "DeleteChannelRequest" not in session.names()
        assert any("канал @src создан и стоит в профиле, bio не обновлено: boom" in m for m in reports)

    def test_a_failed_edit_keeps_the_channel_made_before(self):
        session = self._Session(owned=[self._made()], fail="ForwardMessagesRequest")
        reports = self._run([session])
        assert "DeleteChannelRequest" not in session.names()
        assert any("канал не установлен (пересылка поста): boom" in m for m in reports)


class TestHideLastSeen:
    _Session = TestClearPersonalChannel._Session

    def _run(self, sessions):
        @contextlib.asynccontextmanager
        async def ainitialize_session(session):
            yield

        storage = types.SimpleNamespace(sessions=list(sessions), ainitialize_session=ainitialize_session,
                                        get_session_path=lambda session: None)
        from functions.hide_last_seen import HideLastSeenFunc
        fn = HideLastSeenFunc(storage, types.SimpleNamespace(delay=[1], profile_pause=[0]))
        reports = []

        async def report(msg):
            reports.append(msg)

        asyncio.run(fn.run(report))
        return reports

    def test_hides_on_every_account(self):
        from telethon.tl.functions.account import SetPrivacyRequest
        from telethon.tl.types import InputPrivacyKeyStatusTimestamp, InputPrivacyValueDisallowAll
        sessions = [self._Session(), self._Session()]
        reports = self._run(sessions)

        for s in sessions:
            request = s.requests[0]
            assert isinstance(request, SetPrivacyRequest)
            assert isinstance(request.key, InputPrivacyKeyStatusTimestamp)
            assert [type(rule) for rule in request.rules] == [InputPrivacyValueDisallowAll]
        assert sum("последний визит скрыт" in m for m in reports) == 2

    def test_error_is_reported(self):
        reports = self._run([self._Session(error=RuntimeError("boom"))])
        assert any("не удалось скрыть: boom" in m for m in reports)


class TestHidePhone:
    _Session = TestClearPersonalChannel._Session

    def _run(self, sessions):
        @contextlib.asynccontextmanager
        async def ainitialize_session(session):
            yield

        storage = types.SimpleNamespace(sessions=list(sessions), ainitialize_session=ainitialize_session,
                                        get_session_path=lambda session: None)
        from functions.hide_phone import HidePhoneFunc
        fn = HidePhoneFunc(storage, types.SimpleNamespace(delay=[1], profile_pause=[0]))
        reports = []

        async def report(msg):
            reports.append(msg)

        asyncio.run(fn.run(report))
        return reports

    def test_hides_on_every_account(self):
        from modules.tdata_import import HIDE_PHONE
        sessions = [self._Session(), self._Session()]
        reports = self._run(sessions)

        assert all(s.requests == [HIDE_PHONE] for s in sessions)  # both privacy rules in one call
        assert sum("номер скрыт" in m for m in reports) == 2

    def test_error_is_reported(self):
        reports = self._run([self._Session(error=RuntimeError("boom"))])
        assert any("не удалось скрыть номер: boom" in m for m in reports)


# --- 📺 Канал в профиль's form: a post's link, then the card of the channels' fields ---

class _ChannelManager:
    """A JobManager stand-in: records each run's kwargs; the photo, if any, exists while the job runs."""
    active, project_id = False, 0

    def __init__(self):
        self.runs = []

    async def run(self, bot, chat_id, pool, instance, bot_function, job, header, cleanup=None, only=None):
        async def run(report, **kwargs):
            if kwargs.get("photo_path"):
                assert os.path.exists(kwargs["photo_path"])
            self.runs.append((kwargs, only))

        await job(ns(run=run), None)
        if cleanup is not None:
            cleanup()


def _channel_state():
    from bot.states import ProfileChannel
    return State({"pick_key": "setchannel", "workers": ["w1", "w2"]}, ProfileChannel.link)


def _channel_tap(value, state, manager=None):
    from bot.routers import profile

    callback = Callback()
    asyncio.run(profile.channel_card_tap(callback, ChoiceCB(scope="chan", value=value), state, ns(),
                                         {"SetPersonalChannelFunc": object}, manager or _ChannelManager()))
    return callback


def _channel_send(state, message):
    from bot.routers import profile

    asyncio.run(profile.channel_value(message, state))
    return message


def test_the_channel_card_starts_as_the_posts_channel():
    from bot.routers import profile
    from bot.states import ProfileChannel

    state, msg = _channel_state(), Message(text="https://t.me/src/5")
    asyncio.run(profile.channel_link(msg, state))

    text, markup = msg.answers[0]
    assert state.state == ProfileChannel.card and "воркеры: 2" in text
    assert all(f"{name}: " in text for name in ("Название", "Описание", "Аватар", "Username"))
    assert text.count("как у канала поста") == 3 and "по username канала поста" in text
    assert "Ссылка в bio: да" in text
    assert button_texts(markup) == ["✏️ Название", "📝 Описание", "🖼 Аватар", "🔤 Username", "🔗 Ссылка в bio",
                                    "▶️ Создать каналы", "✖️ Отмена"]

    manager = _ChannelManager()
    _channel_tap("go", state, manager)
    assert manager.runs == [({"link": "https://t.me/src/5", "photo_path": None, "bio": True},
                             ["w1", "w2"])]  # all as the source, its @username in the bio


def test_the_link_in_the_bio_can_be_turned_off():
    from bot.routers import profile
    from bot.states import ProfileChannel

    state = _channel_state()
    asyncio.run(profile.channel_link(Message(text="https://t.me/src/5"), state))
    callback = _channel_tap("bio", state)
    assert state.state == ProfileChannel.card and "Ссылка в bio: нет" in callback.message.edits[-1][0]  # in place
    assert "Ссылка в bio: да" in _channel_tap("bio", state).message.edits[-1][0]  # and back on
    _channel_tap("bio", state)

    manager = _ChannelManager()
    _channel_tap("go", state, manager)
    assert manager.runs[0][0]["bio"] is False


def test_each_field_can_be_given_its_own():
    from bot.routers import profile
    from bot.states import ProfileChannel

    state = _channel_state()
    asyncio.run(profile.channel_link(Message(text="https://t.me/src/5"), state))
    for key, typed in (("title", "Мой канал"), ("about", "-"), ("base", "@mine")):
        callback = _channel_tap(key, state)
        assert state.state == ProfileChannel.value and callback.message.edits  # its prompt, in the card's place
        msg = _channel_send(state, Message(text=typed))
    text = msg.answers[-1][0]
    assert "Название: «Мой канал»" in text and "Описание: без описания" in text and "Username: «mine»" in text

    manager = _ChannelManager()
    _channel_tap("go", state, manager)
    assert manager.runs[0][0] == {"link": "https://t.me/src/5", "photo_path": None, "bio": True,
                                  "title": "Мой канал", "about": "", "base": "mine"}


def test_a_field_s_prompt_goes_back_to_the_card_with_the_fields_kept():
    from bot.routers import profile
    from bot.states import ProfileChannel

    state = _channel_state()
    asyncio.run(profile.channel_link(Message(text="https://t.me/src/5"), state))
    _channel_tap("title", state)
    _channel_send(state, Message(text="Мой канал"))
    callback = _channel_tap("about", state)
    assert button_texts(callback.message.edits[-1][1]) == ["⬅️ К каналу", "✖️ Отмена"]

    asyncio.run(profile.channel_back(callback, state))
    text, markup = callback.message.edits[-1]  # the card again, in the prompt's place
    assert state.state == ProfileChannel.card and "Название: «Мой канал»" in text
    assert state.data["channel_link"] == "https://t.me/src/5" and "▶️ Создать каналы" in button_texts(markup)


def test_a_title_over_telegrams_cap_is_asked_again():
    from bot.routers import profile
    from bot.states import ProfileChannel

    state = _channel_state()
    asyncio.run(profile.channel_link(Message(text="https://t.me/src/5"), state))
    _channel_tap("title", state)
    msg = _channel_send(state, Message(text="x" * 129))
    assert state.state == ProfileChannel.value and "до 128 символов" in msg.answers[0][0]


def test_an_own_avatar_is_downloaded_for_the_run_and_removed_after(monkeypatch, tmp_path):
    from bot.routers import profile

    monkeypatch.setattr(profile, "PHOTO_TMP_DIR", str(tmp_path / "photo"))

    class _DlBot(Bot):
        async def download(self, source, destination, timeout=None):
            assert source == "photo-id"  # only its file_id was kept by the form
            with open(destination, "wb") as fileobj:
                fileobj.write(b"img")

    state = _channel_state()
    asyncio.run(profile.channel_link(Message(text="https://t.me/src/5"), state))
    _channel_tap("photo", state)
    not_image = Message(text="hi")
    not_image.photo = None  # as aiogram's: a text has none
    assert "Нужна картинка" in _channel_send(state, not_image).answers[0][0]
    photo = Message()
    photo.photo = [ns(file_id="small"), ns(file_id="photo-id")]
    assert "Аватар: своя картинка" in _channel_send(state, photo).answers[-1][0]

    manager = _ChannelManager()
    callback = Callback(bot=_DlBot())
    asyncio.run(profile.channel_card_tap(callback, ChoiceCB(scope="chan", value="go"), state, ns(),
                                         {"SetPersonalChannelFunc": object}, manager))
    [(kwargs, _)] = manager.runs
    assert kwargs["photo_path"].startswith(str(tmp_path / "photo"))
    assert not os.path.exists(kwargs["photo_path"])  # cleaned up once the job is over


def test_a_comment_s_link_is_asked_again():
    from bot.routers import profile
    from bot.states import ProfileChannel

    state, msg = _channel_state(), Message(text="https://t.me/src/5?comment=12")
    asyncio.run(profile.channel_link(msg, state))
    assert "не на комментарий" in msg.answers[0][0] and state.state == ProfileChannel.link


def test_a_name_list_from_a_txt_gives_each_worker_one():
    from bot.routers import profile

    state = _channel_state()
    asyncio.run(profile.channel_link(Message(text="https://t.me/src/5"), state))
    _channel_tap("title", state)
    too_long = Message(document=ns(file_id="f", file_size=200), file=("A\n" + "x" * 129).encode())
    assert "строка из 129" in _channel_send(state, too_long).answers[0][0]
    sent = _channel_send(state, Message(document=ns(file_id="f", file_size=20), file="Альфа\n\nБета\n".encode()))
    assert "Название: из списка (2)" in sent.answers[-1][0]

    manager = _ChannelManager()
    _channel_tap("go", state, manager)
    assert manager.runs[0][0]["title"] == ["Альфа", "Бета"]


def test_the_channel_s_picker_marks_fresh_workers_and_leaves_them_unticked():
    from bot.routers import profile
    from modules import warmup

    _seeded("a", "b")
    pool = _jpool(_A, _B)
    for path in (_A, _B):  # registered long ago: not young
        pool.storage.jsessions_paths[path].account.registered_at = 1.5e9
        pool.storage.jsessions_paths[path].account.registration_month = None
    warmup.update("a", status=warmup.WARMED)  # b: never warmed
    callback = Callback()
    asyncio.run(profile.picker_start(callback, FunctionCB(key="setchannel"), State(), pool))
    text, markup = callback.message.shown[0]
    assert button_texts(markup)[:2] == ["✅ @a", "⬜ @b 🌡 не прогрет"] and "🌡 — свежий аккаунт" in text

    asyncio.run(profile.picker_start(callback := Callback(), FunctionCB(key="bio"), State(), pool))
    assert button_texts(callback.message.shown[0][1])[:2] == ["✅ @a", "✅ @b"]  # only 📺 minds it
