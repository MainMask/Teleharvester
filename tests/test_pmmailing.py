"""Offline tests for PmMailingFunc's stateful bits: daily caps, skip-sent, peer resolution.

No disk writes (save_* patched) and no network (fake session). Pins behaviour the
recipient-prep refactor must preserve.
"""

import asyncio
import json
import os
import types
from contextlib import asynccontextmanager
from datetime import date
from unittest.mock import patch

import pytest

from telethon import errors
from telethon.tl import types as tl_types

import functions.pmmailing as pm
from functions.pmmailing import PmMailingFunc
from modules.rich_message import RichContent

import conftest


def _fn():
    storage = types.SimpleNamespace(sessions=[], home=conftest.home())
    settings = types.SimpleNamespace(delay=[0], per_account_daily=[30], pm_gap=[0])
    return PmMailingFunc(storage, settings)


def _run_campaign(n_recipients, cap=(10_000,)):
    """One worker (id 1) mails n recipients under `cap` ([limits] per_account_daily); returns the recipients it sent
    to."""
    @asynccontextmanager
    async def ctx(session):
        yield

    async def get_me():
        return types.SimpleNamespace(id=1, first_name="A")

    async def anoop(*args, **kwargs):
        return None

    session = types.SimpleNamespace(get_me=get_me, send_message=anoop)
    storage = types.SimpleNamespace(sessions=[session], ainitialize_session=ctx, home=conftest.home(),
                                    jsessions_paths={}, get_session_path=lambda s: None)  # a .session worker
    settings = types.SimpleNamespace(delay=[0], per_account_daily=list(cap), pm_gap=[0])
    fn = PmMailingFunc(storage, settings)

    recipients = [f"user{i}" for i in range(n_recipients)]
    asyncio.run(fn.run(recipients, RichContent(text="hi"), anoop))
    return list(fn.stats)


class TestDailyCap:
    """per_account_daily goes through modules.account_limits.DailyCounter (tested there)."""

    def test_account_stops_at_its_cap_and_it_is_saved(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "account_limits.json"))

        assert _run_campaign(3, cap=[1]) == ["user0"]
        saved = json.loads((tmp_path / "account_limits.json").read_text())
        assert saved == {"1": {"date": date.today().isoformat(), "count": 1}}

    def test_zero_means_unlimited(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "account_limits.json"))

        assert len(_run_campaign(3, cap=[0])) == 3

    def test_a_range_stops_the_account_at_its_own_number_for_the_day(self, tmp_path, monkeypatch):
        from modules.account_limits import day_cap

        monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "account_limits.json"))

        assert len(_run_campaign(10, cap=[2, 5])) == day_cap([2, 5], "1")

    @pytest.mark.unwarmed
    def test_a_never_warmed_account_writes_to_no_one(self, tmp_path, monkeypatch):
        from modules import warmup

        monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "account_limits.json"))
        assert _run_campaign(2, cap=[0]) == []
        warmup.update("1", status=warmup.WARMED)
        assert len(_run_campaign(2, cap=[0])) == 2


class TestFilterUnsent:
    def test_drops_already_recorded(self):
        fn = _fn()
        fn.stats = {"alice": {"count": 1}, "123": {"count": 1}}
        recipients = [
            "alice",                                   # string, already sent
            "bob",                                     # string, new
            {"username": "carol", "user_id": 9},       # dict keyed by username, new
            {"user_id": 123, "access_hash": 5},        # dict keyed by user_id, already sent
        ]
        assert fn.filter_unsent(recipients) == ["bob", {"username": "carol", "user_id": 9}]

    def test_drops_a_base_row_recorded_under_its_username_by_older_stats(self):
        fn = _fn()
        fn.stats = {"alice": {"count": 1}}  # written when a base row's key was its username
        recipients = [
            {"user_id": 1, "access_hash": 5, "username": "alice"},  # already sent
            {"user_id": 2, "access_hash": 6, "username": ""},       # new
        ]
        assert fn.filter_unsent(recipients) == [{"user_id": 2, "access_hash": 6, "username": ""}]

    def test_a_person_mailed_from_a_list_is_not_mailed_again_from_a_base(self):
        fn = _fn()
        fn.stats = {"@Alice": {"count": 1}}  # a project's uploaded list
        recipients = [
            {"user_id": 1, "access_hash": 5, "username": "alice"},  # the same person, any case
            {"user_id": 2, "access_hash": 6, "username": "bob"},
        ]
        assert fn.filter_unsent(recipients) == [{"user_id": 2, "access_hash": 6, "username": "bob"}]

    def test_a_person_mailed_from_a_base_is_not_mailed_again_from_a_list(self):
        fn = _fn()
        fn._unsaved = 0
        fn.stats = {}
        fn.record_success({"user_id": 1, "access_hash": 5, "username": "Alice"})
        assert fn.stats == {"1": {"count": 1, "last_date": fn.stats["1"]["last_date"], "username": "Alice"}}
        assert fn.filter_unsent(["@alice", "@bob"]) == ["@bob"]

    def test_phones_and_ids_are_not_taken_for_usernames(self):
        fn = _fn()
        fn.stats = {"123": {"count": 1}, "+79991234567": {"count": 1}}
        assert fn.filter_unsent(["123", "+79991234567", "+79990000000"]) == ["+79990000000"]
        assert fn.filter_unsent([{"user_id": 5, "access_hash": 1, "username": ""}]) == \
            [{"user_id": 5, "access_hash": 1, "username": ""}]

    def test_a_list_s_links_are_matched_with_a_base_s_usernames(self, tmp_path):
        # a pasted list and a .txt are read as a project's list is: a t.me link is its @username
        lines = ["https://t.me/alice", "  bobby ", "", "+7 999 123-45-67", "Иван"]
        assert pm.PmMailingFunc.parse_list(lines) == ["@alice", "@bobby", "+7 999 123-45-67", "Иван"]
        path = tmp_path / "list.txt"
        path.write_text("\n".join(lines), encoding="utf-8")
        assert _fn().load_recipients(str(path)) == ["@alice", "@bobby", "+7 999 123-45-67", "Иван"]

        fn = _fn()
        fn._unsaved = 0
        fn.stats = {}
        fn.record_success({"user_id": 1, "access_hash": 5, "username": "alice"})  # mailed from a base
        assert fn.filter_unsent(pm.PmMailingFunc.parse_list(lines)) == ["@bobby", "+7 999 123-45-67", "Иван"]


