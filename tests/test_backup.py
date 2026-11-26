"""💾 The weekly backup (bot/services/backup.py): the bot's data as one ZIP to every admin, once a week."""
import asyncio
import io
import os
import zipfile
from datetime import datetime, timedelta

from bot.services import backup

NOW = datetime.now().replace(hour=4, minute=10, second=0, microsecond=0)


def _file(root, name, text="x"):
    path = os.path.join(root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fileobj:
        fileobj.write(text)


class Bot:
    def __init__(self):
        self.documents, self.messages = [], []

    async def send_document(self, chat_id, document, caption=None):
        self.documents.append((chat_id, document, caption))

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append((chat_id, text))


def test_the_archive_holds_the_workers_projects_stats_and_config_and_no_secrets_scrapes_nor_main_account(tmp_path):
    """The personal accounts (the owner's main one among them) are not in it: every admin gets the archive, and such
    a key is the costliest to leak — one is added again by phone."""
    root = str(tmp_path)
    for name in ("config.toml", ".env", "sessions/1.jsession", "sessions/inactive/2.jsession",
                 "personal_sessions/3.jsession", "projects/1/sessions/4.jsession", "projects/1/outreach_sends.jsonl",
                 "stats/stop_list.json", "stats/bot_running", "assets/databases/big_posts.parquet",
                 "tdata_import/a/tdata/key", "tmp/lock"):
        _file(root, name)

    data, written, skipped = backup.build(root)

    names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
    assert names == {"config.toml", "sessions/1.jsession", "sessions/inactive/2.jsession",
                     "projects/1/sessions/4.jsession", "projects/1/outreach_sends.jsonl", "stats/stop_list.json"}
    assert (written, skipped) == (6, 0)


def test_it_goes_to_every_admin_once_a_week_from_its_time_on(monkeypatch):
    monkeypatch.setattr(backup, "build", lambda: (b"zip", 3, 0))
    bot = Bot()
    asyncio.run(backup.run_due(bot, [1, 2], NOW.replace(hour=3)))
    assert bot.documents == []  # before its time
    asyncio.run(backup.run_due(bot, [1, 2], NOW))
    assert [chat for chat, _, _ in bot.documents] == [1, 2]
    _, document, caption = bot.documents[0]
    assert document.filename == f"teleharvester_backup_{NOW:%Y-%m-%d}.zip" and "файлов 3" in caption
    asyncio.run(backup.run_due(bot, [1, 2], NOW + timedelta(minutes=30)))  # a restart: not twice
    assert len(bot.documents) == 2
    asyncio.run(backup.run_due(bot, [1, 2], NOW + timedelta(days=6)))  # not a week yet
    assert len(bot.documents) == 2
    asyncio.run(backup.run_due(bot, [1, 2], (NOW + timedelta(days=7)).replace(hour=3)))  # its day, before its time
    assert len(bot.documents) == 2
    asyncio.run(backup.run_due(bot, [1, 2], NOW + timedelta(days=7)))
    assert len(bot.documents) == 4


def test_an_archive_past_telegram_s_limit_is_not_sent_the_admins_are_told_once(monkeypatch):
    monkeypatch.setattr(backup, "TELEGRAM_UPLOAD_LIMIT", 2)
    monkeypatch.setattr(backup, "build", lambda: (b"zip", 3, 1))
    bot = Bot()
    asyncio.run(backup.run_due(bot, [1], NOW))
    asyncio.run(backup.run_due(bot, [1], NOW + timedelta(minutes=5)))
    assert bot.documents == []
    (chat, text), = bot.messages
    assert "больше лимита" in text and "не прочитано: 1" in text


def test_an_archive_no_admin_got_is_sent_again_on_the_next_round(monkeypatch):
    monkeypatch.setattr(backup, "build", lambda: (b"zip", 3, 0))

    class Down(Bot):
        async def send_document(self, chat_id, document, caption=None):
            raise ConnectionError("Bot API down")

    asyncio.run(backup.run_due(Down(), [1], NOW))
    bot = Bot()
    asyncio.run(backup.run_due(bot, [1], NOW + timedelta(minutes=5)))
    assert [chat for chat, _, _ in bot.documents] == [1]
