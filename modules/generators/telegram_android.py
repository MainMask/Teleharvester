import random

from .application import Application


class TelegramAppAPI(Application):
    # (device as the app sends it: Build.MANUFACTURER + Build.MODEL, ConnectionsManager.java — the manufacturers as
    # their build.prop has them, AOSP's cpuinfo test data and device trees; the models as Google Play's supported
    # devices list has them —, the Android SDK levels it runs in November 2026: its current version and the one
    # before, as its Wikipedia article's "Current" and its update history (Samsung's One UI 8 = Android 16 rows,
    # cited to SamMobile / GSMArena) have them; Pixel's Android 16 from developer.android.com/about/versions/16/get)
    devices = [
        ("samsungSM-A566B", (36, 37)),   # Galaxy A56 5G: Android 15 at launch, now 17 (One UI 9)
        ("samsungSM-A366B", (36, 37)),   # Galaxy A36 5G: 15 → 17
        ("samsungSM-A266B", (36, 37)),   # Galaxy A26 5G: 15 → 17
        ("samsungSM-A165F", (36, 37)),   # Galaxy A16: 14 → 17
        ("samsungSM-A556B", (36, 37)),   # Galaxy A55 5G: 14 → 17
        ("samsungSM-A356B", (36, 37)),   # Galaxy A35 5G: 14 → 17
        ("samsungSM-A256B", (36, 37)),   # Galaxy A25 5G: 14 → 17
        ("samsungSM-A155F", (36, 37)),   # Galaxy A15: 14 → 17
        ("samsungSM-S911B", (36, 37)),   # Galaxy S23: 13 → 17
        ("samsungSM-S921B", (36, 37)),   # Galaxy S24: 14 → 17
        ("samsungSM-S931B", (36, 37)),   # Galaxy S25: 15 → 17
        ("Xiaomi23129RAA4G", (34, 35)),  # Redmi Note 13: 13 → 15, its last (HyperOS 2)
        ("Xiaomi2312DRAABG", (35, 36)),  # Redmi Note 13 5G: 13 → 16 (HyperOS 3, March 2026)
        ("Xiaomi23117RA68G", (35, 36)),  # Redmi Note 13 Pro: 13 → 16
        ("Xiaomi2312DRA50G", (35, 36)),  # Redmi Note 13 Pro 5G: 13 → 16
        ("GooglePixel 8", (36, 37)),     # 14 → 17
        ("GooglePixel 9", (36, 37)),     # 14 → 17
    ]
    # the stable releases of November 2026 speaking MTProto layer 233 (Application.LAYER; TLRPC.java at each
    # one's commit — 13.1.x speaks 232): versionName (versionCode)
    app_versions = ["13.2.0 (7280)", "13.2.1 (7291)", "13.2.2 (7303)"]

    lang_pack = "android"

    api_id = 6
    api_hash = "eb06d4abfb49dc3eeb1aeb98ae0f581e"

    @staticmethod
    def profile() -> tuple[str, str, str]:
        device, sdks = random.choice(TelegramAppAPI.devices)
        return device, f"SDK {random.choice(sdks)}", random.choice(TelegramAppAPI.app_versions)

    @staticmethod
    def fits(device: str, system: str) -> bool:
        return system in {f"SDK {sdk}" for sdk in dict(TelegramAppAPI.devices).get(device, ())}

    @classmethod
    def system_lang_code(cls, phone=None) -> str:
        """As the app sends the system's language: the locale lower-cased, "ru-ru" (ConnectionsManager.java,
        LocaleController.getSystemLocaleStringIso639)."""
        return super().system_lang_code(phone).lower()
