"""A permanently restricted worker's contacts go to the other workers only on the admin's button."""

import asyncio
from types import SimpleNamespace as ns

import conftest
from fakes import SPAMBOT_FOREVER, Bot, Callback, SpamBotSession, spambot_storage

UNTIL = "Unfortunately...\nyou are limited until 12 Nov 2026."


def _scan(storage, sessions, replies=False):
    fn, msgs, _ = _run(storage, sessions, replies)
    return fn, msgs


def _run(storage, sessions, replies=False):
    from functions.spamblock import SpamBlockFunc

    fn = SpamBlockFunc(storage, ns(delay=[0]))
    fn.sessions = sessions
    msgs = []

    async def report(text):
        msgs.append(text)

    blocks = asyncio.run(fn.run(report, replies=replies))
    return fn, msgs, blocks


class _Slow(SpamBotSession):
    """Answers last: the report must still follow the worker order."""

    def conversation(self, *_):
        conv = super().conversation()

        class _Late:
            async def __aenter__(self):
                await asyncio.sleep(0.05)
                return await conv.__aenter__()

            async def __aexit__(self, *exc):
                return await conv.__aexit__(*exc)

        return _Late()


def test_waiting_lists_restricted_workers_with_contacts_until_released(monkeypatch, tmp_path):
    from modules import contacts_ledger, restricted_workers

    a, b, c = (SpamBotSession(1, tmp_path, reply=SPAMBOT_FOREVER), SpamBotSession(2, tmp_path, reply=SPAMBOT_FOREVER),
               SpamBotSession(3, tmp_path))
    contacts_ledger.save(conftest.home(), {"10": 1, "11": 1, "12": 3})  # b has no contacts: nothing to decide
    storage = spambot_storage(monkeypatch, tmp_path, [a, b, c])

    fn, msgs = _scan(storage, [a, b, c])
    assert fn.waiting() == [(a.path, 1, "@w1", 2)]
    assert "⛔ @w1 — ограничен бессрочно, его контакты (2) ждут решения" in msgs

    restricted_workers.release(a.path)
    fn, msgs = _scan(storage, [a, b, c])
    assert fn.waiting() == []
    assert "⛔ @w1 — ограничен бессрочно, его контакты (2) переданы другим воркерам" in msgs


def test_the_decision_is_reset_when_the_worker_is_clean_again(monkeypatch, tmp_path):
    from modules import restricted_workers

    a = SpamBotSession(1, tmp_path)
    storage = spambot_storage(monkeypatch, tmp_path, [a])
    restricted_workers.save([a.path])
    restricted_workers.save_released([a.path, str(tmp_path / "sessions" / "gone.jsession")])

    _scan(storage, [a])

    assert restricted_workers.load() == set() and restricted_workers.load_released() == set()


# --- the bot: the message with the button, and the button --------------------------------------


def test_the_check_offers_the_button(tmp_path):
    from bot.callbacks import ReleaseCB
    from bot.routers import spamblock

    bot = Bot()
    func = ns(waiting=lambda: [("sessions/a.jsession", 7, "@a", 12)])
    asyncio.run(spamblock.offer_release(bot, 1, func))

    (text, markup), = bot.sent
    assert text.startswith("⛔ @a — ограничен бессрочно\nЕго контакты (12) ждут решения")
    button = markup.inline_keyboard[0][0]
    assert button.text == "📤 Передать контакты (12)"
    assert ReleaseCB.unpack(button.callback_data).user_id == 7


def _pool(path, user_id):
    js = ns(account=ns(account=ns(user_id=user_id)))
    return ns(storage=ns(jsessions_paths={path: js}, usernames={path: "a"}))


def test_the_button_releases_the_contacts(tmp_path):
    from bot.callbacks import ReleaseCB
    from bot.routers import spamblock
    from modules import restricted_workers

    restricted_workers.save(["sessions/a.jsession"])
    workspaces = conftest.Workspaces(_pool("sessions/a.jsession", 7))
    ask = Callback()  # it can't be undone: asked first, in the button's place
    asyncio.run(spamblock.release(ask, ReleaseCB(user_id=7, people=3), workspaces))
    assert restricted_workers.load_released() == set()
    assert [b.text for row in ask.message.markups[-1].inline_keyboard for b in row] == ["📤 Да, передать", "✖️ Отмена"]
    back = Callback()  # ✖️: the offer as it was
    asyncio.run(spamblock.release(back, ReleaseCB(user_id=7, people=3, step="no"), workspaces))
    assert [b.text for row in back.message.markups[-1].inline_keyboard for b in row] == ["📤 Передать контакты (3)"]

    callback = Callback()
    asyncio.run(spamblock.release(callback, ReleaseCB(user_id=7, people=3, step="ok"), workspaces))

    assert restricted_workers.load_released() == {"sessions/a.jsession"}
    (text, markup), = callback.message.edits
    assert text.startswith("✅ Контакты @a переданы")
    assert [b.text for row in markup.inline_keyboard for b in row] == ["⬅️ 📋 Все аккаунты"]  # never a dead end


