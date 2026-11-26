"""🌐 Прокси' screen and what it shows: each proxy's check (modules/proxy_geo.check_all), its term
(modules/proxy_status, modules/proxy6), its accounts, the daily check (bot/services/proxy_daily.py); the accounts'
cards."""
import asyncio
import datetime
import json
import os
from types import SimpleNamespace as ns

import pytest

from bot.services import lists
from bot.callbacks import ChoiceCB
from bot.routers.accounts import proxy_list
from bot.services import proxy_daily
from modules import phone_countries, projects, proxy6, proxy_geo, proxy_status
from modules.scraper_creds import _proxy_lines
from modules.types.proxy import Proxy

import conftest
from fakes import Callback, Message, State

TODAY = datetime.date(2026, 11, 16)
RU, KZ = Proxy("socks5", "1.1.1.1", 1080, "u", "p"), Proxy("http", "2.2.2.2", 3128)


def _home():
    os.makedirs(conftest.home(), exist_ok=True)
    return conftest.home()


def _lists(pool: str, spare: str = ""):
    with open(projects.proxies_path(_home()), "w") as fileobj:
        fileobj.write(pool)
    if spare:
        with open(projects.restricted_proxies_path(_home()), "w") as fileobj:
            fileobj.write(spare)


def _countries(*found):
    with open(os.path.join(_home(), proxy_geo.GEO_NAME), "w") as fileobj:
        json.dump({proxy_status.name(proxy): code for proxy, code in found}, fileobj)


class _Storage:
    def __init__(self, accounts):
        self.home = _home()
        self.jsessions_paths = {path: ns(account=ns(account=ns(phone_number=phone), proxy=proxy))
                                for path, (phone, proxy) in accounts.items()}


def test_a_country_has_its_russian_name_and_flag():
    assert phone_countries.label("RU") == "🇷🇺 Россия" and phone_countries.label("kz") == "🇰🇿 Казахстан"
    assert phone_countries.label(None) == "❔"


@pytest.mark.parametrize("text, expected", [
    ("30", datetime.date(2026, 12, 16)),
    ("15.12.2026", datetime.date(2026, 12, 15)),
    ("2026-12-15", datetime.date(2026, 12, 15)),
])
def test_one_term_is_for_every_proxy(text, expected):
    dates, everyone = proxy_status.parse_term(text, [RU, KZ], TODAY)
    assert everyone and dates == {proxy_status.name(RU): expected, proxy_status.name(KZ): expected}


def test_a_line_s_term_is_its_proxy_s_by_address_or_url():
    dates, everyone = proxy_status.parse_term("1.1.1.1:1080 10\nhttp://2.2.2.2:3128 01.01.2027", [RU, KZ], TODAY)
    assert not everyone
    assert dates == {proxy_status.name(RU): datetime.date(2026, 11, 26),
                     proxy_status.name(KZ): datetime.date(2027, 1, 1)}


@pytest.mark.parametrize("text, error", [
    ("завтра", "не понимаю срок"),
    ("9.9.9.9:1 30\n1.1.1.1:1080 30", "нет такого прокси"),
    ("1.1.1.1:1080\n2.2.2.2:3128 30", "ip:port срок"),
])
def test_a_term_not_understood_is_told(text, error):
    with pytest.raises(ValueError, match=error):
        proxy_status.parse_term(text, [RU, KZ], TODAY)


def test_a_term_is_kept_and_told_in_days():
    proxy_status.set_until(_home(), {proxy_status.name(RU): datetime.date(2026, 11, 28)}, proxy_status.PROXY6)
    day, source = proxy_status.until(_home(), RU)
    assert (day, source) == (datetime.date(2026, 11, 28), proxy_status.PROXY6)
    assert proxy_status.until(_home(), KZ) == (None, "")
    assert proxy_status.term(day, TODAY) == "⏳ 12 дн." and proxy_status.term(TODAY, TODAY) == "⏳ сегодня"
    assert proxy_status.term(TODAY - datetime.timedelta(days=1), TODAY) == "⛔ истёк"
    assert not proxy_status.ending(day, TODAY) and proxy_status.ending(TODAY + datetime.timedelta(days=3), TODAY)


