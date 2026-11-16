"""The bot's side of the outreach analytics: the mailing's 🧪 step, 🧪 Гипотезы, ✍️ Ответить."""
import asyncio
import datetime
import json
from types import SimpleNamespace as ns

import pytest

from bot.callbacks import ChoiceCB, HypothesisCB, PayCB, ReplyCB, ResultsCB
from bot.routers import hypotheses, mailing, replies, results
from bot.states import Hypotheses, ManualReply, Payment, PmMailing
from modules import outreach

from fakes import Callback, Message, State


def _labels(markup):
    return [b.text for row in markup.inline_keyboard for b in row]


# --- the mailing's 🧪 step ---

def test_the_step_offers_the_open_hypotheses_and_none(tmp_path):
    home = str(tmp_path)
    outreach.add_hypothesis(home, "старая")
    outreach.close_hypothesis(home, 1, "no")
    outreach.add_hypothesis(home, "открытая")
    callback, state = Callback(), State({"path": "x"})
    asyncio.run(mailing.mail_all(callback, state, ns(storage=ns(home=home))))
    (_, markup), = callback.message.shown
    assert _labels(markup) == ["#2 открытая", "Без гипотезы", "✖️ Отмена"]

    asyncio.run(mailing.mail_hypothesis(callback, ChoiceCB(scope="mail_hyp", value="2"), state))
    # a base's run: 🗓 Каждый день asked first
    assert state.data["hypothesis"] == 2 and state.state == PmMailing.daily
    assert _labels(callback.message.shown[-1][1]) == [mailing.DAILY_YES, mailing.DAILY_NO, "✖️ Отмена"]


def test_a_list_s_run_goes_from_the_hypothesis_to_its_message():
    callback, state = Callback(), State({"recipients": ["@a"]})
    asyncio.run(mailing.mail_hypothesis(callback, ChoiceCB(scope="mail_hyp", value="none"), state))
    assert state.data["hypothesis"] is None and state.state == PmMailing.message


def test_every_day_needs_a_number_of_people_or_a_daily_cap():
    state = State({"path": "x", "limit": None}, PmMailing.daily)
    refused = Callback()
    asyncio.run(mailing.mail_daily(refused, ChoiceCB(scope="mail_daily", value="yes"), state,
                                   ns(per_account_daily=0)))
    assert refused.alert == mailing.DAILY_NO_CAP and state.state == PmMailing.daily  # the step stays

    asyncio.run(mailing.mail_daily(Callback(), ChoiceCB(scope="mail_daily", value="yes"), state,
                                   ns(per_account_daily=30)))
    assert state.data["daily"] is True and state.state == PmMailing.message
    state = State({"path": "x", "limit": None}, PmMailing.daily)
    asyncio.run(mailing.mail_daily(Callback(), ChoiceCB(scope="mail_daily", value="no"), state,
                                   ns(per_account_daily=0)))
    assert state.data["daily"] is False and state.state == PmMailing.message


def test_a_hypotheses_file_broken_by_hand_leaves_the_mailing_under_none(tmp_path):
    """outreach.json edited by hand into bad JSON: the mailing goes on, under no hypothesis (the file never
    rewritten: its hypotheses would be lost), and 🧪 Гипотезы says what can't be read."""
    (tmp_path / outreach.STATE_NAME).write_text("{broken")
    callback, state = Callback(), State({"path": "x"})
    asyncio.run(mailing.mail_all(callback, state, ns(storage=ns(home=str(tmp_path)))))
    (text, markup), = callback.message.shown
    assert _labels(markup) == ["Без гипотезы", "✖️ Отмена"] and outreach.STATE_NAME in text

    screen = Callback()
    asyncio.run(hypotheses.hypotheses_screen(screen.message, State(), True, ns(storage=ns(home=str(tmp_path))),
                                             ns(project_id=3)))
    (text, markup), = screen.message.shown
    assert f"{outreach.STATE_NAME} не читается" in text and "⬅️ Назад" in _labels(markup)
    assert (tmp_path / outreach.STATE_NAME).read_text() == "{broken"


