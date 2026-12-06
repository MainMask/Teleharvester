"""The whole installation checked at once, read-only (as Telemirror's selfcheck): .env, the bot's token, config.toml,
the systemd units, the bot's service, the projects' workers and proxies, the disk. Also ⚙️ Настройки → 🩻 Диагностика
in the bot. Exit code 1 when something is ❌.

    python -m modules.selfcheck
"""
import filecmp
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from modules import projects
from modules.config import load_env, load_toml

OK, WARN, FAIL, OFF = "✅", "⚠️", "❌", "⚪"

REPO_DIR = Path(__file__).resolve().parent.parent
UNITS = ("teleharvester-bot.service", "teleharvester-alert@.service")  # what deploy/bootstrap.sh installs
BOT_UNIT = "teleharvester-bot.service"
SYSTEMD_DIR = Path("/etc/systemd/system")
EXAMPLE_API_ID, EXAMPLE_API_HASH = "11111111", "0123456789abcdef0123456789abcdef"  # .env.example's
DISK_WARN, DISK_FAIL = 2 * 1024 ** 3, 512 * 1024 ** 2  # free bytes: a scrape's base can take gigabytes
TIMEOUT_SEC = 10


@dataclass(frozen=True)
class Check:
    status: str  # OK / WARN / FAIL / OFF
    what: str
    hint: str = ""

    def line(self) -> str:
        return f"{self.status} {self.what}" + (f" — {self.hint}" if self.hint else "")