class TestResolvePeer:
    def test_dict_becomes_input_peer_user(self):
        fn = _fn()
        peer = asyncio.run(fn.resolve_peer(None, {"user_id": 42, "access_hash": 7}))
        assert isinstance(peer, tl_types.InputPeerUser)
        assert peer.user_id == 42 and peer.access_hash == 7

    def test_username_passthrough(self):
        fn = _fn()
        assert asyncio.run(fn.resolve_peer(None, "someuser")) == "someuser"

    def test_phone_imports_contact(self):
        fn = _fn()
        imported_user = object()

        async def session(request):  # telethon client is called with the request
            return types.SimpleNamespace(users=[imported_user], retry_contacts=[])

        result = asyncio.run(fn.resolve_peer(session, "+15551234567"))
        assert result is imported_user


class TestStatsSaveBatching:
    """pm_mailing.json is flushed every STATS_SAVE_EVERY successes, not per send,
    and the tail is always persisted by run()."""

    def test_batches_saves_and_flushes_tail(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "account_limits.json"))

        saves = []
        real_save = PmMailingFunc.save_stats

        def spy(self):
            saves.append(1)
            real_save(self)

        with patch.object(PmMailingFunc, "save_stats", spy):
            _run_campaign(60)

        # 60 successes, STATS_SAVE_EVERY=25 -> 2 periodic flushes (at 25, 50) + 1 tail flush
        assert pm.STATS_SAVE_EVERY == 25
        assert len(saves) == 3  # not 60 (one per send)

        data = json.loads(open(os.path.join(conftest.home(), "pm_mailing.json")).read())
        assert len(data) == 60  # tail flushed: every success persisted


class _Worker:
    """A stub worker: answer(ids) is its users.getRequirementsToContact reply, refuse an
    error its sends raise; `sent` collects whom it wrote to (a user id or a username)."""

    def __init__(self, uid, name, premium=False, answer=None, refuse=None):
        self.uid, self.name, self.premium = uid, name, premium
        self.answer, self.refuse = answer, refuse
        self.path, self.checks, self.sent, self.connects = f"{name}.session", [], [], 0

    async def get_me(self):
        return types.SimpleNamespace(id=self.uid, first_name=self.name, premium=self.premium)

    async def send_message(self, peer, text, **kwargs):
        if self.refuse:
            raise self.refuse
        self.sent.append(peer.user_id if isinstance(peer, tl_types.InputPeerUser) else peer)

    async def __call__(self, request):
        ids = [user.user_id for user in request.id]
        self.checks.append(ids)
        return self.answer(ids)


def _run_workers(tmp_path, monkeypatch, recipients, workers, cap=0, gap=0, added=None, run_id=None):
    """The workers mail `recipients`, in this order; returns (reports, stats). `gap`: pm_gap; `added`: {worker's
    uid: its added_at} (else 0: long with the bot); `run_id`: the outreach run the sends are logged under."""
    monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "account_limits.json"))
    reports = []

    @asynccontextmanager
    async def ctx(session):
        session.connects += 1
        yield

    async def report(text):
        reports.append(text)

    # worker_id() reads a worker's user id from its .jsession: the base's owner is found by it
    jsessions = {w.path: types.SimpleNamespace(account=types.SimpleNamespace(
        account=types.SimpleNamespace(user_id=w.uid, added_at=(added or {}).get(w.uid, 0)),
        registered_at=None, registration_month=None)) for w in workers}
    storage = types.SimpleNamespace(sessions=list(workers), ainitialize_session=ctx, home=conftest.home(),
                                    jsessions_paths=jsessions, get_session_path=lambda s: s.path)
    settings = types.SimpleNamespace(delay=[0], per_account_daily=[cap], pm_gap=[gap])
    fn = PmMailingFunc(storage, settings)
    asyncio.run(fn.run(recipients, RichContent(text="hi"), report, run_id))
    return reports, fn.stats


def _run_base(tmp_path, monkeypatch, recipients, answer=None, premium=False, refuse=None):
    """One worker mails `recipients`. Returns (checks, sent, reports, stats)."""
    worker = _Worker(1, "A", premium, answer, refuse)
    reports, stats = _run_workers(tmp_path, monkeypatch, recipients, [worker])
    return worker.checks, worker.sent, reports, stats


def _rows(n):
    return [{"user_id": i, "access_hash": 10 + i} for i in range(1, n + 1)]