def test_proxy6_s_terms_are_its_proxies_by_host_port_and_login():
    found = proxy6.parse({"status": "yes", "list": {
        "11": {"host": "1.1.1.1", "port": "1080", "user": "u", "type": "auto", "date_end": "2026-12-01 11:50:41"},
        "12": {"host": "2.2.2.2", "port": "3128", "user": "", "date_end": "2026-12-02 00:00:00"},
        "13": {"host": "3.3.3.3", "port": "80"},  # no date: skipped
    }})
    assert proxy6.dates_of([RU, KZ, Proxy("socks5", "1.1.1.1", 1080, "other", "p")], found) == {
        proxy_status.name(RU): datetime.date(2026, 12, 1), proxy_status.name(KZ): datetime.date(2026, 12, 2)}
    with pytest.raises(ValueError, match="Error key"):
        proxy6.parse({"status": "no", "error_id": 100, "error": "Error key"})


@pytest.mark.parametrize("response, info", [
    (b'HTTP/1.1 200 OK\r\n\r\n{"ip": "5.6.7.8", "country": "RU", "org": "AS1 Rostelecom", "city": "M"}',
     {"ip": "5.6.7.8", "country": "RU", "org": "AS1 Rostelecom"}),
    (b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n8\r\n{"ip": "\r\n9\r\n5.6.7.8"}\r\n0\r\n\r\n',
     {"ip": "5.6.7.8", "country": None, "org": None}),
    (b"HTTP/1.1 429 Too Many Requests\r\n\r\n{}", None),
    (b"HTTP/1.1 200 OK\r\n\r\n<html>", None),
    (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n{}\r\n0\r\n\r\n", None),  # garbled
])
def test_the_service_s_json_answer_is_read(response, info):
    assert proxy_geo._info(response) == info


@pytest.mark.parametrize("answers, telegram, state", [(True, True, "ok"), (True, False, "no_tg"),
                                                       (False, False, "dead")])
def test_a_check_tells_whether_the_proxy_answers_and_reaches_telegram(monkeypatch, answers, telegram, state):
    async def fetch(proxy, path):
        if not answers:
            raise ConnectionError
        return b'HTTP/1.1 200 OK\r\n\r\n{"ip": "5.6.7.8", "country": "KZ", "org": "AS2 Kcell"}'

    async def ping(proxy):
        if not telegram:
            raise ConnectionError
        return 85

    monkeypatch.setattr(proxy_geo, "_fetch", fetch)
    monkeypatch.setattr(proxy_geo, "_ping", ping)
    found = asyncio.run(proxy_geo.check_all(_home(), [KZ, KZ]))  # one proxy listed twice: checked once
    assert found[KZ.key()]["state"] == state
    kept = proxy_status.status(_home(), KZ)
    assert kept["state"] == state and kept["at"] and (kept["ping"] == 85) == telegram
    assert proxy_geo.cached(_home(), KZ) == ("KZ" if answers else None)  # the country found kept
    assert proxy_status.dead(_home(), [KZ]) == ({KZ.key()} if state == "dead" else set())


def test_no_account_moves_onto_a_dead_proxy():
    found = {RU.key(): "RU", KZ.key(): "RU"}
    assert proxy_geo.plan({"a": ("RU", None)}, [RU, KZ], found, dead={RU.key()})["moves"] == {"a": KZ}
    result = proxy_geo.plan({"a": ("RU", None)}, [RU], found, dead={RU.key()})
    assert result["moves"] == {} and result["unplaced"] == {"RU": 1} and not result["unmatched"]


def _checked(proxy, state, ip=None, ping=None, at="2026-11-16T14:20"):
    proxy_status.save_checks(_home(), {proxy_status.name(proxy): {"state": state, "ping": ping, "ip": ip,
                                                                  "org": "AS1 Rostelecom", "at": at}})


def test_the_screen_tells_the_countries_needs_the_shared_ips_and_the_terms_ending(monkeypatch):
    third = Proxy("socks5", "3.3.3.3", 1080)
    _lists("socks5://u:p@1.1.1.1:1080\nhttp://2.2.2.2:3128\nsocks5://3.3.3.3:1080\n")
    _countries((RU, "RU"), (KZ, "KZ"), (third, "RU"))
    _checked(RU, "ok", "5.5.5.5", 85)
    _checked(KZ, "dead")
    _checked(third, "no_tg", "5.5.5.5")
    proxy_status.set_until(_home(), {proxy_status.name(KZ): datetime.date.today()}, proxy_status.MANUAL)
    # four Russian numbers, one on the Kazakh proxy; six Kazakh ones: two proxies short of theirs
    storage = _Storage({**{f"ru{i}": (f"7916123456{i}", RU) for i in range(3)}, "ru3": ("79161234569", KZ),
                        **{f"kz{i}": (f"7701123456{i}", None) for i in range(6)}})
    lines = proxy_list._summary(storage, *proxy_daily.proxies_of(_home()), datetime.date.today())
    assert lines[0] == "Прокси: <b>3</b> · ✅ 1 · ⚠️ 1 · ❌ 1 · с прокси 4 из 10 воркеров"
    assert "🇰🇿 Казахстан: прокси 0 (+❌ 1) · воркеров 6 → не хватает 2 прокси 🇰🇿" in lines  # the live ones count
    assert "🇷🇺 Россия: прокси 2 · воркеров 4" in lines
    assert any(line.startswith("⚠️ Не на прокси своей страны воркеров: 1 ") for line in lines)
    assert any(line.startswith("⚠️ Один IP выхода 5.5.5.5 у прокси: 1.1.1.1:1080, 3.3.3.3:1080") for line in lines)
    assert "⏳ Истекают за ≤3 дн. или истекли: 1" in lines and lines[-1] == "Проверено: 16.11 14:20"

    message, state = Message(), State()
    asyncio.run(proxy_list.proxies_screen(message, state, False, pool=ns(storage=storage), workspace=ns(project_id=3)))
    text, markup = message.answers[-1]
    assert "🇷🇺 ✅ socks5 1.1.1.1:1080 · 85 мс · 👥 3/5" in text
    assert "🇰🇿 ❌ http 2.2.2.2:3128 · ⏳ сегодня · 👥 1/5" in text
    labels = [button.text for row in markup.inline_keyboard for button in row]
    assert "🇷🇺 ✅ 1.1.1.1:1080 · 3/5" in labels and "📅 Срок оплаты" in labels and "📶 Проверить" in labels


def test_a_proxy_s_card_has_its_accounts_and_tells_one_of_another_country(monkeypatch):
    _lists("http://2.2.2.2:3128\n")
    _countries((KZ, "KZ"))
    _checked(KZ, "ok", "6.6.6.6", 120)
    storage = _Storage({"kz": ("77011234567", KZ), "ru": ("79161234567", KZ)})
    monkeypatch.setattr(proxy_list.projects, "account_label", lambda path: path)
    message, state = Message(), State()
    asyncio.run(proxy_list.proxies_screen(message, state, False, pool=ns(storage=storage), workspace=ns(project_id=3)))
    data = lists.get(1, "pxy")
    callback = Callback(message)
    asyncio.run(proxy_list.proxy_card(callback, ns(value=f"0.{data['token']}"), state, ns(storage=storage),
                                      ns(project_id=3)))
    card, markup = message.edits[-1]
    back = ChoiceCB.unpack(markup.inline_keyboard[0][0].callback_data)  # ⬅️: the list on the proxy's page
    assert back == ChoiceCB(scope="pxy", value=f"pg.0.{data['token']}")
    assert card.startswith("<b>🌐 http://2.2.2.2:3128</b>\n🇰🇿 Казахстан · AS1 Rostelecom · IP выхода "
                           "<code>6.6.6.6</code>\n✅ Telegram доступен, 120 мс · проверено 16.11 14:20\n"
                           "📅 Срок не задан")
    assert "👥 Воркеры: 2/5\n• 🇰🇿 kz\n• 🇷🇺 ru ⚠️ номер 🇷🇺, прокси 🇰🇿" in card
    asyncio.run(proxy_list.proxy_card(callback, ns(value="0.old"), state, ns(storage=storage), ns(project_id=3)))
    assert callback.answers[-1] == (proxy_list.STALE, True)  # another screen's button


def test_the_terms_typed_in_leave_proxy6_s_alone():
    _lists("socks5://u:p@1.1.1.1:1080\nhttp://2.2.2.2:3128\n")
    proxy_status.set_until(_home(), {proxy_status.name(RU): datetime.date(2027, 1, 1)}, proxy_status.PROXY6)
    message, state = Message("30"), State()
    asyncio.run(proxy_list.term_apply(message, state, ns(storage=ns(home=_home())), ns(project_id=3)))
    assert message.answers[-1][0] == "✅ Срок задан: прокси 1."
    assert proxy_status.until(_home(), RU)[0] == datetime.date(2027, 1, 1)
    assert proxy_status.until(_home(), KZ) == (datetime.date.today() + datetime.timedelta(days=30), "manual")
    message = Message("не срок")
    asyncio.run(proxy_list.term_apply(message, State(), ns(storage=ns(home=_home())), ns(project_id=3)))
    assert message.answers[-1][0].startswith("⚠️ не понимаю срок")


def test_an_account_s_card_tells_its_proxy_s_country_state_term_and_a_mismatch():
    _countries((KZ, "KZ"))
    _checked(KZ, "ok", ping=85)
    proxy_status.set_until(_home(), {proxy_status.name(KZ): datetime.date.today() + datetime.timedelta(days=5)},
                           proxy_status.MANUAL)
    _lists("http://2.2.2.2:3128\n")
    assert _proxy_lines(_home(), "a", KZ, "KZ") == ["🌐 🇰🇿 Казахстан · http://2.2.2.2:3128 · ✅ 85 мс · ⏳ 5 дн."]
    assert _proxy_lines(_home(), "a", KZ, "RU")[1] == ("⚠️ Номер 🇷🇺, прокси 🇰🇿: аккаунт пересядет на прокси 🇷🇺, "
                                                      "когда такой будет свободен.")
    assert _proxy_lines(_home(), "a", RU, "RU") == ["🌐 socks5://1.1.1.1:1080 · ❔"]
    assert _proxy_lines(None, "a", None, "RU") == ["🌐 без прокси"]


def test_a_restricted_one_on_its_own_proxy_of_another_country_is_promised_no_move():
    from modules import restricted_workers

    _lists("socks5://u:p@1.1.1.1:1080\n", "http://2.2.2.2:3128\n")  # KZ: the restricted workers' own
    _countries((RU, "RU"), (KZ, "KZ"))
    restricted_workers.save(["held"])
    assert _proxy_lines(_home(), "held", KZ, "RU")[1] == (
        "⚠️ Номер 🇷🇺, прокси 🇰🇿: прокси не из основного списка проекта — по странам аккаунт не пересаживается.")
    assert not proxy_geo.moves_by_country(None, "held", KZ)  # a personal one: never
    storage = _Storage({"held": ("79161234567", KZ), "a": ("79161234568", RU)})
    lines = proxy_list._summary(storage, *proxy_daily.proxies_of(_home()), TODAY)
    assert not any(line.startswith("⚠️ Не на прокси своей страны") for line in lines)


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text))


