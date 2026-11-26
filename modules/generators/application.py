import re
from abc import ABC, abstractmethod

from modules import phone_countries


class Application(ABC):
    # the MTProto layer the apps' versions below speak: Telethon announces its own on every connection, and an app
    # version of another layer is a mismatch Telegram sees (tests check it against the installed Telethon)
    LAYER = 233

    api_id: int
    api_hash: str

    lang_pack: str

    @classmethod
    def system_lang_code(cls, phone=None) -> str:
        """The system's language as TDesktop on Windows sends it (the UI language's locale name, specific_win.cpp's
        SystemLanguage): Russian for Russia and Kazakhstan (Windows' Russian is ru-RU only), English otherwise (or
        unknown)."""
        return "ru-RU" if phone_countries.country_of(phone) in ("RU", "KZ") else "en-US"

    @staticmethod
    @abstractmethod
    def profile() -> tuple[str, str, str]:
        """(device model, system version, app version) of one plausible install, taken together."""
        raise NotImplementedError()

    @staticmethod
    @abstractmethod
    def fits(device: str, system: str) -> bool:
        """The device and its system are one of profile()'s."""
        raise NotImplementedError()


def lang_code(system_lang_code: str) -> str:
    """The app's language, from the system's (the apps take it at their first start): "ru-RU", "ru-ru" → "ru"; a code
    with no region (an older account's "ru", Telegram's own "zh-hans") as it is."""
    match = re.fullmatch(r"([a-z]{2,3})-[a-z]{2}", system_lang_code or "", re.IGNORECASE)
    return match[1].lower() if match else system_lang_code


def present(client, lang_pack: str):
    """`client` sending its official app's lang_pack ("android", "tdesktop"), which Telethon leaves empty ("for
    official apps only"): an official api_id with none is no official app; none to send (another app's): as it is.
    `client`."""
    if lang_pack:
        client._init_request.lang_pack = lang_pack
    return client