class TestContactRequirements:
    """A base row is checked with users.getRequirementsToContact before it is sent to."""

    def test_paid_and_premium_only_are_skipped_unsent(self, tmp_path, monkeypatch):
        answers = {1: tl_types.RequirementToContactEmpty(), 2: tl_types.RequirementToContactPremium(),
                   3: tl_types.RequirementToContactPaidMessages(stars_amount=50)}
        checks, sent, reports, stats = _run_base(
            tmp_path, monkeypatch, _rows(3), lambda ids: [answers[i] for i in ids])

        assert checks == [[1, 2, 3]] and sent == [1] and list(stats) == ["1"]
        assert "[A] пропущено: 2 — пишут только контакты и Premium" in reports
        assert "[A] пропущено: 3 — платные сообщения: 50 ⭐" in reports
        assert "Пропущено по настройкам получателя: только Premium — 1, платные — 1" in reports

    def test_a_premium_worker_writes_to_premium_only(self, tmp_path, monkeypatch):
        _checks, sent, _reports, _stats = _run_base(
            tmp_path, monkeypatch, _rows(1),
            lambda ids: [tl_types.RequirementToContactPremium()], premium=True)
        assert sent == [1]

    def test_checked_in_batches(self, tmp_path, monkeypatch):
        checks, sent, _reports, _stats = _run_base(
            tmp_path, monkeypatch, _rows(150),
            lambda ids: [tl_types.RequirementToContactEmpty()] * len(ids))
        assert [len(batch) for batch in checks] == [100, 50] and len(sent) == 150

    def test_a_failed_check_sends_as_without_it(self, tmp_path, monkeypatch):
        def refuse(ids):
            raise errors.BadRequestError(None, "LIMIT_INVALID")

        checks, sent, reports, _stats = _run_base(tmp_path, monkeypatch, _rows(150), refuse)
        assert len(checks) == 2 and len(sent) == 150
        assert sum("проверка настроек получателей не удалась" in r for r in reports) == 1

    def test_a_txt_list_is_not_checked(self, tmp_path, monkeypatch):
        checks, sent, _reports, _stats = _run_base(tmp_path, monkeypatch, ["bob"])
        assert checks == [] and sent == ["bob"]

    def test_the_whole_base_s_list_lines_go_with_its_rows(self, tmp_path, monkeypatch):
        """📚 Вся база: a base's rows, then its own list's lines (project_base.merged) — all of them sent."""
        checks, sent, _reports, _stats = _run_base(
            tmp_path, monkeypatch, [*_rows(2), "bob"], lambda ids: [tl_types.RequirementToContactEmpty()] * len(ids))
        assert checks == [[1, 2]] and sent == [1, 2, "bob"]

    def test_a_refused_send_names_the_reason(self, tmp_path, monkeypatch):
        _checks, sent, reports, stats = _run_base(
            tmp_path, monkeypatch, ["bob"], refuse=errors.ForbiddenError(None, "PRIVACY_PREMIUM_REQUIRED"))
        assert sent == [] and stats == {}
        assert "[A] не отправлено: bob — пишут только контакты и Premium" in reports


class TestBlockedTheWorker:
    """A send told the person blocked the worker: on the stop list ("closed"), no project writes to them again."""

    def test_a_base_row_goes_on_the_stop_list(self, tmp_path, monkeypatch):
        from modules import stop_list

        _checks, sent, reports, _stats = _run_base(
            tmp_path, monkeypatch, [{"user_id": 1, "access_hash": 11, "username": "ann"}],
            lambda ids: [tl_types.RequirementToContactEmpty()] * len(ids), refuse=errors.UserIsBlockedError(None))
        entry = stop_list.load()["1"]
        assert sent == [] and entry["reason"] == stop_list.CLOSED and entry["username"] == "ann"
        assert f"[A] не отправлено: ann — {pm.CLOSED}" in reports

    def test_a_list_s_name_has_no_id_to_keep(self, tmp_path, monkeypatch):
        from modules import stop_list

        _run_base(tmp_path, monkeypatch, ["bob"], refuse=errors.UserIsBlockedError(None))
        assert stop_list.load() == {}


