"""DailyCounter: per-account daily action caps (0 = off), reset by date, persisted."""

import json

import pytest

from modules.account_limits import DailyCounter


def test_cap_zero_is_inert_and_writes_nothing(tmp_path):
    path = tmp_path / "limits.json"
    counter = DailyCounter(str(path), 0)

    assert counter.reached("acc") is False
    counter.bump("acc")
    counter.bump("acc")

    assert counter.reached("acc") is False
    assert not path.exists()  # disabled: no file touched


def test_a_range_gives_each_worker_its_own_number_a_day_the_same_all_day():
    from datetime import date

    from modules.account_limits import day_cap

    day = date(2026, 11, 24)
    caps = {key: day_cap([20, 30], key, day) for key in range(200)}
    assert all(20 <= cap <= 30 for cap in caps.values()) and len(set(caps.values())) > 5  # each worker its own
    assert {key: day_cap([20, 30], key, day) for key in range(200)} == caps  # through restarts and runs
    assert [day_cap([20, 30], key, date(2026, 11, 25)) for key in range(200)] != list(caps.values())  # another day
    assert day_cap([25], "a", day) == day_cap([25, 25], "a", day) == 25 and day_cap([0], "a", day) == 0


def test_a_range_cap_stops_each_key_at_its_own_number(tmp_path):
    from modules.account_limits import day_cap

    counter = DailyCounter(str(tmp_path / "limits.json"), [2, 4])
    own = counter.cap_of("acc")
    assert own == day_cap([2, 4], "acc") and counter.track
    for _ in range(own):
        assert counter.reached("acc") is False
        counter.bump("acc")
    assert counter.reached("acc") is True
    assert DailyCounter(str(tmp_path / "off.json"), [0]).reached("acc") is False  # [0]: no limit


def test_reached_after_cap_bumps(tmp_path):
    counter = DailyCounter(str(tmp_path / "limits.json"), 2)

    assert counter.reached("acc") is False
    counter.bump("acc")
    assert counter.reached("acc") is False
    counter.bump("acc")
    assert counter.reached("acc") is True  # 2 >= cap 2

    # a different account is tracked separately
    assert counter.reached("other") is False


def test_counts_persist_across_instances(tmp_path):
    path = str(tmp_path / "limits.json")
    DailyCounter(path, 3).bump("acc")
    DailyCounter(path, 3).bump("acc")

    assert DailyCounter(path, 3).reached("acc") is False  # 2 < 3
    DailyCounter(path, 3).bump("acc")
    assert DailyCounter(path, 3).reached("acc") is True   # 3 >= 3


def test_two_projects_running_at_once_keep_each_others_counts(tmp_path):
    path = str(tmp_path / "limits.json")
    first, second = DailyCounter(path, 2), DailyCounter(path, 2)  # two mailings, each on its own workers
    first.bump("a")
    first.bump("a")
    second.bump("b")  # saved after the first's: must not erase "a"

    assert DailyCounter(path, 2).reached("a") is True  # a later run the same day sees "a" at its cap


def test_stale_date_entries_reset(tmp_path):
    path = tmp_path / "limits.json"
    path.write_text(json.dumps({"acc": {"date": "2000-01-01", "count": 99}}))

    counter = DailyCounter(str(path), 5)
    assert counter.reached("acc") is False  # yesterday's count is dropped


def test_a_key_s_own_cap_counts_even_with_no_cap_for_all(tmp_path):
    """A new account's cap (RAMP) with per_account_daily 0: counted all the same (`track`), 0 is none today."""
    path = tmp_path / "limits.json"
    counter = DailyCounter(str(path), 0, track=True)
    assert counter.reached("new", 0) is True  # its first days: no PM at all
    assert counter.reached("new", 2) is False and counter.reached("old") is False
    counter.bump("new")
    counter.bump("new")
    assert counter.reached("new", 2) is True and counter.reached("new") is False  # the counter's own: none
    assert json.loads(path.read_text())["new"]["count"] == 2