def test_the_daily_check_runs_once_a_day_moves_off_the_dead_and_tells_only_what_is_new(monkeypatch):
    from bot.routers.accounts import proxies

    _lists("socks5://u:p@1.1.1.1:1080\nhttp://2.2.2.2:3128\n")
    checked, moved, dead = [], [], {"2.2.2.2"}

    async def check_all(home, listed):
        checked.append(len(listed))
        for proxy in listed:
            _checked(proxy, "dead" if proxy.ip in dead else "ok", at=datetime.datetime.now().isoformat())

    async def rebalance_now(pool):
        moved.append(pool)
        return proxy_geo.ALL_MATCH

    monkeypatch.setattr(proxy_daily.proxy_geo, "check_all", check_all)
    monkeypatch.setattr(proxies, "rebalance_now", rebalance_now)
    monkeypatch.setenv("PROXY6_API_KEY", "")
    workspace = ns(pool=ns(storage=ns(home=_home())), project_id=3)
    workspaces, bot = ns(all=lambda: [workspace]), _Bot()

    def day(days):
        asyncio.run(proxy_daily.run_due(bot, workspaces, {5, 9}, datetime.datetime.now() + days * proxy_daily.EVERY))

    day(0)
    day(0)
    assert checked == [2] and moved == [workspace.pool]  # not again within a day; the accounts moved off the dead
    assert sorted(chat for chat, _ in bot.sent) == [5, 9]  # every admin
    text = bot.sent[0][1]
    assert "❌ не отвечают: 1" in text and "📶 Проверить" in text
    day(1)
    assert checked == [2, 2] and len(bot.sent) == 2  # the same dead proxy: told once
    dead.add("1.1.1.1")
    day(2)
    assert len(bot.sent) == 4 and "❌ не отвечают: 2" in bot.sent[-1][1]  # a new one: told, with the old one
    dead.clear()
    day(3)
    dead.add("2.2.2.2")
    day(4)
    assert len(bot.sent) == 6  # well again, then dead again: told again


