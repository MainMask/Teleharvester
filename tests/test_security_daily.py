"""🛡 The workers' daily 2FA check: a reset asked for declined and told at once, the problems told when new, once a
day."""
import asyncio
import datetime
import os
from types import SimpleNamespace as ns

import pytest

from bot.services import security_daily
from bot.services.delegation import WorkerPool

from fakes import Bot

NOON = datetime.datetime(2026, 11, 19, 12, 30)


class _Client:
    """A worker: its password state as Telegram tells it; connected while borrowed."""

    def __init__(self, path, has_password=True, has_recovery=False, reset=False, fails=False):
        self.path, self.has_password, self.has_recovery, self.fails = path, has_password, has_recovery, fails
        self.reset, self.declined, self.connected = reset, False, False
        self.session = ns(_entities=set())

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def __call__(self, request):
        if self.fails:
            raise ConnectionError("proxy dead")
        if type(request).__name__ == "DeclinePasswordResetRequest":
            self.reset, self.declined = False, True
            return True
        return ns(has_password=self.has_password, has_recovery=self.has_recovery,
                  pending_reset_date=NOON if self.reset else None)


def _workspace(tmp_path, *specs):
    """A project of workers (name, password the bot keeps — None: unknown —, _Client's keywords)."""
    directory, home = str(tmp_path / "sessions"), str(tmp_path / "home")
    os.makedirs(home, exist_ok=True)
    clients = [_Client(os.path.join(directory, f"{name}.jsession"), **kwargs) for name, _, kwargs in specs]
    storage = ns(home=home, directory=directory, sessions=clients, get_session_path=lambda client: client.path,
                 jsessions_paths={client.path: ns(account=ns(password=known, old_auth_key=None,
                                                       reserve_auth_key="RESERVE"))
                                  for client, (_, known, _) in zip(clients, specs, strict=True)})
    return ns(pool=WorkerPool(storage), project_id=3), clients


@pytest.fixture(autouse=True)
def _reserves_alive(monkeypatch):
    """Every worker's reserve answers its daily request (a test of one that doesn't sets its own)."""
    from modules import login

    async def check_reserve(storage, path):
        return True

    monkeypatch.setattr(login, "check_reserve", check_reserve)


def _run(bot, workspace, now=NOON):
    asyncio.run(security_daily.run_due(bot, ns(all=lambda: [workspace]), {5}, now, pause=(0, 0)))


def test_a_reset_is_declined_and_the_problems_told_once(tmp_path):
    workspace, clients = _workspace(
        tmp_path,
        ("ok", "2401", {}),
        ("seller", "2401", {"has_recovery": True, "reset": True}),
        ("lost", None, {}),
        ("open", None, {"has_password": False}),
        ("dead", "2401", {"fails": True}),  # its proxy down: checked again the next day, nothing told of it
    )
    bot = Bot()
    _run(bot, workspace)
    assert clients[1].declined and not any(client.connected for client in clients)  # each released after
    (text, markup), = bot.sent
    assert markup is None  # every one has a reserve: no 🛟 button
    assert "🚨 Кто-то запросил сброс пароля:\nseller.jsession: отменён" in text
    assert "📧 Почта восстановления (вход мимо пароля): seller.jsession" in text
    assert "❓ Пароль неизвестен боту: lost.jsession" in text and "🔓 Без пароля: open.jsession" in text
    assert "ok.jsession" not in text and "dead.jsession" not in text
    assert "2401" not in text and "Пароль прогрева без почты продавца: " in text  # the way, never the password

    _run(bot, workspace)  # the same day: not again
    _run(bot, workspace, NOON + datetime.timedelta(days=1))  # the next: the same problems, not told again
    assert len(bot.sent) == 1

    clients[0].has_recovery = True  # a new one: told, with the rest there is now
    _run(bot, workspace, NOON + datetime.timedelta(days=2))
    assert len(bot.sent) == 2
    assert "Почта восстановления (вход мимо пароля): ok.jsession, seller.jsession" in bot.sent[1][0]


def test_a_reset_is_told_even_with_nothing_new(tmp_path):
    workspace, clients = _workspace(tmp_path, ("a", "2401", {}))
    bot = Bot()
    _run(bot, workspace)
    assert bot.sent == []  # all well: nothing to tell
    clients[0].reset = True
    _run(bot, workspace, NOON + datetime.timedelta(days=1))
    assert clients[0].declined and "a.jsession: отменён" in bot.sent[0][0]


def test_not_before_its_hour_and_not_the_scraper_s_worker(tmp_path):
    workspace, clients = _workspace(tmp_path, ("a", None, {}), ("b", None, {}))
    workspace.pool.scraping = ns(path=clients[0].path)
    bot = Bot()
    _run(bot, workspace, NOON.replace(hour=9))
    assert bot.sent == []
    _run(bot, workspace)
    (text, _), = bot.sent
    assert "b.jsession" in text and "a.jsession" not in text


def test_an_old_session_is_logged_out_every_day_until_it_is_and_told_once(tmp_path, monkeypatch):
    from modules import login

    workspace, clients = _workspace(tmp_path, ("a", "2401", {}))
    account = workspace.pool.storage.jsessions_paths[clients[0].path].account
    account.old_auth_key = "OLDKEY"
    tries = []

    async def close_old_session(storage, path):
        tries.append(path)
        if len(tries) < 3:  # its proxy down twice
            return False
        account.old_auth_key = None
        return True

    monkeypatch.setattr(login, "close_old_session", close_old_session)
    bot = Bot()
    for day in range(4):
        _run(bot, workspace, NOON + datetime.timedelta(days=day))
    assert tries == [clients[0].path] * 3  # every day until it is, then no more
    (text, _), = bot.sent  # told once while it isn't; gone from the list once it is, silently
    assert "🗝 Старая сессия не закрыта (бот пробует каждый день): a.jsession" in text


