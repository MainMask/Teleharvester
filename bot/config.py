import os
import sys

from modules.config import raw_admins


class BotConfig:
    """Control-panel bot settings: token + admin whitelist.

    The token is a secret and comes only from env BOT_TOKEN (.env); admins come
    from config.toml's [bot] table, overridden by env BOT_ADMINS.
    """

    def __init__(self, path: str = "config.toml"):
        admins = raw_admins(path)
        self.token: str = os.environ.get("BOT_TOKEN", "")
        try:
            self.admins: set[int] = {int(a) for a in admins}
        except (TypeError, ValueError):
            sys.exit(f"Админы бота должны быть числовыми Telegram ID, а не {admins!r} "
                     "(config.toml [bot].admins / BOT_ADMINS).")

    def validate(self):
        if not self.token:
            sys.exit("BOT_TOKEN пуст (укажите его в .env). Получить токен — у @BotFather.")
        if not self.admins:
            sys.exit("config.toml [bot].admins пуст (или задайте BOT_ADMINS). Добавьте свой Telegram ID.")