def test_a_typed_hypothesis_is_made_only_when_the_run_starts(tmp_path):
    home, state = str(tmp_path), State({"path": mailing.project_base.WHOLE})
    asyncio.run(mailing.mail_new_hypothesis(Message("Вопрос в начале"), state))
    assert state.state == PmMailing.daily and outreach.load(home)["hypotheses"] == []

    content = ns(text="Привет", media=[1, 2], entities=[])
    run = mailing.start_run(ns(storage=ns(home=home)), state.data, content, 40)
    saved = outreach.load(home)
    assert saved["hypotheses"][0]["text"] == "Вопрос в начале"
    assert saved["runs"] == [{"id": run, "hypothesis": 1, "started": saved["runs"][0]["started"],
                              "segment": "📚 Вся база", "text": "Привет", "media": 2, "planned": 40}]


@pytest.mark.parametrize("gone", [
    pytest.param(lambda home: outreach.delete_hypothesis(home, 1), id="deleted"),
    pytest.param(lambda home: outreach.close_hypothesis(home, 1, "no"), id="closed"),
])
def test_a_hypothesis_gone_after_it_was_picked_leaves_the_run_under_none(tmp_path, gone):
    home = str(tmp_path)
    outreach.add_hypothesis(home, "уйдёт")
    gone(home)
    mailing.start_run(ns(storage=ns(home=home)), {"hypothesis": 1, "recipients": ["@a"]},
                       ns(text="hi", media=[], entities=[]), 1)
    run, = outreach.load(home)["runs"]
    assert run["hypothesis"] is None


def test_a_run_s_segment_names_its_list_or_file():
    assert mailing._segment({"recipients": ["@a", "@b"]}) == "список (2)"
    assert mailing._segment({"path": "assets/databases/G_participants.parquet"}) == "G_participants.parquet"


# --- 🧪 Гипотезы ---

def test_a_hypothesis_is_closed_with_its_verdict_and_insight(tmp_path):
    home = str(tmp_path)
    outreach.add_hypothesis(home, "Короткий оффер")
    pool, workspace = ns(storage=ns(home=home, usernames={})), ns(project_id=3)

    callback, state = Callback(), State()
    asyncio.run(hypotheses.close_ask(callback, HypothesisCB(action="close", id=1, project=3), state, pool, workspace))
    (_, markup), = callback.message.shown
    assert _labels(markup) == [*outreach.VERDICTS.values(), "✖️ Отмена"]

    asyncio.run(hypotheses.close_ask(callback, HypothesisCB(action="close", id=1, value="yes", project=3), state,
                                     pool, workspace))
    assert state.state == Hypotheses.insight
    assert _labels(callback.message.shown[-1][1]) == ["⏭ Без вывода", "✖️ Отмена"]  # ⏭, as every step's skip

    message = Message("работает, масштабируем")
    asyncio.run(hypotheses.close_with_insight(message, state, pool, workspace))
    closed, = outreach.load(home)["hypotheses"]
    assert (closed["verdict"], closed["insight"]) == ("yes", "работает, масштабируем")
    assert message.shown[0][0].startswith("🏁 Гипотеза #1 закрыта.") and state.state is None

    stale = Callback()  # its 🏁 again, from an older screen
    asyncio.run(hypotheses.close_ask(stale, HypothesisCB(action="close", id=1, project=3), State(), pool, workspace))
    assert stale.alerts == [hypotheses.CLOSED]


def test_the_screen_opens_each_hypothesis_s_card(tmp_path):
    home = str(tmp_path)
    for text in ("A", "B"):
        outreach.add_hypothesis(home, text)
    text, markup = hypotheses._view(home, 3)
    assert _labels(markup) == ["#2", "#1", "🔄 Обновить", "⬅️ Назад"]  # the economy's buttons: 📈 Итоги'

    callback, workspace = Callback(), ns(project_id=3)
    pool = ns(storage=ns(home=home))
    asyncio.run(hypotheses.card(callback, HypothesisCB(action="card", id=1, project=3), State(), pool, workspace))
    (text, markup), = callback.message.shown
    assert "Гипотеза #1" in text and "отправок пока нет" in text
    # opened in the screen's place: ⬅️ Назад, as a menu opened in place goes back (a report's ⬅️ names the screen)
    assert _labels(markup) == ["🏁 Закрыть с итогом", "✏️ Изменить текст", "🗑 Удалить", "⬅️ Назад"]

    outreach.add_run(home, 1, "s", "t", 0, 1)  # a mailing under it: no 🗑
    callback = Callback()
    asyncio.run(hypotheses.card(callback, HypothesisCB(action="card", id=1, project=3), State(), pool, workspace))
    assert "🗑 Удалить" not in _labels(callback.message.shown[0][1])


