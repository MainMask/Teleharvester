"""The bot's scrape (bot/routers/scraping/): its flow, its marker and resume, its files sent."""

import asyncio
import functools
import os
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import ChoiceCB
from bot.routers import menu
from bot.services.delegation import Interrupted
from bot.services.jobs import JobManager
from modules import projects
from scraper.errors import ScrapeInterrupted

import conftest
from fakes import WORKER_PATH, Bot, Callback, Message, State, borrow_offline, button_texts, record_scrapes, worker_pool


class TestScrapeSnapshotBeforeSlot:
    def test_unreadable_out_dir_keeps_slot_free(self, monkeypatch):
        from bot.routers import scraping
        from bot.services import scraping as svc
        from bot.services.jobs import JobManager

        def boom(path):
            raise PermissionError("denied")

        monkeypatch.setattr(svc, "dir_snapshot", boom)

        replies = []

        class _Bot:
            async def send_message(self, chat_id, text, **k):
                replies.append(text)

        manager = JobManager()  # the scraper's slot
        pool = ns(storage=ns(sessions=[object()], jsessions_paths={},
                             get_session_path=lambda c: "sessions/w.jsession"))
        params = scraping.scrape._scrape_params({"out_dir": "/root/x", "channels": "@a", "name": "n",
                                          "date_min": "01.01.2024", "date_max": "02.01.2024",
                                          "account": "sessions/w.jsession"})
        asyncio.run(scraping.scrape._run_scrape(_Bot(), 1, manager, pool, None, params))

        assert manager.active is False and any("недоступна" in r for r in replies)


class TestSendFilesErrors:
    def test_failed_upload_reported_and_rest_sent(self, tmp_path):
        from bot.routers.scraping.common import send_files as _send_files

        a, b = tmp_path / "a.parquet", tmp_path / "b.parquet"
        a.write_text("a")
        b.write_text("b")
        docs, msgs = [], []

        class _Bot:
            async def send_document(self, chat_id, doc):
                if doc.path.endswith("a.parquet"):
                    raise RuntimeError("timeout")
                docs.append(doc.path)

            async def send_message(self, chat_id, text):
                msgs.append(text)

        asyncio.run(_send_files(_Bot(), 1, [str(a), str(b)]))
        assert docs == [str(b)] and "Не удалось отправить a.parquet" in msgs[0]


class TestBadDateHandled:
    def test_scrape_run_reports_bad_date(self):
        from bot.routers import scraping

        m = Message("not-a-date")
        state = State({"out_dir": "out", "channels": "@a", "name": "n", "date_min": "01.01.2024",
                       "account": "sessions/a.jsession"})
        asyncio.run(scraping.scrape.scrape_run(m, state))  # the date is checked before any slot

        assert any("not-a-date" in r and r.endswith("Пришлите дату ещё раз:") for r in m.texts)

    class _FlowState:
        """A chat's FSM: its step and data, as aiogram keeps them."""

        def __init__(self, step, data):
            self.step, self.data = step, dict(data)

        async def get_data(self):
            return dict(self.data)

        async def update_data(self, **kwargs):
            self.data.update(kwargs)

        async def set_state(self, step):
            self.step = step

        async def get_state(self):
            return self.step.state if self.step is not None else None

        async def clear(self):
            self.step, self.data = None, {}

    class _TextMsg:
        def __init__(self, text):
            self.text = text
            self.replies = []

        async def answer(self, text, **kwargs):
            self.replies.append(text)

    def test_scrape_bad_start_date_asked_again(self):
        # a typo in «Дата с» must not trap the flow at «Дата по», where no new date can fix it
        from bot.routers import scraping
        from bot.states import Scrape

        state = self._FlowState(Scrape.date_min, {"channels": "@a", "name": "n", "account": "a"})
        m = self._TextMsg("32.13.2024")
        asyncio.run(scraping.scrape.scrape_dmin(m, state))

        assert any("32.13.2024" in r for r in m.replies)
        assert asyncio.run(state.get_state()) == Scrape.date_min.state
        assert "date_min" not in state.data

        asyncio.run(scraping.scrape.scrape_dmin(self._TextMsg("01.01.2024"), state))
        assert asyncio.run(state.get_state()) == Scrape.date_max.state

    def test_verify_bad_dates_asked_again(self):
        # a typo must not end the verify flow: account, file and channel would be picked again
        from bot.routers import scraping
        from bot.states import Verify

        state = self._FlowState(Verify.date_min, {"input": "f.parquet", "channel": "@x", "account": "a"})
        m = self._TextMsg("not-a-date")
        asyncio.run(scraping.verify.verify_dmin(m, state))
        assert any("not-a-date" in r for r in m.replies)
        assert asyncio.run(state.get_state()) == Verify.date_min.state

        asyncio.run(scraping.verify.verify_dmin(self._TextMsg("01.01.2024"), state))
        m = self._TextMsg("31.02.2024")
        asyncio.run(scraping.verify.verify_run(m, state, None, None, JobManager()))
        assert any("31.02.2024" in r for r in m.replies)
        assert asyncio.run(state.get_state()) == Verify.date_max.state
        assert state.data["account"] == "a"  # the flow's data is kept

        m = self._TextMsg("01.01.2023")  # before «Дата с»: asked again at its step, the flow kept
        asyncio.run(scraping.verify.verify_run(m, state, None, None, JobManager()))
        assert any("позже" in r for r in m.replies)
        assert asyncio.run(state.get_state()) == Verify.date_max.state
        assert state.data["account"] == "a"


