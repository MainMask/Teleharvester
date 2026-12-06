# teleharvester

Operating pools of Telegram accounts (Telethon) from a Telegram control bot, one pool per project:
scraping channels and groups, DM mailings and follow-ups with per-recipient statistics, chat and comment
campaigns, inviting, reactions, polls, reports, account warmup and session security.

![Python](https://img.shields.io/badge/python-3.11%2B-blue)

> **Disclaimer.** For educational use and for accounts and chats you own or are authorized to act on.
> Bulk messaging, campaigns and reports may violate Telegram's Terms of Service and local law.
> You are solely responsible for how you use it.

## Features

- **Projects.** Each project has its own worker accounts, proxies, base, mailing statistics and contacts ledger.
- **Accounts.** Import by phone, tdata or `.session` (+ `.json`); purchase batches with cost and survival stats;
  @SpamBot status checks; profile management; 2FA, session reissue and a reserve session.
- **Warmup.** Day-by-day setup (security, profile) and light activity before an account starts working.
- **Proxies.** Per-project pool, matched to the account's phone country; health and expiry checks
  (proxy6.net API supported); separate proxies for restricted workers.
- **Scraping.** Posts, comments, reactors and group members to Parquet; resumable; gap verification and
  offline analysis tools.
- **Outreach.** DM mailing, follow-ups, A/B tests, daily autopilot, inbox, lead funnel, auto-reply, stop list.
- **Results.** Hypotheses (HADI) with confidence intervals, costs, payments (manual or Toolsy sync), ROI,
  best sources and hours, Markdown report.
- **Activity.** Comments (incl. watching new posts), chat broadcasts, joins, reactions, poll votes, invites, reports.
- **Service.** Daily digest, daily restriction and 2FA checks, weekly backup to the admins.

## Safety mechanisms

- Daily per-account caps with a ramp for new accounts and for accounts after a restriction.
- No outreach from accounts younger than 30 days, not warmed up, or without a proxy.
- Workers act in turn with randomized pauses; a worker's daily messages are spread over hours.
- Flood quarantine, automatic pause of workers with poor metrics, run stop on mass restrictions.
- Stop list and refusals shared by all projects; cross-project cooldown for the same recipient.

## Installation

```bash
git clone https://github.com/MainMask/teleharvester.git
cd teleharvester
pip install -r requirements.txt
```

## Configuration

| File | Contents |
|---|---|
| `.env` | Secrets: `TG_API_ID`, `TG_API_HASH`, `BOT_TOKEN`, `WARMUP_2FA_PASSWORD`; optional `PROXY6_API_KEY`, `TOOLSY_API_KEY`. See [`.env.example`](.env.example). Keep it private (`chmod 600`). |
| `config.toml` | Behaviour. Copy [`config.toml.example`](config.toml.example). Most values are also editable in the bot (⚙️ Настройки). |

Key settings:

| Key | Default | Meaning |
|---|---|---|
| `[bot] admins` | `[]` | Telegram user IDs allowed to use the bot (`BOT_ADMINS` overrides). |
| `[limits] per_account_daily` | `15` | DMs per account per day; a number or a range `[min, max]`. |
| `[limits] invite_per_account_daily` | `20` | Invites per account per day. |
| `[limits] contacts_per_account_daily` | `30` | Contact adds per account per day. |
| `[limits] followup_per_account_daily` | `5` | Follow-ups per account per day, within `per_account_daily`. |
| `[limits] comments_per_account_daily` | `0` | Post comments per account per day. |
| `[limits] worker_gap` | `[60, 180]` | Pause (s) between one worker's actions. |
| `[limits] pm_gap` | `[600, 1200]` | Pause (s) between one worker's DMs. |
| `[limits] profile_pause` | `[60, 180]` | Pause (s) between accounts for profile changes. |
| `[limits] cross_project_days` | `30` | Days a recipient of one project is skipped by others. |
| `[limits] inactive_days` | `0` | Skip recipients offline longer than N days. |
| `[autoreply] enabled`, `text`, `interval` | `true`, `""`, `[600, 1200]` | Default auto-reply for projects; reply check interval (s). |

`0` means unlimited / off. Each write from the app keeps the previous file as `config.toml.bak`.

## Usage

```bash
python -m bot                            # control bot
python sessions/add_session.py           # add an account from the terminal
python sessions/login.py [file.jsession] # login codes received in the last 15 minutes
```

- Bot commands: `/start`, `/status`, `/cancel`. Menu structure: [`modules/registry.py`](modules/registry.py).
- One process per folder (lock in `tmp/`): stop the bot before running a session script.
- Each project runs one account-based job at a time; projects run in parallel.

### Accounts

| Location | Role |
|---|---|
| `projects/<id>/sessions/` | Project workers (`.jsession` with metadata and proxy, or `.session`); dead ones in `inactive/`. |
| `sessions/` | Free accounts, not assigned to a project. |
| `personal_sessions/` | Personal accounts, used only for scraping, shared by all projects. |

Proxies: `projects/<id>/proxies.txt`, one per line, `scheme://[user:pass@]ip:port` (`socks5`, `socks4`, `http`),
up to 5 accounts per proxy.

### Content

Profile and warmup content per region: `assets/content/<ru|en>/` — `names.txt`, `usernames.txt`, `bios.txt`,
`channels.txt`, `bots.txt`, `stickers.txt`, `notes.txt`, `photos/`, `music/`.

### Scraping

- Sources: `@name`, `t.me/name`, `t.me/+hash`, numeric IDs, forum topics (`t.me/name/42`).
- Output: Parquet in `assets/databases/` (Excel export available).
- Access hashes are valid only for the scraping account: scrape with a project worker for a usable base.
- Over ~150–200 communities in one run may trigger a 24-hour soft ban.

## Data

| Path | Contents |
|---|---|
| `projects/<id>/` | Project workers, proxies, mailing logs, contacts ledger, settings. |
| `stats/` | Shared state: projects list, daily counters, stop list, check results. |
| `assets/databases/` | Scraped bases. |

Git-ignored: `.env`, `config.toml`, session files, `projects/`, `stats/`, `session_import/`, `assets/` except content lists.

## Backups

Weekly at 04:00 every admin receives a ZIP with `projects/`, `sessions/`, `stats/` and `config.toml`
(not included: `.env`, `personal_sessions/`, `assets/`). The archive holds session keys and 2FA passwords — store it securely.

Restore: stop the service, unpack into the bot's folder, put `.env` back, start the service, re-add personal accounts.

## Deployment (systemd)

The repo lives at `/opt/teleharvester` (the unit's paths are fixed) and runs as the `teleharvester` system
user, which owns the repo. Python 3.13 comes from [uv](https://docs.astral.sh/uv/), installed where that user
can run it: `UV_PYTHON_INSTALL_DIR=/usr/local/lib/uv-python uv python install 3.13`.

```bash
git clone https://github.com/MainMask/teleharvester.git /opt/teleharvester
cd /opt/teleharvester
sudo deploy/bootstrap.sh          # the teleharvester user, the unit — the repo is now its own
sudo -u teleharvester env UV_PYTHON_INSTALL_DIR=/usr/local/lib/uv-python \
    uv venv --python 3.13 .venv
sudo -u teleharvester uv pip install --python .venv/bin/python -r requirements.txt
sudo -u teleharvester cp .env.example .env && sudo chmod 600 .env                  # then fill it in
sudo -u teleharvester cp config.toml.example config.toml
systemctl enable --now teleharvester-bot
journalctl -u teleharvester-bot -f
```

The unit is a root-owned copy, not a symlink into the repo: a unit file the `teleharvester` user could edit
would run as whatever user it says. Includes `Restart=on-failure` and a watchdog (`WatchdogSec=120`).

Anything that writes into the repo by hand (`git pull`, a session import) runs as `sudo -u teleharvester …`:
a file root creates there is one the bot can't read.

Updating:

```bash
cd /opt/teleharvester && sudo -u teleharvester git pull
sudo deploy/bootstrap.sh          # only if deploy/ changed: the unit is a copy
systemctl restart teleharvester-bot
```
