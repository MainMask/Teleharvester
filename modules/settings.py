import json
import os
import re
import shutil
import sys
import toml
from dotenv import set_key
from modules.console import console
from typing import List, Tuple

from modules import atomic_file
from modules.config import load_toml


# one-line TOML value: a flat list, a basic string (escapes kept), a bool or a number
_VALUE = r'\[[^\]]*\]|"(?:[^"\\]|\\.)*"|true|false|-?\d+'


def _toml_literal(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return f"[{', '.join(str(part) for part in value)}]"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # a JSON string is a TOML basic string
    return str(value)


def _replace_value_line(text: str, section_name: str, key: str, literal: str) -> str | None:
    """text with `section_name`'s one-line `key = ...` set to literal (a trailing comment
    kept); a missing key is added under the section's header and a missing section at the
    end. None if the key's value isn't on one line (e.g. a multi-line list)."""
    lines = text.splitlines(keepends=True)
    section = header_index = None
    for index, line in enumerate(lines):
        header = re.match(r"\s*\[([^\]]+)\]\s*(#.*)?$", line)
        if header:
            section = header.group(1).strip()
            if section == section_name:
                header_index = index
            continue
        if section != section_name or not re.match(rf"\s*{re.escape(key)}\s*=", line):
            continue
        match = re.match(rf"(\s*{re.escape(key)}\s*=\s*)(?:{_VALUE})(.*)$", line, re.DOTALL)
        if not match:
            return None
        lines[index] = f"{match.group(1)}{literal}{match.group(2)}"
        return "".join(lines)

    if header_index is None:
        separator = "" if not text or text.endswith("\n") else "\n"
        return f"{text}{separator}\n[{section_name}]\n{key} = {literal}\n"
    if not lines[header_index].endswith("\n"):
        lines[header_index] += "\n"
    lines.insert(header_index + 1, f"{key} = {literal}\n")
    return "".join(lines)


# [limits] when config.toml leaves a key out; also what a new config.toml gets (see save)
LIMIT_DEFAULTS = dict(
    per_account_daily=15,
    worker_gap=[60, 180],
    pm_gap=[600, 1200],
    profile_pause=[60, 180],
    invite_per_account_daily=20,
    contacts_per_account_daily=30,
    comments_per_account_daily=0,
    followup_per_account_daily=5,
    cross_project_days=30,
    inactive_days=0,
)

MIN_AUTOREPLY_INTERVAL = 60  # seconds: each check connects the worker
AUTOREPLY_INTERVAL = [600, 1200]  # each worker's check: a random time within, 10–20 min


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_pause(value) -> bool:
    """[sec] or [min, max] of non-negative whole seconds (as the bot's delay input takes)."""
    return isinstance(value, list) and 1 <= len(value) <= 2 and all(_is_int(v) and v >= 0 for v in value)


def parse_seconds(text: str | None) -> List[int] | None:
    """[sec] or [min, max] from "7" / "5-10" (as typed in ⚙️ Настройки); None if it's no such range."""
    try:
        seconds = [int(part) for part in (text or "").replace(" ", "").split("-")]
    except ValueError:  # "", "-5", "abc"
        return None
    return seconds if _is_pause(seconds) else None


# the per-account daily caps, [limits]: [n] (0: no limit) or [min, max] — each worker's day its own number within
# (account_limits.day_cap); a bare number (as config.toml has one) is [n]
DAILY_CAPS = ("per_account_daily", "invite_per_account_daily", "contacts_per_account_daily",
              "comments_per_account_daily", "followup_per_account_daily")


def _is_daily(value) -> bool:
    """A daily cap (DAILY_CAPS): [n] (0: no limit) or [min, max] from 1."""
    return _is_pause(value) and (value == [0] or 0 < value[0] <= value[-1])


def _as_daily(value):
    """A daily cap as config.toml has it, [n] for a bare number."""
    return [value] if _is_int(value) else value


def parse_daily(text: str | None) -> List[int] | None:
    """[n] or [min, max] from "25" / "20-30" (as typed in ⚙️ Настройки; "30-20" taken as 20–30); None if it's no
    such cap."""
    daily = parse_seconds(text)
    if daily is None:
        return None
    daily = sorted(daily)
    return daily if _is_daily(daily) else None


def daily_text(daily: List[int]) -> str:
    """A daily cap (DAILY_CAPS) as shown: 25, 20–30, no limit."""
    return count_text(daily[0]) if len(daily) == 1 else "–".join(str(part) for part in daily)


def seconds_text(seconds: List[int]) -> str:
    return "–".join(str(part) for part in seconds) + " с"


def count_text(count: int) -> str:
    """[broadcast] messages_count as shown: 0 is no limit."""
    return "без лимита" if count == 0 else str(count)


def _fail(text: str):
    """A config the bot can't run with: said, then the start stops."""
    console.print(f"[bold red]{text}[/]")
    raise SystemExit(1)


class Settings:
    def __init__(self):
        config = load_toml("config.toml")

        if not config:
            # Not interactive here: the session scripts run ensure_config() first, so
            # only the bot reaches this, and it gets a clear message instead of a setup wizard.
            _fail("config.toml не найден. Скопируйте config.toml.example в config.toml.")

        if "sessions" in config:
            _fail("Ключи API переехали в .env: перенесите \\[sessions] api_id/api_hash в "
                  "TG_API_ID/TG_API_HASH и удалите секцию \\[sessions] из config.toml.")

        api_id = os.environ.get("TG_API_ID", "")
        self.api_hash: str = os.environ.get("TG_API_HASH", "")

        if not api_id.isdigit() or not self.api_hash:
            _fail("Укажите TG_API_ID и TG_API_HASH в .env (см. .env.example).")

        self.api_id: int = int(api_id)

        try:
            self.messages_count: int = config["broadcast"]["messages_count"]
            self.trigger: str = config["broadcast"]["trigger"]
            self.delay: List[int] = config["broadcast"]["delay"]
        except KeyError as err:
            _fail(f"В config.toml нет {err}. "
                  "Возьмите недостающее из config.toml.example.")

        limits = {**LIMIT_DEFAULTS, **config.get("limits", {})}
        # per-account daily caps, each [n] (0 = unlimited) or [min, max] (DAILY_CAPS): the PMs a worker sends per day
        self.per_account_daily: List[int] = _as_daily(limits["per_account_daily"])
        # pause between one worker's contact adds and invites: the workers act in turn, each this seldom — not its
        # whole day's share within minutes
        self.worker_gap: List[int] = limits["worker_gap"]
        # the same between one worker's PMs (the mailing's, the follow-up's): longer, a cold PM is what Telegram
        # restricts for — a worker's day spread over hours, not sent in a pack
        self.pm_gap: List[int] = limits["pm_gap"]
        # pause between accounts for profile-wide changes (name/bio/username/2FA/photo/…):
        # so identical edits don't land on every account at once
        self.profile_pause: List[int] = limits["profile_pause"]
        # the same for invites / contact adds / post comments a worker makes per day
        self.invite_per_account_daily: List[int] = _as_daily(limits["invite_per_account_daily"])
        self.contacts_per_account_daily: List[int] = _as_daily(limits["contacts_per_account_daily"])
        self.comments_per_account_daily: List[int] = _as_daily(limits["comments_per_account_daily"])
        # 🔁 Дожим's own cap within per_account_daily: the rest of a worker's day is the new people's
        self.followup_per_account_daily: List[int] = _as_daily(limits["followup_per_account_daily"])
        # days a person another project's mailing or follow-up wrote to is left out of this one's (0: off)
        self.cross_project_days: int = limits["cross_project_days"]
        # days since a base's person was last online (its Last Active) past which a mailing leaves them out (0: off)
        self.inactive_days: int = limits["inactive_days"]

        # bot only: one reply to people who answer a PM mailing (bot/services/autoreply.py); enabled and text: the
        # default of a project that has set none of its own; off when disabled or the text is empty
        autoreply = config.get("autoreply", {})
        self.autoreply_enabled: bool = autoreply.get("enabled", True)
        self.autoreply_text: str = autoreply.get("text", "")
        # [sec] or [min, max]: each worker's next check is drawn within it; a bare number (an older config) is fixed
        interval = autoreply.get("interval", AUTOREPLY_INTERVAL)
        self.autoreply_interval: List[int] = [interval] if _is_int(interval) else interval

        # a hand-edited value would only fail mid-job (an empty pause) or hammer the workers
        # (an auto-reply check with no pause): stop at start instead, like a missing key
        for name, pause in (("[broadcast] delay", self.delay), ("[limits] worker_gap", self.worker_gap),
                            ("[limits] pm_gap", self.pm_gap),
                            ("[limits] profile_pause", self.profile_pause)):
            if not _is_pause(pause):
                _fail(f"config.toml {name}: нужно [сек] или [мин, макс] "
                      f"(целые секунды, не меньше 0), а не {pause!r}.")
        for name, cap in (("[broadcast] messages_count", self.messages_count),
                          ("[limits] cross_project_days", self.cross_project_days),
                          ("[limits] inactive_days", self.inactive_days)):
            if not _is_int(cap) or cap < 0:
                _fail(f"config.toml {name}: нужно целое число, 0 — без лимита, "
                      f"а не {cap!r}.")
        for key in DAILY_CAPS:
            if not _is_daily(getattr(self, key)):
                _fail(f"config.toml [limits] {key}: нужно целое число (0 — без лимита) или [мин, макс] "
                      f"от 1, например [20, 30], а не {limits[key]!r}.")
        if not isinstance(self.trigger, str):
            _fail("config.toml [broadcast] trigger должен быть строкой в кавычках.")
        # a quoted enabled = "false" is a non-empty string, i.e. true: the auto-reply would run
        if not isinstance(self.autoreply_enabled, bool) or not isinstance(self.autoreply_text, str):
            _fail("config.toml [autoreply] enabled должен быть true/false (без кавычек), "
                  "а text — строкой в кавычках.")
        if not _is_pause(self.autoreply_interval) or min(self.autoreply_interval) < MIN_AUTOREPLY_INTERVAL:
            _fail(f"config.toml [autoreply] interval: нужно [сек] или [мин, макс], не меньше "
                  f"{MIN_AUTOREPLY_INTERVAL} секунд, а не {self.autoreply_interval!r}.")

    @staticmethod
    def _write_setting(section: str, key: str, value, path: str = "config.toml"):
        """Set section.key to value in config.toml, keeping every other setting (save()
        would reset [limits] to its defaults) and the file's comments.

        Only the single `key = ...` line is rewritten (or added); a layout that line can't
        be found in is rewritten whole."""
        with open(path, encoding="utf-8") as file:
            text = file.read()

        updated = _replace_value_line(text, section, key, _toml_literal(value))
        try:
            written = updated is not None and toml.loads(updated).get(section, {}).get(key) == value
        except toml.TomlDecodeError:
            written = False
        if not written:
            config = toml.loads(text)
            config.setdefault(section, {})[key] = value
            updated = toml.dumps(config)

        shutil.copy2(path, path + ".bak")  # the previous file, to undo the write (copy2 keeps the mode too)
        atomic_file.write(path, updated)  # whole or not at all: the file also holds the bot's admin whitelist

    def set_delay(self, delay: List[int]):
        """Change the delay between actions in config.toml and in this live object."""
        self._write_setting("broadcast", "delay", delay)
        self.delay = delay

    def set_trigger(self, trigger: str):
        """Change the chat campaign's trigger text, in config.toml and live."""
        self._write_setting("broadcast", "trigger", trigger)
        self.trigger = trigger

    def set_messages_count(self, count: int):
        """Change how many messages each worker sends per chat/post (0 = unlimited), in config.toml and live."""
        self._write_setting("broadcast", "messages_count", count)
        self.messages_count = count

    def set_limit(self, key: str, value):
        """Change a [limits] value — a pause (worker_gap, pm_gap, profile_pause: [sec] or [min, max]), or
        cross_project_days or inactive_days (a number, 0 = off) —, in config.toml and live."""
        self._write_setting("limits", key, value)
        setattr(self, key, value)

    def set_daily_cap(self, key: str, value: List[int]):
        """Change a per-account daily cap (DAILY_CAPS: [n], [0] = unlimited, or [min, max]; one number written as a
        number), in config.toml and live."""
        self._write_setting("limits", key, value[0] if len(value) == 1 else value)
        setattr(self, key, value)

    @staticmethod
    def ensure_config(path: str = "config.toml"):
        """First run of a session script: create config.toml (and the .env API keys) interactively, then exit.

        Called only from the session scripts (sessions/); the bot never triggers the wizard.
        """
        if os.path.exists(path):
            return

        Settings.initial_setup()
        sys.exit()

    @staticmethod
    def save(
        delay: List[int],
        messages_count: int,
        trigger: str
    ):
        config = dict(
            broadcast=dict(
                delay=delay,
                messages_count=messages_count,
                trigger=trigger
            ),
            limits=LIMIT_DEFAULTS
        )

        with open("config.toml", "w", encoding="utf-8") as file:
            toml.dump(config, file)

    @staticmethod
    def initial_setup():
        console.print(
            "[bold yellow]Первичная настройка[/]",
            justify="center"
        )

        print()

        if not os.environ.get("TG_API_ID") or not os.environ.get("TG_API_HASH"):
            console.print(
                "[bold blue]Сессии[/]",
                justify="center"
            )

            print()
            api_id, api_hash = Settings.setup_sessions()

            # secrets go to .env, not config.toml
            set_key(".env", "TG_API_ID", str(api_id))
            set_key(".env", "TG_API_HASH", api_hash)

        console.print(
            "[bold blue]Рассылка[/]",
            justify="center"
        )

        print()
        delay, trigger = Settings.setup_broadcast()

        Settings.save(
            delay,
            0,
            trigger
        )

    @staticmethod
    def setup_sessions() -> Tuple[int, str]:
        api_id = console.input("[bold white]Введите API ID: [/]")

        while not api_id.isdigit():
            api_id = console.input("[bold white]API ID должен быть числом: [/]")

        api_hash = console.input("[bold white]Введите API hash: [/]")

        return int(api_id), api_hash

    @staticmethod
    def setup_broadcast() -> Tuple[List[int], str]:
        while True:
            parts = console.input("[bold white]Задержка между отправками (например 1-3): [/]").split("-")
            # [sec] or [min, max] only: Settings() rejects any other delay at the next start
            if 1 <= len(parts) <= 2 and all(part.strip().isdigit() for part in parts):
                delay = [int(part) for part in parts]
                break

        trigger = console.input("[bold white]Триггер — текст, после которого аккаунты начнут рассылку: [/]")

        return delay, trigger


