import os
import sys

from modules.config import raw_admins


class BotConfig:
    """Control-panel bot settings: token + admin whitelist.

    Both come from .env (secrets and access, as Telemirror's): BOT_TOKEN and BOT_ADMINS.
    """

    def __init__(self):
        admins = raw_admins()
        self.token: str = os.environ.get("BOT_TOKEN", "")
        try:
            self.admins: set[int] = {int(a) for a in admins}
        except (TypeError, ValueError):
            sys.exit(f"Админы бота должны быть числовыми Telegram ID, а не {admins!r} "
                     "(BOT_ADMINS в .env).")

    def validate(self):
        if not self.token:
            sys.exit("BOT_TOKEN пуст (укажите его в .env). Получить токен — у @BotFather.")
        if not self.admins:
            sys.exit("BOT_ADMINS пуст (укажите его в .env). Добавьте свой Telegram ID.")
