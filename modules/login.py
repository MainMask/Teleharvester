"""Sign-in, for the bot (bot/routers/login.py) and the session scripts (sessions/cli.py)
alike: an account's login codes from Telegram, adding an account by phone, removing a personal one; a worker's
session reissued (the warmup's 🗝 and 🔐 Безопасность's: a bought key's copy, a seller's, ends with the old one); a
worker's reserve (🛟: a cold second key a new working one is signed in through once Telegram ends the working one).

Login codes: Telegram (777000) sends them to the account's own chats; they are read on request.
Adding by phone: a worker or a personal account (role). The code is requested from a fresh
client with a random official app's device, and the signed-in account is saved as
<phone>.jsession in its project's sessions/ and joins its pool — a personal one goes to personal_sessions/,
without a proxy and without its 2FA password. The bot's own side (a sign-in waiting for its
code in a chat, the codes of a pool worker) is bot/services/login.py.
"""
import asyncio
import dataclasses
import os
import random
import re
import weakref
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telethon import TelegramClient, errors, functions
from telethon.sessions import StringSession
from telethon.tl.types.auth import SentCodeTypeApp

from modules import phone_countries, projects, proxy_geo, scraper_creds, tdata_import
from modules.registry import title
from modules.generators import update
from modules.generators.application import lang_code, present
from modules.storages.sessions_storage import connect_client
from modules.types.account_settings import AccountSettings
from modules.types.proxy import choose_pool_proxy

SERVICE_ID = 777000           # Telegram's service account: it sends the login codes
CODE_RE = re.compile(r"(?<!\d)\d{5,6}(?!\d)")
CODES_WINDOW = timedelta(minutes=15)  # older codes have expired
DIALOGS_LIMIT = 50            # a fresh code puts the service chat on top
FETCH_TIMEOUT = 20            # a dead proxy must not hang the button
GENERATORS = update.APPS   # a new account's app: one of the official ones
PERSONAL = "personal"         # the role of an account added by phone; any other: a worker


# --- login codes ---------------------------------------------------------------

def extract_code(text: str | None) -> str | None:
    match = CODE_RE.search(text or "")
    return match.group() if match else None


def spaced(code: str) -> str:
    """1 2 3 4 5: a code sent through Telegram whole may be expired by Telegram."""
    return " ".join(code)


NO_CODES = f"За последние {CODES_WINDOW.seconds // 60} мин кодов нет. Запросите вход на устройстве"