def test_a_hypothesis_s_text_is_edited(tmp_path):
    home = str(tmp_path)
    outreach.add_hypothesis(home, "опечтка")
    pool, workspace, state = ns(storage=ns(home=home)), ns(project_id=3), State()
    asyncio.run(hypotheses.edit_ask(Callback(), HypothesisCB(action="edit", id=1, project=3), state, pool))
    assert state.state == Hypotheses.text
    message = Message("без опечатки")
    asyncio.run(hypotheses.edit_apply(message, state, pool, workspace))
    assert outreach.find_hypothesis(home, 1)["text"] == "без опечатки" and state.state is None
    assert message.shown[0][0].startswith("✅ Текст гипотезы изменён.")


def test_a_hypothesis_is_deleted_once_asked_unless_a_mailing_ran_under_it(tmp_path):
    home = str(tmp_path)
    outreach.add_hypothesis(home, "лишняя")
    outreach.add_hypothesis(home, "с рассылкой")
    outreach.add_run(home, 2, "s", "t", 0, 1)
    pool, workspace = ns(storage=ns(home=home)), ns(project_id=3)

    asked = Callback()
    asyncio.run(hypotheses.delete(asked, HypothesisCB(action="delete", id=1, project=3), pool, workspace))
    # on one row, as every confirmation
    assert [[b.text for b in row] for row in asked.message.shown[0][1].inline_keyboard] == \
        [["🗑 Да, удалить", "✖️ Отмена"]]
    assert outreach.find_hypothesis(home, 1) is not None

    late = Callback()  # its «Да» an hour later: nothing deleted
    late.message.date -= datetime.timedelta(hours=1)
    asyncio.run(hypotheses.delete(late, HypothesisCB(action="delete", id=1, value="yes", project=3), pool, workspace))
    assert late.alerts == ["Подтверждение устарело — откройте гипотезу заново."]
    assert outreach.find_hypothesis(home, 1) is not None

    done = Callback()
    asyncio.run(hypotheses.delete(done, HypothesisCB(action="delete", id=1, value="yes", project=3), pool, workspace))
    assert outreach.find_hypothesis(home, 1) is None and done.message.shown[0][0].startswith("🗑 Гипотеза #1 удалена.")

    refused = Callback()
    asyncio.run(hypotheses.delete(refused, HypothesisCB(action="delete", id=2, value="yes", project=3), pool,
                                  workspace))
    assert refused.alerts == [hypotheses.HAS_RUNS] and outreach.find_hypothesis(home, 2) is not None


def test_the_report_is_a_md_document(tmp_path):
    home = str(tmp_path)
    outreach.add_hypothesis(home, "Короткий оффер")
    callback = Callback()
    asyncio.run(results.report(callback, ns(storage=ns(home=home, usernames={})), ns(project_id=3)))
    document, = callback.message.documents
    assert document.filename.endswith(".md") and "Короткий оффер" in document.data.decode()


def test_the_report_counts_who_was_mailed_before_the_first_run(tmp_path):
    (tmp_path / "pm_mailing.json").write_text(
        '{"1": {"count": 1, "last_date": "2020-01-01 10:00:00"}, "2": {"gone": "2020-01-01 10:00:00"}}')
    assert results._earlier(str(tmp_path)) == 1
    outreach.add_run(str(tmp_path), None, "s", "t", 0, 1)
    assert results._earlier(str(tmp_path)) == 1  # the run started after it


def test_a_report_on_a_ledger_broken_by_hand_says_so(tmp_path):
    (tmp_path / "pm_mailing.json").write_text("{broken")
    callback = Callback()
    asyncio.run(results.report(callback, ns(storage=ns(home=str(tmp_path), usernames={})), ns(project_id=3)))
    assert not callback.message.documents and "pm_mailing.json" in callback.message.shown[0][0]


# --- ✍️ Ответить ---

class _Client:
    def __init__(self, path, cached=False, fail=None):
        self.path, self.cached, self.fail, self.sent = path, cached, fail, []

    async def get_input_entity(self, user):
        if not self.cached:
            raise ValueError("Could not find the input entity")
        return ns(id=user)

    async def iter_dialogs(self, limit):
        for user_id in (4, 5):
            yield ns(entity=ns(id=user_id))

    async def send_message(self, entity, text, parse_mode="md"):
        if self.fail:
            raise self.fail
        self.sent.append((entity.id, text, parse_mode))


def _reply_pool(client, scraped=False, home=None):
    return ns(workers=[client], scraped=lambda path: scraped,
              storage=ns(directory="/p/sessions", usernames={"/p/sessions/w1.jsession": "worker1"},
                         get_session_path=lambda c: c.path, home=home))


