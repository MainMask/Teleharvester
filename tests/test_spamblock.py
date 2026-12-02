"""The @SpamBot status check (functions/spamblock.py): a worker's restriction read, released or rehomed; dead sessions
out of the pool, with their cause."""

import asyncio
import os
from datetime import datetime
from types import SimpleNamespace as ns

import pytest

from modules import projects, restricted_workers

import conftest
from fakes import Storage, collect


class TestSpamBlockUnblock:
    def test_unblock_failure_is_reported(self):
        from telethon.errors import YouBlockedUserError

        from functions.spamblock import SpamBlockFunc

        class _S:
            async def get_me(self):
                return ns(username="C1", first_name="Acc", last_name=None)

            def conversation(self, *_):
                raise YouBlockedUserError(request=None)

            async def __call__(self, request):
                raise RuntimeError("no unblock")

        fn = SpamBlockFunc(Storage(), ns(delay=[0]))
        msgs, report = collect()
        assert asyncio.run(fn.check(_S(), report)) is None
        assert any("⚠️ @C1 — не удалось разблокировать @SpamBot" in m for m in msgs)

    def test_still_blocked_after_unblock_is_tried_once(self):
        from telethon.errors import YouBlockedUserError

        from functions.spamblock import SpamBlockFunc

        unblocks = []

        class _S:
            async def get_me(self):
                return ns(username="C1", first_name="Acc", last_name=None)

            def conversation(self, *_):
                raise YouBlockedUserError(request=None)

            async def __call__(self, request):
                from telethon.tl.functions.contacts import UnblockRequest

                if isinstance(request, UnblockRequest):  # not the freeze check's app config
                    unblocks.append(request)

        fn = SpamBlockFunc(Storage(), ns(delay=[0]))
        msgs, report = collect()
        assert asyncio.run(fn.check(_S(), report)) is None
        assert len(unblocks) == 1
        assert any("⚠️ @C1 — @SpamBot всё ещё заблокирован" in m for m in msgs)


class TestSpamBlockReport:
    def _check(self, reply, username="C1", progress=None):
        from functions.spamblock import SpamBlockFunc

        class _Conv:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def send_message(self, text):
                pass

            async def get_response(self):
                return ns(message=reply)

        class _S:
            async def get_me(self):
                return ns(id=7, username=username, first_name="Acc", last_name=None)

            def conversation(self, *_):
                return _Conv()

        msgs, report = collect()
        func = SpamBlockFunc(Storage(), ns(delay=[0]))
        func.progress = progress
        result = asyncio.run(func.check(_S(), report))
        return msgs, result

    def test_restricted_workers_count_as_errors_in_the_summary(self):
        from bot.services.progress import Progress

        progress = Progress()
        self._check("Good news, no limits are currently applied.", progress=progress)
        self._check("Unfortunately...\nlimited until 12 Nov 2026, 10:00 UTC.", progress=progress)
        self._check("К сожалению...\nВаш аккаунт ограничен.", progress=progress)
        assert (progress.ok, progress.failed) == (1, 2)

    CLEAN = "Good news, no limits are currently applied."

    @pytest.mark.parametrize("reply, username, said, status", [
        (CLEAN, "C1", "✅ @C1 — без ограничений", "active"),
        (CLEAN, None, "✅ Acc — без ограничений", "active"),  # no username: its name
        ("Unfortunately...\nlimited until 12 Nov 2026, 10:00 UTC.", "C1", "🚫 @C1 — ЛС ограничены до 12 Nov 2026",
         "12 Nov 2026"),
        # @SpamBot answers in the session's language (random for an account added by phone): a date is a date
        ("К сожалению...\nОграничения будут сняты 12 нояб. 2026 г., 10:00 UTC.", "C1",
         "🚫 @C1 — ЛС ограничены до 12 нояб. 2026", "12 нояб. 2026"),
        ("很遗憾……\n您的账号将于 2026年11月12日 10:00 UTC 解除限制。", "C1", "🚫 @C1 — ЛС ограничены до 2026年11月12日",
         "2026年11月12日"),
        ("Niestety...\nOgraniczenia zostaną zniesione 12.11.2026, 10:00 UTC.", "C1",
         "🚫 @C1 — ЛС ограничены до 12.11.2026", "12.11.2026"),
        # a year alone: still a date
        ("Unfortunately...\nreleased in 2026, somehow.", "C1", "🚫 @C1 — ЛС ограничены до 2026", "2026"),
        ("К сожалению...\nВаш аккаунт ограничен.", "C1", "⛔ @C1 — ограничен бессрочно", "permanent"),  # no year
    ])
    def test_the_reply_says_the_account_s_status(self, reply, username, said, status):
        msgs, result = self._check(reply, username)
        assert msgs == [said] and result[0] == status