def ago(sent_at: datetime, now: datetime) -> str:
    """When a code came, for the code lists (bot and session scripts)."""
    minutes = int((now - sent_at).total_seconds() // 60)
    return "только что" if minutes < 1 else f"{minutes} мин назад"


def recent_codes(messages, now: datetime) -> list[tuple[str, datetime]]:
    """(code, sent at) of the messages carrying a code sent within CODES_WINDOW, newest first."""
    codes = []
    for message in messages:
        code = extract_code(message.message)
        if code and now - message.date <= CODES_WINDOW:
            codes.append((code, message.date))
    return codes


async def read_codes(client) -> list[tuple[str, datetime]]:
    """The recent login codes of a connected client's account."""
    # through the dialogs: a fresh session doesn't know the service account's access hash
    async for dialog in client.iter_dialogs(limit=DIALOGS_LIMIT):
        if dialog.entity.id == SERVICE_ID:
            return recent_codes(await client.get_messages(dialog.entity, limit=5), datetime.now(timezone.utc))
    return []


# --- adding an account by phone --------------------------------------------------

def normalize_phone(text: str | None) -> str | None:
    """The digits of an international number (+7 999 123-45-67 -> 79991234567), or None."""
    digits = re.sub(r"\D", "", text or "")
    return digits if 7 <= len(digits) <= 15 else None


def code_digits(text: str | None) -> str | None:
    """The code typed with separators (1 2 3 4 5 / 1-2-3-4-5) as digits, or None."""
    digits = re.sub(r"\D", "", text or "")
    return digits if 4 <= len(digits) <= 8 else None


def new_client(proxy, phone: str):
    """A fresh client presenting a random official app's device, in the language of `phone`'s country;
    (client, generator)."""
    generator = random.choice(GENERATORS)
    lang = generator.system_lang_code(phone)
    device, system, version = generator.profile()
    client = TelegramClient(
        StringSession(),
        generator.api_id,
        generator.api_hash,
        device_model=device,
        app_version=version,
        system_version=system,
        lang_code=lang_code(lang),  # as SessionsStorage.build_jsession_client loads it back
        system_lang_code=lang,
        proxy=proxy.as_telethon() if proxy else None,
    )
    return present(client, generator.lang_pack), generator


def known(storage, phone: str) -> bool:
    """The number is already loaded there (stored with or without the +)."""
    return storage is not None and bool(storage.is_phone_exists(phone) or storage.is_phone_exists(f"+{phone}"))


def refusal(role: str, phone: str, workers, personal) -> str | None:
    """Why the number gets no code: it is already loaded (as this role or the other one), or it is
    another project's worker or a free one (an account is in one place only)."""
    elsewhere = projects.find_account(phone=phone)
    if role == PERSONAL:
        if known(personal, phone):
            return f"ℹ️ Аккаунт +{phone} уже есть среди личных."
        if known(workers, phone) or elsewhere is not None:
            return f"⛔ +{phone} — воркер: личным аккаунтом он не станет."
        return None
    if known(workers, phone):
        return f"ℹ️ Аккаунт +{phone} уже есть среди воркеров."
    if elsewhere is not None:
        return f"⛔ +{phone} {projects.taken(elsewhere)}."
    if known(personal, phone):
        return f"⛔ +{phone} — ваш личный аккаунт (personal_sessions/): воркером он не станет."
    return None


def no_pool(home: str) -> bool:
    """The project in `home` has no proxy list: a worker added now would sign in from the server's IP."""
    return not tdata_import.load_proxies(projects.proxies_path(home))


def role_proxy(role: str, workers, phone: str | None = None, proxyless: bool = False):
    """The new account's proxy: a worker's from its project's pool, as the tdata import (at most
    ACCOUNTS_PER_PROXY accounts per proxy; ValueError if all are full), one of its number's country first
    (`phone`, if known: modules/proxy_geo.py); for an empty pool, ValueError — a worker never signs in from the
    server's IP — unless the admin chose so (`proxyless`: None then; a proxy list sent later moves it onto one,
    modules/proxy_geo.rebalance). A personal account has none, as the ones put in by hand — no worker proxy ties
    it to the workers."""
    if role == PERSONAL:
        return None
    used = [js.account.proxy for js in workers.jsessions_paths.values()]
    pool = tdata_import.load_proxies(projects.proxies_path(workers.home))
    if not pool:
        if proxyless:
            return None
        raise ValueError(tdata_import.NO_PROXIES)
    return choose_pool_proxy(used, proxy_geo.first_of(workers.home, pool,
                                                                  phone_countries.country_of(phone)))


async def request_code(client, phone: str):
    """Connect the fresh client and ask for the code (a dead proxy: Telethon would retry for a
    minute or more)."""
    async def request():
        await client.connect()
        return await client.send_code_request(phone)
    return await asyncio.wait_for(request(), FETCH_TIMEOUT * 2)


def send_error(err: Exception) -> str:
    """Why a code was not sent."""
    if isinstance(err, errors.FloodWaitError):
        return f"слишком много попыток, подождите {err.seconds} с"
    if isinstance(err, errors.PhoneNumberInvalidError):
        return "неверный номер"
    if isinstance(err, errors.PhoneNumberBannedError):
        return "номер заблокирован в Telegram"
    if "RECAPTCHA_CHECK" in str(err):  # Telegram's reCAPTCHA, which only its official apps can pass
        return ("Telegram требует проверку на робота (капчу) — так бывает при входе с IP сервера (без прокси) или "
                "через «плохой» прокси. Попробуйте через мобильный или резидентный прокси страны номера — или войдите "
                f"в официальном Telegram и добавьте аккаунт через «{title('files')}»")
    return str(err) or type(err).__name__  # a timeout has no text


def already_known(me, workers, personal) -> bool:
    """The signed-in account turned out to be loaded already (under another number format), or to be a
    worker elsewhere."""
    personal_ids = ({js.account.account.user_id for js in personal.jsessions_paths.values()}
                    if personal is not None else set())
    return me.id in personal_ids or known(workers, me.phone) or projects.find_account(user_id=me.id) is not None


async def log_out(client) -> bool:
    """End this client's own authorization (best effort; the account's other ones stay)."""
    async def end():
        await connect_client(client)  # a no-op for a connected one
        return await client.log_out()

    try:
        return bool(await asyncio.wait_for(end(), FETCH_TIMEOUT))
    except Exception:
        await _disconnect(client)
        return False


def store(login, me, role: str, workers, personal) -> str:
    """Save the signed-in account and add it to its storage; returns its path."""
    if role == PERSONAL:
        # a scrape needs the key alone: the main account's 2FA password is not kept in plain text
        path = save_account(login, me, scraper_creds.PERSONAL_DIR, keep_password=False)
        personal.add_jsession(path)
    else:
        path = save_account(login, me, workers.directory)
        workers.add_jsession(path)
    return path


async def set_up_worker(login, me) -> list[str]:
    """A worker just signed in gets what an imported one does (tdata_import.set_up_new_worker), within
    FETCH_TIMEOUT: it is saved already, its summary must not wait on a dead proxy. What it missed, for the summary."""
    try:
        return await asyncio.wait_for(tdata_import.set_up_new_worker(login.client, me.phone), FETCH_TIMEOUT)
    except TimeoutError:
        return [f"Telegram не ответил за {FETCH_TIMEOUT} с — канал, номер и визит не настроены"]


def added_text(login, me, role: str, workers_count: int) -> str:
    """The summary of an account just added."""
    if role == PERSONAL:
        return (f"✅ Личный аккаунт добавлен — для парсинга, воркером он не станет.\n"
                f"📱 Номер: +{me.phone}\n"
                f"🔐 2FA: {'да — пароль не сохранён' if login.password else 'нет'}")
    proxy = login.proxy
    return (f"✅ Воркер добавлен.\n"
            f"📱 Номер: +{me.phone}\n"
            f"🔐 2FA: {'да' if login.password else 'нет'}\n"
            f"🌐 Прокси: {proxy.label() if proxy else tdata_import.PROXYLESS}\n"
            f"🤖 Воркеров в проекте: {workers_count}")


async def remove_personal(personal, account) -> bool:
    """Drop a personal account: the bot's own authorization on it ends (best effort, True if it
    did) and its file is deleted. The caller checks it isn't in use."""
    personal.forget_session(account.path)  # before any await: nothing picks it meanwhile
    logged_out = await log_out(account.client)
    try:
        os.remove(account.path)
    except FileNotFoundError:  # removed by hand meanwhile: gone all the same
        pass
    return logged_out


# --- a worker's session reissued ------------------------------------------------

CODE_WAIT = 60  # seconds a reissue waits for its code in the service chat
CODE_POLL = 3


class NotReissuable(ValueError):
    """The worker's session can't be reissued at all (not just now): no place for a key, no password known."""


def _client_with(storage, settings: AccountSettings, auth_key: str):
    """A client of the account's app, device and proxy, but of `auth_key` ("": none yet, a new sign-in)."""
    return storage.build_jsession_client(SimpleNamespace(account=dataclasses.replace(settings, auth_key=auth_key)))


async def _disconnect(client):
    try:
        await client.disconnect()
    except Exception:
        pass


async def _check_password(client, settings: AccountSettings):
    """NotReissuable before a code is sent for nothing: the account has a 2FA password the bot doesn't know."""
    if (await client(functions.account.GetPasswordRequest())).has_password and settings.password is None:
        raise NotReissuable("пароль 2FA неизвестен боту — без него не войти")


async def _new_code(client, before: set[str]) -> str:
    """The first login code in the account's service chat (read through `client`) not among `before`: by the codes,
    not their times — the server's clock and ours may differ."""
    for _ in range(round(CODE_WAIT / CODE_POLL)):
        await asyncio.sleep(CODE_POLL)
        if fresh := [code for code, _ in await read_codes(client) if code not in before]:
            return fresh[0]
    raise ValueError(f"код не пришёл в приложение за {CODE_WAIT} с")


async def _authorizations(client) -> list:
    return (await client(functions.account.GetAuthorizationsRequest())).authorizations


async def _confirm(old, known: set, api_id: int):
    """The authorization signed in since `known` (the hashes `old` listed before it, of the app `api_id`) confirmed
    from `old` if Telegram holds it unconfirmed: a new sign-in may be — limited until an older session of the account
    confirms it (the apps' «Это вы?»). Looked up and confirmed by `old`: an unconfirmed session may not list them."""
    fresh = [other for other in await _authorizations(old) if other.hash not in known and other.api_id == api_id]
    if not fresh:
        raise ValueError("новая сессия не нашлась среди устройств аккаунта — не подтвердить её")
    mine = max(fresh, key=lambda other: other.date_created)
    if mine.unconfirmed:
        await old(functions.account.ChangeAuthorizationSettingsRequest(hash=mine.hash, confirmed=True))


async def _sign_in_again(new, old, settings: AccountSettings) -> str:
    """`new` (a client of no key) signed in as `old`'s account (_sign_in), within CODE_WAIT and a few requests' time;
    its key. If not (⏹ too), nothing to keep: `new`'s authorization, if any, ended — `old`'s goes on."""
    try:
        return await asyncio.wait_for(_sign_in(new, old, settings), CODE_WAIT + FETCH_TIMEOUT * 3)
    except BaseException:
        await log_out(new)
        raise


async def _sign_in(new, old, settings: AccountSettings) -> str:
    """`new` (a client of no key) signed in as `old`'s account, its code read through `old`, then confirmed by `old`
    if it needs to be (_confirm); its key."""
    phone, account_id = settings.account.phone_number, settings.account.user_id
    known = {other.hash for other in await _authorizations(old)}
    before = {code for code, _ in await read_codes(old)}
    await new.connect()
    sent = await new.send_code_request(phone)
    if not isinstance(sent.type, SentCodeTypeApp):
        try:  # not left waiting for an SMS no one types
            await new(functions.auth.CancelCodeRequest(phone, sent.phone_code_hash))
        except Exception:
            pass
        raise ValueError("Telegram шлёт код не в приложение (SMS или звонком) — сессия не перевыпущена")
    code = await _new_code(old, before)
    try:
        me = await new.sign_in(phone, code)
    except errors.SessionPasswordNeededError:
        me = await new.sign_in(password=settings.password)
    if me.id != account_id:
        raise ValueError("вошёл другой аккаунт — сессия не перевыпущена")
    await _confirm(old, known, settings.application.api_id)
    return new.session.save()


def new_device(settings):
    """The app a reissue signs in with instead of the worker's own (generators/update.py's new_install), None for
    its own — always while it has a reserve, signed in from the old device."""
    return None if settings.reserve_auth_key else update.new_install(settings.application,
                                                                     settings.account.phone_number)


async def reissue_worker(storage, client, path: str) -> str:
    """The worker's session reissued: a new sign-in with its own app, device and proxy — its code read through the
    current session (`client`, connected), its kept 2FA password —, the new key saved, then the old one logged out,
    and any copy of it (a seller's) with it — one that won't is kept, for the daily check to log out
    (close_old_session). A device no real one of its app (generators/update.py's new_install) signs in as its app
    installed anew on a real one, kept with the new key — not while it has a reserve, signed in from the old device.
    What came of it; ValueError, the worker left as it was, if it can't be now (a code sent other than in the app,
    one that never came) — NotReissuable if never: a .session worker (no place for a key), a key the bot made itself
    on a real device (no copy to end), a password the bot doesn't know."""
    json_session = storage.jsessions_paths.get(path)
    if json_session is None:
        raise NotReissuable("у .session-воркера негде сохранить новый ключ")
    settings = json_session.account
    fresh = new_device(settings)
    if settings.own_key and fresh is None:
        raise NotReissuable("сессию создал сам бот — копии у продавца нет, перевыпуск не нужен")
    await _check_password(client, settings)
    new = _client_with(storage, settings if fresh is None else dataclasses.replace(settings, application=fresh), "")
    key = await _sign_in_again(new, client, settings)
    bought = not settings.own_key  # before the new key, the bot's own
    # first: the old key is logged out only once the new one is kept (kept too), with its new device if any
    storage.set_auth_key(path, key, application=fresh)
    await new.disconnect()
    device = f" (новое устройство: {fresh.device_name})" if fresh is not None else ""
    if not await log_out(client):
        return f"⚠️ новая сессия сохранена{device}, старая пока не закрыта — бот закроет её сам ежедневной проверкой"
    storage.forget_old_key(path)
    return f"новая сессия{device}; старая{', общая с продавцом,' if bought else ''} закрыта"


async def close_old_session(storage, path: str) -> bool:
    """The worker's key before its reissue (one its reissue couldn't log out) logged out now, from a client of its
    own with the account's app, device and proxy — and the key no longer kept. True once it is gone: logged out, or
    dead already (Telegram no longer knows it)."""
    settings = storage.jsessions_paths[path].account
    old = _client_with(storage, settings, settings.old_auth_key)

    async def end():  # the request itself: Telethon's log_out() would hide a dead key's error as a mere False
        await old.connect()
        await old(functions.auth.LogOutRequest())

    try:
        await asyncio.wait_for(end(), FETCH_TIMEOUT)
    except errors.UnauthorizedError:  # logged out already (or Telegram ended it): gone all the same
        pass
    except Exception:
        return False
    finally:
        await _disconnect(old)
    storage.forget_old_key(path)
    return True


# --- a worker's reserve: a cold second key ---------------------------------------

class ReserveLost(ValueError):
    """Telegram ended the worker's reserve too: no key left to sign in through."""


async def end_other_sessions(client, keep: int | None = None):
    """Every authorization of the account ended but this client's own and `keep` (the reserve's hash); this client's
    own (its date_created tells it apart in another client's list). FreshResetAuthorisationForbiddenError as is: a
    key younger than a day may not end others."""
    authorizations = await _authorizations(client)
    for authorization in authorizations:
        if authorization.hash not in (0, keep):
            await client(functions.account.ResetAuthorizationRequest(hash=authorization.hash))
    return next(authorization for authorization in authorizations if authorization.hash == 0)


async def _hash_of(client, authorization) -> int:
    """The hash of `authorization` (another client's own, as it saw it) in `client`'s list of the account's ones."""
    for other in await _authorizations(client):
        if other.hash and other.date_created == authorization.date_created and other.api_id == authorization.api_id:
            return other.hash
    raise ValueError("запасная сессия не нашлась среди устройств аккаунта — она не сделана")


def without_reserve(storage) -> tuple[list[str], list[str]]:
    """The .jsession workers with no reserve: (the ones 🛟 can give one — a key of the bot's own —, the bought ones:
    🗝 Новая сессия first). A .session worker has no place for one: in neither."""
    paths = [path for path, json_session in sorted(storage.jsessions_paths.items())
             if not json_session.account.reserve_auth_key]
    own = [path for path in paths if storage.jsessions_paths[path].account.own_key]
    return own, [path for path in paths if path not in own]


async def make_reserve(storage, client, path: str) -> str:
    """The worker's reserve made: every other session ended, the current key (`client`, connected) put aside cold —
    no job uses it —, a new working key signed in through it (its code read through it) with the account's app,
    device and proxy and its kept 2FA password. Both kept in one write; the worker's key left as it was if it can't be
    — the other sessions ended all the same (🛟 says so first): ValueError if not now (a key younger than a day may
    not end others; a code sent other than in the app, one that never came), NotReissuable if not so: a .session
    worker (no place for a key), a reserve there already, a bought key (a seller's copy of it would keep a way in:
    🗝 Новая сессия first), a password the bot doesn't know."""
    json_session = storage.jsessions_paths.get(path)
    if json_session is None:
        raise NotReissuable("у .session-воркера негде хранить запасную сессию")
    settings = json_session.account
    if settings.reserve_auth_key:
        raise NotReissuable("запасная сессия уже есть")
    if not settings.own_key:
        raise NotReissuable("ключ куплен — его копия может быть у продавца: сначала 🗝 Новая сессия")
    await _check_password(client, settings)
    too_new = ValueError("Telegram не даёт сессии моложе суток сбросить чужие — повтор завтра")
    try:
        current = await end_other_sessions(client)
    except errors.FreshResetAuthorisationForbiddenError as err:
        raise too_new from err
    if datetime.now(timezone.utc) - current.date_created < timedelta(days=1):  # no others to end: it may not confirm
        raise too_new                                                         # the new sign-in either — no code asked
    new = _client_with(storage, settings, "")
    key = await _sign_in_again(new, client, settings)
    try:
        reserve_hash = await asyncio.wait_for(_hash_of(new, current), FETCH_TIMEOUT)
    except BaseException:  # nothing saved (⏹ too): the new authorization (if any) ended, the current one goes on
        await log_out(new)
        raise
    storage.set_reserve(path, key, reserve_hash)
    await _disconnect(new)
    return "запасная сессия отложена, задачи идут через новую"


RESTORE_EVERY = timedelta(hours=6)  # between two restores of a worker that asked for a code: each a sign-in to Telegram
RESTORE_PAUSE = (5, 20)  # seconds after a restore before the next: a mass end of sessions brings no pack of sign-ins
_code_asked: dict = {}  # path -> when its last restore asked for a code; in memory: a restart may try once sooner
# event loop -> its lock: one restore at a time, whoever asks
_restore_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _restore_lock() -> asyncio.Lock:
    return _restore_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())


