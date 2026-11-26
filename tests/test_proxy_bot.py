"""Offline tests for the bot proxy-setup handler (bot/routers/accounts/proxies.py)."""

import asyncio
import datetime
import os
from types import SimpleNamespace as ns

import pytest

from bot.routers import accounts
from modules import projects
from modules.types.proxy import Proxy

import conftest
from fakes import Bot, Callback, Message, State


def _manager(active=False, label=""):
    """The project's job slot: busy (`active`, with its job's `label`) or free."""
    return ns(active=active, label=label, project_id=1)


class _Pool:
    def __init__(self, storage, polling=None, scraping=()):
        self.storage = storage
        self.polling = polling  # the worker autoreply is polling now (WorkerPool.polling)
        self.scraping = scraping  # the session paths a scrape runs on

    def busy(self, path):
        return False

    def scraped(self, path):
        return path in self.scraping


class _Storage:
    home = property(lambda self: conftest.home())  # the project's folder: its proxies.txt

    def __init__(self):
        self.applied = None
        self.jsessions_paths = {}

    def apply_proxies(self, proxies, spare=(), restricted=()):
        self.applied = proxies
        return {"accounts": 6, "proxies_used": 2, "restricted": 0, "string_sessions_skipped": 0}


def test_the_list_is_asked_for_in_a_project_with_no_worker_yet():
    """📤 Загрузить список with no worker: asked all the same — the list goes to the accounts added later."""
    callback, state = Callback(), State()
    asyncio.run(accounts.proxies.proxy_start(callback, state, ns(storage=_Storage(), count=lambda: 0), _manager()))
    assert state.state == accounts.proxies.SetProxy.input and callback.message.edits  # in 🌐 Прокси' place


def test_text_proxies_applied_and_file_written(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "assets").mkdir()

    storage = _Storage()
    msg = Message(text="socks5://u:p@1.1.1.1:1080\nhttp://2.2.2.2:3128")
    state = State()

    asyncio.run(accounts.proxies.proxy_apply(msg, state, _Pool(storage), _manager()))

    assert len(storage.applied) == 2
    assert state.state == accounts.proxies.SetProxy.spare  # next: the optional proxies for the restricted
    assert (tmp_path / "home" / "proxies.txt").read_text().strip().splitlines() == [
        "socks5://u:p@1.1.1.1:1080",
        "http://2.2.2.2:3128",
    ]
    # the result in the progress line's place; the optional question below it, a message of its own
    progress = msg.sent[0]
    assert progress.edits[-1][0].startswith("✅ Прокси применены") and progress.edits[-1][1] is None
    assert msg.answers[-1][0].startswith("Ещё, по желанию")

    skip = Callback()
    skip.message = msg.sent[-1]
    asyncio.run(accounts.proxies.proxy_spare_choice(skip, ns(value="skip"), state, _Pool(storage), _manager()))
    assert skip.message.edits[-1][0] == "✅ Прокси для ограниченных — без изменений."
    assert progress.edits[-1][0].startswith("✅ Прокси применены")  # ⏭ answers in the question's place only


def test_a_new_list_moves_the_accounts_onto_their_countries_proxies_at_once(tmp_path, monkeypatch):
    from modules import proxy_geo

    monkeypatch.chdir(tmp_path)
    seen = []

    async def rebalance(storage, in_use, before=None):
        seen.append(os.path.exists(projects.proxies_path(conftest.home())))  # the new list saved before
        return "🌍 Прокси по странам: пересажено воркеров — 3."

    monkeypatch.setattr(proxy_geo, "rebalance", rebalance)
    msg = Message(text="socks5://u:p@1.1.1.1:1080")
    asyncio.run(accounts.proxies.proxy_apply(msg, State(), _Pool(_Storage()), _manager()))
    assert seen == [True] and any("применены" in r and "пересажено воркеров — 3" in r for r in msg.sent[0].texts)


def test_refuses_while_job_active(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "assets").mkdir()

    storage = _Storage()
    msg = Message(text="socks5://u:p@1.1.1.1:1080")
    state = State()

    asyncio.run(accounts.proxies.proxy_apply(msg, state, _Pool(storage), _manager(True, "Рассылка")))

    assert storage.applied is None  # nothing applied
    assert state.cleared is False
    # the step stays, as every form's while the slot is busy (_common.busy_step): said so
    assert any("Когда она закончится, пришлите список ещё раз." in r for r in msg.texts)
    assert not (tmp_path / "home" / "proxies.txt").exists()