class TestGoneRecipients:
    """A deleted account or a username nobody has is kept in stats: the next mailing skips it."""

    def test_a_deleted_account_is_kept_and_skipped_next_time(self, tmp_path, monkeypatch):
        _checks, sent, reports, stats = _run_base(
            tmp_path, monkeypatch, _rows(1), lambda ids: [tl_types.RequirementToContactEmpty()],
            refuse=errors.InputUserDeactivatedError(request=None))

        assert sent == [] and stats["1"]["count"] == 0 and stats["1"]["gone"]
        assert f"[A] не отправлено: 1 — {pm.GONE}" in reports
        fn = _fn()
        fn.load_stats()
        assert "gone" in fn.stats["1"]  # saved: the next run() drops them (see the test below)

    def test_a_username_nobody_has_is_kept(self, tmp_path, monkeypatch):
        _checks, _sent, _reports, stats = _run_base(
            tmp_path, monkeypatch, ["@nobody"], refuse=ValueError('No user has "nobody" as username'))
        assert "gone" in stats["@nobody"]

    def test_a_refusal_that_may_pass_later_is_not_kept(self, tmp_path, monkeypatch):
        _checks, _sent, _reports, stats = _run_base(
            tmp_path, monkeypatch, ["bob"], refuse=errors.UserPrivacyRestrictedError(request=None))
        assert stats == {}

    def test_an_invalid_peer_is_not_kept(self, tmp_path, monkeypatch):
        """An older base without Owner ID: its hash may be another account's, the person alive."""
        _checks, _sent, _reports, stats = _run_base(
            tmp_path, monkeypatch, _rows(1), lambda ids: [tl_types.RequirementToContactEmpty()],
            refuse=errors.PeerIdInvalidError(request=None))
        assert stats == {}

    def test_a_worker_out_of_imports_hands_the_number_on(self, tmp_path, monkeypatch):
        """At its import limit a worker's number isn't "not found" (nor gone): the next worker takes it."""
        class _Importing(_Worker):
            def __init__(self, uid, name, limited):
                super().__init__(uid, name)
                self.limited = limited

            async def __call__(self, request):  # contacts.importContacts
                contact = request.contacts[0]
                if self.limited:
                    return types.SimpleNamespace(users=[], retry_contacts=[contact.client_id])
                return types.SimpleNamespace(users=[tl_types.InputPeerUser(7, 70)], retry_contacts=[])

        first, second = _Importing(1, "A", limited=True), _Importing(2, "B", limited=False)
        reports, stats = _run_workers(tmp_path, monkeypatch, ["+79990000000"], [first, second])

        assert first.sent == [] and second.sent == [7]
        assert stats["+79990000000"]["count"] == 1 and "gone" not in stats["+79990000000"]

    def test_an_invalid_peer_falls_back_to_the_username_only_if_it_is_still_theirs(self, tmp_path, monkeypatch):
        class _Renamed(_Worker):
            def __init__(self, owner_now):
                super().__init__(1, "A", answer=lambda ids: [tl_types.RequirementToContactEmpty()] * len(ids))
                self.owner_now = owner_now

            async def get_input_entity(self, username):
                return tl_types.InputPeerUser(self.owner_now, 0)

            async def send_message(self, peer, text, **kwargs):
                if peer.access_hash:  # the base's hash: refused, the username's peer is sent to
                    raise errors.PeerIdInvalidError(request=None)
                self.sent.append(peer.user_id)

        rows = [{"user_id": 1, "access_hash": 11, "username": "alice"}]
        still, taken = _Renamed(owner_now=1), _Renamed(owner_now=99)
        reports, _stats = _run_workers(tmp_path, monkeypatch, rows, [still])
        assert still.sent == [1] and "[A] отправлено (по username): alice, всего: 1" in reports
        reports, stats = _run_workers(tmp_path, monkeypatch, [dict(rows[0], user_id=2)], [taken])
        assert taken.sent == [] and "2" not in stats
        assert "[A] не отправлено: alice @alice теперь у другого аккаунта" in reports

    def test_a_base_row_s_username_nobody_has_is_not_kept(self, tmp_path, monkeypatch):
        """An older base's hash refused, its username gone: the person renamed, not deleted."""
        class _Renamed(_Worker):
            async def get_input_entity(self, username):
                raise errors.UsernameNotOccupiedError(request=None)

        worker = _Renamed(1, "A", answer=lambda ids: [tl_types.RequirementToContactEmpty()] * len(ids),
                          refuse=errors.PeerIdInvalidError(request=None))
        _reports, stats = _run_workers(tmp_path, monkeypatch, [{"user_id": 1, "access_hash": 11,
                                                                 "username": "alice"}], [worker])
        assert stats == {}

    @pytest.mark.parametrize("stats, user_id", [
        # filter_unsent leaves them to run() (counted there as unreachable); a gone @name taken since is new
        pytest.param({"@bob": {"count": 0, "gone": "2026-01-01 00:00:00"}}, 555, id="gone_by_name"),
        # gone by id (deleted): it can't rename, so whoever holds its old @name now is someone else
        pytest.param({"5": {"count": 1, "username": "bob", "gone": "2026-01-01 00:00:00"}}, 77, id="deleted_account"),
    ])
    def test_gone_ones_are_not_counted_as_already_sent(self, stats, user_id):
        fn = _fn()
        fn.stats = stats
        new_bob = {"user_id": user_id, "access_hash": 1, "username": "bob"}
        assert fn.filter_unsent(["@bob", new_bob]) == ["@bob", new_bob]

    def test_one_written_to_before_it_went_is_still_sent(self):
        """@bob mailed, renamed, then his @name gone: his base row (by id, old username) is not mailed again."""
        fn = _fn()
        fn.stats = {"@bob": {"count": 1, "gone": "2026-01-01 00:00:00"}}
        assert fn.filter_unsent([{"user_id": 123, "access_hash": 1, "username": "bob"}]) == []

    @pytest.mark.parametrize("phone", ["+79990000000", "+7 999 123-45-67"], ids=["plain", "formatted"])
    def test_a_phone_is_never_kept_as_gone(self, tmp_path, monkeypatch, phone):
        """Telegram gives a number to someone new: a deleted account's phone isn't skipped for good."""
        class _Phone(_Worker):
            async def __call__(self, request):  # contacts.importContacts: found
                return types.SimpleNamespace(users=[tl_types.InputPeerUser(7, 70)], retry_contacts=[])

        worker = _Phone(1, "A", refuse=errors.InputUserDeactivatedError(request=None))
        _reports, stats = _run_workers(tmp_path, monkeypatch, [phone], [worker])
        assert stats == {}

    def test_drop_gone_leaves_out_the_kept_ones_a_list_s_in_any_case(self):
        fn = _fn()
        fn.stats = {"@Bob": {"count": 0, "gone": "2026-01-01 00:00:00"},
                    "5": {"count": 0, "gone": "2026-01-01 00:00:00"}, "@ann": {"count": 1}}
        rows = [{"user_id": 5, "access_hash": 1, "username": "x"}, {"user_id": 6, "access_hash": 1, "username": "bob"}]

        assert fn.drop_gone(["@Bob", "@bob", "@ann", *rows]) == ["@ann", rows[1]]  # a base row: by its id


def _premium_only_for(*ids):
    """A requirements answer: the given ids are "Premium only", everyone else is open."""
    return lambda asked: [tl_types.RequirementToContactPremium() if i in ids
                          else tl_types.RequirementToContactEmpty() for i in asked]


def _named(n):
    return [{"user_id": i, "access_hash": 10 + i, "username": f"u{i}"} for i in range(1, n + 1)]


