# teleharvester

A tool for operating pools of Telegram accounts (Telethon), one pool per project: DM mailings with
per-recipient statistics, chat and comment campaigns, joining and inviting, reactions, poll votes,
moderation reports, profile and session management, and a channel/group scraper with offline analysis.
It is controlled from a Telegram control bot; a few session scripts add accounts and read login codes from the terminal.

![Python](https://img.shields.io/badge/python-3.11%2B-blue)

> **Disclaimer.** For educational use and for accounts and chats you own or are authorized to act
> on. Bulk messaging, campaigns and moderation reports may violate Telegram's Terms of Service and
> local law. You are solely responsible for how you use it.

## Features

The bot's menu (Russian labels) is described in [`modules/registry.py`](modules/registry.py); its functions
are discovered from [`functions/`](functions/). ⚠️ marks actions that may get a worker limited by Telegram, in the
screen's description of its buttons (the buttons themselves stay short).

All the work is a project's: each project has its own worker accounts, proxies, mailing statistics
and contacts ledger, and its card holds everything done with them. The main menu has three items, in one row:

| Section | Functions |
|---|---|
| **📁 Проекты** | The projects. A project's card sums it up and opens its screens: in the order of the work — **🤖 Аккаунты** (below: nothing runs without them), **📥 Сбор** (channels, scrape, top-up, group members, verification, analysis), **🎯 База** (the base's people and files, list upload, the whole base as a file, clear), **📣 Рассылки** (add to contacts, DM mailing, follow-up; ✈️ Автопилот), **📮 Входящие** (who waits for an answer; 🗂 Воронка, 📬 Автоответ), **📈 Итоги** (what the mailings brought: the economy, payments, the best sources and hours, the report; 🧪 Гипотезы) —, then **💬 Активность** on its workers, below, and **🛠 Управление** (region, rename, delete); see [Projects](#projects). |
| **📊 Задачи** | Every project's running jobs in one message: progress, **⏹** for each that can be stopped, **🔄 Обновить** (bot only; same as `/status`). |
| **⚙️ Настройки** | Under **Паузы** the action delay, the profile pause and **🔀 Между проектами** (how many days no other project writes to a person one project wrote to, see [Worker rules](#worker-rules)), under **Дневные лимиты на аккаунт** the per-account daily caps (DMs, invites, contacts, comments, follow-ups), each value on its button — for all projects, written back to `config.toml`. The chat campaign's trigger and messages per worker are asked by **🔔 В чат по слову** itself and saved there. |

A project's screens, on its own workers:

| Screen | Functions |
|---|---|
| **🤖 Аккаунты** | The workers' count and warmup; its screens below. |
| **➕ Добавить** | Adding accounts: **🤖 Воркер по номеру**, **👤 Личный по номеру** (all the projects', scrapes only), **📎 Из файлов** (tdata, `.session`), **🆓 Из свободных** (accounts in no project); details under «Adding accounts» below. Each flow ends with ⬅️ back here. |
| **📋 Список** | The accounts' checks, with workers only: **📡 Опросить** (every worker asked for its profile: name, username, Premium, its last @SpamBot status, the numbers' countries) and **🩺 SpamBot** (the @SpamBot status check); **↪️ Перенести** (moving workers to another project, with workers only) and **🏷 Партии** (below). Then the project's accounts by category — 🆕 new, 🌡 warming, ✅ warmed, 🚧 failed (with the error), ⛔ permanently restricted, ⏸ paused from the mailing by their numbers (see [Worker rules](#worker-rules); its card says why and has **▶️ Вернуть**), 💀 dead (`sessions/inactive/`; each with its cause, as the @SpamBot check found it — a ban, or a logout: the session ended, revoked or its key used from two IPs at once, `AUTH_KEY_DUPLICATED`, so only a new login brings it back — and the split in the heading; none for the ones found before causes were kept): a category's accounts, each with its age (🎂, see [Warmup](#warmup)), with their cards (login codes, the age; a dead one has none), **📦 Скачать ZIP** of their session files, **🗑 Удалить** (the files and their state; the accounts are not logged out; busy ones are skipped). **👤 Личные** — the personal accounts' cards (login codes, removal); **📦 Все аккаунты** — a ZIP of all the session files. A ZIP asks its format first: **.session + .json** (Telethon's SQLite session and the app, device, account and 2FA password it was used with — a `.session` worker's has the session only — what other software takes, and what **➕ Добавить → 📎 Из файлов** reads back) or **.jsession** (the bot's own, with the proxy: a backup for this bot). Either holds the bot's own keys: an account run here and elsewhere at once may have its session ended by Telegram. Only what there is is offered (a category with accounts, the ZIP with files). |
| **🔥 Прогрев** | Warming the project's accounts up before work, day by day; see [Warmup](#warmup). |
| **🪪 Профиль** | Name, username, bio, photo, remove profile channel — applied one account at a time with `profile_pause`; the lists offered are the project's region's ([Content](#content)). |
| **🔐 Безопасность** | Set 2FA password, terminate other sessions, hide last seen, hide the phone number (new workers get it and the last seen hidden, with no personal channel, when added), clear dialogs. |
| **💬 Активность** | Every worker of the project on one target: DM to one recipient; comments, a pair as the chat's: **🗨 Под пост** (every worker under one post) and **🆕 Под новые посты** (under the new posts of watched channels: the project's channels or a typed list; N comments a post, each by another worker, a pause of X–Y minutes before each; a job until ⏹ — the project's other jobs wait meanwhile, and a channel whose discussion is for members only needs 🚪 Вступить first; kept in the project's `watch.json`, continued after a bot restart, the posts missed meanwhile commented only if under 3 hours old, the comments still waiting their pause at the stop not written; the comments' message may be a .txt of variants, one a line, both in 🗨 and 🆕: each comment takes one, none twice under a post before every one has); instant and trigger-based chat broadcasts; join chat, reactions (set, or each worker's own taken off), poll vote, inviting members of one chat to another; report a post (**🚩 На пост**) or an account (**📛 На аккаунт**). |

## Installation

Requires Python **3.11+**.

```bash
git clone https://github.com/MainMask/teleharvester.git
cd teleharvester
pip install -r requirements.txt
```

## Configuration

| File | Contents |
|---|---|
| `.env` | Secrets: `TG_API_ID`, `TG_API_HASH`, `BOT_TOKEN`, optionally `PROXY6_API_KEY`, `TOOLSY_API_KEY`. See [`.env.example`](.env.example). Environment variables take precedence. Keep it private (`chmod 600`). |
| `config.toml` | Behaviour. See [`config.toml.example`](config.toml.example). Copy it to `config.toml`, or run a session script once: it creates it and asks for the API ID/hash (from <https://my.telegram.org>) if `.env` lacks them. |

Key `config.toml` settings:

| Key | Default | Meaning |
|---|---|---|
| `[broadcast] delay` | — | Pause between a worker's actions, `[min, max]` s. |
| `[broadcast] trigger`, `messages_count` | — | Trigger phrase and per-chat message cap for chat/comment campaigns (`0` = until stopped); the bot asks for them at each run and saves them here. |
| `[limits] per_account_daily` | `30` | DM mailing messages per account per day (`0` = unlimited). |
| `[limits] account_pause` | `[30, 60]` | Pause when the mailing switches accounts. |
| `[limits] profile_pause` | `[60, 180]` | Pause between accounts for profile changes. |
| `[limits] invite_per_account_daily`, `contacts_per_account_daily` | `0` | Daily invite / contact-add caps. Contacts: the next account continues. Invites: each worker gets its own share of the members, and a worker at its cap skips the rest of its share for that run. |
| `[limits] followup_per_account_daily` | `10` | Daily 🔁 Дожим cap (`stats/followup_limits.json`), within `per_account_daily`: a follow-up counts towards both, so the rest of a worker's day is the new people's. `0`: only `per_account_daily`. |
| `[limits] cross_project_days` | `30` | Days a mailing and a follow-up leave out whom another project wrote to (see [Worker rules](#worker-rules)); `0`: off. |
| `[limits] comments_per_account_daily` | `0` | Daily post-comment cap, 🗨 and 🆕 counted together (`stats/comments_limits.json`). 🗨: a worker at its cap stops; 🆕: it is skipped under the posts until the next day, the next worker comments. A change in ⚙️ applies to the runs started after it, and to a running 🆕 from its next check. |
| `[autoreply] enabled`, `text`, `interval` | `true`, `""`, `[600, 1200]` | Bot only: replies once to people who answer a mailing (their messages are forwarded to the admins either way, once the project has mailed anyone). `enabled` and `text` are the default of a project that has not set its own (**📮 Входящие → 📬 Автоответ**, `projects/<id>/autoreply.json`); `interval` ([sec] or [min, max], ≥ 60 s) is shared: each worker is checked on a timer of its own, a random time within it each time (a bare number: a fixed period) — and one in a live dialog (someone answered it, or an admin answered from it with ✍️) every 1–2 min for an hour after that; the projects are checked side by side, so one's dead proxies don't delay another's replies. Empty text disables it. |
| `[bot] admins` | `[]` | Telegram user IDs allowed to use the bot (`BOT_ADMINS` overrides). |

Every write from the app keeps the previous file as `config.toml.bak`. Legacy configs with
`[sessions]` or `[bot] token` are rejected at startup; move those values to `.env`.

## Accounts

- **Workers** — each project's own, in `projects/<id>/sessions/`: `.session` (Telethon `StringSession`)
  or `.jsession` (JSON with account, app and proxy metadata). An account is in one project only: a number
  or a tdata already a worker elsewhere is refused.
- **Free accounts** — `sessions/`: workers in no project (the shared pool from before projects had their
  own accounts lands here). None of them works until it is moved into a project: **➕ Добавить → 🆓 Из
  свободных**, several at once by ticks (✅/⬜, ☑️ Все). **🤖 Аккаунты → 📋 Список → ↪️ Перенести** moves the ticked
  workers into another project, or back to the free ones; their @SpamBot restrictions and proxies go with
  them, and one busy with a job stays. Only `.jsession` accounts are moved from the menu.
- **Personal accounts** — `personal_sessions/`: same format, used for scraping only, never as workers;
  shared by all projects (one scrape at a time on each).

Adding accounts (bot: a project's **🤖 Аккаунты → ➕ Добавить**; or the scripts, which ask for the project and
don't run while the bot does):

```bash
python sessions/add_session.py           # worker or personal account by phone, tdata, or a free one
python sessions/login.py [file.jsession] # login codes received in the last 15 minutes
```

- **From files** (bot: **➕ Добавить → 📎 Из файлов**; `sessions/add_session.py` → [3]): accounts as sellers give them,
  each made the project's `sessions/<phone>.jsession` on one of its proxies. An account already the project's is
  left as is; one that is a worker elsewhere or a personal account is refused. The bot asks the batch first —
  `3000 ПродавецX`, its price and name (or the name alone), or **⏭ Без партии**: the price goes to the project's
  💸 Расходы («аккаунты: ПродавецX»), the accounts imported then are the batch's (`stats/batches.json`). **🤖 Воркер по
  номеру** asks it too, the number's own price (`50 ПродавецX`): kept once the login is through.
- **🏷 Партии** (📋 Список's button): the workers of every project, free and dead ones too, by their batch — the
  accounts of none by the day they were added: how many work now, ⛔ restricted for good, 💀 dead, how many still
  worked 7 and 30 days after they were added (neither dead nor restricted by then; the @SpamBot check notes the day of
  each; a death before that was kept is left out of these), their sends and leads in every project's mailings, the
  share of their answers that were refusals and of their sends never read in 7 days, how many are ⏸ paused, and,
  with a price, an account's, 1000 sends' and a lead's cost: which seller to buy from.
  - **tdata** — a Telegram Desktop `tdata` folder: in the bot a ZIP of it (≤ 20 MB, ≤ 100 MB unpacked), for the
    script `tdata_import/<name>/tdata` (marked `.imported` once done). Its 2FA password, optionally, in a `.txt`
    beside it: one named so — `Пароль 2фа.txt`, `2fa.txt`, `twoFA.txt`, `password.txt`… — or the only `.txt`
    there, holding `<label>: <password>` or the password alone; without one the bot asks for it. A changed
    password is written back into that `.txt`.
  - **.session** — Telethon `.session` files (SQLite), each optionally with a `.json` of the same name (`app_id`,
    `app_hash`, `device`, `sdk`, `app_version`, `lang_pack`, `system_lang_pack`, `twoFA`, `register_time`): the
    `.json`'s app and device are presented (a random official one without it); its `register_time` (Unix seconds or
    milliseconds, or an ISO date) is kept as the account's registration date (see [Warmup](#warmup)). In the bot send a `.session` with its `.json` at
    once (selected together) or a ZIP of them; for the script put them in `session_import/` (moved to
    `imported/` once done).
  - The bot takes several files at once — the `.session` ones first, then the tdata ones in turn — and after them
    waits for the next ones: no ➕ Добавить again for each account.
- **Proxies.** Each project's own list, `projects/<id>/proxies.txt` (set with **🌐 Прокси → 📤 Загрузить список**), one per line,
  `scheme://[user:pass@]ip:port` (`socks5`, `socks4`, `http`), up to 3 accounts per proxy; the project's
  new accounts take theirs from it. Personal accounts use no proxy.
  Optionally, `projects/<id>/proxies_restricted.txt` (the second step of **📤 Загрузить список**): proxies for the
  permanently restricted workers, no cap per proxy, none of the pool's. They stay workers (they still answer
  replies and can scrape) but leave the pool, so its places go to new accounts and no fresh account shares
  an IP with a restricted one. After each status check the bot offers **🌐 Пересадить** for a day: the
  restricted ones go onto these proxies, the ones clean again back into the pool (or
  stay, reported, while it is full); the other workers keep their proxies, and one busy right now (a scrape,
  a login) is left for the next check. **🗑 Не отделять** at that step
  drops the list and brings them back into the pool. Any other worker not on a pool
  proxy (clean again, its list replaced, or moved here from another project) is offered back into it too.
- **Proxies by country.** Each account works through a proxy of its number's country (+7 Russia and Kazakhstan,
  +1 the USA and Canada told apart). A proxy's country is that of its exit IP, as Telegram sees it: `ipinfo.io`
  asked through the proxy itself (it sees the proxy's exit IP, no account), kept in
  `projects/<id>/proxies_geo.json` (a password as a short hash only: two proxies differing by it alone — a
  provider picking the country by the password — are two); one that could not be told is asked again 6 h later, and the
  accounts on it are left as they are (it may well be their country). A new account takes a proxy of its country
  first when its number is known (by phone; a `.session` whose `.json` or file name holds it): the pool's countries
  are found before it is given one. After a list in 🌐 Прокси, a `.session` or tdata import and a login by phone, the bot goes
  over all the pool's accounts: one already on a proxy of its country stays, the others move onto the least used
  proxy of theirs with a place (≤ 3 accounts), two on each other's full proxies swap; one with no such place stays
  where it is and is told («⚠️ Нет свободного прокси своей страны: 🇷🇺 RU — 4») so proxies of that country can be
  added. The restricted ones on their own proxies, `.session` workers (no proxy kept) and the ones in use right now
  (a scrape, a login code) are left. No account is moved onto a proxy that did not answer at its last check (a new
  account takes a live one first, a dead one only when no other has a place), and one on such a proxy moves onto a
  live one of its country with a place — never onto another country's: else it stays, told («❌ На неотвечающих
  прокси остались…»).
- **🌐 Прокси** (🤖 Аккаунты' screen): the pool and the restricted workers' proxies, each with its country's flag,
  its state — ✅ Telegram reached (its ping in ms), ⚠️ the proxy answers but Telegram does not, ❌ no answer, ❔ not
  checked —, its term (⏳ days left, ⛔ expired) and its accounts (👥 2/3). Over the list: each country's accounts
  against its live proxies («🇰🇿 Казахстан: прокси 0 (+❌ 1) · аккаунтов 4 → не хватает 2 прокси 🇰🇿»), the accounts not on their
  country's proxy, the proxies sharing one exit IP (Telegram sees their accounts as one address), the terms ending
  in ≤ 3 days. A proxy's card: its country, provider (ISP), exit IP, last check, term and accounts, ⚠️ on one of
  another country. **📶 Проверить** checks every proxy now through itself (`ipinfo.io/json` and a connection to a
  Telegram data centre) and then moves the accounts off the dead ones; the bot does the same once a day by itself and
  tells every admin only what is new since it last told (a proxy dead, without Telegram or ending, proxy6.net's terms not
  got, accounts moved; kept in `projects/<id>/proxies_alerted.json`). The terms: proxies bought on proxy6.net get theirs from its API (`PROXY6_API_KEY` in
  `.env`, at each check); others' are typed in with **📅 Срок** — `30` (days) or `15.12.2026` for every proxy
  but proxy6.net's, or a line `ip:port 15.12.2026` per proxy; the accounts are not moved. An account's card shows its
  number's country and its proxy's country, state and term; a category's list, each account's flags («🇷🇺 … ·
  🌐🇷🇺», ⚠️ when they differ).
- Session files put in by hand are read when the bot starts.

## Usage

```bash
python -m bot    # Telegram control bot (needs BOT_TOKEN and [bot] admins)
```

- **Control bot.** The bot only orchestrates; all MTProto actions are performed by the workers.
  Access is limited to `[bot] admins`. Commands: `/start`, `/status`, `/cancel`.
- **Navigation.** One tree of screens (`modules/registry.py`). A project's screen is titled with its path
  (📁 GreenBase › 🤖 Аккаунты › 🪪 Профиль), and each of its buttons carries the project: an older
  message's button acts on its own project, whichever one the chat is in by then (a form under way in
  another project is left). Screens and choices open in place of the message their button is under; a
  prompt for text comes as a new message starting with the function's name, with **✖️ Отмена** — on every
  step, buttons too —, which leads back to the screen the form was started from. Where a value can be left
  out or taken by default, a button says so (**⏭ Без пароля**, **♾ Все**, **♾ Без лимита**,
  **📄 assets/…**); a typed «-» still works. Why a button can't run now (no worker, nothing to work on
  yet, a job in the way, a stale button) is said in a pop-up over its screen. An irreversible action (delete, clear,
  reset) asks first in its screen's place; **✖️ Отмена** brings the screen back; a stale confirmation (an older one,
  or one left too long) does nothing.
- **Jobs.** Each project runs one account-based job at a time, its scraper jobs and analysis in slots of
  their own; projects run side by side, and an account is never used by two jobs at once. Long jobs show
  **📊 Прогресс** and **⏹ Стоп**; each job is named as its button (in **📊 Задачи** too) and ends with a
  summary (workers, successes, errors, elapsed time) and **⬅️** back to the screen it was started from, in
  its own project. A message sent, or a form's last button tapped, while the project's slot is busy is not
  lost: the step stays, to be sent or tapped again once that job is over. A change to a project (its
  channels, name, list, base) ends on the screen it was started from, the result above it.
- **📋 Итоги дня.** At 21:30 every admin gets every project's day in one message: the mailing's sends, answers and
  refusals, payments, the autopilot's runs (and the ones its checks switched off, with why), the workers that died or were restricted for good or ⏸ paused (with why), the proxies dead or
  ending, the people waiting for an answer (📮), the leads' stages marked that day and their ⏰ due (🗂), and the ROI so far (with expenses entered). A project with nothing of these is left out; a quiet day is one
  line. Sent once a day (`stats/digest.json`); a bot started after 21:30 sends that day's at once.
- Only one teleharvester process runs per folder (lock in `tmp/`); stop the service before running
  a session script.

## Worker rules

Applied within each project.

- **Contacts ledger.** *Add to contacts* records which worker added each person
  (the project's `contacts.json`); the mailing writes to that person only from that worker. People without
  a username go to the account whose scrape listed them (access hashes are per account). A base row
  mailed or added to contacts by its username is skipped if that username now belongs to someone else.
- **@SpamBot check** before every mailing and contact run: dead sessions move to
  `inactive/` next to them and their people are reassigned; permanently restricted workers are excluded
  and their people wait until the admin releases them (**Передать контакты**); temporarily
  restricted ones sit the run out.
- **Mid-run failures.** A dead worker's remaining people go to other workers in the same run; a
  restriction or daily cap defers them to the next run. A worker out of contact imports (a phone
  recipient) sits the run out and the next worker takes the number.
- **Unreachable recipients.** A deleted (or Telegram-banned) account and a username nobody has are kept
  in the project's `pm_mailing.json` (`"gone"`, no sends) and skipped by every later mailing, with
  «skip those already messaged» or without. Not kept: privacy refusals, an invalid peer (an older base's
  hash may be another account's), a phone not found, a base row's username nobody has (renamed, not gone). A recipient who blocked the worker can't be told
  apart: Telegram accepts the message, and it counts as sent.
- **Stop list.** Whoever asked not to be written to — their answer says so («не пишите», «спам», «отпишите»,
  «stop»…), or **🚫 Не писать** was tapped under it — is on `stats/stop_list.json`, one for all the projects: no
  mailing nor follow-up writes to them (the mailing says how many it left out), 📇 В контакты doesn't add them, 🤝
  Инвайтинг doesn't invite them (each says how many), ✉️ ЛС человеку refuses one by their @username, and the
  auto-reply doesn't answer them. **↩️ Убрать из стоп-листа** under their notice takes them off.
- **Between projects.** A mailing and a follow-up leave out whom another project's mailing or follow-up wrote to in
  the last N days (⚙️ **🔀 Между проектами**, `[limits] cross_project_days`, 30 by default; 0 — off), by their id or
  @username (the projects' `outreach_sends.jsonl`), before the limit; the run says how many. Within a project, «skip
  those already messaged» does that.
- **⏸ Paused by its numbers.** Before every mailing and follow-up each worker's own last 300 sends in the project (100
  at least, from its last return on) are measured by ✈️ Автопилот's bars — 2% of its people asked to stop, 5% refused or
  asked to stop, half never read it in 7 days —: a worker past one is paused (`projects/<id>/paused_workers.json`) and
  the run says why. A paused worker writes to no one new: it sits the mailing and the follow-up out, its own people
  (contacts) wait for it, the shared ones go to the others; it still answers. Every admin is told of it within 5
  minutes, once (its `"told"`); 📋 Итоги дня and 🏷 Партии show it;
  **▶️ Вернуть** on its card (📋 Список) takes it back, its numbers counted afresh from then.
- **Refusals.** An answer that is a soft no — «не интересно», «нет, спасибо», «не надо», «not interested»…, or a
  request to stop — is a refusal: no auto-reply, and in 🧪 no lead (counted apart, «🙅 отказов N»); **🙅 Отказ** /
  **↩️ Не отказ** under the notice marks or unmarks it by hand (`outreach_refusals.jsonl`).
- **Order.** Workers are ordered by username in the pool and in reports. A base's people go the most recently active
  first (`Last Active`: their latest comment, reaction or message in the scrape; a group member's last time online, as far
  as their privacy shows it), the ones of no known date after them: a limit, and a day's daily caps, take the freshest.
  Before that, once the project's mailings have sends older than 72 h, the people of the sources (the base's `Group`)
  whose people answered more go first: a source's lead rate within 72 h, pulled towards the project's by 50 sends of
  it (a source of a few sends is not taken for the best), a source not mailed yet and a list's line at the project's
  rate; within a source, the freshest first. Once 20 of those sends are paid for, by the revenue per send instead
  (what the mailing is for; too noisy with fewer payments). The mailing names the best sources, and so does 📈 Итоги (each with 30
  sends or more): worth collecting more of. 📈 names the best hours of sending too, by the same measure: ✈️ Автопилот runs at them more often.
- **Settings** (`config.toml`: delays, daily caps) are shared by all projects; the daily caps count per
  account. The auto-reply is each project's own (its default: `config.toml`'s `[autoreply]`).

## Projects

A project is a named audience — a set of channels, or none when its base comes from group members or
an uploaded list — with its own workers, proxies, mailing statistics and contacts ledger in
`projects/<id>/` (named by its id, so a rename moves none of them). Its scraped files live in
`assets/databases/` as `<name>_posts_…`, `<name>_reactors_…` and `<name>_participants_…`; the list is
stored in `stats/projects.json` (backup in `stats/projects.json.bak`). Project names may not contain
`/`, `\` or the file markers (`_posts`, `_reactors`, `_participants`, `_partial`, `_previous`, `_combined`).

The card shows the project's workers and their warmup (🔥 warmed of all, ⛔ restricted, 💀 dead), its base (people,
each once, whom the mailing wrote to, whom the workers added to contacts), channels count, an unfinished scrape or the top-up to
make, and its files count, then each of its screens with what it holds (as every screen lists its buttons); **📥 Сбор** lists its channels and the scrape's files, **🎯 База** the base's people and files (members bases, the list),
**📣 Рассылки** the base with whom the mailing wrote to and whom the workers added to contacts.

| Card screen → button | Description |
|---|---|
| **📥 Сбор → 📢 Каналы** | The project's channels and groups to scrape (**➕ Добавить каналы** while it has none); the new list replaces the old one. |
| **📥 Сбор → ▶️ Скрап** | Scrapes all project channels; resumes an unfinished scrape. |
| **📥 Сбор → ⏩ Дособрать** | Updates the newest scrape from one week before its end to today and merges the result into the project files; replaced files go to `<name>_previous/`. Must run on the account that made the scrape. |
| **📥 Сбор → 👥 Участники** | Adds a group's full member list to `<name>_participants_members.parquet`; a previous base that can't be read is moved to `<name>_previous/`, not overwritten. |
| **📥 Сбор → 🔍 Верификация** | Checks a scrape against the live channel for missed posts. |
| **📥 Сбор → 🔬 Анализ** | Every tool on one screen, each with what it does: t.me links, keyword search, file view, combine, comments table, monthly activity, sample, rebuilding the members base. Combine merges the project's scrapes into `<name>_posts_combined.parquet`, offered on the card like its other posts files (⏩ still continues the newest scrape). |
| **🎯 База → 📄 Свой список** | Adds usernames/phones to `<name>_participants_list.txt` (mailing only). |
| **🎯 База → 📦 Скачать базу** | **📚 Вся база** as one `.csv` (`user_id, access_hash, owner_id, username, name, phone`). The project's base is its files glued as they are used (`modules/project_base.py`): its scrapes' participants, its groups' members and its list, each person once — by ID across the bases (the row whose access hash a worker of the project owns, else one of no known owner, else the newest file's; a missing username taken from another row), and a list's @username a base already has left out. The files stay its sources: a new scrape is in it at once, no copy lies on disk. 🎯 counts its people. |
| **🎯 База → 🧹 Очистить базу** | Moves the members base or the list to `<name>_previous/`, where it can be taken back from. |
| **📣 Рассылки → 📇 В контакты** / **📨 Рассылка** | Add the base to the project's workers' contacts, then mail it: **📚 Вся база** first (the contacts: its people with an ID), or one of its files. With «skip those already messaged» (asked before each mailing), each person is mailed once within the project. A base's mailing asks **🗓 Каждый день?** after its 🧪 step: yes — it goes on by itself every day (✈️ Автопилот), the number of people asked becomes the day's (with «♾ Все», the workers' daily caps — refused without one). |
| **📣 Рассылки → 🔁 Дожим** | One more message to the people the mailing wrote to who never answered: after how many days (2, 3, 5, 7 or typed), to whom — **👁 Прочитали и молчат**, **🙈 Не прочитали**, **📭 Все без ответа** (each with how many there are now) —, its 🧪 hypothesis, **🗓 Каждый день?**, then the message. Each from the worker that wrote to them, in that chat (no other worker, no access hash needed); one who answered meanwhile or whose chat is gone is skipped, and the read or not is checked again there. One follow-up a person; the stop list's are left out; it counts towards the mailing's daily cap and its own within it (⚙️ 🔁 Дожим, 10 by default). A worker's people go by its session file, a `.session` one's too; one whose worker is gone is written to by no one. Its run is in 🧪 like a mailing's (segment «🔁 Дожим: …»): an answer after it counts for it, so its hypothesis shows what it adds. |
| **📣 Рассылки → ✈️ Автопилот** | The project's mailing and follow-up switched on with 🗓 Каждый день: each runs once a day between 10:00 and 21:00 when the project's job slot is free — at an hour the likelier the better the project's sends at it were answered (the sources' measure: the answers within 72 h, smoothed; once an hour has 30 sends — before that, any hour alike; an hour of no sends keeps its chance), a random minute — the follow-up first, then the mailing —, its message forwarded again into the chat that switched it on (from where it was sent to the bot: deleted there, the autopilot goes off), the run's reports there. The mailing goes on to the base's next people, those mailed already skipped, under the same hypothesis (an A/B run with both its texts), and goes off once no one is left; a follow-up day with no one due is quiet. Before each day's run it looks at its last 300 sends under its hypothesis since it was switched on (once there are 100): with 2% of the people on the stop list since, 5% refused or on it, or half never read in 7 days (among those that old: blocked or archived, likely), it is switched off, the reason said in its chat, to the other admins and in that day's 📋 Итоги дня — **🗓 Каждый день** switches it on again. An A/B mailing goes on with the winner alone once its test has one (as 🧪 tells it: 1000 sends a variant and a significant difference), and says so. The screen: what each does, today's time, **⏸ Выключить**. Kept in the project's `autopilot.json`. |
| **📮 Входящие** | Who answered a mailing and waits for an answer by a person: their message came after the worker's last answer typed by an admin (✍️) — the auto-reply is none —, not a refusal, not on the stop list; the longest waiting first, each with its worker, how long they wait and who took them. **✍️** answers from that worker (and takes them off), **✅** takes them off without an answer (answered from the Telegram app, or nothing to answer) — till they write again, **🔖** opens their lead's card (🗂 Воронка). With more than one admin a forwarded reply has **🙋 Беру**: the admin answers them, the others are told. Every 5 minutes, the people waiting longer than 30 min: one message a project with the button to 📮, to every admin — one taken, only to its admin —, once for their messages since the last answer. 📋 Итоги дня says how many wait (`projects/<id>/inbox.json`). |
| **📮 Входящие → 🗂 Воронка** | How far the people who answered went: 💡 Интерес → 🏅 Квалифицирован → 🧾 Ссылка/счёт → 💰 Оплатил (by the payments: a mark or Toolsy) or ❌ Потерян (with why: 💸 дорого, ⏳ не сейчас, 👻 пропал or one typed) — each stage's count, then the leads in work (at a stage, not paid): a due ⏰ first, then the longest at their stage, each with **🔖** its card. A lead's card (**🔖** in 📮, here, or **🔖 Лид** under a forwarded reply): who, its worker, its stage, what they wrote last; the stages (the current one ✅), **⏰ 1 / 3 / 7 дн.** — a reminder of them that day (to the admin who took them with 🙋, else to every admin; once; one set before they paid or were lost is off — set after, «⏳ не сейчас», it stays), **✍️ Ответить**. The stages are logged (`outreach_stages.jsonl`): 🧪 Гипотезы shows each hypothesis's funnel («ответили 40 → 💡 12 → 🏅 7 → 🧾 4 → 💰 2 · ❌ 5 (💸 дорого 3, …)»; a payer counts through every stage), the report puts each dialog's stage by it, 📋 Итоги дня the stages marked that day and the ⏰ due. |
| **📮 Входящие → 📬 Автоответ** | The project's auto-reply: on/off, its text, how many of its workers' mailing recipients answered (in all, a day, a week, per worker; **🔄 Обновить** for the latest). Each worker answers a person once. Once the project has mailed anyone, its workers are checked for replies even with the auto-reply off: what people write is forwarded to the admins with **✍️ Ответить** — an answer typed in the bot, sent by the worker the person answered — and **💰 Оплатил** — the person's payment marked, with its amount or none (a mark again replaces it, 0 takes it off), for 🧪 Гипотезы — and **🚫 Не писать**, the person on the stop list (see [Worker rules](#worker-rules); one who asked to stop is put on it by the check itself, with no auto-reply, and the notice offers **↩️** instead). The screen shows how many are on the stop list. The same check notes which mailing messages were read (two ticks), among each worker's last 100 chats. |
| **📮 Входящие → 🚫 Стоп-лист** | The stop list, one for all the projects: whom no mailing nor follow-up writes to — who asked to stop (put on it by the replies' check) or was marked **🚫 Не писать** under a forwarded reply —, the latest first, each with when and why, 20 a page (◀️ · ▶️); **↩️ N** takes one off. |
| **📈 Итоги** | What the project's mailings brought, over every hypothesis: the sends' numbers in one line (sent, read, answered within 72 h, paid…), the economy against the expenses (**💸 Расходы**, below), the best sources and the best hours of sending; **🧪 Гипотезы** (below) one by one. **💰 Отметить оплату** — a payment of someone mailed who never answered, by their @username or ID. **💳 Оплаты Toolsy** (with `TOOLSY_API_KEY` in `.env`, the Toolsy account's: it sees all its projects; hourly by itself too, every project at once) — the payments taken by Toolsy bots (@toolsy_bot), each payer by their Telegram ID. **🔗 Проекты Toolsy** — whose payments are this project's: the account's Toolsy projects, ✅ by a tap; none chosen — the only one, if the key sees one, else none synced; a person two projects would take goes to the one whose send came later. Per payer: a person's completed payments summed (renewals too), to the last send to them before their first payment if it came within 30 days of it (paid before any send: not the mailing's); a refund takes it off; a synced payment outranks a mark made by hand (one is then not written, and the bot says so). The hourly sync tells every admin each payment new, renewed or refunded (who, the hypothesis, the variant), and once that the payments are not got (a wrong key, Toolsy down) and once that they are again; the screen shows the last sync's time. **📄 Отчёт .md** — every hypothesis with its runs, texts, numbers per worker, the payers (each: the amount, from Toolsy — how soon after the send — or by hand, the variant, answered or not) and the dialogs (what people wrote, the auto-reply, the answers sent with ✍️), the sources' table, and **Экономика** (below), to read or give to an AI. **💸 Расходы** — an expense typed, its amount and a note («3000 20 аккаунтов», «1500 прокси на месяц»; a negative amount corrects one): the screen shows what was spent, the revenue, the ROI and a send's, a lead's (an answer that is no refusal) and a payer's price; the report shares the spending out between the hypotheses and the sources by their shares of the sends (≈) and lists the expenses. |
| **📈 Итоги → 🧪 Гипотезы** | The mailing's hypotheses (HADI): each mailing is put under one at its **🧪** step (an open one, a new one typed, or none). Per hypothesis, a funnel: sent, read (seen by the replies' check), answered within 72 h (any answer but a refusal — those counted apart) among the sends at least 72 h old, the rate with its 95% confidence interval, joined (🔗, by an invite link t.me/+… of the mailing's text — **🚪 Вступления** asks the main account, an admin of that channel or group, who joined, and each join meets the send to that person), paid (💰) with the revenue per send; a note while there are under 1000 such sends or answers may still come. **🆎 Два варианта (A/B)** at the mailing's message step: A, then B (change one thing), or **🏆** the latest test's winner as A (its message forwarded again); each person gets one at random, each worker sends both. A test is its pair of texts (a run again with the same two goes on with it); the card and the report compare each (the two-proportion test): «лучше» only once each variant has 1000 counted sends — before that «предварительно», or how many sends per variant it would take. Its card (**#N**): **🏁 Закрыть** with its verdict and an insight (the autopilot running under it, 🤖, is switched off then, and the message says which), **✏️** its text, **🗑** it while no mailing ran under it. The numbers also show «🙈 не прочитали за 7 дн.» — sends never read in a week: blocked or archived, likely (Telegram takes them as sent). A worker moved to another project: what people answer its earlier sends is not in the report (it is logged in the new project). |
| **🛠 Управление** | **🌍 Регион** — the project's content: the warmup's and 🪪 Профиль's lists ([Content](#content)); **🎨 Значок** — one emoji in place of 📁 before the project's name: in the projects' list, the screens' titles, 📊 Задачи and the notifications (📁 by default, sending 📁 brings it back; not one the bot's sections start with, such as 🔥 or 🌐, nor ⚠️ or ⏸, the bot's own marks); rename (files are renamed too), delete (files are kept; a project with workers is not deleted — move them first). |
| **🤖 Аккаунты** / **💬 Активность** | The project's accounts with their warmup, and the work of its workers on one target (see [Features](#features), [Warmup](#warmup)). |

## Warmup

A project's **🤖 Аккаунты → 🔥 Прогрев** warms its accounts up before they work, one day of it per account a day: the
security and the profile over its days (see below; a step that fails, e.g. terminating other sessions, which Telegram
refuses a new session for 24 h, is tried again the next day); every day, light activity. An account is ✅ warmed once its days are run (**📅 Дней**,
typed, any number from 1, 14 by default; 1 — a single pass) and every setup step is done; a day where no step went through (a flood limit, the profile not read)
is not counted. **▶️ Прогреть** (on top) runs it now; **🗓 Ежедневно** runs it by itself once a day
at a random time between 10:00 and 21:00 when the project's job slot is free (bot only; one still busy at 21:00, or a
bot started later, waits for the next day), reporting to the chat that switched it on. **🧵 Потоков** — accounts warmed at once, typed (any number from 1; each next one after the profile
pause), but never two of one proxy side by side (those without one: the server's address), so at most as many as the
accounts' proxies; the ⚙️ delay between steps. The screen shows whether it runs now and when the daily run is (**🔄 Обновить** redraws it), the accounts by
category and the warmed today / in all; **♻️ Сбросить прогрев** starts every account of the project from day one.

The setup is spread: the security (last seen, 2FA, other sessions — a bought account out of its seller's reach
soonest) alone on the first day, then the profile evenly over the days after, a security step that failed (other
sessions, refused a fresh session for 24 h) tried again along with it — one failing every day holds nothing up: e.g.
14 days, 6 profile steps — about one a day; on the last day (or with a single day), all that is left.

**Account age** (on its card and in 📋 Список; information only — the warmup is the same for all): the seller's
registration date if its `.json` had one, else estimated from its user id (`~`) by the dataset of
[telegram-id-age](https://github.com/Jobians/telegram-id-age) (`modules/telegram_id_dates.json`, MIT) — off by
weeks for accounts of 2013–2023, by 2–3 months (up to 10) for newer ones: a year from five, not a month from three.
An id newer than the dataset is shown as «новый, после ММ.ГГГГ». The bot downloads the dataset from that repository
weekly (5 min after its start, again in 6 h after a failure) into `stats/telegram_id_dates.json` and uses it once
checked — 100+ entries of an id and a date between 2013-08 and today, no fewer, no older and reaching no lower id
than the one in use —, else keeps the one in use, the bundled one its fallback; each check is logged
(`journalctl`). A `.session` worker's file holds no user id: the lists show no age for it.

- **🧩 Шаги** — each step on (✅), off (⬜) or, for username, avatars, bio and music, only while the field is empty
  (🛡, a filled one is kept); 🎲 next to a step — how many or with what chance:
  - setup: name, username (made of the name, `olga_petrova`, `opetrova92`…), avatars (1 or 1–3; the old ones
    removed, each slightly cropped and re-encoded so no two accounts share a file), bio, profile music, a sticker set,
    hide last seen, a random 2FA password (only where there is none; kept in the `.jsession` and `tdata_import/` — a
    `.session` worker, with nowhere to keep it, gets none),
    terminate other sessions;
  - activity: join channels (0–3, 1, 2, 3, 5, 3–7 or 5–10 a day, at most as many as `channels.txt` holds) and read
    them and the joined ones, `/start` a bot, notes in Saved Messages, one pinned.
- The content is the project's region's (**🛠 Управление → 🌍 Регион**, [Content](#content)). A step without content
  is skipped.
- The steps also mark the profile pickers' ledger (`stats/profile_done.json`), so a later 🪪 Профиль run picks the
  rest. Permanently restricted accounts are not warmed; a dead one goes to `sessions/inactive/`.

## Content

What accounts are given — by the warmup and by 🪪 Профиль's «📄 Из …» lists — is one set
per region, the project's (🛠 Управление → 🌍 Регион): `assets/content/ru/` or `assets/content/en/` — `names.txt`,
`usernames.txt` (🪪 Профиль only), `bios.txt`, `channels.txt`, `bots.txt`, `stickers.txt` (a set's short name or
`t.me/addstickers/…` link), `notes.txt` (a line each, `#` comments; the starter lists ship with the repo), `photos/`
and `music/` (`Artist - Title.mp3`; yours). **Upgrading:** move your `assets/bios.txt`, `usernames.txt` and `photos/`
into the region's folder; the old `assets/names.txt` is in `assets/content/en/names.txt`.

## Scraping & analysis

- **Sources:** `@name`, `t.me/name`, `t.me/+hash`, numeric IDs, forum topic links
  (`t.me/name/42`). Private sources are read only if the account is a member. Sources are
  validated on the chosen account before the scrape starts.
- **Dates:** `DD.MM.YYYY` or `YYYY-MM-DD`, inclusive.
- **Output:** Parquet in `assets/databases/` (the analysis tools can also export Excel): posts, reactors (slow: one call per
  reacted message) and a participants base that feeds *Add to contacts* and the mailing. Options:
  comments, reactors, participants, keyword filter, post limit.
- **Participants base:** `ID, Username, Access Hash, Name, Comments, Reactions, Messages, Total, Last Active, Group`
  (+ `Owner ID`): `Last Active` — their latest comment, reaction or message, `Group` — where it was; the most recently
  active first (in UTC). A group members base has `Last Active` too (their last time online, as their privacy shows
  it). The
  report of 🧪 has a table of the sources: each `Group`'s sends, answers and payments. A base built before these
  columns: 🔬 Анализ's rebuilding of the members base makes it again from the posts.
- **Access hashes** are valid only for the account that scraped them; scrape with one of the project's
  workers for a base fully usable by its mailing.
- **Resilience.** `FLOOD_WAIT` is waited out; connection drops are retried. An interrupted run keeps
  a checkpoint in `<name>_partial/` and resumes on the same account (automatically after a bot
  restart). Memory use is bounded regardless of scrape size.
- **Group members** lists up to ~10,000 members directly, the rest via name search; hidden member
  lists and channel subscribers require admin rights.
- **Verification** requires a full (non-keyword) scrape.

Output columns: `Type, Group, Topic ID, Author ID, Author Username, Author Access Hash, Author Name, Content,
Date, Message ID, Author, Views, Reactions, Shares, Media, Url, Comments List` (+ `Comments` count).

Scraping more than ~150–200 communities in one block may trigger a 24-hour soft ban.

## Files

| Path | Purpose |
|---|---|
| `assets/databases/` | Scraped bases (default output). |
| `assets/content/<ru\|en>/` | The content: lists and files for profiles and the warmup (see [Content](#content)). |
| `assets/targets.txt` | Mailing recipients (username/phone per line). |
| `assets/contacts.parquet` | Base for *Add to contacts* (`user_id`, `access_hash`). |
| `projects/<id>/sessions/` | The project's workers (dead ones in `inactive/` inside). |
| `projects/<id>/proxies.txt`, `pm_mailing.json`, `contacts.json` | The project's proxy pool, mailing statistics and contacts ledger. |
| `projects/<id>/outreach.json`, `outreach_sends.jsonl`, `outreach_dialogs.jsonl`, `outreach_reads.jsonl`, `outreach_payments.jsonl`, `outreach_joins.jsonl`, `outreach_refusals.jsonl`, `outreach_stages.jsonl` | The project's hypotheses and mailing runs (an A/B run's two texts with where they were sent to the bot; the invite links), each send (whom, by which worker, its variant and message id), each message of the dialogs after it, both ways, the reads seen, the payments marked, the joins by the links, the refusals marked and the leads' stages (🧪 Гипотезы, 🗂 Воронка). |
| `projects/<id>/proxies_restricted.txt` | Optional: the project's proxies for its permanently restricted workers. |
| `projects/<id>/proxies_geo.json` | Each pool proxy's exit country, as `ipinfo.io` told it (by `scheme://user@ip:port#<password's short hash>`, never the password). |
| `projects/<id>/toolsy.json` | The Toolsy projects whose payments are the project's (🔗 Проекты Toolsy). |
| `projects/<id>/inbox.json` | 📮 Входящие: the people taken off its queue (✅, till they write again) and taken by an admin (🙋); the leads' ⏰ (🗂 Воронка). |
| `projects/<id>/paused_workers.json` | The workers paused from the mailing by their numbers (when, why) and the ones taken back (when: their numbers count from then). |
| `projects/<id>/autopilot.json` | The project's mailing and follow-up that run by themselves daily (✈️ Автопилот): their base, number a day, days, whom, hypothesis, where their message was sent to the bot, the day each last ran. |
| `projects/<id>/proxies_status.json`, `proxies_expiry.json` | Each proxy's last check (state, ping, exit IP, provider, time) and its term (the day, from proxy6.net or typed in), keyed as above. |
| `projects/<id>/warmup.json` | The project's warmup settings. |
| `stats/warmup.json` | Each account's warmup: day, steps done, status, last error (by user id: kept when moved). |
| `session_import/` | `.session` (+ `.json`) files for `sessions/add_session.py`'s import; imported ones in `imported/`. |
| `sessions/` | Free accounts: workers in no project. |
| `stats/account_limits.json`, `invite_limits.json`, `contacts_limits.json`, `followup_limits.json` | Daily per-account counters (mailing, invites, contact adds, follow-ups). |
| `projects/<id>/costs.jsonl` | The project's expenses (📈 Итоги → 💸 Расходы): amount, note, when. |
| `stats/released.json` | Released workers. |
| `stats/digest.json` | The day 📋 Итоги дня last went to the admins. |
| `stats/backup.json` | The day 💾 the backup last went to the admins. |
| `stats/batches.json` | 🏷 Партии: each batch's price, each account's batch, the day it died or was first restricted for good. |
| `stats/restricted.json`, `spambot_status.json` | Results of the last @SpamBot check. |
| `stats/telegram_id_dates.json` | The user id → registration date table as last downloaded and checked (the account's age). |
| `stats/dead.json` | Why the @SpamBot check found each dead worker dead (ban / logout), by its file in `inactive/`. |
| `stats/auto_replies.json` | People who answered a mailing (each auto-replied to once, with the auto-reply on). |
| `stats/stop_list.json` | People who asked not to be written to (all the projects'): by id, with their username, when and how (by their words, or by 🚫). |
| `stats/projects.json` | Projects. |
| `stats/profile_done.json` | Which profile function last changed which worker (the pickers tick the rest). |
| `stats/bot_scrape.json`, `bot_running` | Each project's bot scrape to continue after a restart; a marker telling a crash from a clean stop. |

Git-ignored: `.env`, `config.toml`, session files, `projects/`, `stats/`, `session_import/` and everything in `assets/`
except the content's text lists.

## Backups

At 04:00 every admin gets the bot's data as one ZIP, `teleharvester_backup_YYYY-MM-DD.zip`: `projects/` (each
project's workers, proxies, mailing logs and contacts ledger), `sessions/`, `stats/` and `config.toml`. It is built
in memory and sent: nothing is kept on the server's disk, the chat holds the copies. Not in it: `.env` (the secrets;
the bot's token is not sent through the bot), `personal_sessions/` (the personal accounts, the main one among them:
every admin gets the archive — after a restore add them again, **👤 Личный по номеру**), `assets/` (scrapes, made
again by a scrape) and `tdata_import/` (its accounts are in their `.jsession`). The workers' sessions are in it: keep
it as safe as the server. An archive past Telegram's 50 MB upload limit is not sent, the admins are told so. Sent once
a day (`stats/backup.json`); a bot started after 04:00 sends that day's at once.

To restore: stop the service, unpack the archive into the bot's folder, put `.env` back, start the service, then add
the personal accounts again by phone (**🤖 Аккаунты → ➕ Добавить → 👤 Личный по номеру**).

## Running under systemd

The unit file is [`deploy/teleharvester-bot.service`](deploy/teleharvester-bot.service). It assumes
`/opt/teleharvester`, a venv in `.venv/` and a `teleharvester` user; adjust `User=`,
`WorkingDirectory=` and `ExecStart=` as needed.

```bash
sudo cp deploy/teleharvester-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now teleharvester-bot
journalctl -u teleharvester-bot -f
```

- `Restart=on-failure`; five failed starts within 5 minutes stop retries
  (`systemctl reset-failed teleharvester-bot` after fixing the cause).
- Watchdog (`WatchdogSec=120`) restarts a hung process.
- Each start is reported to the admins, including restarts after a crash or OOM kill.