"""Toolsy's payments (modules/toolsy.py): a page of its API read, every page asked, a project's Toolsy projects."""
import asyncio
from datetime import datetime, timezone

import pytest

from modules import toolsy


def _payment(tg_id, amount, at="2026-11-10T09:30:00.000Z", code="RUB", project="t1"):
    return {"id": "p", "createdAt": at, "status": "completed", "amountGross": amount, "currency": {"code": code},
            "invoice": {"visit": {"client": {"tgId": tg_id}, "project": {"id": project, "name": "Курс"}}}}


def _page(items, page=1, last=1):
    return {"data": items, "pagination": {"currentPage": page, "lastPage": last}}


def test_a_page_s_payments_by_telegram_id_and_one_without_it_left_out():
    payments, last = toolsy.parse(_page([_payment("123", 1500), _payment(None, 99),
                                         {**_payment("5", 1), "invoice": {"visit": None}}], last=3))
    assert last == 3
    assert payments == [{"user": 123, "amount": 1500.0, "currency": "RUB",
                         "at": datetime(2026, 11, 10, 9, 30, tzinfo=timezone.utc), "project": "t1"}]


def test_an_error_s_answer_is_a_value_error():
    with pytest.raises(ValueError, match="Unauthorized"):
        toolsy.parse({"statusCode": 401, "message": "Unauthorized"})


def test_every_page_is_asked_with_the_key(monkeypatch):
    asked = []

    class Response:
        def __init__(self, page):
            self.page = page

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def json(self, content_type=None):
            return _page([_payment(str(self.page), 10)], self.page, 2)

    class Session:
        def __init__(self, timeout, headers):
            asked.append(headers)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def get(self, url, params):
            assert url == "https://api.toolsy.bot/v1/payments"
            asked.append(params)
            return Response(params["page"])

    monkeypatch.setattr(toolsy.aiohttp, "ClientSession", Session)
    payments = asyncio.run(toolsy.fetch("secret"))
    assert [p["user"] for p in payments] == [1, 2]
    assert asked[0] == {"x-api-key": "secret"}
    assert [(p["page"], p["status"]) for p in asked[1:]] == [(1, "completed"), (2, "completed")]


def test_the_account_s_projects_by_id_name_and_bot():
    projects, last = toolsy.parse_projects(_page([{"id": "t1", "name": "Курс", "botTgUsername": "pay_bot"},
                                                  {"id": "t2", "name": None}, {"name": "без id"}]))
    assert (projects, last) == ([{"id": "t1", "name": "Курс", "bot": "pay_bot"}, {"id": "t2", "name": "", "bot": ""}],
                                1)


def test_a_project_takes_its_chosen_toolsy_projects_else_the_only_one(tmp_path):
    home, one, two = str(tmp_path), [{"id": "t1"}], [{"id": "t1"}, {"id": "t2"}]
    assert toolsy.projects_for(home, one) == ["t1"] and toolsy.projects_for(home, two) is None  # several: choose
    assert toolsy.toggle(home, "t2") == ["t2"] and toolsy.projects_for(home, two) == ["t2"]
    assert toolsy.toggle(home, "t1") == ["t2", "t1"] and toolsy.toggle(home, "t2") == ["t1"]
    (tmp_path / toolsy.CHOSEN_NAME).write_text("{broken")
    assert toolsy.chosen(home) == []  # edited badly: none chosen