def next_restore(path: str) -> str:
    """When the worker's restore is tried again, for a report."""
    asked = _code_asked.get(path)
    return "повтор при следующей проверке" if asked is None else f"повтор после {asked + RESTORE_EVERY:%H:%M}"


async def restore_worker(storage, path: str) -> str:
    """A new working key for the worker whose one Telegram ended, signed in through its reserve (connected for it
    alone, then cold again), and kept; what came of it. One restore at a time, RESTORE_PAUSE after each: the status
    check asks of every worker at once, and a mass end of sessions must not sign in many at once from the same
    proxies; one asking for a code at most every RESTORE_EVERY per worker (next_restore), a code not coming being
    asked for again and again from every check. ReserveLost (the reserve no longer kept) if Telegram ended the reserve
    too; another error (a dead proxy, a code that never came, too soon): the worker left as it was, to try again."""
    dead = storage.jsessions_paths[path].account.auth_key
    async with _restore_lock():
        settings = storage.jsessions_paths[path].account
        if settings.auth_key != dead:  # restored meanwhile (another check of it, waiting for this lock too)
            return "новая рабочая сессия уже выпущена"
        asked = _code_asked.get(path)
        if asked is not None and datetime.now() - asked < RESTORE_EVERY:
            raise ValueError("прошлая попытка была недавно")
        try:
            return await _restore(storage, path, settings)
        finally:
            await asyncio.sleep(random.uniform(*RESTORE_PAUSE))


