"""A unit that gave up, told to the bot's admins (as Telemirror's alert): its last journal lines, through the Bot
API straight — the bot itself is the one that is down. Used by teleharvester-alert@.service (OnFailure=).
Best effort: never raises; exit code 1 only when no admin got it (the journal keeps that).

    python -m modules.alert teleharvester-bot.service
"""
import json
import os
import socket
import subprocess
import sys
import urllib.request
from datetime import datetime

from modules.config import load_env
from modules.selfcheck import admin_ids

SEND_TIMEOUT = 20
MAX_TEXT = 4096


def journal_tail(unit: str, lines: int = 15) -> str:
    try:
        out = subprocess.run(["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "-o", "cat"],
                             capture_output=True, text=True, timeout=10, check=False)
        if out.returncode != 0 and not out.stdout.strip():  # e.g. no access: not "empty"
            return f"(журнал недоступен: {out.stderr.strip()[:200] or f'код {out.returncode}'})"
        return out.stdout.strip() or "(журнал пуст)"
    except Exception as e:  # noqa: BLE001 - best effort
        return f"(журнал недоступен: {e})"


def message(unit: str) -> str:
    return (f"🔴 {unit} остановилась после сбоев и сама больше не запустится.\n\n"
            f"Последние строки журнала:\n{journal_tail(unit)[-3000:]}\n\n"
            f"сервер: {socket.gethostname()}  •  {datetime.now():%d.%m.%Y %H:%M:%S}\n"
            f"После исправления: systemctl reset-failed {unit} && systemctl start {unit}")


def send(token: str, admins: list[str], text: str) -> bool:
    """Plain text (journal lines are never markup) to every admin; True if one got it."""
    delivered = False
    for admin in admins:
        body = json.dumps({"chat_id": int(admin), "text": text[:MAX_TEXT], "disable_web_page_preview": True})
        request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body.encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=SEND_TIMEOUT) as response:
                delivered |= bool(json.load(response).get("ok"))
        except Exception as e:  # noqa: BLE001 - try the other admins
            print(f"alert to {admin} not sent: {type(e).__name__}", file=sys.stderr)  # not the URL: the token's in it
    return delivered


def main() -> None:
    load_env()
    unit = sys.argv[1] if len(sys.argv) > 1 else "teleharvester-bot.service"
    token, admins = os.environ.get("BOT_TOKEN", ""), [a for a in admin_ids() if a.isdigit()]
    if not token or not admins:
        print("BOT_TOKEN or the bot's admins not set: nobody to tell", file=sys.stderr)
        sys.exit(1)
    sys.exit(0 if send(token, admins, message(unit)) else 1)


if __name__ == "__main__":
    main()