class TestPremiumHandoff:
    """A shared-queue recipient refused as "Premium only" goes to a Premium worker of the run."""

    # the workers write in turn — A: u1, B: u2, A: u3 … —: "Premium only" at 3 is A's to meet
    def test_a_premium_worker_takes_them(self, tmp_path, monkeypatch):
        plain = _Worker(1, "A", answer=_premium_only_for(3))
        premium = _Worker(2, "B", premium=True, answer=_premium_only_for(3))
        reports, stats = _run_workers(tmp_path, monkeypatch, _named(3), [plain, premium])

        assert plain.sent == [1] and premium.sent == [2, 3]
        assert set(stats) == {"1", "2", "3"}
        assert "[A] пропущено: u3 — пишут только контакты и Premium, передаю Premium-воркеру" in reports
        assert "Ищу Premium-воркера для 1 получателей «только Premium»" in reports
        assert not any(r.startswith("Пропущено по настройкам") for r in reports)

    def test_the_pass_asks_nothing_its_worker_knows(self, tmp_path, monkeypatch):
        plain = _Worker(1, "A", answer=_premium_only_for(3, 5))
        premium = _Worker(2, "B", premium=True, answer=_premium_only_for(3, 5))
        _run_workers(tmp_path, monkeypatch, _named(6), [plain, premium])

        # B checked the queue from its first turn on: the pass sends to 3 with no second check
        assert premium.checks == [[2, 3, 4, 5, 6]] and sorted(premium.sent) == [2, 3, 5]
        assert plain.sent == [1, 4, 6]

    def test_without_a_premium_worker_they_stay_unsent(self, tmp_path, monkeypatch):
        plain = _Worker(1, "A", answer=_premium_only_for(3))
        other = _Worker(2, "B", answer=_premium_only_for(3))  # polled at its first turn: no Premium
        reports, stats = _run_workers(tmp_path, monkeypatch, _named(3), [plain, other])

        assert plain.sent == [1] and other.sent == [2] and "3" not in stats
        assert "[A] пропущено: u3 — пишут только контакты и Premium" in reports
        assert "Пропущено по настройкам получателя: только Premium — 1, платные — 0" in reports
        assert plain.connects == 1 and other.connects == 1  # A, polled without Premium, sits the pass out

    def test_a_worker_the_pass_finds_without_premium_is_not_said(self, tmp_path, monkeypatch):
        plain = _Worker(1, "A", answer=_premium_only_for(1))
        unasked = _Worker(3, "C", answer=_premium_only_for(1))  # no turn in the first pass: asked in the Premium one
        premium = _Worker(2, "B", premium=True, answer=_premium_only_for(1))
        reports, _ = _run_workers(tmp_path, monkeypatch, _named(1), [plain, unasked, premium])

        assert premium.sent == [1] and unasked.sent == [] and unasked.connects == 1
        assert not any(pm.NO_PREMIUM in r for r in reports)

    def test_a_lone_worker_without_premium_hands_over_nothing(self, tmp_path, monkeypatch):
        _checks, sent, reports, _stats = _run_base(tmp_path, monkeypatch, _named(1), _premium_only_for(1))
        assert sent == [] and "[A] пропущено: u1 — пишут только контакты и Premium" in reports
        assert not any(r.startswith(("Ищу", "Нет свободного")) for r in reports)

    def test_a_refused_send_is_handed_over_too(self, tmp_path, monkeypatch):
        plain = _Worker(1, "A", refuse=errors.ForbiddenError(None, "PRIVACY_PREMIUM_REQUIRED"))
        premium = _Worker(2, "B", premium=True)
        reports, stats = _run_workers(tmp_path, monkeypatch, ["bob"], [plain, premium])

        assert premium.sent == ["bob"] and list(stats) == ["bob"]
        assert "[A] не отправлено: bob — пишут только контакты и Premium, передаю Premium-воркеру" in reports

    def test_a_premium_worker_out_of_its_cap_takes_none(self, tmp_path, monkeypatch):
        # A hands u1 over, writes to u2 and hits its cap of 1; B writes to u3, hits it on u4
        plain = _Worker(1, "A", answer=_premium_only_for(1))
        premium = _Worker(2, "B", premium=True, answer=_premium_only_for(1))
        reports, _stats = _run_workers(tmp_path, monkeypatch, _named(4), [plain, premium], cap=1)

        assert plain.sent == [2] and premium.sent == [3]
        assert "Нет свободного Premium-воркера: 1 получателей «только Premium» не отправлены" in reports

    def test_the_base_owners_own_people_are_not_handed_over(self, tmp_path, monkeypatch):
        # no username: only the owner's hash reaches them, no other worker may take them
        owner = _Worker(1, "A", answer=_premium_only_for(5))
        premium = _Worker(2, "B", premium=True, answer=_premium_only_for(5))
        rows = [{"user_id": 5, "access_hash": 15, "owner_id": 1}]
        reports, stats = _run_workers(tmp_path, monkeypatch, rows, [owner, premium])

        assert owner.sent == [] and premium.sent == [] and stats == {}
        assert "[A] пропущено: 5 — пишут только контакты и Premium" in reports


class TestCachedMe:
    """TelethonFunction.cached_me: the mailing and adding to contacts poll each worker once per run."""

    def test_polled_once_and_a_failure_is_account_limited(self):
        from modules.account_limits import AccountLimited

        calls = []

        async def get_me():
            calls.append(1)
            return types.SimpleNamespace(id=7)

        async def broken():
            raise ConnectionError("proxy down")

        async def dead():
            return None  # Telethon's answer for a banned / logged-out account

        fn = _fn()
        fn._me_cache = {}
        good = types.SimpleNamespace(get_me=get_me)
        assert asyncio.run(fn.cached_me(good)).id == 7
        assert asyncio.run(fn.cached_me(good)).id == 7 and len(calls) == 1
        for session, why in ((types.SimpleNamespace(get_me=broken), "не удалось опросить воркера: proxy down"),
                             (types.SimpleNamespace(get_me=dead), "сессия мертва")):
            try:
                asyncio.run(fn.cached_me(session))
            except AccountLimited as err:
                assert why in str(err)
            else:
                raise AssertionError("must raise AccountLimited")


