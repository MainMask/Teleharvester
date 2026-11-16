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
from telethon.tl.types import Photo

from bot.callbacks import ChoiceCB, FunctionCB
from bot.services.delegation import WorkerPool
from bot.states import ProfileText
from functions.base.telethon import TelethonFunction
from functions.changename import ChangeNameFunc
from functions.changeusername import ChangeUsernameFunc
from modules import content, json_file, profile_done

import conftest
from fakes import Bot, Callback, Message, Session, State, Storage, button_texts, collect, worker_pool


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
    def __init__(self, error=None):
        self.error, self.requests = error, []

    async def get_me(self):
        return ns(first_name="Acc", last_name=None)

    async def __call__(self, request):
        if self.error:
            raise self.error
        self.requests.append(request)


def test_bio_marks_the_changed_workers_only():
    from functions.changebio import ChangeBioFunc

    ok, failing = _Session(), _Session(error=RuntimeError("boom"))
    fn = ChangeBioFunc(_storage([ok, failing], {id(ok): "ok", id(failing): "failing"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, bio="hi"))
    assert set(_done()) == {"ok"}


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


# --- no repeats: a list's / the folder's values go to the workers that do not have them -------

def test_bios_from_a_list_skip_the_ones_other_workers_have():
    from functions.changebio import ChangeBioFunc

    json_file.save(profile_done.PATH, {"done": {}, "values": {"ChangeBioFunc": {"old": "one"}}})
    b, c = _Session(), _Session()
    fn = ChangeBioFunc(_storage([b, c], {id(b): "b", id(c): "c"}), ns(profile_pause=[0]))
    asyncio.run(fn.run(_quiet, bios=["one", "two", "three"]))
    assert {b.requests[0].about, c.requests[0].about} == {"two", "three"}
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
    assert ok.requests[0].about == "one" and profile_done.used("ChangeBioFunc") == ["one"]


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

        fn = ChangeProfilePhotoFunc(Storage([object()] * 5), ns(delay=[0], profile_pause=[0]))
        picked = []

        async def set_profile_photo(session, pick, report):
            picked.append(pick())

        fn.set_profile_photo = set_profile_photo
        _, report = collect()
        asyncio.run(fn.run(report))

        assert picked and all(p.endswith("a.jpg") for p in picked)


def test_changebio():
    from functions.changebio import ChangeBioFunc
    fn = ChangeBioFunc(Storage(), ns(delay=[0], profile_pause=[0]))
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
        fn = ChangeProfilePhotoFunc(storage, ns(delay=[1], profile_pause=[0]))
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

        async def run(self, bot, chat_id, pool, instance, bot_function, job, *labels, only=None):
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
    assert button_texts(callback.message.answers[0][1]) == [f"📄 Из {content.path('ru', 'names.txt')} (3)", "✖️ Отмена"]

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
    assert button_texts(callback.message.shown[0][1])[:2] == ["✅ @a ⛔", "✅ @b 🚫 до 01.11.2026 ⏳ занят скрапом"]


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
        def __init__(self, error=None):
            self.error, self.requests = error, []

        async def get_me(self):
            return types.SimpleNamespace(first_name="Acc")

        async def __call__(self, request):
            if self.error:
                raise self.error
            self.requests.append(request)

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
        from telethon.tl.functions.account import UpdatePersonalChannelRequest
        sessions = [self._Session(), self._Session()]
        reports = self._run(sessions)

        assert all(isinstance(s.requests[0], UpdatePersonalChannelRequest) for s in sessions)
        assert sum("канал убран из профиля" in m for m in reports) == 2

    def test_error_is_reported(self):
        reports = self._run([self._Session(error=RuntimeError("boom"))])
        assert any("не удалось убрать канал: boom" in m for m in reports)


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
