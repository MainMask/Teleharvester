"""modules/selfcheck.py: each check's verdicts (no real systemd, network or projects)."""
import re
import shutil
from pathlib import Path

from modules import selfcheck
from modules.selfcheck import FAIL, OK, WARN, Check

REPO = Path(__file__).resolve().parent.parent


def test_units_are_the_ones_bootstrap_installs():
    script = (REPO / "deploy" / "bootstrap.sh").read_text(encoding="utf-8")
    listed = script.split("\nUNITS=(", 1)[1].split(")", 1)[0]
    assert tuple(re.findall(r"teleharvester[\w@.-]+", listed)) == selfcheck.UNITS
    assert all((REPO / "deploy" / "systemd" / u).is_file() for u in selfcheck.UNITS)


def test_env_placeholders_and_admins(monkeypatch):
    monkeypatch.setattr(selfcheck, "raw_admins", lambda path: [111])  # as config.toml gives them
    monkeypatch.setenv("TG_API_ID", selfcheck.EXAMPLE_API_ID)  # left from .env.example
    monkeypatch.setenv("TG_API_HASH", selfcheck.EXAMPLE_API_HASH)
    monkeypatch.setenv("WARMUP_2FA_PASSWORD", "x")
    assert [c.what for c in selfcheck.check_env() if c.status == FAIL] == ["TG_API_ID", "TG_API_HASH"]
    monkeypatch.setenv("TG_API_ID", "12345")
    monkeypatch.setenv("TG_API_HASH", "f" * 32)
    assert selfcheck.check_env() == [Check(OK, ".env и админы", "заданы")]
    monkeypatch.setattr(selfcheck, "raw_admins", lambda path: ["@me"])  # not an id
    monkeypatch.delenv("WARMUP_2FA_PASSWORD")
    assert {c.what: c.status for c in selfcheck.check_env()} == {"WARMUP_2FA_PASSWORD": WARN, "Админы бота": FAIL}


def test_unit_files_are_compared_with_the_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(selfcheck, "SYSTEMD_DIR", tmp_path)
    (check,) = selfcheck.check_units()
    assert check.status == FAIL and "bootstrap.sh" in check.hint
    for unit in selfcheck.UNITS:
        shutil.copyfile(REPO / "deploy" / "systemd" / unit, tmp_path / unit)
    assert selfcheck.check_units() == [Check(OK, "Юниты systemd", f"все {len(selfcheck.UNITS)} установлены")]
    (tmp_path / "teleharvester-bot.service").write_text("[Unit]\n")  # changed in the repo since bootstrap
    (check,) = selfcheck.check_units()
    assert check.status == WARN and "teleharvester-bot.service" in check.hint


def test_the_bot_its_service_and_the_disk(monkeypatch):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    assert selfcheck.check_bot()[0].status == FAIL
    monkeypatch.setenv("BOT_TOKEN", "1:x")
    monkeypatch.setattr(selfcheck, "_get", lambda url: (200, b'{"result": {"username": "harvest_bot"}}'))
    assert selfcheck.check_bot() == [Check(OK, "Бот @harvest_bot", "отвечает")]
    monkeypatch.setattr(selfcheck, "_get", lambda url: (401, b""))
    assert "не принял" in selfcheck.check_bot()[0].hint

    monkeypatch.setattr(selfcheck, "_show", lambda unit, *p: {"ActiveState": "failed"})
    (check,) = selfcheck.check_service()
    assert check.status == FAIL and "failed" in check.hint

    usage = type("U", (), {"free": 100 * 1024 ** 2})()
    monkeypatch.setattr(selfcheck.shutil, "disk_usage", lambda path: usage)
    assert selfcheck.check_disk()[0].status == FAIL


def test_summary_counts_but_the_switched_off():
    checks = [Check(OK, "a"), Check(OK, "b"), Check(WARN, "c"), Check(selfcheck.OFF, "d")]
    assert selfcheck.summary(checks) == "✅ 2 · ⚠️ 1 · ❌ 0"