def _get(url: str) -> tuple:
    """(HTTP status, body); no answer (refused, timed out) raises OSError."""
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SEC) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def _show(unit: str, *props: str) -> dict[str, str]:
    """`systemctl show` of the unit's properties; {} when systemctl doesn't answer."""
    try:
        out = subprocess.run(["systemctl", "show", unit, *(f"-p{p}" for p in props)],
                             capture_output=True, text=True, timeout=TIMEOUT_SEC, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def admin_ids() -> list[str]:
    """As bot/config.py takes them: env BOT_ADMINS over config.toml's [bot] admins."""
    raw = os.environ.get("BOT_ADMINS")
    if raw:
        return raw.replace(",", " ").split()
    return [str(a) for a in load_toml(str(REPO_DIR / "config.toml")).get("bot", {}).get("admins", [])]


def check_env() -> list[Check]:
    out = []
    api_id, api_hash = os.environ.get("TG_API_ID", ""), os.environ.get("TG_API_HASH", "")
    if not api_id.isdigit() or api_id == EXAMPLE_API_ID:
        out.append(Check(FAIL, "TG_API_ID", "не задан в .env (или остался из .env.example) — my.telegram.org/apps"))
    if len(api_hash) != 32 or api_hash == EXAMPLE_API_HASH:
        out.append(Check(FAIL, "TG_API_HASH", "не задан в .env (или остался из .env.example) — my.telegram.org/apps"))
    if not os.environ.get("WARMUP_2FA_PASSWORD"):
        out.append(Check(WARN, "WARMUP_2FA_PASSWORD", "не задан в .env: шаг 2FA прогрева не пройдёт"))
    admins = admin_ids()
    if not admins or not all(a.isdigit() for a in admins):
        out.append(Check(FAIL, "Админы бота", "config.toml [bot] admins (или BOT_ADMINS): числовые Telegram ID"))
    return out or [Check(OK, ".env и админы", "заданы")]


def check_config() -> list[Check]:
    path = REPO_DIR / "config.toml"
    if not path.exists():
        return [Check(FAIL, "config.toml", "нет файла — cp config.toml.example config.toml")]
    try:
        load_toml(str(path))
    except Exception as e:  # noqa: BLE001 - a hand-broken file: said, not raised
        return [Check(FAIL, "config.toml", f"не читается: {type(e).__name__}: {e}")]
    return [Check(OK, "config.toml", "читается")]


def check_bot() -> list[Check]:
    token = os.environ.get("BOT_TOKEN", "")
    if not token:
        return [Check(FAIL, "Бот", "BOT_TOKEN не задан в .env — токен у @BotFather")]
    try:
        code, body = _get(f"https://api.telegram.org/bot{token}/getMe")
    except OSError as e:  # the URL (the token) isn't in the message: only its type
        return [Check(FAIL, "Бот", f"нет связи с api.telegram.org ({type(e).__name__})")]
    if code != 200:
        return [Check(FAIL, "Бот", f"Telegram не принял BOT_TOKEN (HTTP {code})")]
    return [Check(OK, f"Бот @{json.loads(body)['result']['username']}", "отвечает")]


def check_units() -> list[Check]:
    """bootstrap.sh installs copies: one that differs from the repo's is outdated."""
    missing, outdated = [], []
    for unit in UNITS:
        installed = SYSTEMD_DIR / unit
        if not installed.exists():
            missing.append(unit)
        elif not filecmp.cmp(installed, REPO_DIR / "deploy" / "systemd" / unit, shallow=False):
            outdated.append(unit)
    out = []
    if missing:
        out.append(Check(FAIL, "Юниты systemd", f"не установлены: {', '.join(missing)} — "
                                                "выполните sudo deploy/bootstrap.sh"))
    if outdated:
        out.append(Check(WARN, "Юниты systemd", f"отличаются от {REPO_DIR}/deploy/systemd: {', '.join(outdated)} — "
                                                "выполните sudo deploy/bootstrap.sh"))
    return out or [Check(OK, "Юниты systemd", f"все {len(UNITS)} установлены")]


def check_service() -> list[Check]:
    state = _show(BOT_UNIT, "ActiveState").get("ActiveState", "")
    if state == "active":
        return [Check(OK, BOT_UNIT, "работает")]
    return [Check(FAIL, BOT_UNIT, f"не работает ({state or 'нет данных'}) — systemctl enable --now {BOT_UNIT}")]


def check_projects() -> list[Check]:
    try:
        found = projects.load()
    except ValueError as e:  # the projects' file edited by hand
        return [Check(FAIL, "Проекты", f"не читаются: {e}")]
    if not found:
        return [Check(WARN, "Проекты", "ни одного — 📁 Проекты → ➕ Новый проект")]
    out = []
    for project in found:
        name = f"{project.icon} {project.name}"
        sessions = REPO_DIR / projects.sessions_dir(project)
        workers = len(list(sessions.glob("*.jsession")) + list(sessions.glob("*.session"))) if sessions.is_dir() else 0
        proxies_file = REPO_DIR / projects.proxies_path(projects.home(project))
        proxies = sum(1 for line in proxies_file.read_text(encoding="utf-8").splitlines()
                      if line.strip() and not line.lstrip().startswith("#")) if proxies_file.exists() else 0
        if not workers:
            out.append(Check(WARN, name, "воркеров нет — 🤖 Аккаунты → ➕ Добавить"))
        elif not proxies:
            out.append(Check(WARN, name, f"воркеров {workers}, прокси нет — рассылки и рискованные задачи не пойдут"))
        else:
            out.append(Check(OK, name, f"воркеров {workers}, прокси {proxies}"))
    return out


def check_disk() -> list[Check]:
    free = shutil.disk_usage(REPO_DIR).free
    text = f"свободно {free / 1024 ** 3:.1f} ГБ"
    if free < DISK_FAIL:
        return [Check(FAIL, "Диск", f"{text} — сбор и бэкапы не поместятся")]
    if free < DISK_WARN:
        return [Check(WARN, "Диск", f"{text} — большая база может не поместиться")]
    return [Check(OK, "Диск", text)]


def run() -> list[Check]:
    checks = [*check_env(), *check_config(), *check_bot()]
    if shutil.which("systemctl") is not None:
        checks += [*check_units(), *check_service()]
    else:
        checks.append(Check(WARN, "systemd", "нет на этой машине — юниты и сервис не проверялись"))
    return checks + check_projects() + check_disk()


def summary(checks: list[Check]) -> str:
    """``✅ 9 · ⚠️ 1 · ❌ 0`` (⚪ — switched off on purpose — isn't counted)."""
    return " · ".join(f"{s} {sum(c.status == s for c in checks)}" for s in (OK, WARN, FAIL))


def main() -> None:
    load_env()
    checks = run()
    print("\n".join(c.line() for c in checks))
    print(f"\n{summary(checks)}")
    sys.exit(1 if any(c.status == FAIL for c in checks) else 0)


if __name__ == "__main__":
    main()