def test_a_reserve_is_checked_every_day_and_one_telegram_ended_told_once(tmp_path, monkeypatch):
    from modules import login

    workspace, clients = _workspace(tmp_path, ("a", "2401", {}), ("b", "2401", {}))
    checks = []

    async def check_reserve(storage, path):
        checks.append(os.path.basename(path))
        if path == clients[0].path:
            return None  # its proxy down: not known, nothing told
        storage.jsessions_paths[path].account.reserve_auth_key = None  # ended: no longer kept
        return False

    monkeypatch.setattr(login, "check_reserve", check_reserve)
    bot = Bot()
    for day in range(2):
        _run(bot, workspace, NOON + datetime.timedelta(days=day))
    assert checks == ["a.jsession", "b.jsession", "a.jsession"]  # b's gone: not checked again
    (text, _), = bot.sent  # without one from then on: not told again the next day
    assert "🛟 Запасную сессию завершил Telegram — сделайте новую: b.jsession" in text
    assert "Без запасной сессии" not in text  # that day: told as ended alone
    assert "a.jsession" not in text and "🔐 Безопасность → 🛟 Запасная сессия" in text


def test_a_worker_without_a_reserve_is_told_once_and_a_session_one_never(tmp_path):
    workspace, clients = _workspace(tmp_path, ("a", "2401", {}), ("b", "2401", {}), ("s", "2401", {}))
    storage = workspace.pool.storage
    storage.jsessions_paths[clients[0].path].account.reserve_auth_key = None
    storage.jsessions_paths.pop(clients[2].path)  # a .session worker: no place for a reserve
    bot = Bot()
    for day in range(2):
        _run(bot, workspace, NOON + datetime.timedelta(days=day))
    (text, markup), = bot.sent
    assert "🛟 Без запасной сессии: a.jsession\n" in text and "b.jsession" not in text
    assert "s.jsession" in text and "Без запасной сессии: a.jsession, " not in text  # s: its password unknown
    assert "кнопкой ниже (с подтверждением) или" in text and "🔐 Безопасность → 🛟 Запасная сессия" in text
    # the button asks first, in its own project whichever the chat is in (ProjectMiddleware)
    from bot.callbacks import ReserveCB
    (only,), = markup.inline_keyboard
    assert only.text == "🛟 Сделать запасную сессию"
    assert ReserveCB.unpack(only.callback_data) == ReserveCB(action="ask", project=3)


def test_a_worker_s_timeout_is_logged_by_its_name(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(security_daily, "TIMEOUT", 0.05)

    class _Hanging(_Client):
        async def __call__(self, request):
            await asyncio.sleep(3600)

    workspace, clients = _workspace(tmp_path, ("a", "2401", {}))
    workspace.pool.storage.sessions[0] = clients[0] = _Hanging(clients[0].path)
    with caplog.at_level("WARNING", logger=security_daily.__name__):
        _run(Bot(), workspace)
    assert [record.getMessage() for record in caplog.records] == [f"security check: {clients[0].path}: TimeoutError"]


def test_a_whole_pool_without_a_reserve_still_fits_in_one_message(tmp_path):
    """The first check after 🛟 came: every worker without one — and the other lists long too — within Telegram's
    4096, the rest counted: a message refused would be lost, and its problems kept as told."""
    names = [f"worker_with_a_rather_long_name_{index:03}" for index in range(120)]
    workspace, clients = _workspace(tmp_path, *((name, None, {"has_password": index % 2 == 0, "has_recovery": True})
                                                for index, name in enumerate(names)))
    for client in clients:
        workspace.pool.storage.jsessions_paths[client.path].account.reserve_auth_key = None
    bot = Bot()
    _run(bot, workspace)
    (text, markup), = bot.sent
    assert len(text) < 4096 and markup is not None
    assert "🛟 Без запасной сессии: worker_with_a_rather_long_name_000.jsession, " in text
    assert "…и ещё 110" in text  # the 120 without one: 10 shown


def test_a_worker_unchecked_for_a_day_is_not_told_again_when_back(tmp_path):
    """Its proxy down for a day: what was told of it stays told — not «new» the day after."""
    workspace, clients = _workspace(tmp_path, ("open", None, {"has_password": False}))
    bot = Bot()
    _run(bot, workspace)
    clients[0].fails = True
    _run(bot, workspace, NOON + datetime.timedelta(days=1))
    clients[0].fails = False
    _run(bot, workspace, NOON + datetime.timedelta(days=2))
    assert len(bot.sent) == 1


def test_problems_told_to_no_one_are_told_the_next_day(tmp_path):
    workspace, _ = _workspace(tmp_path, ("open", None, {"has_password": False}))
    bot = Bot()
    sent = bot.send_message

    async def down(*args, **kwargs):
        raise ConnectionError("Bot API down")

    bot.send_message = down
    _run(bot, workspace)
    bot.send_message = sent
    _run(bot, workspace, NOON + datetime.timedelta(days=1))
    assert len(bot.sent) == 1 and "🔓 Без пароля: open.jsession" in bot.sent[0][0]