class TestOutreachLog:
    """A run's sends go to the project's outreach log (modules/outreach.py): whom, by which worker."""

    def _fn(self, tmp_path, run_id=3):
        storage = types.SimpleNamespace(sessions=[], home=str(tmp_path),
                                        get_session_path=lambda s: "/p/sessions/w1.jsession")
        fn = PmMailingFunc(storage, types.SimpleNamespace(delay=[0]))
        fn._run_id, fn.reports = run_id, []

        async def report(text):
            fn.reports.append(text)
        fn._report = report
        return fn

    @staticmethod
    def _session(peer_id=77):
        async def get_peer_id(peer):
            if peer_id is None:
                raise ValueError("not cached")
            return peer_id
        return types.SimpleNamespace(get_peer_id=get_peer_id)

    @staticmethod
    def _logged(tmp_path):
        from modules import outreach
        path = tmp_path / outreach.SENDS_NAME
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_a_base_row_a_username_and_a_phone_are_logged_by_their_ids(self, tmp_path):
        fn = self._fn(tmp_path)
        asyncio.run(fn._log_send(self._session(), {"user_id": 5, "access_hash": 1, "username": "ann"}, None))
        asyncio.run(fn._log_send(self._session(77), "@Bob", "@Bob"))
        asyncio.run(fn._log_send(self._session(88), "+79990000000", None))
        logged = [(e["run"], e["worker"], e["user"], e["username"]) for e in self._logged(tmp_path)]
        assert logged == [(3, "w1.jsession", 5, "ann"), (3, "w1.jsession", 77, "Bob"),
                          (3, "w1.jsession", 88, None)]

    def test_a_base_row_s_group_is_logged_as_its_source(self, tmp_path):
        fn = self._fn(tmp_path)
        asyncio.run(fn._log_send(self._session(), {"user_id": 5, "access_hash": 1, "group": "@cats"}, None))
        assert self._logged(tmp_path)[0]["source"] == "@cats"

    def test_a_base_row_s_premium_is_logged_when_known(self, tmp_path):
        fn = self._fn(tmp_path)
        asyncio.run(fn._log_send(self._session(), {"user_id": 5, "access_hash": 1, "premium": True}, None))
        asyncio.run(fn._log_send(self._session(), {"user_id": 6, "access_hash": 1}, None))  # an older base's
        asyncio.run(fn._log_send(self._session(77), "@Bob", "@Bob"))
        assert [e.get("premium") for e in self._logged(tmp_path)] == [True, None, None]

    def test_a_run_outside_the_analytics_logs_nothing(self, tmp_path):
        fn = self._fn(tmp_path, run_id=None)
        asyncio.run(fn._log_send(self._session(), "@bob", "@bob"))
        assert self._logged(tmp_path) == []

    def test_a_failed_log_is_reported_and_the_mailing_goes_on(self, tmp_path):
        fn = self._fn(tmp_path)
        asyncio.run(fn._log_send(self._session(None), "@bob", "@bob"))
        assert self._logged(tmp_path) == [] and "не записана" in fn.reports[0]


class TestAbRun:
    """An A/B run (content_b): half the people get A, half B, at random, each worker sends both; every send is
    logged with its variant and its message's id (for its read)."""

    class _Worker:
        def __init__(self, uid):
            self.uid, self.path, self.sent = uid, f"w{uid}.jsession", []

        async def get_me(self):
            return types.SimpleNamespace(id=self.uid, first_name=f"w{self.uid}", premium=False)

        async def send_message(self, peer, text, **kwargs):
            self.sent.append((peer, text))
            return types.SimpleNamespace(id=100 + len(self.sent))

        async def get_peer_id(self, peer):
            return int(peer.lstrip("@u"))

    def test_half_get_each_variant_and_every_worker_sends_both(self, tmp_path, monkeypatch):
        import random

        from modules import outreach

        random.seed(3)
        monkeypatch.setattr(pm, "LIMITS_PATH", str(tmp_path / "account_limits.json"))
        workers = [self._Worker(1), self._Worker(2)]

        @asynccontextmanager
        async def ctx(session):
            yield

        async def report(text):
            pass

        storage = types.SimpleNamespace(sessions=list(workers), ainitialize_session=ctx, home=str(tmp_path),
                                        jsessions_paths={}, get_session_path=lambda s: s.path)
        fn = PmMailingFunc(storage, types.SimpleNamespace(delay=[0], per_account_daily=[6], pm_gap=[0]))
        people = [f"@u{i}" for i in range(12)]  # a cap of 6: each worker writes to 6 of them
        asyncio.run(fn.run(people, RichContent(text="A text"), report, run_id=1, content_b=RichContent(text="B text")))

        logged = [json.loads(line) for line in (tmp_path / outreach.SENDS_NAME).read_text().splitlines()]
        assert sorted(e["variant"] for e in logged) == ["A"] * 6 + ["B"] * 6
        texts = {peer: text for w in workers for peer, text in w.sent}
        assert all(texts[f"@u{e['user']}"] == f"{e['variant']} text" for e in logged)  # each got its own
        assert all({text for _, text in w.sent} == {"A text", "B text"} for w in workers)
        assert all(e["msg"] > 100 for e in logged)

    def test_a_run_with_one_text_logs_no_variant(self, tmp_path):
        fn = TestOutreachLog()._fn(tmp_path)
        fn._assign(["@bob"], RichContent(text="hi"), None)
        asyncio.run(fn._log_send(TestOutreachLog._session(77), "@bob", "@bob",
                                 [types.SimpleNamespace(id=7), types.SimpleNamespace(id=9)]))
        entry, = TestOutreachLog._logged(tmp_path)
        assert "variant" not in entry and entry["msg"] == 9  # an album: its last message


