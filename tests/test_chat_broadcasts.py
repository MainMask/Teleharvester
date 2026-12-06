"""The chat broadcasts' flows in the bot (bot/routers/chat_broadcasts.py): 🗨 comments, ⚡ instant, 🔔 by trigger, 🆕 the
new posts' watch — their options asked and kept, the run started, a kept watch resumed."""

import asyncio
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import ChoiceCB, FunctionCB
from bot.keyboards.common import cancel_kb
from bot.routers import _common, chat_broadcasts as broadcasts
from bot.states import ChatPost
from modules import projects, watch_state
from modules.rich_message import RichContent

import conftest
from fakes import Callback, Message, State, button_texts


class _Settings:
    def __init__(self, trigger="go", messages_count=0):
        self.trigger, self.messages_count = trigger, messages_count
        self.saved = []

    def set_trigger(self, trigger):
        self.saved.append(("trigger", trigger))
        self.trigger = trigger

    def set_messages_count(self, count):
        self.saved.append(("messages_count", count))
        self.messages_count = count


class _Manager:
    def __init__(self, active=False):
        self.active, self.label, self.runs, self.project_id = active, "Другая задача", [], 1

    async def run(self, *args, **kwargs):
        self.runs.append(args)
        return True


def _content(monkeypatch):
    content = ns(cleaned=False)
    content.cleanup = lambda: setattr(content, "cleaned", True)

    async def build(message, album):
        return content
    monkeypatch.setattr(broadcasts, "build_content", build)
    monkeypatch.setattr(broadcasts, "resolve", lambda functions, key: (object(), object()))
    return content


def test_comments_link_asks_the_count_with_the_current_value():
    state, msg = State({"flow": "comments"}), Message("https://t.me/c/1/2")
    asyncio.run(broadcasts.link_input(msg, state, _Settings(messages_count=5)))

    assert state.state == ChatPost.count and state.data["flow"] == "comments"
    text, markup = msg.shown[-1]
    assert "5" in markup.inline_keyboard[0][0].text


def test_count_typed_moves_to_the_flows_message_step():
    state, msg = State({"flow": "comments"}), Message(" 3 ")
    asyncio.run(broadcasts.count_input(msg, state))
    assert state.data["messages_count"] == 3 and state.state == ChatPost.message


def test_count_garbage_asks_again():
    state, msg = State({"flow": "comments"}), Message("-1")
    asyncio.run(broadcasts.count_input(msg, state))
    assert "messages_count" not in state.data and state.state is None
    assert "♾ Без лимита" in msg.shown[-1][0]


def test_count_keep_takes_the_current_setting_and_unlimited_takes_none():
    state, callback = State({"flow": "chat"}), Callback()
    asyncio.run(broadcasts.count_keep(callback, ChoiceCB(scope="bc_count", value="keep"), state,
                                      _Settings(messages_count=7)))
    assert state.data["messages_count"] == 7 and state.state == ChatPost.message

    state = State({"flow": "chat"})
    asyncio.run(broadcasts.count_keep(Callback(), ChoiceCB(scope="bc_count", value="0"), state,
                                      _Settings(messages_count=7)))
    assert state.data["messages_count"] == 0 and state.state == ChatPost.message


def test_trigger_step_has_no_keep_button_when_empty_only_cancel():
    state, msg = State(), Message()
    asyncio.run(broadcasts._ask_trigger(msg.answer, state, _Settings(trigger="")))
    assert state.state == ChatPost.trigger and msg.shown[-1][1] == cancel_kb(ChatPost.trigger)

    asyncio.run(broadcasts._ask_trigger(msg.answer, state, _Settings(trigger="go")))
    assert "go" in msg.shown[-1][1].inline_keyboard[0][0].text


def test_trigger_typed_then_count_asked_for_the_chat():
    state, msg = State({"flow": "chat"}), Message("старт")
    asyncio.run(broadcasts.trigger_input(msg, state, _Settings()))
    assert state.data["trigger"] == "старт" and state.data["flow"] == "chat"
    assert state.state == ChatPost.count


def test_busy_slot_saves_nothing_and_drops_the_content(monkeypatch):
    content = _content(monkeypatch)
    settings, manager = _Settings(), _Manager(active=True)
    state = State({"flow": "comments", "link": "https://t.me/c/1/2", "messages_count": 9})
    msg = Message()

    asyncio.run(broadcasts.message_input(msg, state, None, None, {}, manager, settings))

    assert settings.saved == [] and content.cleaned and manager.runs == []
    assert "Занят" in msg.shown[-1][0]
    assert state.data["link"] == "https://t.me/c/1/2"  # the step stays: the message can be sent again


def test_start_saves_the_chosen_values(monkeypatch):
    _content(monkeypatch)
    settings, manager = _Settings(trigger="go", messages_count=0), _Manager()
    state = State({"flow": "chat", "choice": 0, "trigger": "старт", "messages_count": 4})

    asyncio.run(broadcasts.message_input(Message(), state, None, ns(workers=[]), {}, manager, settings))

    assert settings.saved == [("trigger", "старт"), ("messages_count", 4)] and len(manager.runs) == 1


