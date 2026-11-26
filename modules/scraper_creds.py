import datetime
import html as html_text
import os
from typing import NamedTuple

from modules import account_age, phone_countries, proxy_geo, proxy_status, restricted_workers
from modules.storages.sessions_storage import SessionsStorage

from scraper.config import Credentials

# personal accounts (.jsession, as in sessions/): never workers, but a scrape — read-only — may
# run on one when it is picked explicitly
PERSONAL_DIR = "personal_sessions"


class ScrapeAccount(NamedTuple):
    path: str        # its session file: a resume runs on the same one
    client: object   # its TelegramClient (never connected here; build_credentials reads it)
    label: str
    personal: bool


def build_credentials(client) -> Credentials:
    """scraper Credentials for a teleharvester account: its key, app, proxy and device.

    The same auth key seen from another IP / app risks AUTH_KEY_DUPLICATED (revoked)."""
    init = client._init_request
    return Credentials(
        api_id=client.api_id,
        api_hash=client.api_hash,
        session_string=client.session.save(),
        proxy=client._proxy,
        # the same authorization must keep presenting the account's device, not Telethon's
        device={
            "device_model": init.device_model,
            "system_version": init.system_version,
            "app_version": init.app_version,
            "lang_code": init.lang_code,
            "system_lang_code": init.system_lang_code,
            "lang_pack": init.lang_pack,  # no TelegramClient argument: scrape.connect sets it
        },
    )


def personal_storage(api_id, api_hash) -> SessionsStorage | None:
    """The personal accounts, loaded like the workers (no connection); None without the folder."""
    if not os.path.isdir(PERSONAL_DIR):
        return None
    return SessionsStorage(PERSONAL_DIR, api_id, api_hash)


def _label(storage, path: str) -> str:
    json_session = storage.jsessions_paths.get(path)
    if json_session is None:  # a plain .session file: nothing but its name
        return os.path.basename(path)
    account = json_session.account.account
    phone = account.phone_number if account.phone_number.startswith("+") else f"+{account.phone_number}"
    handle = f"@{account.username}" if account.username else phone
    return f"{account.first_name} ({handle})" if account.first_name else handle


def _proxy_lines(home, path: str, proxy, number: str | None) -> list[str]:
    """A card's proxy (HTML), as last found — never asked for a card —: its country, state and term; a ⚠️ when the
    number's country (`number`) is not the proxy's, the move promised only when there will be one
    (proxy_geo.moves_by_country)."""
    if proxy is None:
        return ["🌐 без прокси"]
    exit_ = proxy_geo.cached(home, proxy)
    state = proxy_status.status(home, proxy)
    parts = [f"🌐 {phone_countries.label(exit_) + ' · ' if exit_ else ''}{html_text.escape(proxy.label())}",
             proxy_status.ICONS[state.get("state")] + (f" {state['ping']} мс" if state.get("ping") is not None else "")]
    if term := proxy_status.term(proxy_status.until(home, proxy)[0], datetime.date.today()):
        parts.append(term)
    lines = [" · ".join(parts)]
    if number and exit_ and number != exit_:
        mismatch = f"⚠️ Номер {phone_countries.flag(number)}, прокси {phone_countries.flag(exit_)}"
        lines.append(f"{mismatch}: аккаунт пересядет на прокси {phone_countries.flag(number)}, когда такой будет "
                     "свободен." if proxy_geo.moves_by_country(home, path, proxy) else
                     f"{mismatch}: прокси не из основного списка проекта — по странам аккаунт не пересаживается.")
    return lines


def card_lines(storage, account: ScrapeAccount) -> list[str]:
    """An account's card, from what is stored — never connected for it: its kind, number, proxy, a worker's
    last @SpamBot check, its file. HTML for the bot: escaped, the number, id and file in <code> (a tap
    copies them)."""
    esc = html_text.escape

    def code(value):
        return f"<code>{html_text.escape(str(value))}</code>"

    kind = "👤 Личный (только для парсинга)" if account.personal else "🤖 Воркер"
    lines = [f"{kind}: {esc(account.label)}"]
    js = storage.jsessions_paths.get(account.path) if storage is not None else None
    if js is not None:
        number = str(js.account.account.phone_number).lstrip("+")
        country = phone_countries.country_of(number)
        lines.append(f"📱 {code('+' + number)}" + (f" {phone_countries.label(country)}" if country else "")
                     + f" · 🆔 {code(js.account.account.user_id)}")
        stored = js.account.account
        # Telegram's month (🎂 Возраст), else the seller's date, if known
        sold, month = js.account.registered_at, js.account.registration_month
        if age := account_age.label(sold, stored.user_id, month=month):
            source = f"Telegram: {month}" if account_age.month_date(month) else "дата продавца" if sold else \
                "оценка по ID"
            lines.append(f"🎂 Возраст: {esc(age)} ({esc(source)})")
        lines += _proxy_lines(storage.home, account.path, js.account.proxy, country)
    if not account.personal:
        lines.append(esc(restricted_workers.classify(account.path, set(restricted_workers.load()),
                                                     restricted_workers.load_status())[1]))
    lines.append(f"📄 {code(os.path.basename(account.path))}")  # its file; the folder is the project's
    return lines


def scrape_accounts(workers, personal=None) -> list[ScrapeAccount]:
    """The accounts a scrape may run on: the personal ones first, then the workers."""
    accounts = []
    for storage, is_personal in ((personal, True), (workers, False)):
        if storage is None:
            continue
        for client in storage.sessions:
            path = storage.get_session_path(client)
            accounts.append(ScrapeAccount(path, client, _label(storage, path), is_personal))
    return accounts


def find_account(accounts: list[ScrapeAccount], path: str) -> ScrapeAccount | None:
    return next((account for account in accounts if account.path == path), None)