class TestSpamBlockUnusableWorkers:
    """Dead sessions leave the pool; permanently restricted ones are excluded until clean."""

    class _S:
        def __init__(self, path, reply=None, me=True):
            self.path, self.reply, self.me = path, reply, me
            self.session = ns(_entities=set())

        async def connect(self):
            pass

        async def disconnect(self):
            pass

        async def get_me(self):
            if self.me is None:
                return None  # what Telethon returns for a banned / logged-out account
            if isinstance(self.me, Exception):
                raise self.me
            return ns(id=7, username="C1", first_name="Acc", last_name=None)

        def conversation(self, *_):
            reply = self.reply

            class _Conv:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *exc):
                    return False

                async def send_message(self, text):
                    pass

                async def get_response(self):
                    return ns(message=reply)

            return _Conv()

    def _storage(self, tmp_path, sessions):
        from modules.storages.sessions_storage import SessionsStorage

        (tmp_path / "sessions").mkdir(exist_ok=True)
        storage = SessionsStorage("sessions", 1, "x", home=conftest.home())
        for s in sessions:
            (tmp_path / s.path).write_text("x")
            storage.full_sessions[s.path] = s
        return storage

    def _run(self, storage, replies=False):
        from functions.spamblock import SpamBlockFunc

        fn = SpamBlockFunc(storage, ns(delay=[0]))
        fn.sessions = storage.sessions
        msgs, report = collect()
        asyncio.run(fn.run(report, replies=replies))
        return msgs

    def test_spambot_replies_are_shown_once_each(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        forever = "Unfortunately...\nyou are limited forever."
        workers = [self._S(f"sessions/{n}.jsession", reply=forever) for n in "ab"]
        workers.append(self._S("sessions/c.jsession", reply="Good news, no limits are currently applied."))
        storage = self._storage(tmp_path, workers)

        assert not any(m.startswith("💬") for m in self._run(storage))  # only when asked

        quotes = [m for m in self._run(storage, replies=True) if m.startswith("💬")]
        assert quotes == [f"💬 Ответ @SpamBot (@C1, @C1):\n{forever}"]  # the clean one: no quote

    def test_spambot_reply_is_cut_to_700(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        storage = self._storage(tmp_path, [self._S("sessions/a.jsession", reply="x\n" + "y" * 2000)])

        quote = [m for m in self._run(storage, replies=True) if m.startswith("💬")][0]
        assert quote.endswith("…") and len(quote.split(":\n", 1)[1]) == 701

    def test_entries_of_gone_sessions_are_dropped(self, monkeypatch, tmp_path):
        from modules import restricted_workers

        monkeypatch.chdir(tmp_path)
        restricted_workers.save(["sessions/gone.jsession"])
        restricted_workers.save_status({"sessions/gone2.jsession": "active"})
        s = self._S("sessions/a.jsession", reply="Good news, no limits are currently applied.")

        self._run(self._storage(tmp_path, [s]))

        assert restricted_workers.load() == set()
        assert restricted_workers.load_status() == {"sessions/a.jsession": "active"}

    def test_dead_session_moves_to_inactive(self, monkeypatch, tmp_path):
        from modules import batches, profile_done

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(profile_done, "worker_key", lambda storage, path: {"sessions/d.jsession": "42"}.get(path))
        dead = self._S("sessions/d.jsession", me=None)
        alive = self._S("sessions/a.jsession", reply="Good news, no limits are currently applied.")
        storage = self._storage(tmp_path, [dead, alive])

        msgs = self._run(storage)

        assert (tmp_path / "sessions" / "inactive" / "d.jsession").exists()
        assert storage.sessions == [alive]
        assert list(batches._load()["accounts"]) == ["42"] and "died" in batches._load()["accounts"]["42"]  # its day
        # the fake answers no probe: the cause unknown, not kept
        assert "💀 d.jsession — сессия мертва (бан или вылет — причину узнать не удалось), перенесена в inactive/ " \
               "папки проекта" in msgs

    @pytest.mark.parametrize("error, cause, why", [
        ("UserDeactivatedBanError", "banned", "аккаунт забанен"),
        ("UserDeactivatedError", "banned", "аккаунт забанен"),
        ("AuthKeyUnregisteredError", "logged_out", restricted_workers.CAUSE_TEXTS["logged_out"]),
        ("SessionRevokedError", "logged_out", restricted_workers.CAUSE_TEXTS["logged_out"]),
    ])
    def test_a_dead_session_s_cause_is_told_and_kept_under_its_new_path(self, monkeypatch, tmp_path, error, cause,
                                                                         why):
        from telethon import errors

        from modules import restricted_workers

        monkeypatch.chdir(tmp_path)

        class _Dead(self._S):
            async def __call__(self, request):  # what Telegram answers the account's own lookup
                raise getattr(errors, error)(request)

        dead = _Dead("sessions/d.jsession", me=None)
        storage = self._storage(tmp_path, [dead])

        msgs = self._run(storage)

        assert f"💀 d.jsession — сессия мертва ({why}), перенесена в inactive/ папки проекта" in msgs
        new = os.path.join("sessions", "inactive", "d.jsession")
        assert restricted_workers.load_dead() == {new: cause}
        restricted_workers.forget(new)  # the dead file deleted (🗑): its cause goes too
        assert restricted_workers.load_dead() == {}

    def test_a_duplicated_key_is_a_dead_session_logged_out(self, monkeypatch, tmp_path):
        """AUTH_KEY_DUPLICATED (get_me raises it, unswallowed): the key is dropped for good, not a check that failed."""
        from telethon.errors import AuthKeyDuplicatedError

        from modules import restricted_workers

        monkeypatch.chdir(tmp_path)
        dup = self._S("sessions/d.jsession", me=AuthKeyDuplicatedError(request=None))
        storage = self._storage(tmp_path, [dup])

        msgs = self._run(storage)

        assert (f"💀 d.jsession — сессия мертва ({restricted_workers.CAUSE_TEXTS['logged_out']}), перенесена в "
                "inactive/ папки проекта") in msgs
        assert storage.sessions == []
        assert restricted_workers.load_dead() == {os.path.join("sessions", "inactive", "d.jsession"): "logged_out"}

    def test_permanent_is_excluded_until_clean(self, monkeypatch, tmp_path):
        from modules import contacts_ledger, restricted_workers

        from modules import batches, profile_done

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(profile_done, "worker_key", lambda storage, path: "42")
        contacts_ledger.save(conftest.home(), {"1": 7, "2": 7, "3": 8})
        s = self._S("sessions/a.jsession", reply="Unfortunately...\nyou are limited forever.")
        storage = self._storage(tmp_path, [s])

        msgs = self._run(storage)
        assert restricted_workers.load() == {"sessions/a.jsession"}
        assert storage.sessions == [s]  # stays in sessions/
        assert "restricted" in batches._load()["accounts"]["42"]  # the day it was, for its batch's numbers
        assert "⛔ @C1 — ограничен бессрочно, его контакты (2) переданы другим воркерам" in msgs  # no .jsession: shared

        s.me = RuntimeError("network")  # a failed check keeps the entry
        self._run(storage)
        assert restricted_workers.load() == {"sessions/a.jsession"}

        s.me, s.reply = True, "Good news, no limits are currently applied."
        self._run(storage)
        assert restricted_workers.load() == set()

    def test_report_is_grouped_working_first(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        workers = [  # every group out of place
            self._S("sessions/e.jsession", me=RuntimeError("network")),
            self._S("sessions/d.jsession", me=None),
            self._S("sessions/c.jsession", reply="Unfortunately...\nyou are limited forever."),
            self._S("sessions/b.jsession", reply="Unfortunately...\nyou are limited until 12 Nov 2026."),
            self._S("sessions/a.jsession", reply="Good news, no limits are currently applied."),
        ]
        msgs = self._run(self._storage(tmp_path, workers))

        assert [m.split()[0] for m in msgs] == ["✅", "🚫", "⛔", "💀", "⚠️"]
        assert msgs[-1] == "⚠️ e.jsession — не удалось опросить: network"
        assert msgs[2] == "⛔ @C1 — ограничен бессрочно"  # no contacts: no tail

    def test_check_result_is_kept_for_the_accounts_list(self, monkeypatch, tmp_path):
        from modules import restricted_workers

        monkeypatch.chdir(tmp_path)
        s = self._S("sessions/a.jsession", reply="Unfortunately...\nyou are limited until 12 Nov 2026.")
        storage = self._storage(tmp_path, [s])

        self._run(storage)
        assert restricted_workers.load_status() == {"sessions/a.jsession": "12 Nov 2026"}
        assert storage.sessions == [s]  # stays in sessions/

        s.me = RuntimeError("network")  # a failed check keeps the entry
        self._run(storage)
        assert restricted_workers.load_status() == {"sessions/a.jsession": "12 Nov 2026"}

        s.me, s.reply = True, "Unfortunately...\nyou are limited forever."  # permanent: no date
        self._run(storage)
        assert restricted_workers.load_status() == {}

        s.reply = "Unfortunately...\nyou are limited until 12 Nov 2026."
        self._run(storage)
        s.reply = "Good news, no limits are currently applied."
        self._run(storage)
        assert restricted_workers.load_status() == {"sessions/a.jsession": "active"}


def test_a_dead_session_s_unknown_cause_clears_the_one_kept_for_its_file_before(monkeypatch, tmp_path):
    """Died once (banned), added again, died again of a cause not found: no "бан" left for it."""
    from modules import restricted_workers

    monkeypatch.chdir(tmp_path)
    case = TestSpamBlockUnusableWorkers()
    old = os.path.join("sessions", "inactive", "d.jsession")
    restricted_workers.save_dead({old: "banned", "sessions/inactive/other.jsession": "logged_out"})
    storage = case._storage(tmp_path, [case._S("sessions/d.jsession", me=None)])
    case._run(storage)
    assert restricted_workers.load_dead() == {"sessions/inactive/other.jsession": "logged_out"}


def test_a_restriction_over_ramps_the_worker_again(monkeypatch, tmp_path):
    """@SpamBot clean again after a restriction (until a date, or a permanent one): account_limits.restart; a worker
    clean before, or never checked, is not ramped again."""
    from functions.spamblock import SpamBlockFunc
    from modules import account_limits

    from fakes import SpamBotSession, spambot_storage

    restarted = []
    monkeypatch.setattr(account_limits, "restart", restarted.append)
    workers = [SpamBotSession(uid, tmp_path) for uid in (1, 2, 3, 4)]  # every one clean now
    storage = spambot_storage(monkeypatch, tmp_path, workers)
    restricted_workers.save_status({workers[0].path: "12 Nov 2026", workers[1].path: "active"})
    restricted_workers.save([workers[2].path])

    fn = SpamBlockFunc(storage, ns(delay=[0]))
    fn.sessions = workers
    asyncio.run(fn.scan(collect()[1]))

    assert sorted(restarted) == ["1", "3"]


# --- 🥶 frozen: Telegram's read-only mode, told by its app config (help.getAppConfig's freeze_*) ----------

SINCE, UNTIL = (datetime(2026, 11, 20, 12).timestamp(), datetime(2026, 12, 20, 12).timestamp())
FROZEN = {"freeze_since_date": SINCE, "freeze_until_date": UNTIL, "freeze_appeal_url": "https://t.me/spambot?start=a"}
FROZEN_LINE = "🥶 @w1 — заморожен Telegram с 20.11.2026; удаление 20.12.2026, если апелляцию не примут: " \
              "https://t.me/spambot?start=a"


def _frozen_scan(monkeypatch, tmp_path, workers):
    from functions.spamblock import SpamBlockFunc

    from fakes import spambot_storage

    storage = spambot_storage(monkeypatch, tmp_path, workers)
    fn = SpamBlockFunc(storage, ns(delay=[0]))
    fn.sessions = list(workers)
    msgs, report = collect()
    blocks = asyncio.run(fn.run(report))
    return fn, msgs, blocks


def test_a_frozen_worker_is_told_with_its_dates_and_kept_as_permanently_restricted(monkeypatch, tmp_path):
    from fakes import SPAMBOT_FOREVER, SpamBotSession

    worker = SpamBotSession(1, tmp_path, reply=SPAMBOT_FOREVER, frozen=FROZEN)
    _, msgs, blocks = _frozen_scan(monkeypatch, tmp_path, [worker])

    assert msgs == [FROZEN_LINE] and blocks == {"frozen": [worker]}
    assert restricted_workers.load() == {worker.path}  # out of the work, its proxy for the restricted list's
    status = restricted_workers.load_status()
    assert status == {worker.path: "frozen:20.12.2026"}
    assert restricted_workers.classify(worker.path, {worker.path}, status) == (2, "🥶 заморожен, удаление 20.12.2026")
    import json

    from modules import batches

    kept = json.load(open(batches.PATH, encoding="utf-8"))["accounts"]["1"]
    assert "frozen" in kept and "restricted" not in kept  # 🏷 Партии count it apart


def test_a_frozen_worker_is_frozen_whatever_spambot_says(monkeypatch, tmp_path):
    """A frozen one's @SpamBot reply is not known to tell it: a clean one must not send it back to work."""
    from fakes import SpamBotSession

    worker = SpamBotSession(1, tmp_path, frozen=FROZEN)  # @SpamBot: "Good news, no limits…"
    _, msgs, blocks = _frozen_scan(monkeypatch, tmp_path, [worker])
    assert msgs == [FROZEN_LINE] and blocks == {"frozen": [worker]}


def test_a_frozen_worker_that_cannot_write_to_spambot_is_frozen_not_unchecked(monkeypatch, tmp_path):
    from fakes import SpamBotSession

    class _Mute(SpamBotSession):
        def conversation(self, *_):
            raise RuntimeError("FROZEN_METHOD_INVALID")

    _, msgs, blocks = _frozen_scan(monkeypatch, tmp_path, [_Mute(1, tmp_path, frozen=FROZEN), _Mute(2, tmp_path)])
    assert msgs == [FROZEN_LINE, "⚠️ @w2 — не удалось проверить: FROZEN_METHOD_INVALID"]
    assert list(blocks) == ["frozen"]


def test_a_restricted_worker_not_frozen_is_read_by_its_spambot_reply(monkeypatch, tmp_path):
    from fakes import SPAMBOT_FOREVER, SpamBotSession

    workers = [SpamBotSession(1, tmp_path, reply=SPAMBOT_FOREVER, frozen={"freeze_since_date": 0}),
               SpamBotSession(2, tmp_path, reply="Unfortunately...\nyou are limited until 12 Nov 2026.")]
    _, msgs, blocks = _frozen_scan(monkeypatch, tmp_path, workers)
    assert msgs == ["🚫 @w2 — ЛС ограничены до 12 Nov 2026", "⛔ @w1 — ограничен бессрочно"]
    assert restricted_workers.load_status() == {workers[1].path: "12 Nov 2026"}


def test_a_worker_unfrozen_is_back_in_the_work_and_ramped(monkeypatch, tmp_path):
    from modules import account_limits

    from fakes import SPAMBOT_FOREVER, SpamBotSession

    restarted = []
    monkeypatch.setattr(account_limits, "restart", restarted.append)
    worker = SpamBotSession(1, tmp_path, reply=SPAMBOT_FOREVER, frozen={**FROZEN, "freeze_until_date": 0})
    fn, msgs, _ = _frozen_scan(monkeypatch, tmp_path, [worker])
    assert msgs == ["🥶 @w1 — заморожен Telegram с 20.11.2026: https://t.me/spambot?start=a"]  # no deletion date
    assert restricted_workers.classify(worker.path, {worker.path}, restricted_workers.load_status())[1] == \
        "🥶 заморожен"

    worker.reply, worker.frozen = "Good news, no limits are currently applied.", {}
    asyncio.run(fn.run(collect()[1]))
    assert restricted_workers.load() == set() and restricted_workers.load_status() == {worker.path: "active"}
    assert restarted == ["1"]


def test_a_frozen_worker_whose_config_is_not_read_stays_frozen(monkeypatch, tmp_path):
    """Its @SpamBot reply may read clean: an app config not read must not send it back to work."""
    from modules import account_limits

    from fakes import SpamBotSession

    class _Unread(SpamBotSession):
        async def __call__(self, request):
            if not self.frozen:
                raise TimeoutError("config timed out")
            return await super().__call__(request)

    restarted = []
    monkeypatch.setattr(account_limits, "restart", restarted.append)
    frozen, clean = _Unread(1, tmp_path, frozen=FROZEN), _Unread(2, tmp_path)  # @SpamBot: "Good news, no limits…"
    fn, _, _ = _frozen_scan(monkeypatch, tmp_path, [frozen, clean])
    frozen.frozen = {}
    msgs, report = collect()
    asyncio.run(fn.run(report))
    assert msgs == ["✅ @w2 — без ограничений", "⚠️ @w1 — заморожен, проверить не удалось: config timed out"]
    assert restricted_workers.load() == {frozen.path}  # never found frozen: read by its reply, as before
    assert restricted_workers.load_status() == {frozen.path: "frozen:20.12.2026", clean.path: "active"}
    assert restarted == []


def test_a_frozen_worker_s_people_wait_and_its_offer_says_it_is_frozen(monkeypatch, tmp_path):
    from bot.routers.spamblock import offer_release
    from modules import contacts_ledger

    from fakes import SPAMBOT_FOREVER, Bot, SpamBotSession

    contacts_ledger.save(conftest.home(), {"10": 1})
    worker = SpamBotSession(1, tmp_path, reply=SPAMBOT_FOREVER, frozen=FROZEN)
    fn, msgs, _ = _frozen_scan(monkeypatch, tmp_path, [worker])
    assert msgs == [FROZEN_LINE + ", его контакты (1) ждут решения"]

    bot = Bot()
    asyncio.run(offer_release(bot, 1, fn))
    (text, _), = bot.sent
    assert text.startswith("🥶 @w1 — заморожен, удаление 20.12.2026\nЕго контакты (1) ждут решения")
    assert "Если апелляцию не подавать или её отклонят, передайте их другим воркерам." in text


def test_frozen_workers_proxies_not_freed_without_a_list_for_the_restricted_are_told(monkeypatch, tmp_path):
    from bot.routers import spamblock

    from fakes import SPAMBOT_FOREVER, Bot, SpamBotSession

    worker = SpamBotSession(1, tmp_path, reply=SPAMBOT_FOREVER, frozen=FROZEN)
    fn, _, _ = _frozen_scan(monkeypatch, tmp_path, [worker])
    monkeypatch.setattr(spamblock, "rehome", lambda storage, dry_run=False: {"out": [], "back": [], "stuck": []})
    workspace = ns(project_id=7, pool=ns(storage=fn.storage))

    bot = Bot()
    asyncio.run(spamblock.rehome_after_check(bot, 1, workspace))
    (text, _), = bot.sent
    assert text.startswith("🥶 Замороженных: 1 — их прокси не освобождены: задайте прокси для ограниченных")

    os.makedirs(fn.storage.home, exist_ok=True)
    open(projects.restricted_proxies_path(fn.storage.home), "w").write("\n")  # emptied by hand: no list as well
    bot = Bot()
    asyncio.run(spamblock.rehome_after_check(bot, 1, workspace))
    (text, _), = bot.sent
    assert text.startswith("🥶 Замороженных: 1")

    open(projects.restricted_proxies_path(fn.storage.home), "w").write("socks5://1.2.3.4:1080\n")
    bot = Bot()
    asyncio.run(spamblock.rehome_after_check(bot, 1, workspace))
    assert bot.sent == []  # the list there: the move takes it (nothing pending in this stub)


def test_a_worker_a_job_finds_frozen_is_out_of_every_job_at_once(monkeypatch, tmp_path):
    """FROZEN_METHOD_INVALID mid-job (a join, a reaction…): 🥶 now, not at the next status check; its batch's day."""
    import json

    from telethon.errors import FrozenMethodInvalidError

    from functions.base import TelethonFunction
    from modules import batches
    from modules.account_limits import SpamLimited

    from fakes import SpamBotSession, spambot_storage

    worker = SpamBotSession(1, tmp_path, frozen=FROZEN)
    storage = spambot_storage(monkeypatch, tmp_path, [worker])
    fn = TelethonFunction(storage, ns(delay=[0]))

    async def join():
        raise FrozenMethodInvalidError(request=None)

    with pytest.raises(SpamLimited, match="заморожен"):
        asyncio.run(fn.safe_call(join, worker))
    assert restricted_workers.load() == {worker.path}
    assert restricted_workers.load_status() == {worker.path: "frozen:20.12.2026"}
    assert "frozen" in json.load(open(batches.PATH, encoding="utf-8"))["accounts"]["1"]


def test_a_worker_a_job_finds_frozen_is_frozen_even_with_its_config_not_read(monkeypatch, tmp_path):
    """Its deletion date not known then: 🥶 all the same, and the job told it is frozen, not the config's error."""
    from telethon.errors import FrozenMethodInvalidError

    from functions.base import TelethonFunction
    from modules.account_limits import SpamLimited

    from fakes import SpamBotSession, spambot_storage

    class _Unread(SpamBotSession):
        async def __call__(self, request):
            raise ConnectionError("config not read")

    worker = _Unread(1, tmp_path)
    fn = TelethonFunction(spambot_storage(monkeypatch, tmp_path, [worker]), ns(delay=[0]))

    async def join():
        raise FrozenMethodInvalidError(request=None)

    with pytest.raises(SpamLimited, match="заморожен"):
        asyncio.run(fn.safe_call(join, worker))
    assert restricted_workers.load_status() == {worker.path: "frozen:"}