def test_chat_run_without_a_trigger_is_stale(monkeypatch):
    content = _content(monkeypatch)
    manager, msg = _Manager(), Message()
    asyncio.run(broadcasts.message_input(msg, State({"flow": "chat", "choice": 0, "messages_count": 1}), None,
                                         ns(workers=[]), {}, manager, _Settings()))
    assert manager.runs == [] and "устарел" in msg.shown[-1][0] and not content.cleaned  # never built


# --- the 🆕 watch's flow, kept and resumed

def _workspaces(channels):
    workspaces = conftest.Workspaces()
    workspaces.open(1, projects.add("Green", channels))
    return workspaces


def test_the_project_s_channels_are_one_tap_away():
    callback, state = Callback(), State()
    asyncio.run(broadcasts.start(callback, FunctionCB(key="watch"), state, ns(count=lambda: 2),
                                 _workspaces(["@a", "@b"])))
    text, markup = callback.message.shown[-1]
    assert text.startswith("<b>🆕 Комменты к новым постам</b> — за какими каналами следить?")
    assert state.state == ChatPost.channels
    assert markup.inline_keyboard[0][0].text == "📢 Каналы проекта (2)"

    asyncio.run(broadcasts.watch_own(Callback(), state, ns(count=lambda: 2)))
    assert state.data["channels"] == ["@a", "@b"] and state.state == ChatPost.per_post


def test_a_project_without_channels_asks_for_them_typed():
    callback, state = Callback(), State()
    asyncio.run(broadcasts.start(callback, FunctionCB(key="watch"), state, ns(count=lambda: 2), _workspaces([])))
    text, markup = callback.message.shown[-1]
    assert [button.text for row in markup.inline_keyboard for button in row] == ["✖️ Отмена"]

    asyncio.run(broadcasts.watch_channels(Message("@x, t.me/y"), state, ns(count=lambda: 2)))
    assert state.data["channels"] == ["@x", "t.me/y"] and state.state == ChatPost.per_post


@pytest.mark.parametrize("raw", ["0", "два", ""])
def test_a_wrong_comments_count_is_asked_again(raw):
    state, msg = State({"flow": "watch"}), Message(raw)
    asyncio.run(broadcasts.per_post_input(msg, state))
    assert "per_post" not in state.data and "Нужно число от 1" in msg.shown[-1][0]


def test_the_pause_is_typed_in_minutes_and_kept_in_seconds():
    state = State({"flow": "watch"})
    asyncio.run(broadcasts.per_post_all(Callback(), state))
    assert state.data["per_post"] == 0 and state.state == ChatPost.gap

    msg = Message("пять")
    asyncio.run(broadcasts.gap_input(msg, state))
    assert "gap" not in state.data and "Нужно число минут" in msg.shown[-1][0]

    asyncio.run(broadcasts.gap_input(Message("3-10"), state))
    assert state.data["gap"] == [180, 600] and state.state == ChatPost.message


def _pool(workers=1):
    return ns(storage=ns(home=conftest.home()), count=lambda: workers, workers=[object()] * workers)


def test_the_message_starts_the_watch_kept_on_disk_and_saves_no_settings(monkeypatch):
    content = _content(monkeypatch)
    content.text, content.entities, content.media = "привет", [], []
    settings, manager = _Settings(), _Manager()
    state = State({"flow": "watch", "channels": ["@a"], "per_post": 2, "gap": [60, 300]})
    asyncio.run(broadcasts.message_input(Message(), state, None, _pool(), {}, manager, settings))
    [args] = manager.runs
    factory, header = args[5], args[6]
    assert header.startswith("Слежу за каналами (1): комментарии под новыми постами по 2, пауза 1–5 мин.")
    assert settings.saved == [] and state.data == {}
    kept = watch_state.load(conftest.home())
    assert kept["channels"] == ["@a"] and kept["per_post"] == 2 and kept["gap"] == [60, 300] and kept["chat_id"] == 1

    calls = []
    factory(ns(run=lambda *a, **k: calls.append((a, k))), "report")
    [(positional, named)] = calls
    assert positional == (["@a"], 2, [60, 300], [content], "report") and named["last"] is None
    named["on_seen"]({"@a": 7})  # the newest post seen goes to disk: a restart continues after it
    assert watch_state.load(conftest.home())["last"] == {"@a": 7}


