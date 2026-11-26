import random

from .application import Application


class WindowsAPI(Application):
    # (the device as TDesktop names it, the Windows it runs). lib_base's base_info_win.cpp: the BIOS'
    # SystemProductName if at most 15 characters (an "HP " one: "Notebook PC" dropped, at most 32), else its
    # BaseBoardProduct, else "Desktop" — the names as BIOSes give them, from Linux's DMI tables (drivers/hwmon/
    # nct6775-platform.c: ASUS boards, whose SystemProductName is "System Product Name"; sound/soc/amd/yc/
    # acp6x-mach.c: laptops on AMD's Yellow Carp, Ryzen 6000 / 7x35, 2022–2023). Windows 10 only for what came out
    # before Windows 11 (October 2021); Windows 11 on what Microsoft's lists of its processors take
    BOTH = ("Windows 11 x64", "Windows 10 x64")  # SystemVersionPretty: no build number
    ELEVEN = ("Windows 11 x64",)
    devices = [
        ("Desktop", BOTH),  # a board whose names are all longer, e.g. ASUS TUF GAMING B550-PLUS
        ("PRIME B550M-A", BOTH), ("PRIME A520M-K", BOTH),  # AM4 500 series: 2020, Ryzen 5000
        ("PRIME H510M-E", BOTH),  # Intel H510: Q1 2021, 11th Generation Core
        ("PRIME B650M-A", ELEVEN),  # AM5: September 2022
        ("PRIME B760M-A", ELEVEN),  # Intel B760: Q1 2023
        ("HP Laptop 15-fc0xxx", ELEVEN), ("Swift SFA16-41", ELEVEN), ("Thin A15 B7VF", ELEVEN),  # Yellow Carp
    ]
    # the stable releases of November 2026 speaking MTProto layer 233 (Application.LAYER; api.tl at v7.4.0 and
    # v7.4.4); a 64-bit Windows build adds " x64" (session_private.cpp)
    app_versions = ["7.4.0 x64", "7.4.1 x64", "7.4.2 x64", "7.4.3 x64", "7.4.4 x64"]

    lang_pack = "tdesktop"

    api_id = 2040
    api_hash = "b18441a1ff607e10a989891a5462e627"

    @staticmethod
    def profile() -> tuple[str, str, str]:
        device, systems = random.choice(WindowsAPI.devices)
        return device, random.choice(systems), random.choice(WindowsAPI.app_versions)

    @staticmethod
    def fits(device: str, system: str) -> bool:
        return system in dict(WindowsAPI.devices).get(device, ())