def test_an_admin_who_blocked_the_bot_does_not_keep_the_others_from_being_told(monkeypatch):
    _lists("http://2.2.2.2:3128\n")

    async def check_all(home, listed):
        _checked(KZ, "dead", at=datetime.datetime.now().isoformat())

    async def rebalance_now(pool):
        return proxy_geo.ALL_MATCH

    class Blocked(_Bot):
        async def send_message(self, chat, text, **kwargs):
            if chat == 5:
                raise RuntimeError("Forbidden: bot was blocked by the user")
            await super().send_message(chat, text)

    from bot.routers.accounts import proxies

    monkeypatch.setattr(proxy_daily.proxy_geo, "check_all", check_all)
    monkeypatch.setattr(proxies, "rebalance_now", rebalance_now)
    monkeypatch.setenv("PROXY6_API_KEY", "")
    bot = Blocked()
    asyncio.run(proxy_daily.run_due(bot, ns(all=lambda: [ns(pool=ns(storage=ns(home=_home())), project_id=3)]),
                                    {5, 9}, datetime.datetime.now()))
    assert [chat for chat, _ in bot.sent] == [9]
    assert json.load(open(os.path.join(_home(), proxy_daily.ALERTED_NAME)))  # told: not again tomorrow


def test_the_daily_check_tells_proxy6_s_terms_not_got_and_the_accounts_moved(monkeypatch):
    from bot.routers.accounts import proxies

    _lists("http://2.2.2.2:3128\n")

    async def check_all(home, listed):
        _checked(KZ, "ok", at=datetime.datetime.now().isoformat())

    async def fetch(key):
        raise ValueError("proxy6: Error key")

    async def rebalance_now(pool):
        return "🌍 Прокси по странам: пересажено воркеров — 2."

    monkeypatch.setattr(proxy_daily.proxy_geo, "check_all", check_all)
    monkeypatch.setattr(proxy_daily.proxy6, "fetch", fetch)
    monkeypatch.setattr(proxies, "rebalance_now", rebalance_now)
    monkeypatch.setenv("PROXY6_API_KEY", "wrong")
    bot = _Bot()
    asyncio.run(proxy_daily.run_due(bot, ns(all=lambda: [ns(pool=ns(storage=ns(home=_home())), project_id=3)]),
                                    {5}, datetime.datetime.now()))
    (_, text), = bot.sent
    assert "🌐 <b>📁 3</b>: прокси — ✅ все в порядке" in text
    assert "Сроки с proxy6.net не получены: proxy6: Error key" in text
    assert "пересажено воркеров — 2" in text