def _no_borrow(monkeypatch):
    async def borrow(pool, client, path, work, timeout):
        return await work()
    monkeypatch.setattr(replies, "borrow", borrow)


def test_an_answer_goes_from_the_worker_the_person_replied_to(monkeypatch, tmp_path):
    _no_borrow(monkeypatch)
    client = _Client("/p/sessions/w1.jsession")
    pool, callback, state = _reply_pool(client, home=str(tmp_path)), Callback(), State()
    asyncio.run(replies.reply_start(callback, ReplyCB(project=1, worker="w1.jsession", user=5), state, pool))
    assert state.state == ManualReply.text and "@worker1" in callback.message.shown[0][0]

    message = Message("Добрый день! Расскажу подробнее")
    asyncio.run(replies.reply_send(message, state, pool, ns(project_id=1)))
    assert client.sent == [(5, "Добрый день! Расскажу подробнее", None)]  # found among its chats, sent as typed
    (text, markup), = message.shown
    assert text == "✅ Отправлено от @worker1." and state.state is None
    assert _labels(markup) == ["⬅️ 📬 Автоответ"]  # the flow's last word: never a dead end
    logged, = [json.loads(line) for line in (tmp_path / outreach.DIALOGS_NAME).read_text().splitlines()]
    assert (logged["worker"], logged["user"], logged["dir"], logged["auto"]) == ("w1.jsession", 5, "out", False)
    from bot.services import autoreply
    assert list(autoreply._hot) == ["/p/sessions/w1.jsession"]  # their answer to it is checked for every minute or two


def test_a_worker_gone_scraping_or_refused_is_said(monkeypatch):
    _no_borrow(monkeypatch)
    gone = Callback()
    asyncio.run(replies.reply_start(gone, ReplyCB(project=1, worker="other.jsession", user=5), State(),
                                    _reply_pool(_Client("/p/sessions/w1.jsession"))))
    assert gone.alerts == [replies.WORKER_GONE]

    data = {"reply_worker": "w1.jsession", "reply_user": 5}
    client = _Client("/p/sessions/w1.jsession", cached=True)
    state, message = State(data), Message("ответ")
    state.state = ManualReply.text
    asyncio.run(replies.reply_send(message, state, _reply_pool(client, scraped=True), ns(project_id=1)))
    assert client.sent == [] and "занят скрапом" in message.shown[0][0] and state.state == ManualReply.text
    from bot.services import autoreply
    assert autoreply._hot == {}  # nothing sent: no live dialog

    client.fail = ValueError("USER_IS_BLOCKED")
    asyncio.run(replies.reply_send(message, state, _reply_pool(client), ns(project_id=1)))
    assert "Не отправлено от @worker1" in message.shown[1][0] and state.state == ManualReply.text

    # a job's end released the worker mid-send: Telethon cancels its pending request — said, the step stays
    client.fail = asyncio.CancelledError()
    asyncio.run(replies.reply_send(message, state, _reply_pool(client), ns(project_id=1)))
    assert "соединение прервано" in message.shown[2][0] and state.state == ManualReply.text

    message = Message("ответ")  # the worker moved out since ✍️: said, with ⬅️
    asyncio.run(replies.reply_send(message, State({"reply_worker": "other.jsession", "reply_user": 5}),
                                   _reply_pool(client), ns(project_id=1)))
    assert message.shown == [(replies.WORKER_GONE, message.shown[0][1])]
    assert _labels(message.shown[0][1]) == ["⬅️ 📬 Автоответ"]