class TestInTurn:
    """The workers write in turn, each one pm_gap apart — not a worker's whole share at once."""

    def test_the_workers_alternate_each_its_pause_apart(self, tmp_path, monkeypatch):
        waits = []

        async def sleep(seconds):
            waits.append(seconds)

        monkeypatch.setattr(pm.asyncio, "sleep", sleep)
        a, b = _Worker(1, "A", answer=_premium_only_for()), _Worker(2, "B", answer=_premium_only_for())
        reports, _ = _run_workers(tmp_path, monkeypatch, _named(4), [a, b], gap=100)

        assert [r.split("]")[0] for r in reports if "отправлено" in r] == ["[A", "[B", "[A", "[B"]
        assert a.sent == [1, 3] and b.sent == [2, 4]
        # B's first at once; then each waits out its own pause (the clock barely moves here)
        assert len(waits) == 2 and all(99 < seconds <= 100 for seconds in waits)
        assert a.connects == b.connects == 1  # each connected once for the run

    def test_a_new_account_writes_its_ramp_s_share_the_others_the_rest(self, tmp_path, monkeypatch):
        from datetime import datetime, timedelta

        new, old = _Worker(1, "N", answer=_premium_only_for()), _Worker(2, "O", answer=_premium_only_for())
        added = {1: (datetime.now() - timedelta(days=4)).timestamp()}  # with the bot 4 days: 5 PMs today
        reports, stats = _run_workers(tmp_path, monkeypatch, _named(14), [new, old], cap=30, added=added)

        assert len(new.sent) == 5 and len(old.sent) == 9 and len(stats) == 14
        assert "[N] новый аккаунт (у бота 4 дн.): сегодня до 5 ЛС — в этом запуске больше не пишет" in reports

    def test_its_first_days_a_new_account_writes_none(self, tmp_path, monkeypatch):
        from datetime import datetime

        new = _Worker(1, "N", answer=_premium_only_for())
        reports, stats = _run_workers(tmp_path, monkeypatch, _named(2), [new],
                                      added={1: datetime.now().timestamp()})
        assert new.sent == [] and not stats
        assert "[N] новый аккаунт (у бота 0 дн.): с 4-го дня — в этом запуске больше не пишет" in reports


def test_a_frozen_account_is_out_of_the_run_at_once():
    from telethon.errors import FrozenMethodInvalidError

    from functions.base.base import AccountLimited

    fn = PmMailingFunc(types.SimpleNamespace(sessions=[]), types.SimpleNamespace())

    async def frozen():
        raise FrozenMethodInvalidError(request=None)

    with pytest.raises(AccountLimited, match="заморожен"):
        asyncio.run(fn.safe_call(frozen))


class TestSpamStop:
    """Workers restricted by Telegram in one run: at max(2, a quarter of its workers) the whole run stops."""

    @staticmethod
    def _workers(flooded: str):
        return [_Worker(i, name, answer=_premium_only_for(),
                        refuse=errors.PeerFloodError(request=None) if name in flooded else None)
                for i, name in enumerate("ABCD", 1)]

    def test_two_of_four_restricted_stop_the_run_and_it_is_logged(self, tmp_path, monkeypatch):
        from modules import outreach

        run = outreach.add_run(conftest.home(), None, "s", "hi", 0, 20)
        workers = self._workers("AB")
        reports, _ = _run_workers(tmp_path, monkeypatch, _named(20), workers, run_id=run)

        assert all(w.sent == [] for w in workers)  # A and B out on u1, C and D never wrote
        stop = [r for r in reports if r.startswith("🛑")]
        assert stop == ["🛑 Рассылка остановлена: 2 воркеров получили ограничение Telegram за этот запуск — скорее "
                        "всего, дело в тексте или базе. Смените их, прежде чем запускать снова. Не отправлено: 20."]
        entry = outreach.load(conftest.home())["runs"][0]
        assert entry["blocked"] == ["A.session", "B.session"]
        assert entry["stopped"] == "2 воркеров получили ограничение Telegram"

    def test_one_restricted_or_capped_ones_go_on(self, tmp_path, monkeypatch):
        workers = self._workers("A")
        reports, _ = _run_workers(tmp_path, monkeypatch, _named(9), workers)
        assert sorted(i for w in workers for i in w.sent) == list(range(1, 10))  # A's u1 taken by another
        assert not any(r.startswith("🛑") for r in reports)

        reports, _ = _run_workers(tmp_path, monkeypatch, _named(9), self._workers(""), cap=1)  # all at their cap
        assert not any(r.startswith("🛑") for r in reports)

    def test_a_stopped_run_hands_nothing_to_premium_and_says_no_accounts_ran_out(self, tmp_path, monkeypatch):
        plain = _Worker(1, "A", answer=_premium_only_for(1))  # u1 kept for a Premium worker
        flooded = [_Worker(i, name, answer=_premium_only_for(), refuse=errors.PeerFloodError(request=None))
                   for i, name in ((2, "B"), (3, "C"))]
        premium = _Worker(4, "D", premium=True)
        reports, _ = _run_workers(tmp_path, monkeypatch, _named(9), [plain, *flooded, premium])

        assert any(r.startswith("🛑 Рассылка остановлена") for r in reports)
        assert 1 not in premium.sent and not any(r.startswith("Ищу Premium-воркера") for r in reports)
        assert not any("воркеры исчерпали лимиты" in r for r in reports)

    def test_one_restricted_in_the_premium_pass_is_logged(self, tmp_path, monkeypatch):
        from modules import outreach

        class _FloodsOn(_Worker):  # Premium, restricted by Telegram at its send to u3 only
            async def send_message(self, peer, text, **kwargs):
                if peer == "u3" or getattr(peer, "user_id", None) == 3:
                    raise errors.PeerFloodError(request=None)
                return await super().send_message(peer, text, **kwargs)

        run = outreach.add_run(conftest.home(), None, "s", "hi", 0, 3)
        plain = _Worker(1, "A", answer=_premium_only_for(3))
        premium = _FloodsOn(2, "B", premium=True, answer=_premium_only_for(3))
        _run_workers(tmp_path, monkeypatch, _named(3), [plain, premium], run_id=run)

        assert premium.sent == [2] and outreach.load(conftest.home())["runs"][0]["blocked"] == ["B.session"]


    def test_the_premium_pass_s_restrictions_count_with_the_run_s_and_stop_it(self, tmp_path, monkeypatch):
        """C restricted in the run, B in its Premium pass: two of three — the run stops, as with both in one pass."""
        from modules import outreach

        class _FloodsOn(_Worker):  # Premium, restricted by Telegram at its send to u3 only
            async def send_message(self, peer, text, **kwargs):
                if getattr(peer, "user_id", None) == 3:
                    raise errors.PeerFloodError(request=None)
                return await super().send_message(peer, text, **kwargs)

        run = outreach.add_run(conftest.home(), None, "s", "hi", 0, 3)
        plain = _Worker(1, "A", answer=_premium_only_for(3))
        premium = _FloodsOn(2, "B", premium=True, answer=_premium_only_for(3))
        flooded = _Worker(3, "C", answer=_premium_only_for(), refuse=errors.PeerFloodError(request=None))
        reports, _ = _run_workers(tmp_path, monkeypatch, _named(3), [plain, premium, flooded], run_id=run)

        entry = outreach.load(conftest.home())["runs"][0]
        assert entry["blocked"] == ["C.session", "B.session"] and entry["stopped"]
        assert any(r.startswith("🛑 Рассылка остановлена: 2 воркеров") for r in reports)
        assert not any(r.startswith("Нет свободного Premium-воркера") for r in reports)