def test_the_check_button_moves_the_accounts_off_the_dead_and_shows_it(monkeypatch):
    _lists("http://2.2.2.2:3128\n")

    async def check_all(home, listed):
        _checked(KZ, "dead")

    async def rebalance_now(pool):
        return "🌍 Прокси по странам: пересажено воркеров — 1."

    monkeypatch.setattr(proxy_daily.proxy_geo, "check_all", check_all)
    monkeypatch.setattr(proxy_list, "rebalance_now", rebalance_now)
    monkeypatch.setenv("PROXY6_API_KEY", "")
    callback = Callback(Message())
    asyncio.run(proxy_list.proxy_check(callback, State(), ns(storage=_Storage({})), ns(project_id=3)))
    text = callback.message.edits[-1][0]
    assert "🌍 Прокси по странам: пересажено воркеров — 1." in text and "❌ http 2.2.2.2:3128" in text


def test_a_new_account_takes_a_live_proxy_first_a_dead_one_last():
    third = Proxy("socks5", "3.3.3.3", 1080)
    _countries((RU, "RU"), (KZ, "RU"), (third, "KZ"))
    _checked(RU, "dead")
    assert proxy_geo.first_of(_home(), [RU, KZ, third], "RU") == [KZ, third, RU]
    assert proxy_geo.first_of(_home(), [RU, KZ, third], None) == [KZ, third, RU]  # no number known: live ones first


