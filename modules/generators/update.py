"""An account's app over its life: stored with an app version of another MTProto layer than Telethon's
(Application.LAYER), it reports its app updated to the newest version speaking it — what the app would have done by
itself, its device as it is; signed in anew (its session reissued) from a device no real one of its app, it is a new
install on a real one."""
import dataclasses
import re

from .telegram_android import TelegramAppAPI
from .windows import WindowsAPI

APPS = (WindowsAPI, TelegramAppAPI)
OLD_ANDROID_SYSTEM = re.compile(r"\d+\S* .*\((\d+)\)")  # the old generator's "11 R? (30)": the app sends "SDK 30"


def app_of(api_id):
    """The official app of this api_id (an int, or a seller's .json's string), or None for one not known here."""
    return next((app for app in APPS if str(app.api_id) == str(api_id)), None)


def updated(api_id: int, app_version: str | int, system: str) -> tuple[str | int, str]:
    """(app version, system version) an account reports now: as stored if its version is one of its app's current
    ones, or its app is not one known here; else its app's newest, with the system written as that version writes
    it (Android: "SDK 30"; TDesktop on Windows: " x64" after the version and the system, lib_base's
    SystemVersionPretty — elsewhere none, as on x86-64 Linux)."""
    if api_id == TelegramAppAPI.api_id:
        if app_version in TelegramAppAPI.app_versions:
            return app_version, system
        old = OLD_ANDROID_SYSTEM.fullmatch(system)
        return TelegramAppAPI.app_versions[-1], f"SDK {old[1]}" if old else system
    if api_id == WindowsAPI.api_id:
        windows = system.startswith("Windows")
        versions = [version if windows else version.removesuffix(" x64") for version in WindowsAPI.app_versions]
        if app_version in versions:
            return app_version, system
        return versions[-1], f"{system} x64" if system in ("Windows 10", "Windows 11") else system
    return app_version, system


def new_install(application, phone):
    """The app of an account's new sign-in (its session reissued): its app installed anew on a real device, whole —
    in its number's language — if its device and system are none of that app's here (an impossible pair an older
    generator gave, a seller's); None, its own kept, if they are, or its app is not one known here."""
    app = app_of(application.api_id)
    if app is None or app.fits(application.device_name, application.sdk):
        return None
    device, system, version = app.profile()
    return dataclasses.replace(application, device_name=device, sdk=system, app_version=version,
                               lang_pack=app.lang_pack, system_lang_code=app.system_lang_code(phone))