def test_a_txt_on_the_message_step_is_the_comments_variants(monkeypatch):
    manager = _Manager()
    _content(monkeypatch)  # its resolve: no function looked up

    async def read(message, max_size):
        return message.document.text
    monkeypatch.setattr(_common, "read_text_document", read)  # sent_lines' read

    state = State({"flow": "comments", "link": "https://t.me/c/1/2", "messages_count": 1})
    empty = Message(document=ns(file_name="v.TXT", text=" \n\n"))
    asyncio.run(broadcasts.message_input(empty, state, None, _pool(), {}, manager, _Settings()))
    assert manager.runs == [] and "нет ни одного варианта" in empty.shown[-1][0] and state.data  # the step stays

    asyncio.run(broadcasts.message_input(Message(document=ns(file_name="v.txt", text="первый\n\n второй \n")), state,
                                         None, _pool(), {}, manager, _Settings()))
    [args] = manager.runs
    calls = []
    args[5](ns(run=lambda *a: calls.append(a)), "report")
    [(link, contents, _)] = calls
    assert [content.text for content in contents] == ["первый", "второй"]


def test_the_message_step_offers_the_variants_to_the_comments_only():
    for flow, offered in (("comments", True), ("watch", True), ("instant", False)):
        msg, state = Message(), State({"flow": flow})
        asyncio.run(broadcasts._ask_message(msg.answer, state))
        assert ("Или пришлите .txt со списком вариантов" in msg.shown[-1][0]) == offered, flow


def test_resume_continues_a_kept_watch_after_the_posts_it_saw(monkeypatch):
    watch_state.save(conftest.home(), 5, ["@a"], 1, [60], [RichContent(text="hi")])
    watch_state.update_last(conftest.home(), {"@a": 7})
    manager, sent = _Manager(), []

    async def send_message(chat_id, text, **kwargs):
        sent.append((chat_id, text))
    workspace = ns(pool=_pool(), functions={}, manager=manager)
    monkeypatch.setattr(broadcasts, "resolve", lambda functions, key: (object(), object()))
    asyncio.run(broadcasts.resume_watches(ns(send_message=send_message), ns(all=lambda: [workspace])))
    assert sent == [(5, "🔄 Бот перезапущен — продолжаю «🆕 Комменты к новым постам».")]
    [args] = manager.runs
    calls = []
    args[5](ns(run=lambda *a, **k: calls.append((a, k))), "report")
    [(positional, named)] = calls
    assert positional[:3] == (["@a"], 1, [60]) and positional[3][0].text == "hi" and named["last"] == {"@a": 7}


def test_resume_without_workers_says_so_and_forgets_the_watch():
    watch_state.save(conftest.home(), 5, ["@a"], 1, [60], [RichContent(text="hi")])
    manager, sent = _Manager(), []

    async def send_message(chat_id, text, reply_markup=None, **kwargs):
        sent.append((text, reply_markup))
    asyncio.run(broadcasts.resume_watches(ns(send_message=send_message), ns(all=lambda: [
        ns(project_id=3, pool=_pool(0), functions={}, manager=manager)])))
    [(text, markup)] = sent
    assert manager.runs == [] and "нет воркеров" in text and watch_state.load(conftest.home()) is None
    assert button_texts(markup) == ["➕ Добавить ›"]  # where to add them: not a dead end


def test_the_end_of_a_watch_forgets_it_but_a_bot_stopping_keeps_it(monkeypatch):
    monkeypatch.setattr(broadcasts, "resolve", lambda functions, key: (object(), object()))
    cleanups = []

    class _Keeping(_Manager):
        async def run(self, *args, **kwargs):
            cleanups.append(kwargs["cleanup"])
            return True

    watch = {"channels": ["@a"], "per_post": 1, "gap": [60], "contents": [RichContent(text="hi")]}
    asyncio.run(broadcasts._start_watch(None, 5, _pool(), {}, _Keeping(), dict(watch)))
    monkeypatch.setattr(watch_state, "shutting_down", True)
    cleanups[-1]()  # the bot stops: cancelled, kept
    assert watch_state.load(conftest.home()) is not None
    monkeypatch.setattr(watch_state, "shutting_down", False)
    cleanups[-1]()  # ⏹, its end, or a start refused
    assert watch_state.load(conftest.home()) is None


def test_the_messages_count_prompt_offers_to_keep_only_a_count_there_is():
    from bot.routers import chat_broadcasts

    for count, keep in ((0, False), (5, True)):
        said = []
        settings = ns(messages_count=count)
        asyncio.run(chat_broadcasts._ask_count(lambda text, **kw: said.append((text, kw["reply_markup"]))  # noqa: B023 - run in this iteration
                                               or asyncio.sleep(0), State(), settings))
        (text, markup), = said
        assert ("оставьте текущее" in text) == keep
        assert any(label.startswith("✅ Оставить") for label in button_texts(markup)) == keep


def test_the_mention_buttons_name_as_many_as_are_mentioned():
    from bot.routers.chat_broadcasts import MMODE_OPTIONS
    from functions.broadcast import MENTION_ADMINS, MENTION_USERS

    assert [label for label, _ in MMODE_OPTIONS] == [f"👮 {MENTION_ADMINS} случайных админа",
                                                     f"👤 {MENTION_USERS} случайных участников"]