def test_a_mailing_that_does_not_start_leaves_no_run_nor_new_hypothesis(monkeypatch, tmp_path):
    class _Manager:  # no workers: the job never runs
        active, project_id = False, 1

        async def run(self, *args, **kwargs):
            return False

    async def content(message, album):
        return ns(text="hi", media=[], entities=[], cleanup=lambda: None)

    instance = ns(settings=ns(cross_project_days=0), load_stats=lambda: None, drop_gone=lambda rows: rows)
    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (instance, ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", content)
    state = State({"recipients": ["@a"], "skip": False, "limit": None, "hypothesis_text": "новая"})
    asyncio.run(mailing.mail_run(ns(answer=Message().answer, chat=ns(id=1), bot=None), state, None,
                                 ns(storage=ns(home=str(tmp_path))), {}, _Manager(), None))
    assert outreach.load(str(tmp_path)) == {"hypotheses": [], "runs": []}


def test_a_hypothesis_deleted_while_its_insight_was_typed_is_said_gone_not_closed(tmp_path):
    home = str(tmp_path)
    pool, workspace = ns(storage=ns(home=home)), ns(project_id=3)
    state = State({"hypothesis": 1, "verdict": "yes"})
    message = Message("вывод")
    asyncio.run(hypotheses.close_with_insight(message, state, pool, workspace))  # no #1 by now
    assert message.shown[0][0].startswith(hypotheses.GONE)


def test_a_card_s_button_on_a_hypotheses_file_broken_by_hand_says_so(tmp_path, monkeypatch):
    """Through the real dispatcher: 🧪's error handler, not a tap left unanswered; the file never rewritten."""
    from aiogram import Bot, Dispatcher
    from aiogram.methods import AnswerCallbackQuery
    from aiogram.types import CallbackQuery, Chat, Message, Update, User

    (tmp_path / outreach.STATE_NAME).write_text("{broken")
    calls = []

    class Offline(Bot):
        async def __call__(self, method, request_timeout=None):
            calls.append(method)

    for module in (hypotheses, results):  # included again, in this dispatcher
        monkeypatch.setattr(module.router, "_parent_router", None)
    dp = Dispatcher(pool=ns(storage=ns(home=str(tmp_path))), workspace=ns(project_id=3), personal=None)
    dp.include_router(hypotheses.router)
    dp.include_router(results.router)  # 📈 Итоги' buttons: said by the same handler, the errors go through every router
    user = User(id=1, is_bot=False, first_name="x")
    message = Message(message_id=1, date=datetime.datetime.now(), chat=Chat(id=1, type="private"), from_user=user,
                      text="…")
    try:
        for data in (*(HypothesisCB(action=action, id=1, project=0) for action in ("card", "close", "edit", "delete")),
                     ResultsCB(action="joins")):
            calls.clear()
            action = data.pack()
            callback = CallbackQuery(id="1", from_user=user, chat_instance="1", message=message, data=action)
            asyncio.run(dp.feed_update(Offline("42:TEST"), Update(update_id=1, callback_query=callback)))
            (answer,) = calls
            assert isinstance(answer, AnswerCallbackQuery) and answer.show_alert, action
            assert f"{outreach.STATE_NAME} не читается" in answer.text, action
    finally:
        hypotheses.router._parent_router = results.router._parent_router = None
    assert (tmp_path / outreach.STATE_NAME).read_text() == "{broken"


def test_an_ab_mailing_takes_a_then_b_and_runs_both(monkeypatch, tmp_path):
    """🆎: the next message is A (kept), the one after it B; the run gets both, its outreach both texts."""
    captured, cleaned = {}, []

    class _Manager:
        active, project_id = False, 1

        async def run(self, bot, chat_id, pool, instance, bot_function, job, header, cleanup=None, **kw):
            captured["header"] = header
            await job(instance, lambda text: asyncio.sleep(0))
            cleanup()
            return True

    async def run(recipients, content, reporter, run_id=None, content_b=None):
        captured.update(a=content.text, b=content_b.text, run=run_id)

    texts = iter(["Привет!", "Как дела с каналом?"])

    async def content(message, album):
        text = next(texts)
        return ns(text=text, media=[], entities=[], cleanup=lambda: cleaned.append(text))

    instance = ns(settings=ns(cross_project_days=0), load_stats=lambda: None, drop_gone=lambda rows: rows, run=run)
    monkeypatch.setattr(mailing, "resolve", lambda functions, key: (instance, ns(risk="risky")))
    monkeypatch.setattr(mailing, "build_content", content)
    state = State({"recipients": ["@a", "@b"], "skip": False, "limit": None, "hypothesis_text": "вопрос лучше"},
                  PmMailing.message)
    callback, pool = Callback(), ns(storage=ns(home=str(tmp_path)))
    asyncio.run(mailing.mail_ab(callback, state, pool))
    assert state.data["ab"] == "A" and callback.message.shown[0][0] == mailing.AB_A_ASK
    assert _labels(callback.message.shown[0][1]) == ["✖️ Отмена"]  # no winner yet: no 🏆

    first = Message("A", message_id=7)
    asyncio.run(mailing.mail_run(first, state, None, pool, {}, _Manager(), None))
    assert state.data["ab"] == "B" and first.shown[0][0] == mailing.AB_B_ASK and "a" not in captured
    asyncio.run(mailing.mail_run(Message("B"), state, None, pool, {}, _Manager(), None))

    assert (captured["a"], captured["b"]) == ("Привет!", "Как дела с каналом?") and "🆎" in captured["header"]
    run, = outreach.load(str(tmp_path))["runs"]
    assert [v["text"] for v in run["variants"]] == ["Привет!", "Как дела с каналом?"]
    assert run["variants"][0]["source"] == {"chat": 1, "ids": [7]}  # the winner's to forward again
    assert sorted(cleaned) == sorted(["Привет!", "Как дела с каналом?"]) and mailing._pending_a == {}


def test_a_payment_is_marked_with_its_amount_or_none_and_0_takes_it_off(tmp_path):
    pool, workspace = ns(storage=ns(home=str(tmp_path))), ns(project_id=1)
    callback, state = Callback(), State()
    asyncio.run(replies.pay_start(callback, PayCB(project=1, worker="w1.jsession", user=5), state))
    assert state.state == Payment.amount and _labels(callback.message.shown[0][1]) == ["⏭ Без суммы", "✖️ Отмена"]

    wrong = Message("много")
    asyncio.run(replies.pay_amount(wrong, state, pool, workspace))
    assert "Нужно число" in wrong.shown[0][0] and state.state == Payment.amount  # the step stays

    paid = Message("1 500,50")
    asyncio.run(replies.pay_amount(paid, state, pool, workspace))
    assert paid.shown[0][0].startswith("💰 Оплата отмечена: 1500.5") and state.state is None
    assert _labels(paid.shown[0][1]) == [f"⬅️ {results.RESULTS}"]

    state = State({"pay_worker": "w1.jsession", "pay_user": 5}, Payment.amount)
    asyncio.run(replies.pay_without_amount(Callback(), state, pool, workspace))
    off = Message("0")
    state = State({"pay_worker": "w1.jsession", "pay_user": 5}, Payment.amount)
    asyncio.run(replies.pay_amount(off, state, pool, workspace))
    assert off.shown[0][0] == "💰 Отметка оплаты снята."
    marks = [json.loads(line) for line in (tmp_path / outreach.PAYMENTS_NAME).read_text().splitlines()]
    assert [(m["worker"], m["user"], m["amount"]) for m in marks] == [("w1.jsession", 5, 1500.5),
                                                                      ("w1.jsession", 5, None),
                                                                      ("w1.jsession", 5, 0)]


def test_a_mark_by_hand_is_not_written_over_a_payment_synced_from_toolsy(tmp_path):
    pool, workspace = ns(storage=ns(home=str(tmp_path))), ns(project_id=1)
    outreach.log_payment(str(tmp_path), "w1.jsession", 5, 1500, toolsy=True)
    paid = Message("900")
    asyncio.run(replies.pay_amount(paid, State({"pay_worker": "w1.jsession", "pay_user": 5}, Payment.amount), pool,
                                   workspace))
    assert paid.shown[0][0] == ("⚠️ Отметка не записана: по этому человеку есть оплата из Toolsy — 1500, "
                                "считается она.")
    assert len((tmp_path / outreach.PAYMENTS_NAME).read_text().splitlines()) == 1

def test_a_payment_of_someone_who_never_answered_is_marked_from_the_screen(tmp_path):
    """💰 Отметить оплату: the person typed, found among the sends, then the amount as 💰 Оплатил's."""
    home = str(tmp_path)
    outreach.log_send(home, 1, "w2.jsession", 5, "Ann")
    pool, state, callback = ns(storage=ns(home=home)), State(), Callback()
    asyncio.run(results.pay_ask(callback, state))
    assert state.state == Payment.who

    stranger = Message("@bob")
    asyncio.run(results.pay_who(stranger, state, pool))
    assert "нет «@bob»" in stranger.shown[0][0] and state.state == Payment.who  # the step stays

    ann = Message("@ann")
    asyncio.run(results.pay_who(ann, state, pool))
    assert state.state == Payment.amount and state.data == {"pay_worker": "w2.jsession", "pay_user": 5}
    assert "@ann" in ann.shown[0][0] and _labels(ann.shown[0][1]) == ["⏭ Без суммы", "✖️ Отмена"]


def test_the_joins_button_asks_the_main_account_or_says_why_not(tmp_path, monkeypatch):
    home = str(tmp_path)
    pool = ns(storage=ns(home=home), busy=lambda path: False, scraped=lambda path: False)
    no_links = Callback()
    asyncio.run(results.joins_update(no_links, pool, None, ns(project_id=3)))
    assert "нет пригласительных ссылок" in no_links.alerts[0]

    outreach.add_run(home, None, "s", "t.me/+abc", 0, 1, links=["https://t.me/+abc"])
    no_account = Callback()
    asyncio.run(results.joins_update(no_account, pool, None, ns(project_id=3)))
    assert "Нет основного аккаунта" in no_account.alerts[0]

    personal = ns(sessions=["main"], get_session_path=lambda c: "/p/personal_sessions/main.jsession", usernames={},
                  jsessions_paths={})
    asked = []

    async def borrow(pool, client, path, work, timeout):
        return await work()

    async def gather(client, home_, links):
        asked.append((client, links))
        return ["https://t.me/+abc: вступили 2, новых 2"]

    monkeypatch.setattr(results, "borrow", borrow)
    monkeypatch.setattr(results.joins, "gather", gather)
    callback = Callback()
    asyncio.run(results.joins_update(callback, pool, personal, ns(project_id=3)))
    assert asked == [("main", ["https://t.me/+abc"])]
    assert callback.message.shown[0][0].startswith("🔗 Вступления:\nhttps://t.me/+abc: вступили 2, новых 2")


def test_the_winner_is_offered_as_a_and_forwarded_into_the_chat(tmp_path, monkeypatch):
    from aiogram.exceptions import TelegramBadRequest

    home = str(tmp_path)
    monkeypatch.setattr(mailing, "_winner", lambda home_: ("B", {"chat": 1, "ids": [11, 12]}, "Как дела с каналом?"))
    state, pool = State({"recipients": ["@a"]}, PmMailing.message), ns(storage=ns(home=home))
    callback = Callback()
    asyncio.run(mailing.mail_ab(callback, state, pool))
    assert _labels(callback.message.shown[0][1]) == ["🏆 A = победитель: «Как дела с каналом?»", "✖️ Отмена"]

    forwarded, taken = [], []

    async def forward_message(chat_id, from_chat_id, message_id):
        forwarded.append(message_id)
        return Message(message_id=100 + message_id)

    async def content(message, album):
        taken.append([m.message_id for m in album])
        return ns(text="Как дела с каналом?", media=[1, 2], entities=[], cleanup=lambda: None)

    from bot.routers import _common

    monkeypatch.setattr(_common, "build_content", content)  # refetch's
    callback.bot.forward_message = forward_message
    asyncio.run(mailing.mail_winner(callback, state, pool))
    assert forwarded == [11, 12] and taken == [[111, 112]]  # the album, forwarded and taken whole
    assert state.data["ab"] == "B" and state.data["a_source"] == {"chat": 1, "ids": [111, 112]}
    mailing._drop_a(1)

    async def gone(chat_id, from_chat_id, message_id):
        raise TelegramBadRequest(method=None, message="message to forward not found")

    state, callback = State({"ab": "A"}, PmMailing.message), Callback()
    callback.bot.forward_message = gone
    asyncio.run(mailing.mail_winner(callback, state, pool))
    assert callback.alerts == [mailing.WINNER_GONE] and state.data["ab"] == "A"

    from aiogram.exceptions import TelegramNetworkError

    async def hiccup(chat_id, from_chat_id, message_id):  # the message is there: Telegram didn't answer
        raise TelegramNetworkError(method=None, message="Connection reset")

    callback = Callback()
    callback.bot.forward_message = hiccup
    asyncio.run(mailing.mail_winner(callback, state, pool))
    assert callback.alerts == [mailing.WINNER_RETRY] and state.data["ab"] == "A"


def test_a_run_keeps_the_invite_links_of_its_text_and_under_its_words(tmp_path):
    home = str(tmp_path)
    content = ns(text="Вступайте t.me/+abc", media=[], entities=[ns(url="https://t.me/+hidden"), ns()])
    mailing.start_run(ns(storage=ns(home=home)), {"recipients": ["@a"]}, content, 1)
    run, = outreach.load(home)["runs"]
    assert run["links"] == ["https://t.me/+abc", "https://t.me/+hidden"]


def test_a_card_shows_the_latest_ab_tests_only(tmp_path):
    home = str(tmp_path)
    number = outreach.add_hypothesis(home, "первая строка")
    for i in range(hypotheses.CARD_TESTS + 2):
        outreach.add_run(home, number, "s", "X", 0, 2, [{"text": "X", "media": 0}, {"text": f"Y{i}", "media": 0}])
        outreach.log_send(home, i + 1, "w1.jsession", 2 * i, None, "A")
        outreach.log_send(home, i + 1, "w1.jsession", 2 * i + 1, None, "B")
    text, _ = hypotheses._card_view(home, number, 3)
    assert "…и ещё тестов раньше: 2" in text and "Тест 3:" in text and "Тест 5:" in text and "Тест 2:" not in text


def test_a_card_with_a_long_text_and_insight_still_fits_a_message(tmp_path):
    from bot.routers._common import MAX_MESSAGE

    home = str(tmp_path)
    number = outreach.add_hypothesis(home, "гипотеза " * 500)
    for i in range(hypotheses.CARD_TESTS):
        outreach.add_run(home, number, "s", "X", 0, 2, [{"text": "X", "media": 0}, {"text": f"Y{i}", "media": 0}])
        outreach.log_send(home, i + 1, "w1.jsession", 2 * i, None, "A")
        outreach.log_send(home, i + 1, "w1.jsession", 2 * i + 1, None, "B")
    outreach.close_hypothesis(home, number, "yes", "вывод " * 700)
    text, _ = hypotheses._card_view(home, number, 3)
    assert len(text) <= MAX_MESSAGE - hypotheses.NOTE_ROOM
    assert "целиком — в 📄 Отчёте" in text and "Вывод:" in text and "Тест 3:" in text


def test_the_refusal_button_marks_the_answer_and_turns_into_the_other(tmp_path):
    from aiogram.types import InlineKeyboardMarkup

    from bot.callbacks import RefuseCB
    from bot.routers import replies
    from bot.services import autoreply

    home = str(tmp_path)
    callback = Callback()
    callback.message.markups = []
    callback.message.reply_markup = InlineKeyboardMarkup(inline_keyboard=[
        [autoreply.stop_button(2, 5, True), autoreply.refuse_button(2, "w1.jsession", 5, True)]])
    asyncio.run(replies.refuse_toggle(callback, RefuseCB(project=2, worker="w1.jsession", user=5, on=True),
                                      ns(storage=ns(home=home))))
    assert outreach.refused_pairs(home) == {("w1.jsession", 5)}
    assert _labels(callback.message.markups[-1]) == [autoreply.STOP, autoreply.UNREFUSE]  # 🚫 left as it was

    callback.message.reply_markup = callback.message.markups[-1]
    asyncio.run(replies.refuse_toggle(callback, RefuseCB(project=2, worker="w1.jsession", user=5, on=False),
                                      ns(storage=ns(home=home))))
    assert outreach.refused_pairs(home) == set() and _labels(callback.message.markups[-1])[-1] == autoreply.REFUSE


def test_an_expense_is_typed_and_the_screen_shows_what_a_client_costs(tmp_path):
    from bot.states import Costs
    from modules import costs

    home = str(tmp_path)
    pool, workspace = ns(storage=ns(home=home)), ns(project_id=3)
    screen = Callback()
    asyncio.run(results.results_screen(screen.message, State(), True, pool, workspace))
    (text, markup), = screen.message.shown
    assert "Расходы не внесены" in text and results.COSTS in _labels(markup)
    assert "Отправок пока нет" in text and _labels(markup)[-3:] == ["🧪 Гипотезы ›", "🔄 Обновить", "⬅️ Назад"]

    callback, state = Callback(), State()
    asyncio.run(results.cost_ask(callback, state))
    assert state.state == Costs.entry

    wrong = Message("аккаунты")
    asyncio.run(results.cost_add(wrong, state, pool, workspace))
    assert "Нужна сумма" in wrong.shown[0][0] and state.state == Costs.entry

    message = Message("3000 20 аккаунтов")
    asyncio.run(results.cost_add(message, state, pool, workspace))
    assert costs.total(costs.load(home)) == 3000 and state.state is None
    assert message.shown[0][0].startswith("💸 Записано: 3000 — 20 аккаунтов.")
    assert "💸 потрачено 3000" in message.shown[0][0]

    run = outreach.add_run(home, None, "s", "t", 0, 1)  # every hypothesis's sends in one line, over the economy
    outreach.log_send(home, run, "w1.jsession", 5, "ann")
    again = Callback()
    asyncio.run(results.results_screen(again.message, State(), True, pool, workspace))
    text = again.message.shown[0][0]
    assert "Все рассылки: отправлено 1 ·" in text and text.index("Все рассылки") < text.index("💸 потрачено 3000")