_ACC = WORKER_PATH


_SCRAPE = {"channels": "@a", "name": "n", "out_dir": "out", "date_min": "01.01.2024", "account": _ACC}


def _sent(bot):
    return [text for text, _ in bot.sent]


def test_scrape_asks_before_starting_then_runs_in_its_own_slot(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    scrapes, manager = JobManager(), JobManager()
    seen = []
    calls = record_scrapes(monkeypatch, lambda params: seen.append((scrapes.active, manager.active)))
    state = State(_SCRAPE)
    msg = Message(text="31.01.2024")
    asyncio.run(router.scrape.scrape_run(msg, state))
    assert calls == [] and button_texts(msg.shown[0][1]) == ["▶️ Запустить", "🎛 Дополнительно", "✖️ Отмена"]

    go = Callback()
    asyncio.run(router.scrape.scrape_go(go, ChoiceCB(scope="scrape_go", value="run"), state, worker_pool(), None,
                                        scrapes))
    [params] = calls
    assert params.keyword == "" and params.with_reactors and params.with_comments and params.resume is False
    assert params.account == _ACC
    assert seen == [(True, False)]  # the scraper's slot is taken, the bot's task slot stays free
    assert not scrapes.active and any("<b>▶️ Начать парсинг</b> — запущено на аккаунте" in t for t in _sent(go.bot))


def test_scrape_options_toggle_in_place_and_reach_the_run(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager
    from bot.states import Scrape

    calls = record_scrapes(monkeypatch)
    state = State({**_SCRAPE, "date_max": "31.01.2024"})
    state.state = Scrape.confirm

    more = Callback()
    asyncio.run(router.scrape.scrape_go(more, ChoiceCB(scope="scrape_go", value="more"), state, worker_pool(), None,
                                 JobManager()))
    assert button_texts(more.message.edits[0][1]) == [  # in the summary's place
        "🗨 Комментарии ✅", "❤️ Реакции (медленно) ✅", "👥 База участников ✅",
        "🔎 Фильтр по слову: —", "🔢 Максимум постов: все", "▶️ Запустить", "⬅️ К сводке", "✖️ Отмена"]

    toggle = Callback()
    asyncio.run(router.scrape.scrape_option(toggle, ChoiceCB(scope="scrape_opt", value="reactors"), state,
                                     worker_pool(), None, JobManager()))
    assert button_texts(toggle.message.markups[0])[1] == "❤️ Реакции (медленно) ❌"  # edited, not resent

    back = Callback()  # ⬅️ К сводке: the summary in place, what was set kept
    asyncio.run(router.scrape.scrape_option(back, ChoiceCB(scope="scrape_opt", value="summary"), state,
                                     worker_pool(), None, JobManager()))
    assert back.message.edits[0][0].startswith("<b>▶️ Начать парсинг</b> — каналы:") and not back.message.answers
    assert state.state == Scrape.confirm and state.data["reactors"] is False

    ask = Callback()
    asyncio.run(router.scrape.scrape_option(ask, ChoiceCB(scope="scrape_opt", value="keyword"), state,
                                     worker_pool(), None, JobManager()))
    assert state.state == Scrape.keyword
    asyncio.run(router.scrape.scrape_keyword(Message(text="крипта"), state))
    asyncio.run(router.scrape.scrape_option(Callback(), ChoiceCB(scope="scrape_opt", value="max"), state,
                                     worker_pool(), None, JobManager()))
    bad = Message(text="abc")
    asyncio.run(router.scrape.scrape_max(bad, state))
    assert state.state == Scrape.max_messages and "число" in bad.shown[0][0]
    asyncio.run(router.scrape.scrape_max(Message(text="500"), state))
    assert state.state == Scrape.confirm

    asyncio.run(router.scrape.scrape_option(Callback(), ChoiceCB(scope="scrape_opt", value="run"), state,
                                     worker_pool(), None, JobManager()))
    [params] = calls
    assert (params.keyword, params.with_reactors, params.max_messages) == ("крипта", False, 500)


def test_an_interrupted_scrape_keeps_its_marker_and_says_how_to_continue(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    def interrupted(params):
        raise ScrapeInterrupted()

    record_scrapes(monkeypatch, interrupted)
    bot = Bot()
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024"})
    asyncio.run(router.scrape._run_scrape(bot, 1, JobManager(), worker_pool(), None, params))
    assert any("нажмите «▶️ Начать парсинг» — бот предложит продолжить" in t for t in _sent(bot))
    assert router.scrape._read_marker(conftest.home()) == {"out_dir": "out", "name": "n", "account": _ACC, "chat_id": 1}


def test_the_stop_button_stops_and_drops_the_marker(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    scrapes = JobManager()

    async def press_stop(params):
        # the operator's ⏹, mid-run
        await menu.stop_job(Callback(), ChoiceCB(scope="scrape_stop", value=str(scrapes.key)),
                               conftest.Workspaces(scrapes=scrapes))
        assert params.stop.is_set()
        raise ScrapeInterrupted()  # the scrape checkpoints and exits

    record_scrapes(monkeypatch, press_stop)
    bot = Bot()
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024"})
    asyncio.run(router.scrape._run_scrape(bot, 1, scrapes, worker_pool(), None, params))
    assert any(t.startswith("⏹ Парсинг остановлен") for t in _sent(bot))
    assert router.scrape._read_marker(conftest.home()) is None and not scrapes.active


def test_a_bot_shutdown_checkpoints_silently_and_keeps_the_marker(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    async def checkpoints_on_stop(params):
        while not params.stop.is_set():
            await asyncio.sleep(0.01)
        raise ScrapeInterrupted()

    record_scrapes(monkeypatch, checkpoints_on_stop)
    bot = Bot()
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024"})

    scrapes = JobManager()

    async def scenario():
        run = asyncio.create_task(router.scrape._run_scrape(bot, 1, scrapes, worker_pool(), None, params))
        await asyncio.sleep(0.05)
        await router.scrape.stop_for_shutdown(conftest.Workspaces(scrapes=scrapes))
        # returns once the job is over: its last bot call came before aiogram closes the session
        assert not scrapes.active
        await run

    asyncio.run(scenario())
    assert not any("прерван" in t or "остановлен" in t for t in _sent(bot))  # the bot is going down
    assert router.scrape._read_marker(conftest.home()) is not None


def test_a_finished_scrape_drops_the_marker(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    record_scrapes(monkeypatch)
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024"})
    asyncio.run(router.scrape._run_scrape(Bot(), 1, JobManager(), worker_pool(), None, params))
    assert router.scrape._read_marker(conftest.home()) is None


def test_a_worker_in_a_bot_job_is_not_scraped_on(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    calls, bot, scrapes, pool = record_scrapes(monkeypatch), Bot(), JobManager(), worker_pool()
    pool.in_job = pool.workers  # a mailing runs on it
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024"})
    asyncio.run(router.scrape._run_scrape(bot, 1, scrapes, pool, None, params))
    assert calls == [] and _sent(bot) == [router.common.WORKER_BUSY]
    assert not scrapes.active and router.scrape._read_marker(conftest.home()) is None and pool.scraping is None


def test_a_scraping_worker_is_kept_out_of_bot_jobs_until_the_scrape_ends(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    pool, during = worker_pool(), []

    def check(params):
        during.append(pool.scraping.path)
        raise RuntimeError("process killed")  # it is released on an error too

    record_scrapes(monkeypatch, check)
    bot = Bot()
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024"})
    asyncio.run(router.scrape._run_scrape(bot, 1, JobManager(), pool, None, params))
    assert during == [_ACC] and pool.scraping is None
    assert any("без этого воркера" in t for t in _sent(bot))


def test_a_failed_marker_write_frees_the_slot_and_the_worker(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    def no_space(key, marker):
        raise OSError(28, "No space left on device")

    calls, bot, scrapes, pool = record_scrapes(monkeypatch), Bot(), JobManager(), worker_pool()
    monkeypatch.setattr(router.scrape, "_write_marker", no_space)
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024"})
    asyncio.run(router.scrape._run_scrape(bot, 1, scrapes, pool, None, params))
    assert calls == [] and any("No space left" in t for t in _sent(bot))
    assert not scrapes.active and pool.scraping is None


def test_a_gone_account_is_reported_and_nothing_runs(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    calls = record_scrapes(monkeypatch)
    bot = Bot()
    params = router.scrape._scrape_params({**_SCRAPE, "date_max": "31.01.2024", "account": "sessions/gone.jsession"})
    asyncio.run(router.scrape._run_scrape(bot, 1, JobManager(), worker_pool(), None, params))
    assert calls == [] and "не найден" in _sent(bot)[0]


def _project_scrape(router, msg, state, pool=None, name="n"):
    """A project's ▶️ Начать парсинг (the only way to start a scrape): the project's name and channels."""
    from bot.services.jobs import JobManager

    asyncio.run(router.scrape.scrape_project(msg, state, ns(name=name, channels=["@a", "@b"]),
                                      {"pool": pool or worker_pool(), "personal": None, "scrapes": JobManager()}))


def test_one_account_is_taken_without_asking(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from bot.states import Scrape

    monkeypatch.setattr(router.common, "DEFAULT_OUT", str(tmp_path))
    state = State({})
    msg = Message()  # no output folder is asked, the bases folder is the one
    _project_scrape(router, msg, state)
    assert state.data["account"] == _ACC and state.state == Scrape.date_min  # no «На каком аккаунте?»
    assert state.data["name"] == "n" and state.data["out_dir"] == str(tmp_path)
    assert not any(text.startswith("На каком аккаунте") for text, _ in msg.answers)


def test_a_personal_account_is_offered_marked_and_warned_about(tmp_path):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager
    from bot.states import Members

    personal = ns(sessions=[object()], jsessions_paths={},
                  get_session_path=lambda c: "personal_sessions/me.jsession")
    state = State()
    start = Callback()
    asyncio.run(router.members.members_project(start.message, state, ns(name="P"),
                                       {"pool": worker_pool(), "personal": personal, "scrapes": JobManager()}))
    # in the card's place, personal first
    assert button_texts(start.message.edits[0][1]) == ["👤 me.jsession", "🤖 w.jsession", "⬅️ 📥 Сбор"]

    pick = Callback()
    asyncio.run(router.common.account_pick(pick, ChoiceCB(scope="scr_acc", value="0"), state, worker_pool(), personal,
                                    JobManager()))
    assert state.data["account"] == "personal_sessions/me.jsession" and state.state == Members.chats
    warning = pick.message.answers[0][0]
    assert warning.startswith("⚠️ Это ваш личный аккаунт") and "только тем, у кого есть username" in warning


def test_many_accounts_to_scrape_on_are_paged():
    """Telegram takes at most 100 buttons under a message: the accounts are offered 20 a page."""
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager
    from bot.states import Members

    pool = worker_pool(*[f"sessions/w{i:02}.jsession" for i in range(25)])
    state = State()
    start = Callback()
    asyncio.run(router.members.members_project(start.message, state, ns(name="P"),
                                       {"pool": pool, "personal": None, "scrapes": JobManager()}))
    assert button_texts(start.message.edits[0][1])[-4:] == ["◀️", "📄 стр. 1/2", "▶️", "⬅️ 📥 Сбор"]

    page = Callback()
    asyncio.run(router.common.account_pick(page, ChoiceCB(scope="scr_acc", value="pg.1"), state, pool, None,
                                           JobManager()))
    assert button_texts(page.message.markups[-1]) == ["🤖 w20.jsession", "🤖 w21.jsession", "🤖 w22.jsession",
                                                 "🤖 w23.jsession", "🤖 w24.jsession", "◀️", "📄 стр. 2/2", "▶️",
                                                 "⬅️ 📥 Сбор"]
    asyncio.run(router.common.account_pick(Callback(), ChoiceCB(scope="scr_acc", value="22"), state, pool, None,
                                    JobManager()))
    assert state.data["account"] == "sessions/w22.jsession" and state.state == Members.chats


def test_verify_on_a_personal_account_warns_only_about_limits():
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    personal = ns(sessions=[object()], jsessions_paths={},
                  get_session_path=lambda c: "personal_sessions/me.jsession")
    state = State()
    asyncio.run(router.verify.verify_project(Callback().message, state, ns(name="P"),
                                      {"pool": worker_pool(), "personal": personal, "scrapes": JobManager()}))
    pick = Callback()
    asyncio.run(router.common.account_pick(pick, ChoiceCB(scope="scr_acc", value="0"), state, worker_pool(), personal,
                                    JobManager()))
    warning = pick.message.answers[0][0]
    assert warning.startswith("⚠️ Это ваш личный аккаунт") and "username" not in warning  # no base here


def test_a_personal_scrape_holds_its_account_too():
    """Its login codes (🔑 Код входа) must not connect a second client to the scraped key."""
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    pool, account = worker_pool(), ns(path="personal_sessions/me.jsession", label="me", personal=True)

    async def say(text):
        raise AssertionError(text)
    assert asyncio.run(router.common.take_slot(JobManager(), pool, account, "Парсинг", say)) is not None
    assert pool.scraping is account


def test_no_scrape_starts_on_a_personal_account_whose_codes_are_read():
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    pool, account, said = worker_pool(), ns(path="personal_sessions/me.jsession", label="me", personal=True), []
    pool.borrowed[account.path] += 1

    async def say(text):
        said.append(text)
    scrapes = JobManager()
    assert asyncio.run(router.common.take_slot(scrapes, pool, account, "Парсинг", say)) is None
    assert said == [router.common.PERSONAL_BUSY] and not scrapes.active and pool.scraping is None


def test_the_verify_stop_says_stopped(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from bot.services import scraping
    from bot.services.jobs import JobManager

    scrapes = JobManager()

    async def stopped(creds, params):
        await menu.stop_job(Callback(), ChoiceCB(scope="scrape_stop", value=str(scrapes.key)),
                               conftest.Workspaces(scrapes=scrapes))
        raise ScrapeInterrupted()  # verify ends as interrupted

    monkeypatch.setattr(scraping, "do_verify", stopped)
    monkeypatch.setattr(router.verify, "build_credentials", lambda client: None)
    msg = Message()
    asyncio.run(router.verify._run_verify(msg, scrapes, worker_pool(),
                                          ns(client=None, label="w", path=_ACC, personal=False),
                                          str(tmp_path / "x_posts.parquet"), "@a", "01.01.2024", "31.01.2024"))
    assert button_texts(msg.answers[0][1]) == ["📊 Прогресс", "⏹ Стоп"]
    assert msg.answers[-1][0] == "⏹ Поиск пропусков остановлен." and not scrapes.active


def test_a_stale_account_button_says_so():
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    pick = Callback()
    asyncio.run(router.common.account_pick(pick, ChoiceCB(scope="scr_acc", value="0"), State(), worker_pool(), None,
                                           JobManager()))
    assert pick.alerts == ["Кнопка устарела — откройте раздел заново."] and not pick.message.shown


def _checkpoint(out_dir, name="n", account=_ACC, **extra):
    import json

    ckpt = out_dir / f"{name}_partial" / "checkpoint"
    ckpt.mkdir(parents=True)
    meta = {"name": name, "channels": ["@a", "@b"], "keyword": "", "t_index": 42,
            "date_min": "2024-01-01T00:00:00+00:00", "date_max": "2024-01-31T23:59:59+00:00",
            "with_reactors": False, "channel_index": 1, "last_id": 9}
    if account is not None:
        meta["account"] = account
    meta.update(extra)
    (ckpt / "resume.json").write_text(json.dumps(meta))


def test_scrape_offers_to_continue_an_interrupted_one_on_its_account(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager
    from bot.states import Scrape

    calls = record_scrapes(monkeypatch)
    _checkpoint(tmp_path)
    monkeypatch.setattr(router.common, "DEFAULT_OUT", str(tmp_path))
    state = State({})
    msg = Message()
    _project_scrape(router, msg, state)

    text, markup = msg.edits[0]  # in 📥 Сбор's place
    assert state.state == Scrape.resume and "Уже собрано постов: 42" in text and "1. @a\n\n2. @b" in text
    assert button_texts(markup)[0] == "▶️ Продолжить"

    asyncio.run(router.scrape.scrape_resume(Callback(), ChoiceCB(scope="scrape_resume", value="continue"),
                                     state, worker_pool("sessions/other.jsession", _ACC), None, JobManager()))
    [params] = calls
    assert params.resume and params.channels == ["@a", "@b"] and params.with_reactors is False
    assert params.out_dir == tmp_path and params.name == "n" and params.account == _ACC


def test_an_old_checkpoint_without_an_account_asks_for_one(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    calls = record_scrapes(monkeypatch)
    _checkpoint(tmp_path, account=None)
    state = State({"name": "n", "out_dir": str(tmp_path)})
    asyncio.run(router.scrape.scrape_resume(Callback(), ChoiceCB(scope="scrape_resume", value="continue"),
                                     state, worker_pool(), None, JobManager()))
    [params] = calls  # one account: taken at once, then continued on it
    assert params.resume and params.account == _ACC


def test_scrape_start_fresh_keeps_the_project_s_channels(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager
    from bot.states import Scrape

    calls = record_scrapes(monkeypatch)
    _checkpoint(tmp_path)
    state = State({"name": "n", "out_dir": str(tmp_path), "channels": "@a, @b"})
    state.state = Scrape.resume
    fresh = Callback()
    asyncio.run(router.scrape.scrape_resume(fresh, ChoiceCB(scope="scrape_resume", value="fresh"),
                                     state, worker_pool(), None, JobManager()))
    assert calls == [] and state.state == Scrape.date_min  # the channels aren't asked: the project's
    assert state.data["channels"] == "@a, @b"


def test_a_new_scrape_drops_an_abandoned_ones_settings():
    from bot.routers import scraping as router

    state = State({"keyword": "крипта", "max_messages": 50, "comments": False})
    _project_scrape(router, Message(), state)
    assert not {"keyword", "max_messages", "comments"} & set(state.data)  # no hidden filter on the new run


def test_a_broken_marker_reads_as_none(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from modules import scraped_files

    monkeypatch.setattr(scraped_files, "SCRAPE_MARKER", str(tmp_path / "bot_scrape.json"))
    (tmp_path / "bot_scrape.json").write_text("{half-writ")
    assert router.scrape._read_marker(conftest.home()) is None


def test_a_restart_continues_the_marked_scrape(monkeypatch, tmp_path):
    from bot.routers import scraping as router

    calls = record_scrapes(monkeypatch)
    _checkpoint(tmp_path)
    router.scrape._write_marker(conftest.home(), {"out_dir": str(tmp_path), "name": "n", "account": _ACC, "chat_id": 7})
    bot = Bot()

    async def scenario():
        await router.scrape.resume_after_restart(bot, conftest.Workspaces(worker_pool()), None)
        await asyncio.sleep(0.05)  # it runs in the background

    asyncio.run(scenario())
    [params] = calls
    assert params.resume and params.account == _ACC and params.channels == ["@a", "@b"]
    assert _sent(bot)[0].startswith("🔄 Бот перезапущен")


def test_a_restart_without_a_checkpoint_drops_a_stale_marker(monkeypatch, tmp_path):
    from bot.routers import scraping as router

    calls = record_scrapes(monkeypatch)
    router.scrape._write_marker(conftest.home(), {"out_dir": str(tmp_path), "name": "n", "account": _ACC, "chat_id": 7})
    asyncio.run(router.scrape.resume_after_restart(Bot(), conftest.Workspaces(worker_pool()), None))
    assert calls == [] and router.scrape._read_marker(conftest.home()) is None


def test_a_restart_drops_the_marker_of_a_gone_account(monkeypatch, tmp_path):
    from bot.routers import scraping as router

    calls = record_scrapes(monkeypatch)
    gone = "sessions/gone.jsession"
    _checkpoint(tmp_path, account=gone)
    router.scrape._write_marker(conftest.home(), {"out_dir": str(tmp_path), "name": "n", "account": gone, "chat_id": 7})
    bot = Bot()

    async def scenario():
        await router.scrape.resume_after_restart(bot, conftest.Workspaces(worker_pool()), None)
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert calls == [] and router.scrape._read_marker(conftest.home()) is None  # no retry on the next restart
    assert any("не найден" in text for text in _sent(bot))


def test_a_restart_that_returns_early_still_counts_the_stall(monkeypatch, tmp_path):
    from bot.routers import scraping as router

    calls = record_scrapes(monkeypatch)
    _checkpoint(tmp_path)  # t_index 42, as in the marker: no progress since
    router.scrape._write_marker(conftest.home(), {"out_dir": str(tmp_path), "name": "n", "account": _ACC, "chat_id": 7,
                          "t_index": 42, "stalls": 0})
    pool = worker_pool()
    pool.in_job = pool.workers  # its worker is busy: _run_scrape returns before its own marker

    async def scenario():
        await router.scrape.resume_after_restart(Bot(), conftest.Workspaces(pool), None)
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert calls == [] and router.scrape._read_marker(conftest.home())["stalls"] == 1


def test_auto_resume_gives_up_after_restarts_without_progress(monkeypatch, tmp_path):
    from bot.routers import scraping as router

    calls = record_scrapes(monkeypatch)
    _checkpoint(tmp_path)  # 42 posts saved
    # the previous automatic resume already found 42 posts and was killed again at the same spot
    router.scrape._write_marker(conftest.home(), {"out_dir": str(tmp_path), "name": "n", "account": _ACC, "chat_id": 7,
                          "t_index": 42, "stalls": 1})
    bot = Bot()
    asyncio.run(router.scrape.resume_after_restart(bot, conftest.Workspaces(worker_pool()), None))

    assert calls == [] and router.scrape._read_marker(conftest.home()) is None
    assert _sent(bot)[0].startswith("⚠️ Автопродолжение парсинга «n» отключено")


def test_restarts_after_a_clean_shutdown_dont_count_as_stalls(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    seen = []
    record_scrapes(monkeypatch, lambda params: seen.append(router.scrape._read_marker(conftest.home())))
    _checkpoint(tmp_path)  # 42 posts, as in the marker: no progress since
    router.scrape._write_marker(conftest.home(), {"out_dir": str(tmp_path), "name": "n", "account": _ACC, "chat_id": 7,
                          "t_index": 42, "stalls": 1})
    # e.g. needrestart after a library upgrade
    asyncio.run(router.scrape.stop_for_shutdown(conftest.Workspaces(scrapes=JobManager())))
    router.common.shutting_down = False

    async def scenario():
        await router.scrape.resume_after_restart(Bot(), conftest.Workspaces(worker_pool()), None)
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    [marker] = seen
    assert (marker["t_index"], marker["stalls"]) == (42, 1) and "clean_shutdown" not in marker


def test_auto_resume_with_progress_counts_afresh(monkeypatch, tmp_path):
    from bot.routers import scraping as router

    seen = []
    record_scrapes(monkeypatch, lambda params: seen.append(router.scrape._read_marker(conftest.home())))
    _checkpoint(tmp_path)  # 42 posts now
    router.scrape._write_marker(conftest.home(), {"out_dir": str(tmp_path), "name": "n", "account": _ACC, "chat_id": 7,
                          "t_index": 10, "stalls": 1})

    async def scenario():
        await router.scrape.resume_after_restart(Bot(), conftest.Workspaces(worker_pool()), None)
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    [marker] = seen  # what the running scrape's marker holds for the next restart
    assert (marker["t_index"], marker["stalls"]) == (42, 0)


def test_the_marker_is_written_atomically(tmp_path):

    from bot.routers import scraping as router

    router.scrape._write_marker(conftest.home(), {"name": "n"})
    assert router.scrape._read_marker(conftest.home()) == {"name": "n"}
    assert not os.path.exists(router.common.scraped_files.SCRAPE_MARKER + ".tmp")


def test_a_crashed_scrape_process_says_the_data_is_kept(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    def killed(params):
        raise RuntimeError("процесс парсера аварийно завершился (код -9 — вероятно, не хватило памяти)")

    record_scrapes(monkeypatch, killed)
    _checkpoint(tmp_path)  # what it saved before dying
    bot = Bot()
    params = router.scrape._scrape_params({**_SCRAPE, "out_dir": str(tmp_path), "date_max": "31.01.2024"})
    asyncio.run(router.scrape._run_scrape(bot, 1, JobManager(), worker_pool(), None, params))
    text = _sent(bot)[-1]
    assert "не хватило памяти" in text and "Собранное сохранено" in text


def _named_chats(monkeypatch, names, error=None):
    """The real _lookup over chats named by `names` (raw -> title; any other is not found);
    `error`: the lookup itself fails with it. Returns the chat lists looked up."""
    from bot.routers import scraping as router
    from scraper.channels import ChatInfo

    import conftest

    looked_up = []

    async def lookup_on(client, chats):
        looked_up.append(chats)
        if error is not None:
            raise error
        return [ChatInfo(c, f"«{names[c]}»", None) if c in names else ChatInfo(c, None, "нет такого")
                for c in chats]

    monkeypatch.setattr(router.common, "lookup", conftest.REAL_BOT_LOOKUP)
    monkeypatch.setattr(router.common, "lookup_on", lookup_on)
    monkeypatch.setattr(router.common, "borrow", borrow_offline)
    return looked_up


def test_scrape_channels_are_shown_by_name_up_to_the_confirmation(monkeypatch):
    from bot.routers import scraping as router
    from bot.states import Scrape

    projects.add("n", ["@a", "@b"])  # a scrape is a project's: its checks name the chats on it
    _named_chats(monkeypatch, {"@a": "Канал А", "@b": "Канал Б"})
    state = State({k: v for k, v in _SCRAPE.items() if k != "channels"})
    msg = Message(text="@a, @b")
    asyncio.run(router.scrape.scrape_channels(msg, state, worker_pool(), None))
    assert [text for text, _ in msg.shown] == [
        "🔎 Проверяю названия…", "1. «Канал А»\n👤 @a\n\n2. «Канал Б»\n👤 @b",
        "Пришлите дату «с» (ДД.ММ.ГГГГ или ГГГГ-ММ-ДД):"]
    assert msg.sent[0].deleted  # the 🔎 gives way to the names
    assert state.state == Scrape.date_min

    confirm = Message(text="31.01.2024")
    asyncio.run(router.scrape.scrape_run(confirm, state))
    # one block each, as on the project's card
    assert "— каналы:\n\n1. «Канал А»\n👤 @a\n\n2. «Канал Б»\n👤 @b\n\nПериод:" in confirm.shown[0][0]


def test_a_check_s_message_telegram_won_t_delete_stays_and_the_flow_goes_on(monkeypatch):
    """The 🔎 gives way best effort: one Telegram refuses to delete (too old, already gone) stays, the names still
    come and the flow goes on."""
    from aiogram.exceptions import TelegramBadRequest

    from bot.routers import scraping as router
    from bot.states import Scrape

    class _Undeletable(Message):
        async def delete(self):
            raise TelegramBadRequest(method=None, message="Bad Request: message can't be deleted")

    class _Chat(Message):
        async def answer(self, text, reply_markup=None, **kwargs):
            await super().answer(text, reply_markup)
            self.sent[-1] = _Undeletable(text)
            return self.sent[-1]

    projects.add("n", ["@a"])
    _named_chats(monkeypatch, {"@a": "Канал А"})
    state = State({k: v for k, v in _SCRAPE.items() if k != "channels"})
    msg = _Chat(text="@a")
    asyncio.run(router.scrape.scrape_channels(msg, state, worker_pool(), None))
    assert not msg.sent[0].deleted and msg.texts[1] == "1. «Канал А»\n👤 @a" and state.state == Scrape.date_min


def test_a_chat_not_found_asks_before_each_flow_goes_on(monkeypatch):
    from bot.routers import scraping as router
    from bot.states import Members, Scrape, Verify

    _named_chats(monkeypatch, {"@a": "Канал А"})
    flows = [(router.scrape.scrape_channels, Scrape.channels, Scrape.date_min, "Пришлите дату «с» (ДД"),
             # ▶️ collects the project's base at once (test_members)
             (functools.partial(router.members.members_chats, scrapes=None), Members.chats, None, None),
             (router.verify.verify_channel, Verify.channel, Verify.date_min, "Пришлите дату «с»")]
    for handler, asking, next_state, next_prompt in flows:
        state = State({"account": _ACC})
        state.state = asking
        msg = Message(text="@typo")
        asyncio.run(handler(msg, state, worker_pool(), None))
        assert msg.shown[-2][0] == "1. @typo\n⚠️ нет такого"  # the list, then the question under it
        text, markup = msg.shown[-1]
        assert text == "Пришлите список заново или продолжите как есть:"
        assert button_texts(markup) == ["▶️ Продолжить всё равно", "✖️ Отмена"] and state.state == asking
        if next_state is None:
            continue

        go = Callback()
        asyncio.run(router.common.chats_ok(go, state, worker_pool(), None, None))
        assert state.state == next_state and go.message.answers[0][0].startswith(next_prompt)


def test_a_long_list_of_chats_goes_in_messages_within_telegram_s_limit(monkeypatch):
    from bot.routers import scraping as router
    from bot.states import Scrape

    chats = [f"@chan{i:03}" for i in range(40)]
    _named_chats(monkeypatch, dict.fromkeys(chats, "Т" * 120))  # long titles: ~5 400 characters in all
    state = State({"account": _ACC})
    state.state = Scrape.channels
    msg = Message(text=", ".join([*chats, "@typo"]))
    asyncio.run(router.scrape.scrape_channels(msg, state, worker_pool(), None))
    blocks = msg.shown[1:-1]  # after the 🔎, before the question
    assert len(blocks) > 1 and all(len(text) <= 4096 for text, _ in blocks)
    assert "\n\n".join(text for text, _ in blocks).count("\n👤 @chan") == 40
    assert button_texts(msg.shown[-1][1]) == ["▶️ Продолжить всё равно", "✖️ Отмена"]


def test_a_retyped_list_is_checked_again(monkeypatch):
    from bot.routers import scraping as router
    from bot.states import Scrape

    looked_up = _named_chats(monkeypatch, {"@a": "Канал А"})
    state = State({"account": _ACC})
    state.state = Scrape.channels
    asyncio.run(router.scrape.scrape_channels(Message(text="@typo"), state, worker_pool(), None))
    asyncio.run(router.scrape.scrape_channels(Message(text="@a"), state, worker_pool(), None))
    assert looked_up == [["@typo"], ["@a"]] and state.state == Scrape.date_min
    assert state.data["channels"] == "@a" and state.data["chat_labels"] == ["«Канал А» (@a)"]


def test_a_stale_continue_button_says_so():
    from bot.routers import scraping as router

    go = Callback()
    asyncio.run(router.common.chats_ok(go, State(), None, None, None))
    assert go.alerts == ["Кнопка устарела — откройте раздел заново."] and not go.message.shown


def test_a_busy_account_is_not_asked_and_the_flow_goes_on(monkeypatch):
    from bot.routers import scraping as router
    from bot.states import Scrape

    looked_up = _named_chats(monkeypatch, {"@a": "Канал А"})
    pool = worker_pool()
    pool.polling = _ACC  # autoreply reads it
    state, msg = State({"account": _ACC}), Message(text="@a")
    asyncio.run(router.scrape.scrape_channels(msg, state, pool, None))
    assert looked_up == [] and state.state == Scrape.date_min
    assert msg.shown[0][0] == "ℹ️ Названия не проверены: аккаунт сейчас занят."


def test_a_failed_lookup_goes_on_with_the_input_as_typed(monkeypatch):
    from bot.routers import scraping as router
    from bot.states import Scrape

    _named_chats(monkeypatch, {}, error=TimeoutError())
    state, msg = State({**_SCRAPE, "channels": None}), Message(text="@a")
    asyncio.run(router.scrape.scrape_channels(msg, state, worker_pool(), None))
    status = msg.sent[0]  # the 🔎 becomes the reason
    assert [text for text, _ in status.edits] == ["ℹ️ Названия не проверены: Telegram не ответил вовремя"]
    assert not status.deleted
    assert state.state == Scrape.date_min and state.data["chat_labels"] is None

    confirm = Message(text="31.01.2024")
    asyncio.run(router.scrape.scrape_run(confirm, state))
    assert "— каналы:\n\n1. @a\n\nПериод:" in confirm.shown[0][0]  # never named: as typed


def test_a_check_cut_by_a_job_s_end_goes_on_with_the_input_as_typed(monkeypatch):
    """The names are asked on the account's own client: a job ending meanwhile disconnects it, and
    Telethon cancels the pending request — that check only, not the bot."""
    from bot.routers import scraping as router
    from bot.states import Scrape

    _named_chats(monkeypatch, {}, error=Interrupted())  # borrow's, for the cancelled request
    state, msg, pool = State({**_SCRAPE, "channels": None}), Message(text="@a"), worker_pool()
    asyncio.run(router.scrape.scrape_channels(msg, state, pool, None))
    assert [text for text, _ in msg.sent[0].edits] == ["ℹ️ Названия не проверены: соединение прервано"]
    assert state.state == Scrape.date_min and not pool.busy(_ACC)


def test_an_empty_channel_list_is_asked_again(monkeypatch):
    from bot.routers import scraping as router
    from bot.states import Scrape

    looked_up = _named_chats(monkeypatch, {})
    state = State({"account": _ACC})
    state.state = Scrape.channels
    msg = Message(text=" , ")
    asyncio.run(router.scrape.scrape_channels(msg, state, worker_pool(), None))
    assert looked_up == [] and state.state == Scrape.channels
    assert msg.shown == [("Не вижу ни одного канала или группы. Пришлите ещё раз:", None)]


def test_an_interrupted_scrape_is_offered_with_its_channels_names(monkeypatch, tmp_path):
    from bot.routers import scraping as router
    from scraper.channels import ChatInfo

    record_scrapes(monkeypatch)
    looked_up = _named_chats(monkeypatch, {"@a": "Канал А", "@b": "Канал Б"})
    projects.add("n", ["@a", "@b"])
    projects.remember("n", [ChatInfo("@a", "«Канал А»", None, -1001, "a"), ChatInfo("@b", "«Канал Б»", None)])
    _checkpoint(tmp_path)
    monkeypatch.setattr(router.common, "DEFAULT_OUT", str(tmp_path))
    msg = Message()
    _project_scrape(router, msg, State({}))
    # as the project's checks named them, one block each as on its card
    assert ("Каналы:\n\n1. «Канал А»\n👤 @a · 🆔 <code>-1001</code>\n\n2. «Канал Б»\n👤 @b\n\nПериод:"
            in msg.edits[0][0])
    assert looked_up == []  # no call to Telegram


def test_the_channels_names_ride_along_with_the_scrape(monkeypatch):
    from bot.routers import scraping as router
    from bot.services.jobs import JobManager

    calls = record_scrapes(monkeypatch)
    state = State({**_SCRAPE, "date_max": "31.01.2024", "chat_labels": ["«Канал А» (@a)"]})
    asyncio.run(router.scrape.scrape_go(Callback(), ChoiceCB(scope="scrape_go", value="run"), state,
                                 worker_pool(), None, JobManager()))
    [params] = calls
    assert params.chat_labels == ["«Канал А» (@a)"]  # kept in its checkpoint


def test_the_scrape_s_run_button_is_pressed_once():
    from bot.routers.scraping import scrape

    callback = Callback()
    removed = []

    async def edit_reply_markup(reply_markup=None):
        removed.append(reply_markup)

    callback.message.edit_reply_markup = edit_reply_markup
    callback.bot = None
    # its data gone (a bad value): the run is refused, the ▶️ is gone all the same
    asyncio.run(scrape._start_scrape(callback, State(), None, None, ns(project_id=7)))
    assert removed == [None]


@pytest.mark.parametrize("key, value", [("keyword", ""), ("max_messages", None)])
def test_no_keyword_and_all_posts_by_button(key, value):
    from bot.routers.scraping import scrape
    from bot.states import Scrape

    callback = Callback()
    state = State({"keyword": "war", "max_messages": 50}, Scrape.keyword)
    asyncio.run(scrape.scrape_any(callback, ChoiceCB(scope="scrape_any", value=key), state))
    assert state.data[key] == value and state.state == Scrape.confirm
    assert callback.message.edits[0][0].startswith("<b>🎛 Дополнительно</b> — ")  # in the prompt's place


def test_a_finished_scraper_job_s_status_no_longer_says_it_runs():
    """Its ⏹ and 📊 gone, «запущено… может занять много времени» becomes «закончено… итог — ниже»."""
    from bot.routers import scraping as router
    from scraper.channels import started

    edits = []

    async def edit_text(text, parse_mode=None, reply_markup=None):
        edits.append((text, reply_markup))

    status = ns(html_text=started("<b>🔍 Найти пропуски</b>", "🤖 w1") + "\nОстальные функции бота доступны.",
                edit_text=edit_text)
    asyncio.run(router.common.drop_button(status))
    assert edits == [("<b>🔍 Найти пропуски</b> — закончено на аккаунте 🤖 w1. Итог — ниже.", None)]
