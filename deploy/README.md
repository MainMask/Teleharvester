# deploy/ — running Teleharvester on a VPS under systemd

The wiring for keeping the control bot running 24/7 (as Telemirror's `deploy/`).
Built for bare-metal Ubuntu with systemd — the only supported deployment.

## What's inside

| File | Purpose |
|---|---|
| `bootstrap.sh` | installer (idempotent): the `teleharvester` user + units + journal |
| `systemd/teleharvester-bot.service` | the control bot (`python -m bot`), 24/7, with a watchdog |
| `systemd/teleharvester-alert@.service` | `OnFailure=`: tells the bot's admins (through the Bot API) that a unit gave up |
| `systemd/journald.conf.d/teleharvester.conf` | `SystemMaxUse=500M` — the journal won't fill up `/var` |

## Requirements

- Ubuntu + systemd.
- The repo at `/opt/teleharvester` (the units' paths are fixed), owned by the
  `teleharvester` system user — `bootstrap.sh` creates the user and hands it the repo.
- Python 3.13 through [uv](https://docs.astral.sh/uv/), installed where the
  `teleharvester` user can run it:
  `UV_PYTHON_INSTALL_DIR=/usr/local/lib/uv-python uv python install 3.13`.
- `.env` and `config.toml` at the repo root (see the main README → Configuration).

## Installation

```bash
git clone https://github.com/MainMask/teleharvester.git /opt/teleharvester
cd /opt/teleharvester
sudo deploy/bootstrap.sh          # the teleharvester user, units, journal — the repo is now its own
sudo -u teleharvester env UV_PYTHON_INSTALL_DIR=/usr/local/lib/uv-python \
    uv venv --python 3.13 .venv
sudo -u teleharvester uv pip install --python .venv/bin/python -r requirements.txt
sudo -u teleharvester cp .env.example .env && sudo chmod 600 .env    # then fill it in
sudo -u teleharvester cp config.toml.example config.toml
systemctl enable --now teleharvester-bot
journalctl -u teleharvester-bot -f
```

Then check the whole installation (also ⚙️ Настройки → 🩻 Диагностика in the
bot): `.env`, the bot's token, `config.toml`, the units, the bot's service,
the projects' workers and proxies, the disk. Read-only; exit code 1 when
something is ❌.

```bash
sudo -u teleharvester .venv/bin/python -m modules.selfcheck
```

Units are root-owned copies, not symlinks into the repo: a unit file the
`teleharvester` user could edit would run as whatever user it says.

Anything that writes into the repo by hand (`git pull`, a session import) runs
as `sudo -u teleharvester …`: a file root creates there is one the bot can't read.

## How it stays up 24/7

| Failure | What happens |
|---|---|
| Crash | `Restart=on-failure`, 5 s later |
| Hung event loop (alive, answering nothing) | the bot pings `WatchdogSec=120` from its loop (`bot/services/watchdog.py`); no ping for 2 min → killed and restarted |
| A config error (exit 1 at start) | restarted 5 times in 5 min, then `failed` → `OnFailure=teleharvester-alert@` tells the admins; fix it, then `systemctl reset-failed teleharvester-bot && systemctl start teleharvester-bot` |

## Updating

```bash
cd /opt/teleharvester && sudo -u teleharvester git pull
sudo deploy/bootstrap.sh           # only if deploy/ changed: units and the journal limit are copies
systemctl restart teleharvester-bot
```

The selfcheck says when `bootstrap.sh` is due (⚠️ Юниты systemd: отличаются …,
❌ … не установлены).