@pytest.mark.parametrize("text, polling, said", [
    pytest.param("garbage-line", None, "разобрать", id="bad_line"),
    # the polled worker's old client stays connected through its old proxy until the poll ends
    pytest.param("socks5://u:p@1.1.1.1:1080", "sessions/a.jsession", "автоответа", id="autoreply_polls"),
])
def test_a_proxy_list_is_refused(tmp_path, monkeypatch, text, polling, said):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "assets").mkdir()

    storage = _Storage()
    msg = Message(text=text)
    state = State()

    asyncio.run(accounts.proxies.proxy_apply(msg, state, _Pool(storage, polling=polling), _manager()))

    assert storage.applied is None
    assert state.cleared is False
    assert any(said in r for r in msg.texts)


# --- the proxies for the permanently restricted workers -------------------------------------------

class _Rehoming(_Storage):
    def __init__(self, on=()):
        super().__init__()
        self.rehomed = []
        # the workers' proxies, by URL (the retired list keeps the ones still in use)
        self.jsessions_paths = {url: ns(account=ns(proxy=Proxy.from_url(url))) for url in on}

    def rehome_restricted(self, restricted, main, spare, dry_run=False, busy=()):
        self.rehomed.append((len(main), len(spare), dry_run, sorted(busy)))
        moving = "busy" if "a" in busy else "out"  # its one move: "a"
        return {"out": [], "back": [], "stuck": [], "busy": [], moving: ["a"]}


def _write(tmp_path, name, text):
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / name).write_text(text)


def test_the_restricted_proxies_are_saved_and_the_restricted_moved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies_restricted.txt", "socks5://8.8.8.8:1080\n")  # replaced: its workers found too
    storage, state = _Rehoming(on=["socks5://8.8.8.8:1080"]), State()
    msg = Message(text="socks5://9.9.9.9:1080")

    asyncio.run(accounts.proxies.proxy_spare_apply(msg, state, _Pool(storage), _manager()))

    assert (tmp_path / "home" / "proxies_restricted.txt").read_text() == "socks5://9.9.9.9:1080\n"
    assert storage.rehomed == [(0, 1, False, [])] and state.cleared
    assert any("На прокси для ограниченных: 1" in r for r in msg.texts)


def test_after_the_rehome_the_pool_s_accounts_go_to_their_countries_proxies(tmp_path, monkeypatch):
    """The ones back in the pool took any place free: then every one onto its country's proxy."""
    from modules import proxy_geo

    monkeypatch.chdir(tmp_path)
    calls = []

    async def rebalance(storage, in_use, before=None):
        calls.append(storage.rehomed[:])  # after the rehome
        return "🌍 Прокси по странам: пересажено воркеров — 1."

    monkeypatch.setattr(proxy_geo, "rebalance", rebalance)
    storage = _Rehoming()
    msg = Message(text="socks5://9.9.9.9:1080")
    asyncio.run(accounts.proxies.proxy_spare_apply(msg, State(), _Pool(storage), _manager()))
    assert calls == [[(0, 1, False, [])]]
    assert any("На прокси для ограниченных: 1" in r and "пересажено воркеров — 1" in r for r in msg.texts)