def test_the_ramp_grows_a_new_account_s_pms_by_its_days_with_the_bot():
    from datetime import datetime, timedelta

    from modules.account_limits import ramp_cap

    now = datetime(2026, 11, 20, 12)

    def added(days):
        return (now - timedelta(days=days)).timestamp()

    assert [ramp_cap(added(days), 30, now) for days in (0, 2, 3, 6, 7, 13, 14, 400)] == [
        (0, 0), (0, 2), (5, 3), (5, 6), (15, 7), (15, 13), None, None]
    assert ramp_cap(added(8), 10, now) == (10, 8)  # never past the usual cap
    assert ramp_cap(added(8), 0, now) == (15, 8)  # nor without one: the ramp's alone
    assert ramp_cap(None, 30, now) is None  # a .session worker: no date known


def test_a_restart_ramps_a_worker_again_from_today(tmp_path):
    """After a restriction (or ▶️ Вернуть) a worker writes few at first: RESTART_RAMP from restart()'s day."""
    from datetime import datetime, timedelta

    from modules.account_limits import RESTART_RAMP, ramp_cap, restart, restarted_at

    now = datetime(2026, 11, 20, 12)
    assert restarted_at(7) is None
    restart(None)  # an unknown worker: nothing kept
    restart(7, now - timedelta(days=4))
    since = restarted_at("7")  # the key as a string or the id alike
    assert [ramp_cap((now - timedelta(days=days)).timestamp(), 30, now, RESTART_RAMP)
            for days in (0, 2, 3, 6, 7)] == [(5, 0), (5, 2), (15, 3), (15, 6), None]
    assert ramp_cap(since, 30, now, RESTART_RAMP) == (15, 4)
    assert ramp_cap(since, 3, now, RESTART_RAMP) == (3, 4)  # never past the usual cap


def _gated(tmp_path, registered_at=None, month=None, key="1", warmed_only=False):
    """daily_limited's answer for a worker long with the bot (no ramp), registered `registered_at` / in `month`."""
    from types import SimpleNamespace as ns

    from functions.base.telethon import TelethonFunction

    settings = ns(account=ns(added_at=0), registered_at=registered_at, registration_month=month)
    storage = ns(sessions=[], get_session_path=lambda s: "w.jsession",
                 jsessions_paths={"w.jsession": ns(account=settings)})
    fn = TelethonFunction(storage, ns())
    return fn.daily_limited(object(), key, DailyCounter(str(tmp_path / "limits.json"), 15), "ЛС",
                            warmed_only=warmed_only)


def test_a_young_account_writes_to_no_one_until_a_month_old(tmp_path):
    from datetime import datetime, timedelta

    young = (datetime.now() - timedelta(days=12)).timestamp()
    assert _gated(tmp_path, young) == "молодой аккаунт (12 дн. с регистрации): с 30-го дня"
    assert _gated(tmp_path, (datetime.now() - timedelta(days=30)).timestamp()) is None
    assert _gated(tmp_path) is None  # user id 1: of 2013


def test_a_young_account_by_its_id_alone_says_its_age_is_estimated(tmp_path, monkeypatch):
    from datetime import date, timedelta

    from modules import account_age

    monkeypatch.setattr(account_age, "estimate", lambda user_id: date.today() - timedelta(days=12))
    assert _gated(tmp_path) == f"молодой аккаунт (~12 дн. с регистрации, {account_age.ESTIMATE_HINT}): с 30-го дня"


def test_an_account_writes_to_no_one_while_its_warmup_is_begun_and_not_done(tmp_path):
    from modules import warmup

    for status, why in ((warmup.WARMING, "прогрев не закончен: после него"),
                        (warmup.FAILED, "прогрев не закончен: после него"), (warmup.WARMED, None)):
        warmup.update("1", status=status)
        assert _gated(tmp_path) == why, status
    warmup.forget(["1"])
    assert _gated(tmp_path) is None  # never warmed: the ramp's alone


@pytest.mark.unwarmed
def test_a_never_warmed_account_writes_no_pm_but_adds_and_invites(tmp_path):
    from modules import warmup

    assert _gated(tmp_path, warmed_only=True) == "не прогрет: сначала 🔥 Прогрев"  # PMs: a mailing's, a follow-up's
    assert _gated(tmp_path) is None  # contacts, invites: the ramp's alone
    warmup.update("1", status=warmup.WARMED)
    assert _gated(tmp_path, warmed_only=True) is None