def test_the_button_does_nothing_for_a_worker_no_longer_restricted(tmp_path):
    from bot.callbacks import ReleaseCB
    from bot.routers import spamblock
    from modules import restricted_workers

    callback = Callback()  # the last check found it clean again
    asyncio.run(spamblock.release(callback, ReleaseCB(user_id=7, step="ok"),
                                  conftest.Workspaces(_pool("sessions/a.jsession", 7))))

    assert restricted_workers.load_released() == set()
    assert callback.message.edits[0][0] == "Воркер уже не ограничен бессрочно — передавать нечего."


# --- review fixes ----------------------------------------------------------------------------

def test_only_permanent_replies_are_quoted_in_worker_order(monkeypatch, tmp_path):
    a, b, c = (_Slow(1, tmp_path, reply=SPAMBOT_FOREVER), SpamBotSession(2, tmp_path, reply=UNTIL),
               SpamBotSession(3, tmp_path, reply=SPAMBOT_FOREVER))
    storage = spambot_storage(monkeypatch, tmp_path, [a, b, c])

    _, msgs = _scan(storage, [a, b, c], replies=True)

    assert [m for m in msgs if m.startswith("💬")] == [f"💬 Ответ @SpamBot (@w1, @w3):\n{SPAMBOT_FOREVER}"]


def test_the_ledger_is_read_once_per_check(monkeypatch, tmp_path):
    from modules import contacts_ledger

    workers = [SpamBotSession(n, tmp_path, reply=SPAMBOT_FOREVER) for n in (1, 2, 3)]
    storage = spambot_storage(monkeypatch, tmp_path, workers)
    reads = []
    load = contacts_ledger.load
    monkeypatch.setattr(contacts_ledger, "load", lambda home: reads.append(1) or load(home))

    _scan(storage, workers)

    assert len(reads) == 1


def test_a_stopped_check_still_reports_the_checked_workers(monkeypatch, tmp_path):
    class _Stopped(SpamBotSession):
        def conversation(self, *_):
            class _Cancel:
                async def __aenter__(self):
                    await asyncio.sleep(0.05)  # the others are done by now
                    raise asyncio.CancelledError

                async def __aexit__(self, *exc):
                    return False

            return _Cancel()

    a, b = SpamBotSession(1, tmp_path, reply=SPAMBOT_FOREVER), _Stopped(2, tmp_path)
    storage = spambot_storage(monkeypatch, tmp_path, [a, b])
    msgs = []

    async def report(text):
        msgs.append(text)

    from functions.spamblock import SpamBlockFunc

    fn = SpamBlockFunc(storage, ns(delay=[0]))
    fn.sessions = [a, b]
    try:
        asyncio.run(fn.run(report))
    except asyncio.CancelledError:
        pass

    assert msgs == ["⛔ @w1 — ограничен бессрочно"]


def test_a_stale_button_releases_nothing(tmp_path):
    import datetime

    from bot.callbacks import ReleaseCB
    from bot.routers import spamblock
    from modules import restricted_workers

    restricted_workers.save(["sessions/a.jsession"])
    now = datetime.datetime.now(datetime.timezone.utc)
    callback = Callback()
    callback.message.date = now - datetime.timedelta(hours=25)
    callback.message.edit_date = int(now.timestamp())  # its ✖️ tapped just now: the offer is as old as its check
    asyncio.run(spamblock.release(callback, ReleaseCB(user_id=7, step="ok"),
                                  conftest.Workspaces(_pool("sessions/a.jsession", 7))))

    assert restricted_workers.load_released() == set()
    assert callback.message.edits == [] and "устарела" in callback.alert

    late = Callback()  # its «Да» asked an hour ago: asked again
    late.message.edit_date = int((now - datetime.timedelta(hours=1)).timestamp())
    asyncio.run(spamblock.release(late, ReleaseCB(user_id=7, step="ok"),
                                  conftest.Workspaces(_pool("sessions/a.jsession", 7))))
    assert restricted_workers.load_released() == set() and "устарела" in late.alert


def test_a_button_on_an_inaccessible_message_releases_nothing(tmp_path):
    from aiogram.types import InaccessibleMessage

    from bot.callbacks import ReleaseCB
    from bot.routers import spamblock
    from modules import restricted_workers

    restricted_workers.save(["sessions/a.jsession"])
    callback = Callback()
    callback.message = InaccessibleMessage(chat={"id": 1, "type": "private"}, message_id=1, date=0)
    asyncio.run(spamblock.release(callback, ReleaseCB(user_id=7), conftest.Workspaces(_pool("sessions/a.jsession", 7))))

    assert restricted_workers.load_released() == set() and "устарела" in callback.alert