def test_a_run_stopped_by_its_button_is_marked_so_not_as_stopped(tmp_path, monkeypatch):
    """⏹ mid-run: run["cancelled"] — the report says so; not run["stopped"], which brakes the guard and fails a
    pilot."""
    from modules import outreach

    run = outreach.add_run(conftest.home(), None, "s", "hi", 0, 3)
    worker = _Worker(1, "A", answer=_premium_only_for(), refuse=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        _run_workers(tmp_path, monkeypatch, _named(3), [worker], run_id=run)
    entry = outreach.load(conftest.home())["runs"][0]
    assert entry["cancelled"] is True and "stopped" not in entry
    assert "⏹ остановлен вручную" in outreach.report_md(conftest.home(), "Green")


def test_a_restarted_worker_writes_few_at_first(tmp_path, monkeypatch):
    """After a restriction (account_limits.restart) a worker long with the bot is on RESTART_RAMP again."""
    from modules import account_limits

    account_limits.restart(1)
    worker = _Worker(1, "A", answer=_premium_only_for())
    reports, _ = _run_workers(tmp_path, monkeypatch, _named(8), [worker], cap=30)

    assert worker.sent == [1, 2, 3, 4, 5]
    assert "[A] после ограничения (0 дн.): сегодня до 5 ЛС — в этом запуске больше не пишет" in reports


@pytest.mark.parametrize("hour, day", [(9, False), (10, True), (20, True), (21, False), (3, False)])
def test_daytime_is_first_to_last_hour(monkeypatch, hour, day):
    from datetime import datetime as real
    from modules import outreach

    class Clock(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 1, 1, hour, 59)

    monkeypatch.setattr(outreach, "FIRST_HOUR", 10)
    monkeypatch.setattr(outreach, "LAST_HOUR", 21)
    monkeypatch.setattr(pm, "datetime", Clock)
    if day:
        PmMailingFunc.check_daytime()
    else:
        with pytest.raises(pm.NightPause):
            PmMailingFunc.check_daytime()


@pytest.mark.parametrize("start, sent", [(20, [1, 2]), (23, [])])
def test_a_mailing_stops_for_the_night(tmp_path, monkeypatch, start, sent):
    """At LAST_HOUR (or launched at night) the run stops, not sleeps till morning — asleep, it would hold the
    project's slot all night: the rest unsent, said once, no worker named as out."""
    from datetime import datetime as real
    from modules import outreach

    hour, total = [start], []

    class Clock(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 1, 1, hour[0], 30)

    class Late(_Worker):
        async def send_message(self, peer, text, **kwargs):
            await super().send_message(peer, text, **kwargs)
            total.append(peer)
            if len(total) == 2:  # the run's second PM, by either worker
                hour[0] = 21

    monkeypatch.setattr(outreach, "FIRST_HOUR", 10)
    monkeypatch.setattr(outreach, "LAST_HOUR", 21)
    monkeypatch.setattr(pm, "datetime", Clock)
    workers = [Late(1, "A", answer=_premium_only_for()), Late(2, "B", answer=_premium_only_for())]
    reports, stats = _run_workers(tmp_path, monkeypatch, _named(5), workers)

    assert sorted(workers[0].sent + workers[1].sent) == sent and set(stats) == {str(i) for i in sent}
    night = [r for r in reports if r.startswith("🌙 Ночная пауза")]
    assert len(night) == 1 and f"Не отправлено: {5 - len(sent)}" in night[0]
    assert not any(r.startswith("Внимание") or "больше не пишет" in r for r in reports)
