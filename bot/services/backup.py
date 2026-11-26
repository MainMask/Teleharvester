"""💾 The weekly backup: once a week (EVERY), at AT, the bot's own data — the workers' sessions, the projects' folders
(their workers, proxies, mailing logs, contacts ledgers), stats/ (the stop list, the warmup, the batches…) and
config.toml — as one ZIP, built in memory and sent to every admin as a document: nothing is kept on the server's
disk, the chat holds the copies. Not in it: .env (the secrets, known to the owner; the bot's token is not sent
through the bot), personal_sessions/ (the personal accounts, the owner's main one among them: every admin gets the
archive, and such a key is the costliest to leak — one is added again by phone), assets/ (scrapes, made again by a
scrape) and tdata_import/ (its accounts are in their .jsession). Past Telegram's upload limit the archive is not
sent: the admins are told so. The day it was sent is kept (stats/backup.json): a restart doesn't send it twice, and a
bot started after AT on a day it is due sends it at once. Weekly, not daily: each archive holds every worker's key
and 2FA password — the fewer copies in the chats, the fewer to leak.
"""
import asyncio
import datetime
import io
import os
import zipfile

from aiogram.types import BufferedInputFile

from bot.services import periodic
from bot.services.admins import tell, tell_document
from modules import json_file
from bot.services.scraping import TELEGRAM_UPLOAD_LIMIT

PATH = os.path.join("stats", "backup.json")
AT = datetime.time(4, 0)  # a quiet hour: no autopilot, no warmup
EVERY = datetime.timedelta(days=7)
ROUND = 300  # seconds between looks
FOLDERS = ("projects", "sessions", "stats")
FILES = ("config.toml",)
LEFT_OUT = (os.path.join("stats", "bot_running"),)  # the running marker: restored, it would say «after a crash»


def build(root: str = ".") -> tuple[bytes, int, int]:
    """(the ZIP of `root`'s FOLDERS and FILES, files in it, files that could not be read)."""
    buffer, written, skipped = io.BytesIO(), 0, 0
    paths = [name for name in FILES if os.path.isfile(os.path.join(root, name))]
    for folder in FOLDERS:
        for directory, _, names in os.walk(os.path.join(root, folder)):
            paths += [os.path.relpath(os.path.join(directory, name), root) for name in names]
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(paths):
            if name in LEFT_OUT:
                continue
            try:
                archive.write(os.path.join(root, name), name)
                written += 1
            except OSError:  # removed meanwhile, unreadable
                skipped += 1
    return buffer.getvalue(), written, skipped


def _mb(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} МБ"


def due(now: datetime.datetime) -> bool:
    """Past AT, and EVERY since it last went (never yet: at once)."""
    try:
        gone = now.date() - datetime.date.fromisoformat(json_file.load_or(PATH, {}).get("day")) >= EVERY
    except (TypeError, ValueError):  # none yet, a file edited badly
        gone = True
    return now.time() >= AT and gone


async def run_due(bot, admins, now: datetime.datetime):
    if not due(now):
        return
    data, written, skipped = await asyncio.to_thread(build)
    note = f" · не прочитано: {skipped}" if skipped else ""
    if len(data) > TELEGRAM_UPLOAD_LIMIT:
        told = await tell(bot, admins, f"⚠️ Бэкап {_mb(len(data))} больше лимита Telegram "
                                       f"{_mb(TELEGRAM_UPLOAD_LIMIT)} — не отправлен. Файлов: {written}{note}.")
    else:
        told = await tell_document(
            bot, admins, BufferedInputFile(data, filename=f"teleharvester_backup_{now:%Y-%m-%d}.zip"),
            f"💾 Бэкап за {now:%d.%m.%Y}: {_mb(len(data))}, файлов {written}{note}. Сессии внутри "
            "— храните архив в надёжном месте. Восстановление: README → Backups.")
    if told:  # sent or told: not again for EVERY; no admin got it: again on the next round
        periodic.daily_done(PATH, now)


_loop = periodic.Periodic("weekly backup", ROUND)
stop = _loop.stop


async def start(bot, admins):
    _loop.start(lambda: run_due(bot, admins, datetime.datetime.now()))
