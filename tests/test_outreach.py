"""Outreach analytics (modules/outreach.py): hypotheses, runs, sends and replies joined, the .md report."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from modules import outreach

NOW = datetime(2026, 11, 9, 12, 0, 0)


def _at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime(outreach.TIME_FORMAT)


def _write(path, entries):
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")


def _send(run, user, hours_ago, worker="w1.jsession", username=None):
    return {"run": run, "worker": worker, "user": user, "username": username, "at": _at(hours_ago)}


def _reply(user, hours_ago, text="да", worker="w1.jsession"):
    return {"worker": worker, "user": user, "at": _at(hours_ago), "text": text}


def _project(tmp_path, sends, replies):
    home = str(tmp_path)
    first = outreach.add_hypothesis(home, "Короткий оффер")
    outreach.add_run(home, first, "📚 Вся база", "Привет!", 0, 10)
    outreach.add_run(home, None, "список (3)", "Без гипотезы", 1, 3)
    _write(tmp_path / outreach.SENDS_NAME, sends)
    _write(tmp_path / outreach.DIALOGS_NAME, replies)
    return home


def test_hypotheses_and_runs_are_numbered_and_closed(tmp_path):
    home = str(tmp_path)
    assert outreach.add_hypothesis(home, "A") == 1 and outreach.add_hypothesis(home, "B") == 2
    assert outreach.close_hypothesis(home, 1, "yes", "работает")
    assert not outreach.close_hypothesis(home, 1, "no")  # closed already
    assert [h["text"] for h in outreach.open_hypotheses(home)] == ["B"]
    assert outreach.add_run(home, 2, "s", "t", 0, 5) == 1 and outreach.add_run(home, None, "s", "t", 0, 5) == 2


def test_a_reply_counts_within_the_window_for_the_last_send_before_it_once(tmp_path):
    home = _project(tmp_path, [
        _send(1, 5, 200), _send(1, 6, 200), _send(1, 7, 200), _send(1, 8, 200),
        _send(2, 9, 100),
    ], [
        _reply(5, 190),                  # 10 h after: counts
        _reply(5, 180),                  # the same person again: once
        _reply(6, 100),                  # 100 h after: an answer, but past the window
        _reply(7, 199, worker="other"),  # another worker's chat: not this send's
        _reply(9, 99),                   # the run under no hypothesis
        _reply(42, 1),                   # someone never mailed: no one's
    ])
    stats = outreach.stats(home, NOW)
    assert (stats[1]["sent"], stats[1]["replied"], stats[1]["replied_all"]) == (4, 1, 2)
    assert stats[1]["rate"] == 25.0 and stats[1]["median"] == timedelta(hours=55)
    assert (stats[None]["sent"], stats[None]["replied"]) == (1, 1)
    assert not stats[1]["fresh"]


def test_a_reply_before_any_send_to_that_person_is_not_counted(tmp_path):
    home = _project(tmp_path, [_send(1, 5, 10)], [_reply(5, 20)])
    assert outreach.stats(home, NOW)[1]["replied_all"] == 0


def test_the_rate_counts_only_the_sends_whose_window_is_over(tmp_path):
    # 2 old sends (one answered), 2 of an hour ago (unanswered yet): 1 of 2, not 1 of 4
    home = _project(tmp_path, [_send(1, 5, 100), _send(1, 6, 100), _send(1, 7, 1), _send(1, 8, 1)],
                    [_reply(5, 99)])
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["sent"], numbers["counted"], numbers["replied"], numbers["rate"]) == (4, 2, 1, 50.0)
    assert outreach.flags(numbers) == "мало данных, 2 отправок моложе 72 ч ещё не в доле"


def test_while_no_send_is_old_enough_the_rate_is_of_all_and_provisional(tmp_path):
    home = _project(tmp_path, [_send(1, 5, 2), _send(1, 6, 1)], [_reply(5, 1)])
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["counted"], numbers["replied"]) == (2, 1)
    assert outreach.flags(numbers) == "мало данных, ответы ещё приходят — доля предварительная"


def test_the_interval_narrows_with_more_sends():
    low, high = outreach.interval(5, 100)
    assert 2.1 < low < 2.2 and 11.1 < high < 11.4  # Wilson's for 5%
    wide, narrow = outreach.interval(5, 100), outreach.interval(50, 1000)
    assert narrow[1] - narrow[0] < wide[1] - wide[0]
    assert outreach.interval(0, 0) == (0.0, 0.0) and outreach.interval(0, 10)[0] == 0.0


def test_the_report_has_each_source_s_numbers_and_none_for_sends_without_one(tmp_path):
    sends = [{**_send(1, 5, 100), "source": "@cats"}, {**_send(1, 6, 100), "source": "@cats"},
             {**_send(1, 7, 100), "source": "@dogs"}, _send(1, 8, 100)]
    home = _project(tmp_path, sends, [_reply(5, 98)])
    report = outreach.report_md(home, "Green", now=NOW)
    assert "## Источники (каналы, все гипотезы)" in report
    assert "| @cats | 2 | 1 из 2 | 50.0 | 9.5–90.5 | 0 | — |" in report and "| @dogs | 1 | 0 из 1 |" in report

    home = _project(tmp_path / "old", [_send(1, 5, 100)], [])
    assert "Источники" not in outreach.report_md(home, "Green", now=NOW)  # none known: no table


def test_a_send_keeps_its_source(tmp_path):
    outreach.log_send(str(tmp_path), 1, "w1.jsession", 5, "ann", source="@cats")
    outreach.log_send(str(tmp_path), 1, "w1.jsession", 6, None)
    first, second = [json.loads(line) for line in (tmp_path / outreach.SENDS_NAME).read_text().splitlines()]
    assert first["source"] == "@cats" and "source" not in second


def _sourced(tmp_path, counts: dict, fresh=()):
    """A project whose sends of each source (`counts`: source -> (sends, leads)) are 100 h old; `fresh`: sources of
    sends too young to count."""
    sends, replies, user = [], [], 0
    for source, (sent, leads) in counts.items():
        for i in range(sent):
            user += 1
            sends.append({**_send(1, user, 100), "source": source})
            if i < leads:
                replies.append(_reply(user, 99))
    for source in fresh:
        user += 1
        sends.append({**_send(1, user, 1), "source": source})
        replies.append(_reply(user, 0.5))
    return _project(tmp_path, sends, replies)


def test_a_source_s_rate_is_pulled_to_the_project_s_by_its_few_sends(tmp_path):
    home = _sourced(tmp_path, {"@cats": (100, 20), "@dogs": (100, 0), "@tiny": (3, 1)}, fresh=["@new"])
    scores, p0, by = outreach.source_scores(home, NOW)
    assert p0 == pytest.approx(21 / 203) and by == outreach.LEADS
    assert scores["@cats"] == (pytest.approx((20 + 50 * p0) / 150), 100) and scores["@cats"][0] < 0.2
    assert scores["@tiny"][0] < scores["@cats"][0]  # 1 of 3 is no proof
    assert "@new" not in scores  # its sends' window is not over yet
    assert outreach.source_scores(str(tmp_path / "empty"), NOW) == ({}, 0.0, outreach.LEADS)


def test_the_people_of_the_better_sources_go_first_each_source_in_its_own_order(tmp_path):
    scores, p0, _ = outreach.source_scores(_sourced(tmp_path, {"@cats": (100, 20), "@dogs": (100, 0)}), NOW)
    people = [{"user_id": 1, "group": "@dogs"}, {"user_id": 2, "group": "@new"}, "@listed",
              {"user_id": 3, "group": "@cats"}, {"user_id": 4, "group": "@dogs"}, {"user_id": 5, "group": "@cats"}]
    ranked = outreach.rank(people, scores, p0)
    assert [p if isinstance(p, str) else p["user_id"] for p in ranked] == [3, 5, 2, "@listed", 1, 4]


def test_the_best_sources_need_enough_sends_to_be_shown(tmp_path):
    scores, _, _ = outreach.source_scores(_sourced(tmp_path, {"@cats": (100, 20), "@dogs": (40, 0), "@tiny": (3, 3)}),
                                          NOW)
    assert [source for source, *_ in outreach.top_sources(scores)] == ["@cats", "@dogs"]
    assert outreach.sources_line(scores).startswith("@cats — ")
    assert outreach.sources_line({"@tiny": (0.9, 3)}) is None


def test_once_enough_sends_are_paid_for_the_sources_go_by_the_revenue_per_send(tmp_path):
    # @cats answer more, @dogs pay more: by the answers until MIN_PAYERS sends are paid for, then by the money
    home = _sourced(tmp_path, {"@cats": (100, 30), "@dogs": (100, 5)})
    dogs = [100 + i + 1 for i in range(outreach.MIN_PAYERS)]  # @dogs' people are users 101..200
    for user in dogs[:-1]:
        outreach.log_payment(home, "w1.jsession", user, 1000, at=NOW - timedelta(hours=50))
    scores, _, by = outreach.source_scores(home, NOW)
    assert by == outreach.LEADS and scores["@cats"][0] > scores["@dogs"][0]

    outreach.log_payment(home, "w1.jsession", dogs[-1], 1000, at=NOW - timedelta(hours=50))
    scores, p0, by = outreach.source_scores(home, NOW)
    assert by == outreach.REVENUE and p0 == pytest.approx(20 * 1000 / 200)
    assert scores["@dogs"][0] > scores["@cats"][0] and scores["@cats"][0] == pytest.approx(50 * p0 / 150)
    assert outreach.sources_line(scores, by).startswith("@dogs — 166.67 на отправку (100)")

    # the sends stats read already give the same
    numbers = outreach.stats(home, NOW)
    assert outreach.source_scores(home, NOW, [s for g in numbers.values() for s in g["sends"]]) == (scores, p0, by)


def test_a_send_never_read_in_a_week_is_counted_as_unseen(tmp_path):
    def send(user, hours_ago, msg=10):
        return {**_send(1, user, hours_ago), "msg": msg}

    # 5: 8 days, never read; 6: 8 days, read; 7: 8 days, answered; 8: 2 days, not read yet; 9: no message id
    home = _project(tmp_path, [send(5, 192), send(6, 192), send(7, 192), send(8, 48), _send(1, 9, 192)],
                    [_reply(7, 190)])
    _write(tmp_path / outreach.READS_NAME, [{"worker": "w1.jsession", "user": 6, "max_id": 10, "at": _at(150)}])
    numbers = outreach.stats(home, NOW)[1]
    assert numbers["unseen"] == 1
    assert outreach.summary(numbers).endswith(f"🙈 не прочитали за {outreach.UNSEEN_DAYS} дн. 1")
    assert "🙈" not in outreach.summary({**numbers, "unseen": 0})


def test_a_refusal_is_no_lead_and_is_counted_apart_until_its_mark_is_taken_off(tmp_path):
    home = _project(tmp_path, [_send(1, 5, 100), _send(1, 6, 100)],
                    [_reply(5, 98, text="не интересно"), _reply(6, 98, text="а сколько стоит?")])
    outreach.log_refusal(home, "w1.jsession", 5)
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["replied"], numbers["refused"], numbers["replied_all"]) == (1, 1, 2)
    assert "🙅 отказов 1" in outreach.summary(numbers)
    assert "— 🙅 отказ:" in outreach.report_md(home, "Green", now=NOW)

    outreach.log_refusal(home, "w1.jsession", 5, on=False)  # ↩️: a lead again
    assert outreach.stats(home, NOW)[1]["replied"] == 2


@pytest.mark.parametrize("text, refusal", [
    ("Спасибо, не интересно", True), ("неинтересно", True), ("Нет, спасибо", True), ("не надо", True),
    ("уже не актуально", True), ("No thanks", True), ("not interested", True),
    ("Интересно, расскажите", False), ("сколько стоит?", False), ("да", False),
    # «мне …» holds «не …»: an interested answer, never a refusal
    ("мне интересно, расскажите", False), ("Мне нужно больше информации", False), ("мне надо подумать", False),
    ("мне подходит", False), ("мне актуально", False)])
def test_a_soft_no_is_told(text, refusal):
    assert outreach.refuses(text) is refusal


@pytest.mark.parametrize("text, entry", [
    ("3000 20 аккаунтов", (3000.0, "20 аккаунтов")), ("1500,50  прокси\nна месяц", (1500.5, "прокси на месяц")),
    ("-3000 ошибка", (-3000.0, "ошибка")), ("700", (700.0, "")), ("аккаунты 3000", None), ("0 ничего", None)])
def test_an_expense_is_an_amount_then_a_note(text, entry):
    from modules import costs

    assert costs.parse(text) == entry


def test_what_a_client_costs_and_where_the_money_went(tmp_path):
    from modules import costs

    sends = [{**_send(1, 5, 100), "source": "@cats"}, {**_send(1, 6, 100), "source": "@cats"},
             {**_send(2, 7, 100), "source": "@dogs"}, {**_send(1, 8, 100), "source": "@dogs"}]
    home = _project(tmp_path, sends, [_reply(5, 98, text="да"), _reply(6, 98, text="не интересно")])
    outreach.log_refusal(home, "w1.jsession", 6)
    outreach.log_payment(home, "w1.jsession", 5, 3000, NOW - timedelta(hours=90))
    assert "Расходы не внесены" in outreach.report_md(home, "Green", now=NOW)

    costs.add(home, 1500, "20 аккаунтов")
    costs.add(home, 600, "прокси")
    costs.add(home, -100, "ошибка")  # 2000 in all
    eco, entries = outreach.project_economy(home, outreach.stats(home, NOW), NOW)
    assert len(entries) == 3
    # 4 sends, 1 lead (the refusal is none), 1 payer of 3000
    assert (eco["spent"], eco["revenue"], eco["send"], eco["lead"], eco["payer"]) == (2000, 3000, 500, 2000, 2000)
    assert eco["roi"] == 50
    assert outreach.economy_line(eco) == ("💸 потрачено 2000 · выручка 3000 · ROI +50% · отправка ≈500 · лид ≈2000 · "
                                          "платящий ≈2000")
    report = outreach.report_md(home, "Green", now=NOW)
    # hypothesis #1: 3 of the 4 sends, so ≈1500 of the spending; its payer brought 3000
    assert "| #1 Короткий оффер | 3 | 1500 | 3000 | +100% | 1500 | 1500 |" in report
    assert "| Без гипотезы | 1 | 500 | 0 | -100% | — | — |" in report
    assert "| @cats | 2 | 1000 | 3000 | +200% | 1000 | 1000 |" in report
    assert "- " + entries[0]["at"][:10] + " · 1500 · 20 аккаунтов" in report


def test_a_line_cut_by_a_crash_is_skipped(tmp_path):
    home = _project(tmp_path, [_send(1, 5, 100)], [])
    with open(tmp_path / outreach.SENDS_NAME, "a", encoding="utf-8") as fileobj:
        fileobj.write('{"run": 1, "wor')
    assert outreach.stats(home, NOW)[1]["sent"] == 1


def test_the_report_has_the_table_each_hypothesis_and_the_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(outreach, "_now", lambda: NOW.strftime(outreach.TIME_FORMAT))  # the runs' dates: NOW's
    home = _project(tmp_path, [_send(1, 5, 100, username="ann"), _send(1, 6, 100)],
                    [_reply(5, 98, text="а сколько | стоит?\nи когда")])
    outreach.close_hypothesis(home, 1, "no", "оффер слишком длинный")
    report = outreach.report_md(home, "Green", earlier=12, workers={"w1.jsession": "@worker1"}, now=NOW)
    assert report.startswith("# Аутрич: Green — отчёт на 09.11.2026 12:00")
    assert "До учёта гипотез рассылка написала 12 людям" in report
    # whom it went to and when, next to its numbers: hypotheses compare only alike
    assert ("| 1 | Короткий оффер | ❌ не подтвердилась | 📚 Вся база | 05.11 | 2 | — | 1 из 2 | 50.0 | 9.5–90.5 | 1 | "
            "— | 0 | — | мало данных |") in report
    assert "- 09.11.2026" in report and "сегмент: 📚 Вся база · отправлено 2 из 10 · 05.11" in report
    assert "## Гипотеза #1" in report and "- **Вывод:** оффер слишком длинный" in report
    assert "> Привет!" in report
    assert "## Воркеры (все гипотезы)" in report and "| @worker1 | 2 | 1 из 2 | 50.0 | 9.5–90.5 |" in report
    assert report.count("← пишет человек") == 1  # the legend once, in «Как читать»
    assert "- **@ann** — ответ через 2.0 ч:\n  - ← а сколько \\| стоит? и когда" in report  # one line, no column break
    assert "## Без гипотезы" in report and "_+ медиа: 1_" in report


def test_the_report_caps_the_answers_per_hypothesis(tmp_path):
    count = outreach.MAX_REPORT_REPLIES + 3
    home = _project(tmp_path, [_send(1, i, 100) for i in range(count)], [_reply(i, 99) for i in range(count)])
    report = outreach.report_md(home, "Green", now=NOW)
    assert f"### Диалоги ({count})" in report and "- … и ещё 3" in report


def test_an_empty_project_s_report_says_so(tmp_path):
    report = outreach.report_md(str(tmp_path), "Green", now=NOW)
    assert "## Сводка" in report and "## Гипотеза" not in report and "Без гипотезы" not in report


def test_the_dialog_after_a_reply_goes_both_ways_in_order_to_the_send_replied_to(tmp_path):
    out = {"dir": "out"}
    home = _project(tmp_path, [_send(1, 5, 100, username="ann"), _send(1, 5, 10)], [
        {**_reply(5, 95), "dir": "out", "text": "до ответа — не его"},  # the worker first: no reply
        _reply(5, 90, text="а цена?"),
        {**_reply(5, 90, text="Спасибо! Пишите @manager"), **out, "auto": True},
        {**_reply(5, 89, text="От 100$ в месяц"), **out},
        _reply(5, 5, text="дорого"),  # after the second send: still the same dialog, no second reply
    ])
    sends = outreach.stats(home, NOW)[1]["sends"]
    assert [bool(s["reply"]) for s in sends] == [True, False]
    report = outreach.report_md(home, "Green", now=NOW)
    assert ("- **@ann** — ответ через 10.0 ч:\n  - ← а цена?\n  - → 🤖 Спасибо! Пишите @manager\n"
            "  - → От 100$ в месяц\n  - ← дорого") in report


def test_a_dialog_is_capped_in_the_report(tmp_path):
    many = [_reply(5, 99 - i / 100, text=f"m{i}") for i in range(outreach.MAX_DIALOG_MESSAGES + 2)]
    home = _project(tmp_path, [_send(1, 5, 100)], many)
    assert "  - … и ещё 2 сообщений" in outreach.report_md(home, "Green", now=NOW)


def test_a_hypothesis_is_edited_and_deleted_only_while_no_mailing_ran_under_it(tmp_path):
    home = str(tmp_path)
    used, unused = outreach.add_hypothesis(home, "опечатка"), outreach.add_hypothesis(home, "лишняя")
    outreach.add_run(home, used, "s", "t", 0, 1)
    assert outreach.edit_hypothesis(home, used, "исправлено")
    assert outreach.find_hypothesis(home, used)["text"] == "исправлено"
    assert not outreach.edit_hypothesis(home, 9, "нет такой")
    assert not outreach.delete_hypothesis(home, used)  # its mailing is data: closed instead
    assert outreach.delete_hypothesis(home, unused) and outreach.find_hypothesis(home, unused) is None
    assert not outreach.delete_hypothesis(home, unused)


def test_the_workers_table_counts_every_hypothesis_s_sends(tmp_path):
    home = _project(tmp_path, [_send(1, 5, 100), _send(2, 6, 100), _send(1, 7, 100, worker="w2.jsession")],
                    [_reply(6, 99)])
    report = outreach.report_md(home, "Green", now=NOW)
    assert "| w1.jsession | 2 | 1 из 2 | 50.0 |" in report and "| w2.jsession | 1 | 0 из 1 | 0.0 |" in report
    assert "| — | Без гипотезы | — | список (3) | 05.11 | 1 | — | 1 из 1 |" in report


def test_a_deleted_hypothesis_s_number_is_never_given_again(tmp_path):
    # a card or a mailing step still showing #2 must not act on another hypothesis; a report's #2 stays one
    home = str(tmp_path)
    outreach.add_hypothesis(home, "первая")
    outreach.add_hypothesis(home, "удалят")
    outreach.delete_hypothesis(home, 2)
    assert outreach.add_hypothesis(home, "новая") == 3


def _ab_project(tmp_path, sends, replies=(), reads=(), payments=()):
    home = str(tmp_path)
    number = outreach.add_hypothesis(home, "Вопрос в первой строке")
    outreach.add_run(home, number, "📚 Вся база", "Привет!", 0, 10,
                     [{"text": "Привет!", "media": 0}, {"text": "Как дела с каналом?", "media": 1}])
    _write(tmp_path / outreach.SENDS_NAME, sends)
    _write(tmp_path / outreach.DIALOGS_NAME, list(replies))
    _write(tmp_path / outreach.READS_NAME, list(reads))
    _write(tmp_path / outreach.PAYMENTS_NAME, list(payments))
    return home


def _ab_send(user, variant, msg, hours_ago=100):
    return {**_send(1, user, hours_ago), "variant": variant, "msg": msg}


def _read(user, max_id, hours_ago, worker="w1.jsession"):
    return {"worker": worker, "user": user, "max_id": max_id, "at": _at(hours_ago)}


def _paid(user, amount, hours_ago, worker="w1.jsession"):
    return {"worker": worker, "user": user, "amount": amount, "at": _at(hours_ago)}


def test_a_read_covers_the_sends_up_to_its_message_and_an_answer_is_a_read(tmp_path):
    sends = [_ab_send(1, "A", 10), _ab_send(2, "A", 11), _ab_send(3, "B", 12), _ab_send(4, "B", 13)]
    home = _ab_project(tmp_path, sends, replies=[_reply(4, 99)],
                       reads=[_read(1, 10, 99), _read(2, 10, 99), _read(3, 12, 30)])  # 2 read an older one only
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["read"], numbers["readable"]) == (3, 4)  # 1 and 4 (its answer) in time, 3 within 72 h too
    assert numbers["ab"][0]["A"]["read"] == 1 and numbers["ab"][0]["B"]["read"] == 2


def test_the_last_payment_mark_stands_and_0_takes_it_off(tmp_path):
    sends = [_ab_send(1, "A", 10), _ab_send(2, "B", 11), _ab_send(3, "B", 12)]
    home = _ab_project(tmp_path, sends, replies=[_reply(1, 99), _reply(2, 99)],
                       payments=[_paid(1, 1000, 90), _paid(1, 1500, 80), _paid(2, 500, 90), _paid(2, 0, 80),
                                 _paid(3, None, 80)])
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["paid"], numbers["revenue"]) == (2, 1500)  # 1 at its last amount, 2 off, 3 without one
    assert "💰 оплатили 2, доход 1500 (500 на отправку)" in outreach.summary(numbers)


def test_the_two_proportion_test_and_the_sends_needed():
    assert 1040 <= outreach.needed(0.05, 0.08) <= 1070  # the article's 1000–2000 a variant
    assert outreach.needed(0.05, 0.05) is None
    assert outreach.p_value(50, 1000, 80, 1000) < 0.01
    assert outreach.p_value(5, 100, 6, 100) > 0.5
    assert outreach.p_value(0, 0, 1, 10) == 1.0


def test_compare_names_the_better_variant_or_how_many_sends_it_takes():
    def n(hits, total):
        return {"replied": hits, "counted": total}
    assert outreach.compare(n(50, 1000), n(80, 1000), "replied", "counted").startswith("B лучше A: 8.0% против 5.0%")
    line = outreach.compare(n(5, 100), n(8, 100), "replied", "counted")
    assert "не значима" in line and "нужно ~" in line and "(сейчас 100)" in line
    assert outreach.compare(n(0, 0), n(1, 10), "replied", "counted") == "данных пока нет"


def test_the_report_has_the_ab_test_and_both_texts(tmp_path):
    sends = [_ab_send(1, "A", 10), _ab_send(2, "B", 11)]
    home = _ab_project(tmp_path, sends, replies=[_reply(2, 99)])
    report = outreach.report_md(home, "Green", now=NOW)
    assert "### 🆎 Тест 1: A «Привет!» / B «Как дела с каналом?»" in report
    assert "- 💬 Ответы: A 0.0%, B 100.0%" in report
    assert "**Вариант A:**" in report and "> Как дела с каналом?" in report and "_+ медиа: 1_" in report


def test_old_runs_and_sends_have_no_ab_and_no_reads(tmp_path):
    home = _project(tmp_path, [_send(1, 5, 100)], [_reply(5, 99)])
    numbers = outreach.stats(home, NOW)[1]
    assert "ab" not in numbers and numbers["readable"] == 0 and numbers["paid"] == 0
    assert "прочитали" not in outreach.summary(numbers) and "💰" not in outreach.summary(numbers)


def _variants(a, b, links=(), source=None):
    return [{"text": a, "media": 0, "links": list(links), "source": source}, {"text": b, "media": 0,
                                                                              "links": list(links)}]


def test_two_tests_under_a_hypothesis_stay_apart_and_a_run_again_goes_on_with_its_own(tmp_path):
    home = str(tmp_path)
    number = outreach.add_hypothesis(home, "первая строка")
    outreach.add_run(home, number, "s", "X", 0, 4, _variants("X", "Y"))
    outreach.add_run(home, number, "s", "X", 0, 4, _variants("X", "Z"))
    outreach.add_run(home, number, "s", "X", 0, 4, _variants("X", "Y"))  # the first test, on
    sends = [{**_send(run, user, 100), "variant": variant} for run, user, variant in
             [(1, 1, "A"), (1, 2, "B"), (2, 3, "A"), (2, 4, "B"), (3, 5, "A"), (3, 6, "B")]]
    _write(tmp_path / outreach.SENDS_NAME, sends)
    first, second = outreach.stats(home, NOW)[number]["ab"]
    assert first["texts"] == ("X", "Y") and (first["A"]["sent"], first["B"]["sent"]) == (2, 2)
    assert second["texts"] == ("X", "Z") and (second["A"]["sent"], second["B"]["sent"]) == (1, 1)
    assert outreach.test_title(2, second) == "🆎 Тест 2: A «X» / B «Z»"


def test_a_winner_only_once_each_variant_has_its_sends(tmp_path):
    def n(hits, total):
        return {"replied": hits, "counted": total}
    early = outreach.compare(n(5, 100), n(20, 100), "replied", "counted")
    assert early.startswith("предварительно B впереди: 20.0% против 5.0%") and "(сейчас 100)" in early
    assert outreach.winner({"A": n(5, 100), "B": n(20, 100)}) is None  # p < 0.05, but 100 a variant
    assert outreach.winner({"A": n(50, 1000), "B": n(80, 1000)}) == "B"
    assert outreach.winner({"A": n(50, 1000), "B": n(55, 1000)}) is None  # enough sends, no difference


def test_the_last_winner_gives_its_message_to_forward_again(tmp_path):
    home = str(tmp_path)
    outreach.add_run(home, None, "s", "X", 0, 2000, _variants("X", "Y", source={"chat": 1, "ids": [7]}))
    sends = [{**_send(1, user, 100), "variant": "AB"[user % 2]} for user in range(2000)]
    replies = [_reply(user, 99) for user in range(0, 2000, 2) if user % 20 == 0]  # A: 10%, B: none
    _write(tmp_path / outreach.SENDS_NAME, sends)
    _write(tmp_path / outreach.DIALOGS_NAME, replies)
    assert outreach.last_winner(home) == ("A", {"chat": 1, "ids": [7]}, "X")


def test_invite_links_are_found_in_the_text_and_under_its_words():
    links = outreach.invite_links("Вступайте: t.me/+AbC_1 и https://t.me/joinchat/XyZ-2, ещё t.me/+AbC_1",
                                  ["https://t.me/+Hidden", "https://example.com", "https://t.me/channel"])
    assert links == ["https://t.me/+AbC_1", "https://t.me/+XyZ-2", "https://t.me/+Hidden"]


def test_a_join_by_the_link_counts_for_the_last_send_with_it_before(tmp_path):
    home = str(tmp_path)
    outreach.add_run(home, None, "s", "t.me/+abc", 0, 3, links=["https://t.me/+abc"])
    outreach.add_run(home, None, "s", "без ссылки", 0, 1)
    _write(tmp_path / outreach.SENDS_NAME, [_send(1, 5, 100), _send(1, 6, 100), _send(1, 7, 10), _send(2, 8, 100)])
    joined_at = datetime.now(timezone.utc) - timedelta(days=365)  # replaced below, by hours before NOW
    assert outreach.log_joins(home, "https://t.me/+abc", [(5, joined_at), (7, joined_at)]) == 2
    assert outreach.log_joins(home, "https://t.me/+abc", [(5, joined_at)]) == 0  # logged already
    entries = [json.loads(line) for line in (tmp_path / outreach.JOINS_NAME).read_text().splitlines()]
    entries[0]["at"], entries[1]["at"] = _at(50), _at(50)  # 7 was mailed 10 h ago: joined before that send
    _write(tmp_path / outreach.JOINS_NAME, entries)
    numbers = outreach.stats(home, NOW)[None]
    assert (numbers["joined"], numbers["linked"]) == (1, 3)  # 8's run had no link: not among them
    assert "🔗 вступили 1 из 3 (33.3%)" in outreach.summary(numbers)


def test_a_mailed_person_is_found_by_id_or_username(tmp_path):
    home = str(tmp_path)
    _write(tmp_path / outreach.SENDS_NAME, [_send(1, 5, 100, username="Ann"), _send(1, 5, 50, worker="w2.jsession"),
                                            _send(1, 6, 10)])
    assert outreach.find_mailed(home, "@ann") == ("w2.jsession", 5)  # the last send to them
    assert outreach.find_mailed(home, " 6 ") == ("w1.jsession", 6)
    assert outreach.find_mailed(home, "@bob") is None and outreach.find_mailed(home, "@") is None


def test_a_test_whose_variants_went_out_unequally_is_flagged():
    def n(sent):
        return {"sent": sent}
    assert outreach.imbalance({"A": n(1200), "B": n(1010)}).startswith("⚠️ Варианты ушли неравно (A 1200, B 1010)")
    assert outreach.imbalance({"A": n(1200), "B": n(1150)}) is None  # within chance
    assert outreach.imbalance({"A": n(12), "B": n(0)}) is None  # nothing of B yet: no comparison at all


def _toolsy(user, amount, hours_ago, currency="RUB"):
    """A payment as modules/toolsy.parse gives it."""
    return {"user": user, "amount": amount, "currency": currency,
            "at": (NOW - timedelta(hours=hours_ago)).astimezone(timezone.utc)}


def test_toolsy_payments_go_to_the_last_send_before_the_first_payment_summed(tmp_path):
    sends = [_ab_send(1, "A", 10), _ab_send(2, "B", 11), _ab_send(3, "B", 12, hours_ago=24 * 31 + 90),
             {**_ab_send(1, "B", 13, hours_ago=50), "worker": "w2.jsession"}]  # 1 mailed again after paying
    home = _ab_project(tmp_path, sends)
    payments = [_toolsy(1, 1000, 90), _toolsy(1, 500, 40),  # a renewal after the second send
                _toolsy(2, 700, 110),  # paid before any send: a customer already
                _toolsy(3, 300, 90),  # 31 days after the send: too long
                _toolsy(9, 100, 90)]  # never mailed
    matched, changes = outreach.sync_payments(home, payments)
    assert (matched, changes) == (1, [{"user": 1, "username": None, "amount": 1500, "was": 0, "hypothesis": 1,
                                       "variant": "A"}])
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["paid"], numbers["revenue"]) == (1, 1500)
    assert (numbers["ab"][0]["A"]["paid"], numbers["ab"][0]["B"]["paid"]) == (1, 0)  # w1's send, before the first


def _synced(home, payments):
    """(people matched, the changes as (who, amount, was))."""
    matched, changes = outreach.sync_payments(home, payments)
    return matched, [(c["user"], c["amount"], c["was"]) for c in changes]


def test_toolsy_sync_again_writes_nothing_and_a_refund_takes_the_payment_off(tmp_path):
    home = _ab_project(tmp_path, [_ab_send(1, "A", 10), _ab_send(2, "B", 11)])
    payments = [_toolsy(1, 1000, 90), _toolsy(2, 500, 90)]
    assert _synced(home, payments) == (2, [(1, 1000, 0), (2, 500, 0)])
    assert _synced(home, payments) == (2, [])
    assert _synced(home, payments[:1]) == (1, [(2, 0, 500)])  # 2's refunded: no longer "completed"
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["paid"], numbers["revenue"]) == (1, 1000)
    assert _synced(home, payments) == (2, [(2, 500, 0)])  # paid again
    assert outreach.stats(home, NOW)[1]["revenue"] == 1500


def test_a_toolsy_payment_outranks_a_mark_made_by_hand(tmp_path):
    home = _ab_project(tmp_path, [_ab_send(1, "A", 10), _ab_send(2, "B", 11)],
                       payments=[_paid(1, 5000, 20), _paid(2, 300, 20)])  # 1's by hand, after Toolsy's payment
    outreach.sync_payments(home, [_toolsy(1, 1000, 90)])
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["paid"], numbers["revenue"]) == (2, 1300)  # 1 by Toolsy's sum, 2 by hand


def test_a_toolsy_payment_stays_with_the_send_before_it_though_a_later_one_was_answered(tmp_path):
    sends = [_ab_send(1, "A", 10), _ab_send(1, "B", 11, hours_ago=50)]  # the same worker writes again after
    home = _ab_project(tmp_path, sends, replies=[_reply(1, 40)])  # ...and the answer is to that one
    outreach.sync_payments(home, [_toolsy(1, 1000, 90)])
    test = outreach.stats(home, NOW)[1]["ab"][0]
    assert (test["A"]["paid"], test["B"]["paid"]) == (1, 0)


def test_the_report_lists_each_payer_with_where_the_payment_came_from(tmp_path):
    sends = [{**_ab_send(1, "A", 10), "username": "anna"}, _ab_send(2, "B", 11), _ab_send(3, "B", 12)]
    home = _ab_project(tmp_path, sends, replies=[_reply(2, 95)], payments=[_paid(2, None, 80)])
    outreach.sync_payments(home, [_toolsy(1, 1500, 76)])
    report = outreach.report_md(home, "P")
    assert "### Оплаты (2)" in report
    assert "- **@anna** — 1500 · Toolsy, через 24.0 ч после отправки · вариант A · без ответа" in report
    assert "- **🆔 2** — сумма не указана · отмечено вручную · вариант B · ответил" in report


def test_a_toolsy_payment_outranks_a_mark_by_hand_by_another_worker_too(tmp_path):
    sends = [_ab_send(1, "A", 10), {**_ab_send(1, "B", 11, hours_ago=50), "worker": "w2.jsession"}]
    home = _ab_project(tmp_path, sends, payments=[_paid(1, 900, 20, worker="w2.jsession")])  # w2: the last send's
    outreach.sync_payments(home, [_toolsy(1, 1000, 90)])  # to w1's: the send before it
    numbers = outreach.stats(home, NOW)[1]
    assert (numbers["paid"], numbers["revenue"]) == (1, 1000)  # one person, once
    assert outreach.synced_payment(home, 1) == 1000