def test_the_restricted_proxies_may_not_repeat_the_pool(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies.txt", "socks5://9.9.9.9:1080\n")
    storage, state = _Rehoming(), State()
    msg = Message(text="socks5://9.9.9.9:1080")

    asyncio.run(accounts.proxies.proxy_spare_apply(msg, state, _Pool(storage), _manager()))

    assert storage.rehomed == [] and not state.cleared
    assert not (tmp_path / "home" / "proxies_restricted.txt").exists()


def test_a_worker_scraping_is_left_for_later_the_others_moved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    storage, state = _Rehoming(), State()
    storage.jsessions_paths["a"] = ns(account=ns(proxy=None))  # its one move, scraping now
    msg = Message(text="socks5://9.9.9.9:1080")

    asyncio.run(accounts.proxies.proxy_spare_apply(msg, state, _Pool(storage, scraping=["a"]),
                                                   _manager()))

    assert storage.rehomed == [(0, 1, False, ["a"])]  # moved the rest, "a" left as it is
    assert (tmp_path / "home" / "proxies_restricted.txt").exists() and state.cleared
    assert any("Заняты сейчас (сбор или вход): 1" in r for r in msg.texts)


def test_not_separating_clears_the_list_and_brings_them_back(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies_restricted.txt", "socks5://9.9.9.9:1080\n")
    storage, state = _Rehoming(on=["socks5://9.9.9.9:1080"]), State()  # one still on it: stuck, say
    cb = ns(message=Message(), answer=lambda *a, **k: asyncio.sleep(0))

    asyncio.run(accounts.proxies.proxy_spare_choice(cb, ns(value="clear"), state, _Pool(storage),
                                                    _manager()))

    assert not (tmp_path / "home" / "proxies_restricted.txt").exists() and state.cleared
    assert storage.rehomed[-1] == (0, 0, False, [])  # no list for them now: everyone off the pool comes back
    assert any("больше не отделяются" in r for r in cb.message.texts)


def test_not_separating_while_busy_says_so_in_a_pop_up_and_keeps_the_step(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies_restricted.txt", "socks5://9.9.9.9:1080\n")
    storage, state = _Rehoming(on=["socks5://9.9.9.9:1080"]), State()
    for pool, manager, why in ((_Pool(storage), _manager(True, "Рассылка"), "Занято: идёт «Рассылка»"),
                               (_Pool(storage, polling="sessions/a.jsession"), _manager(), "автоответа")):
        cb = _callback()
        asyncio.run(accounts.proxies.proxy_spare_choice(cb, ns(value="clear"), state, pool, manager))
        assert why in cb.alert and not cb.message.texts and not state.cleared
        assert (tmp_path / "home" / "proxies_restricted.txt").exists()

    """Its step before the pool's: counted in the pool, a pool sized for the others would fall short."""
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies_restricted.txt", "garbage\n")
    storage, state = _Storage(), State()
    msg = Message(text="socks5://u:p@1.1.1.1:1080")

    asyncio.run(accounts.proxies.proxy_apply(msg, state, _Pool(storage), _manager()))

    assert storage.applied is None and state.state == accounts.proxies.SetProxy.spare
    assert any("испорчен" in r and "Сначала" in r for r in msg.texts)


def _workspace(storage, project_id=7, active=False):
    return ns(project_id=project_id, pool=_Pool(storage),
              manager=ns(active=active, label="Рассылка", project_id=project_id))


def test_the_status_check_offers_the_move_only_when_there_is_one(tmp_path, monkeypatch):
    from bot.routers import spamblock

    bot = Bot()
    monkeypatch.setattr(spamblock, "rehome", lambda storage, dry_run=False: storage)
    asyncio.run(spamblock.offer_rehome(bot, 1, _workspace({"out": [], "back": [], "stuck": ["x"]})))
    assert bot.sent == []  # nothing a press would change
    asyncio.run(spamblock.offer_rehome(bot, 1, _workspace({"out": ["a", "b"], "back": [], "stuck": []})))
    (text, markup), = bot.sent
    assert "на их прокси: 2" in text
    assert markup.inline_keyboard[0][0].callback_data == "ch:rehome:7"  # the project it was offered for


def test_a_broken_list_is_told_after_the_check(monkeypatch):
    from bot.routers import spamblock

    def broken(storage, dry_run=False):
        raise ValueError("ошибка в proxies_restricted.txt: неверный прокси")

    bot = Bot()
    monkeypatch.setattr(spamblock, "rehome", broken)
    asyncio.run(spamblock.offer_rehome(bot, 1, _workspace(None)))
    assert "невозможна" in bot.sent[0][0]


def _callback(age_hours=0):
    """A button of a message sent `age_hours` ago, never edited."""
    callback = Callback()
    callback.message.date -= datetime.timedelta(hours=age_hours)
    return callback


def test_the_move_button_moves_its_own_project_and_waits_for_a_job(monkeypatch):
    from bot.routers import spamblock

    moved = []
    monkeypatch.setattr("bot.routers.accounts.proxies.rehome", lambda storage, dry_run=False, busy=():
                        moved.append(storage.name) or {"out": [], "back": [], "stuck": [], "busy": []})
    mine = _workspace(ns(name="mine", jsessions_paths={}, home=conftest.home()), 7, active=True)
    other = _workspace(ns(name="other", jsessions_paths={}), 8)
    workspaces = ns(get=lambda pid: {7: mine, 8: other}.get(pid))

    cb = _callback()
    asyncio.run(spamblock.rehome_restricted(cb, ns(value="7"), workspaces))
    # its job runs: in a pop-up over the button, as every button's while the slot is busy (_common.busy_tap)
    assert moved == [] and "Занято: идёт «Рассылка»" in cb.alert and not cb.message.texts

    mine.manager.active = False
    edits = []
    cb = _callback()
    cb.message.edit_text = lambda text, **k: asyncio.sleep(0, edits.append(text))
    asyncio.run(spamblock.rehome_restricted(cb, ns(value="7"), workspaces))
    assert moved == ["mine"] and edits  # project 7's, whatever the chat is in


def test_a_stale_move_button_moves_nothing(monkeypatch):
    from bot.routers import spamblock

    moved = []
    monkeypatch.setattr(spamblock, "rehome", lambda storage, dry_run=False: moved.append(storage))
    cb = _callback(age_hours=25)
    asyncio.run(spamblock.rehome_restricted(cb, ns(value="7"), ns(get=lambda pid: _workspace("mine"))))
    assert moved == [] and "устарела" in cb.alert


def test_a_button_from_before_the_project_id_is_stale(monkeypatch):
    from bot.routers import spamblock

    cb = _callback()
    asyncio.run(spamblock.rehome_restricted(cb, ns(value="go"), ns(get=lambda pid: _workspace("mine"))))
    assert "устарела" in cb.alert


def test_a_bad_pool_list_writes_nothing_for_the_restricted(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies.txt", "garbage\n")
    storage, state = _Rehoming(), State()
    msg = Message(text="socks5://9.9.9.9:1080")

    asyncio.run(accounts.proxies.proxy_spare_apply(msg, state, _Pool(storage), _manager()))

    assert not (tmp_path / "home" / "proxies_restricted.txt").exists() and storage.rehomed == []


def test_a_broken_list_for_the_restricted_can_be_replaced_from_the_bot(tmp_path, monkeypatch):
    """No dead end: the list being replaced is not read before it is written."""
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies_restricted.txt", "garbage\n")
    storage, state = _Rehoming(), State()
    msg = Message(text="socks5://9.9.9.9:1080")

    asyncio.run(accounts.proxies.proxy_spare_apply(msg, state, _Pool(storage), _manager()))

    assert (tmp_path / "home" / "proxies_restricted.txt").read_text() == "socks5://9.9.9.9:1080\n"
    assert storage.rehomed[-1] == (0, 1, False, []) and state.cleared


def test_a_broken_list_for_the_restricted_can_be_dropped_too(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "proxies_restricted.txt", "garbage\n")
    storage, state = _Storage(), State()
    msg = Message(text="socks5://u:p@1.1.1.1:1080")

    sent = []
    async def answer(text, **kwargs):
        sent.append(kwargs.get("reply_markup"))
    msg.answer = answer

    asyncio.run(accounts.proxies.proxy_apply(msg, state, _Pool(storage), _manager()))

    labels = [b.text for markup in sent if markup for row in markup.inline_keyboard for b in row]
    assert "↩️ Не отделять" in labels


def _proxied(proxy):
    return ns(account=ns(proxy=proxy))


def test_the_prompt_says_what_the_project_has_now(tmp_path, monkeypatch):
    from modules import projects

    storage = _Storage()
    storage.jsessions_paths = {"a": _proxied(Proxy("socks5", "1.1.1.1", 1080)), "b": _proxied(None)}
    assert accounts.proxies.proxy_state(storage) == "Сейчас: списка прокси нет · с прокси 1 из 2 воркеров."

    os.makedirs(conftest.home(), exist_ok=True)

    with open(projects.proxies_path(conftest.home()), "w") as fileobj:
        fileobj.write("socks5://1.1.1.1:1080\nhttp://2.2.2.2:3128\n")
    with open(projects.restricted_proxies_path(conftest.home()), "w") as fileobj:
        fileobj.write("socks5://3.3.3.3:1080\n")
    assert accounts.proxies.proxy_state(storage) == \
        "Сейчас: в списке 2 прокси (+1 для ограниченных) · с прокси 1 из 2 воркеров."

    with open(projects.proxies_path(conftest.home()), "w") as fileobj:
        fileobj.write("не прокси\n")  # edited by hand
    assert accounts.proxies.proxy_state(storage).startswith("Сейчас: ⚠️ список прокси испорчен")