async def _restore(storage, path: str, settings: AccountSettings) -> str:
    assert settings.reserve_auth_key is not None  # restored only through a reserve its callers found kept
    reserve = _client_with(storage, settings, settings.reserve_auth_key)

    async def probe():
        await reserve.connect()
        await _check_password(reserve, settings)

    try:
        try:
            await asyncio.wait_for(probe(), FETCH_TIMEOUT)
        except errors.UnauthorizedError as err:
            storage.forget_reserve(path)
            raise ReserveLost("запасную сессию Telegram тоже завершил") from err
        new = _client_with(storage, settings, "")
        _code_asked[path] = datetime.now()  # from here a code is asked for
        key = await _sign_in_again(new, reserve, settings)
        storage.set_auth_key(path, key, keep_old=False)  # the key before is dead: nothing to log out
        _code_asked.pop(path, None)
        await _disconnect(new)
    finally:
        await _disconnect(reserve)
    return "новая рабочая сессия выпущена через запасную"


async def check_reserve(storage, path: str) -> bool | None:
    """The worker's reserve alive? One light request from it (a session long unused Telegram would end, this keeps it
    in use). False: Telegram ended it — no longer kept; None: not known now (a dead proxy). Never while a restore signs
    in through a reserve (its lock): a key is never on two connections at once."""
    async with _restore_lock():
        settings = storage.jsessions_paths[path].account
        if not settings.reserve_auth_key:  # a restore meanwhile found it ended: no longer kept
            return None
        reserve = _client_with(storage, settings, settings.reserve_auth_key)

        async def probe():
            await reserve.connect()
            await reserve(functions.updates.GetStateRequest())

        try:
            await asyncio.wait_for(probe(), FETCH_TIMEOUT)
        except errors.UnauthorizedError:
            storage.forget_reserve(path)
            return False
        except Exception:
            return None
        finally:
            await _disconnect(reserve)
        return True


def save_account(login, me, sessions_dir: str, keep_password: bool = True) -> str:
    """Write the signed-in account to <sessions_dir>/<phone>.jsession; returns its path."""
    path = os.path.join(sessions_dir, f"{me.phone}.jsession")
    # an account not loaded (e.g. its connect failed at the start) may still be on disk:
    # its file holds a live key, its proxy and 2FA password; as the tdata import, it is kept
    if os.path.exists(path):
        raise FileExistsError(f"{path} уже есть на диске (аккаунт не загружен — проверьте прокси)")
    os.makedirs(sessions_dir, exist_ok=True)
    password = login.password if keep_password else None
    settings = AccountSettings.from_client(login.client, me, login.proxy, password, login.generator.lang_pack)
    settings.own_key = True  # signed in by the bot: no seller has a copy of this key, no reissue needed
    settings.save(path)
    return path


class Login:
    """One sign-in by phone: its client and what it signs in with (maybe a 2FA password too)."""

    def __init__(self, client, phone: str, proxy, generator):
        self.client, self.phone, self.proxy, self.generator = client, phone, proxy, generator
        self.password: str | None = None
        # the bot's expiry of a sign-in waiting for its code (bot/services/login.py)
        self.timer: asyncio.Task | None = None