def test_an_account_on_a_dead_proxy_moves_to_a_live_one_of_its_country_never_of_another():
    third = Proxy("socks5", "3.3.3.3", 1080)
    found = {RU.key(): "RU", KZ.key(): "RU", third.key(): "KZ"}
    result = proxy_geo.plan({"a": ("RU", RU)}, [RU, KZ, third], found, dead={RU.key()})
    assert result["moves"] == {"a": KZ} and not result["stranded"] and not result["unmatched"]
    # its country's other proxy dead too: it stays, told as stranded, not as of no proxy of its country
    result = proxy_geo.plan({"a": ("RU", RU), "b": ("RU", KZ)}, [RU, KZ, third], found, dead={RU.key(), KZ.key()})
    assert result["moves"] == {} and result["stranded"] == ["a", "b"] and not result["unmatched"]
    assert "❌ На неотвечающих прокси остались воркеров: 2 " in proxy_geo.report(result, 0)
    assert proxy_geo.report({"moves": {}, "unmatched": {}, "unplaced": {}, "busy": [], "stranded": []},
                            0) == proxy_geo.ALL_MATCH


def test_the_check_button_waits_for_a_check_under_way_and_needs_a_list():
    _lists("")
    callback = Callback(Message())
    pool = ns(storage=_Storage({}))
    asyncio.run(proxy_list.proxy_check(callback, State(), pool, ns(project_id=3)))
    assert callback.answers[-1][0].startswith("Списка прокси нет")
    _lists("http://2.2.2.2:3128\n")
    proxy_daily._running.add(_home())
    try:
        asyncio.run(proxy_list.proxy_check(callback, State(), pool, ns(project_id=3)))
    finally:
        proxy_daily._running.discard(_home())
    assert callback.answers[-1][0].startswith("⏳ Прокси уже проверяются")


def test_a_check_that_fails_says_why_and_brings_the_screen_back(monkeypatch):
    _lists("http://2.2.2.2:3128\n")

    async def broken(home, proxies):
        raise OSError("disk full")

    async def rebalanced(pool):
        return ""

    monkeypatch.setattr(proxy_daily, "refresh", broken)
    monkeypatch.setattr(proxy_list, "rebalance_now", rebalanced)
    message = Message()
    asyncio.run(proxy_list.proxy_check(Callback(message), State(), ns(storage=_Storage({})), ns(project_id=3)))
    assert "⚠️ Проверка прокси не удалась: disk full" in message.texts[-1]
