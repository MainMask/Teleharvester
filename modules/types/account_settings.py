import dataclasses
import datetime
import json
from dataclasses import dataclass

from modules import atomic_file
from modules.types.account import Account
from modules.types.application import Application
from modules.types.proxy import Proxy


@dataclass
class AccountSettings:
    auth_key: str

    account: Account
    application: Application
    proxy: Proxy | None
    password: str | None = None
    # a Unix timestamp: the seller's registration date (modules/account_age.py), if known. Here, not in `account`:
    # an older bot reads `account` strictly (Account(**…)) but leaves the keys out here unread — a rollback keeps
    # every worker
    registered_at: float | None = None
    # Telegram's own registration month ("10.2026"), once asked (modules/account_age.ask_month): kept here for the
    # same reason
    registration_month: str | None = None
    # the key before a reissue (modules/login.reissue_worker), until it is logged out — a seller's copy with it; the
    # daily check tries it again until it is (bot/services/security_daily.py). Here for the same reason
    old_auth_key: str | None = None
    # the key is the bot's own — it signed in itself (by phone, or a reissue): no one has a copy of it, a reissue is
    # needless. Unknown (False) for an imported one: a seller may have its file. Here for the same reason
    own_key: bool = False
    # the reserve: a second key of the bot's own, cold — no job uses it; once Telegram ends the working key, a new one
    # is signed in through it (modules/login.restore_worker). Its authorization's hash: 📴 Чужие сессии leave it be.
    # Here for the same reason
    reserve_auth_key: str | None = None
    reserve_hash: int | None = None

    @staticmethod
    def from_dict(session_dict: dict) -> "AccountSettings":
        proxy = session_dict.get("proxy")

        return AccountSettings(
            auth_key=session_dict["auth_key"],
            account=Account(**session_dict["account"]),
            application=Application(**session_dict["application"]),
            proxy=Proxy(**proxy) if proxy else None,
            password=session_dict.get("password"),
            registered_at=session_dict.get("registered_at"),
            registration_month=session_dict.get("registration_month"),
            old_auth_key=session_dict.get("old_auth_key"),
            own_key=session_dict.get("own_key", False),
            reserve_auth_key=session_dict.get("reserve_auth_key"),
            reserve_hash=session_dict.get("reserve_hash"),
        )

    @staticmethod
    def from_client(client, me, proxy: Proxy | None, password: str | None, lang_pack: str,
                    registered_at: float | None = None) -> "AccountSettings":
        """The settings of a freshly authorized client: its key, its account and the device
        and app it presented (a later load must keep presenting them). `registered_at`: the seller's date."""
        init = client._init_request
        return AccountSettings(
            auth_key=client.session.save(),
            account=Account(
                first_name=me.first_name,
                last_name=me.last_name,
                user_id=me.id,
                added_at=datetime.datetime.now().timestamp(),
                phone_number=me.phone,
                username=me.username,
            ),
            application=Application(
                api_id=client.api_id,
                api_hash=client.api_hash,
                device_name=init.device_model,
                app_version=init.app_version,
                sdk=init.system_version,
                lang_pack=lang_pack,
                system_lang_code=init.system_lang_code,
            ),
            proxy=proxy,
            password=password,
            registered_at=registered_at,
        )

    def save(self, path: str):
        """Write these settings to a `.jsession` file at `path`: whole or not at all (the account's
        only auth key), owner-only (the key and the 2FA password)."""
        atomic_file.write(path, json.dumps(dataclasses.asdict(self), ensure_ascii=True, indent=4), mode=0o600)
