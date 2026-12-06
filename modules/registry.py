from dataclasses import dataclass

from modules.outreach import REPLY_HOURS

SAFE = "safe"
RISKY = "risky"


@dataclass(frozen=True)
class BotFunction:
    key: str        # callback id, used in FunctionCB
    classname: str  # TelethonFunction subclass name, as discovered from functions/; "" for one run by its own
                    # router (bot/routers/scraping/)
    title: str      # label shown in the menu
    risk: str       # SAFE or RISKY
    category: str   # menu category
    hint: str = ""  # one line under the title in the section message: what it does
    group: str = ""  # a subheading within its section's message


@dataclass(frozen=True)
class Button:
    """A screen's button that is neither a function nor a screen of its own."""
    action: str  # a MenuAction value (bot/callbacks.py)
    title: str
    hint: str    # one line next to its title on its screen: what it does
    group: str = ""  # a subheading within its screen's message, as BotFunction.group


@dataclass(frozen=True)
class Screen:
    title: str
    hint: str         # one line next to its button: in the /start message, or on its parent screen
    parent: str = ""  # the screen its ⬅️ Назад goes to (and its menu path); "" for a main-menu button
    buttons: tuple[Button, ...] = ()  # its actions, before its functions (BOT_FUNCTIONS of its category)
    keeps_form: bool = False  # only shows: opened, a form under way stays at its step (as /status does)
    own_buttons: bool = False  # its view adds buttons of its own (screen_kb's `own`), none risky: see all_risky
    refresh: bool = False  # its view shows live state: 🔄 Обновить next to its ⬅️ Назад (screen_kb)


# The whole menu lives here: the bot's keyboards, its screens' texts and the menu
# paths in messages (menu_path) are built from it, so a button can't lose its description.
# One tree of screens: each holds its actions, then its functions (under their subheadings), then
# the screens whose parent it is. The main menu (reply keyboard): the projects — all the work is a
# project's: its card opens its screens in the order of the work — its accounts, collect, the base, the
# mailings, the answers to them, what they brought —, then its workers' activity and the project itself —,
# the jobs running now, the settings. Every function has one place in it. How the bot shows a screen:
# bot/services/screens.py.
# what the delay and the pause between accounts hold up: the settings' screen and their prompts say the same
DELAY_HINT = ("между шагами прогрева и между действиями разных воркеров в рассылке ЛС, контактах и инвайтах")
WORKER_GAP_HINT = ("между действиями одного воркера (контакты, инвайты, сообщения в чат, комменты) и между воркерами "
                   "при вступлении, реакциях, опросах, жалобах, сообщениях человеку и на старте рассылки в чат")
PM_GAP_HINT = ("между ЛС одного воркера в рассылке и дожиме — его сообщения дня растянуты на часы, а не уходят "
               "пачкой")
PROFILE_PAUSE_HINT = "между воркерами при смене имени, username, bio, фото, 2FA, канала и онлайна"
PROJECTS = "📁 Проекты"  # the projects: each one's card runs its scrape, the work on its bases, its accounts
CARD = "📁 Проект"  # a project's card (bot/routers/projects/), the parent of its screens
CARD_IN_PATH = "проект"  # how menu_path names the card: it is opened by the project's own name
COLLECT = "📥 Сбор"
BASE = "🎯 База"
MAILING = "📣 Рассылки"
MANAGE = "🛠 Управление"
ADD_CHANNELS = "➕ Добавить каналы"  # 📢 Каналы' title for a project without channels
ACTIVITY = "💬 Активность"
ACCOUNTS = "🤖 Аккаунты"
ADD = "➕ Добавить"
POLL = "📡 Опрос профилей"  # 📋 Все аккаунты' button (bot/routers/accounts/base.py)
ACCOUNT_LIST = "📋 Все аккаунты"
PROXIES = "🌐 Прокси"
PROFILE = "🪪 Профиль"
SECURITY = "🔐 Безопасность"
WARMUP = "🔥 Прогрев"
WARMUP_STEPS = "🧩 Шаги прогрева"
SETTINGS = "⚙️ Настройки"
INBOX = "📮 Входящие"
FUNNEL = "🗂 Воронка"
AUTOREPLY = "📬 Автоответ"
STOP_LIST = "🚫 Стоп-лист"
RESULTS = "📈 Итоги"
HYPOTHESES = "🧪 Гипотезы"
AUTOPILOT = "✈️ Автопилот"
TASKS = "📊 Задачи"
CHECKS_GROUP = "Проверка"  # 📋 Все аккаунты's checks: its poll (an action) and @SpamBot's (a function), one row
# ⚙️ Настройки' screens: the pauses, the daily caps, whom not to write to (its filters, then 🚫 Стоп-лист ›)
PAUSES = "🕰 Паузы"
CAPS = "📏 Лимиты в день"
FILTERS = "🔕 Кому не писать"
SELFCHECK = "🩻 Диагностика сервера"  # the installation checked: modules/selfcheck.py
# 💬 Активность's screens: every worker writes to one target, the actions in chats, the reports
WRITE = "✍️ Написать"
IN_CHATS = "👋 В чатах"
REPORTS = "🚨 Жалобы"
SCREENS = {screen.title: screen for screen in (
    # its list and cards: bot/routers/projects/
    Screen(PROJECTS, "ваши проекты: у каждого свои аккаунты, прокси, база и вся работа с ними"),
    Screen(CARD, "аккаунты, сбор, база, рассылки, входящие, итоги, активность, управление проектом", PROJECTS,
           refresh=True),
    # the card's screens, in the order of the work: the accounts first — nothing runs without them —, then
    # collect and check the scrape, the base, its mailings, the answers, what they brought
    # its view (the warmup's line): bot/routers/accounts/base.py
    Screen(ACCOUNTS, "добавить аккаунты, проверить и перенести их, прокси, прогрев, профиль, безопасность", CARD,
           refresh=True),
    # by phone: bot/routers/login.py; from files: accounts/upload.py; the free ones: accounts/move.py
    Screen(ADD, "по номеру, из файлов (tdata, .session) или из свободных аккаунтов", ACCOUNTS, buttons=(
        Button("byphone", "🤖 Воркер по номеру", "вход по номеру и коду; работает в этом проекте"),
        Button("personal", "👤 Личный по номеру",
               "вход по номеру и коду; общий для всех проектов, только для парсинга"),
        Button("files", "📎 Из файлов", "ZIP с tdata или файлы .session (+ .json) — воркерами проекта"),
        Button("free", "🆓 Из свободных", "отметить аккаунты, которые ещё ни в одном проекте, — станут "
               "воркерами этого"),
    )),
    # the accounts' state: its checks, the workers moved out, the batches, then (its view's own buttons) the
    # categories, the personal accounts, the ZIP — bot/routers/accounts/base.py, 📡 with workers only
    Screen(ACCOUNT_LIST, "все аккаунты по категориям: проверка, перенос в другой проект, партии, карточки, ZIP, "
                         "удаление", ACCOUNTS, buttons=(
               Button("profiles", POLL, "профиль и страна каждого воркера (запрос к Telegram), его ограничения по "
                      "последней проверке SpamBot", CHECKS_GROUP),
               Button("move", "↪️ Перенести", "отмеченных воркеров — в другой проект или в свободные"),
               Button("batches", "🏷 Партии", "аккаунты всех проектов по партиям (продавцам): сколько работают, "
                      "отправки, лиды и их цена"),
           ), own_buttons=True, refresh=True),
    # its view (the proxies, each one's card): bot/routers/accounts/proxy_list.py; the upload: accounts/proxies.py
    Screen(PROXIES, "статус, срок и страна каждого прокси и его воркеры; загрузка списка", ACCOUNTS, buttons=(
        Button("proxy", "📤 Загрузить список", "прислать список прокси проекта — бот раздаст их воркерам"),
        Button("proxycheck", "📶 Проверить", "жив ли каждый прокси, пинг до Telegram, страна, IP и провайдер; "
               "сроки с proxy6.net"),
        Button("proxyterm", "📅 Срок оплаты", "указать, до какого дня оплачены прокси (сроки proxy6.net бот "
               "берёт сам)"),
    ), own_buttons=True, refresh=True),
    # their views: bot/routers/warmup.py
    Screen(WARMUP, "оформление и ежедневная активность аккаунтов перед работой", ACCOUNTS, own_buttons=True,
           refresh=True),
    Screen(WARMUP_STEPS, "что делает прогрев: оформление, безопасность, активность; шансы и количества", WARMUP,
           own_buttons=True),
    Screen(PROFILE, "имя, username, bio, фото, канал в профиле", ACCOUNTS),
    Screen(SECURITY, "2FA, чужие сессии, видимость, очистка диалогов", ACCOUNTS),
    Screen(COLLECT, "каналы, парсинг, участники групп; проверка и анализ файлов парсинга", CARD, buttons=(
        Button("channels", "📢 Каналы", "посмотреть или заменить список каналов и групп проекта для парсинга"),
        Button("scrape", "▶️ Начать парсинг", "собрать посты каналов проекта за период: комментаторов, реакции, "
               "участников"),
        Button("topup", "⏩ Собрать новое", "дособрать то, что появилось после прошлого парсинга, в те же файлы"),
    ), refresh=True),
    # the base: what it holds (its view: bot/routers/projects/views.py), its list, its file, its clearing
    Screen(BASE, "люди для рассылки: свой список, выгрузка базы одним файлом, очистка", CARD, buttons=(
        Button("upload", "➕ Добавить людей", "прислать @username, ссылки t.me или номера — они добавятся к базе"),
        Button("exportbase", "📦 Скачать базу", "получить всю базу проекта одним файлом .csv — каждый человек "
               "один раз"),
        Button("clearbase", "🧹 Очистить базу", "участники групп или загруженный список уходят в <имя>_previous/, "
               "оттуда их можно вернуть"),
    ), refresh=True),
    # the mailings on the base (its view: bot/routers/projects/views.py): the contacts, the mailing, the follow-up,
    # then what runs by itself
    Screen(MAILING, "в контакты, рассылка и дожим по базе; автопилот", CARD),
    # its view: bot/routers/autopilot.py
    Screen(AUTOPILOT, "рассылка и дожим сами каждый день: что включено, когда запуск, выключить", MAILING,
           own_buttons=True, refresh=True),
    # its view: bot/routers/inbox.py
    Screen(INBOX, "кто ответил на рассылку и ждёт ответа: ответить или убрать из очереди; воронка, автоответ", CARD,
           own_buttons=True, refresh=True),
    # its view: bot/routers/leads.py
    Screen(FUNNEL, "путь лида: New → Interested → Qualified → Offer sent → Won или Lost; напоминания", INBOX,
           own_buttons=True, refresh=True),
    # its view: bot/routers/autoreply.py
    Screen(AUTOREPLY, "автоответ тем, кто ответил на рассылку, и пересылка их сообщений админам", INBOX,
           own_buttons=True, refresh=True),
    # its view: bot/routers/stopped.py
    Screen(STOP_LIST, "кому рассылки и дожим не пишут ни в одном проекте: кто попросил, отмечен «🚫 Не писать» "
           "или отказался",
           FILTERS, own_buttons=True, refresh=True),
    # what the mailings brought — its view: bot/routers/results.py; the hypotheses' — bot/routers/hypotheses.py
    Screen(RESULTS, "что принесли рассылки за 7, 30 дней или всё время: Spend, Revenue, ROI, CPL, CAC, Payback; "
                    "лучшие источники и часы; гипотезы, отчёт .md", CARD, own_buttons=True, refresh=True),
    Screen(HYPOTHESES, "гипотезы рассылки по HADI: H → A → D → I, 🎯 цель до запуска, итог и вывод; Sent, OR, "
                       f"RR за {REPLY_HOURS} ч, CR, воронка, A/B-тесты с Uplift",
           RESULTS, own_buttons=True, refresh=True),
    Screen(ACTIVITY, "все воркеры проекта по одной цели: написать, действия в чатах, жалобы", CARD),
    Screen(WRITE, "все воркеры пишут одному человеку, под постом, под новыми постами или в чат", ACTIVITY),
    Screen(IN_CHATS, "вступить, реакции, голосование, приглашение участников из чата в чат", ACTIVITY),
    Screen(REPORTS, "жалобы от всех воркеров на посты или на аккаунт", ACTIVITY),
    Screen(MANAGE, "регион, значок, имя, удаление проекта", CARD, buttons=(
        Button("region", "🌍 Регион", "нажатие переключает язык и страну имён, username, bio, фото и прогрева"),
        Button("icon", "🎨 Значок", "эмодзи проекта вместо 📁 в списке, заголовках и уведомлениях"),
        Button("rename", "✏️ Переименовать", "новое имя проекта, его файлы переименуются вместе с ним"),
        Button("delete", "🗑 Удалить", "проект удаляется, файлы парсинга остаются; воркеров сначала перенесите"),
    )),
    # its view: bot/routers/menu.py, as /status
    Screen(TASKS, "что сейчас выполняется во всех проектах: ход задач и их остановка", keeps_form=True,
           refresh=True),
    Screen(SETTINGS, "паузы, дневные лимиты на аккаунт, кому не писать и стоп-лист — общие для всех проектов"),
    # their views (the values on their buttons): bot/routers/settings.py
    Screen(PAUSES, "сколько ждать между действиями воркеров: чем дольше, тем безопаснее", SETTINGS, buttons=(
        Button("delay", "⏱ Общая пауза", DELAY_HINT),
        Button("worker_gap", "⏲ Пауза воркера", WORKER_GAP_HINT),
        Button("pm_gap", "🐢 Между ЛС", PM_GAP_HINT),
        Button("ppause", "⏳ Смена профиля", PROFILE_PAUSE_HINT),
    )),
    Screen(CAPS, "сколько ЛС, инвайтов, контактов, комментов и дожимов в сутки на один аккаунт", SETTINGS, buttons=(
        Button("cap_pm", "📨 ЛС", "личных сообщений рассылки"),
        Button("cap_invite", "🤝 Инвайты", "приглашений в чат"),
        Button("cap_contacts", "📇 Контакты", "добавлений в контакты"),
        Button("cap_comments", "🗨 Комменты", "комментариев под постами — к посту и к новым постам вместе"),
        Button("cap_followup", "🔁 Дожим",
               "повторных сообщений молчащим — внутри лимита 📨 ЛС, остальное новым людям"),
    )),
    # its filters, then 🚫 Стоп-лист › (a screen opened from it: under its buttons)
    Screen(FILTERS, "кого рассылка и дожим пропускают: писал другой проект, давно не в сети, стоп-лист", SETTINGS,
           buttons=(
        Button("cross_days", "🔀 Писал другой проект",
               "сколько дней не писать человеку, которому писал другой проект (рассылка и дожим); 0 — выключено"),
        Button("inactive_days", "💤 Давно не в сети",
               "не писать тем, кто не был в сети дольше стольких дней (по базе, на момент её сбора); 0 — выключено"),
    )),
    # its view: bot/routers/settings.py
    Screen(SELFCHECK, "всё ли на сервере в порядке: .env, бот, юниты, проекты, диск", SETTINGS, keeps_form=True,
           refresh=True),
)}
MAIN_MENU = tuple(title for title, screen in SCREENS.items() if not screen.parent)  # the reply keyboard


def children(title: str) -> list[str]:
    """The screens opened from this one, in SCREENS order."""
    return [child for child, screen in SCREENS.items() if screen.parent == title]


def trail(title: str) -> list[str]:
    """The screens from the main menu down to this one."""
    parent = SCREENS[title].parent
    return [*(trail(parent) if parent else []), title]


def in_project(title: str) -> bool:
    """The screen is a project's: its buttons act on that project (bot/callbacks.py: their `project`)."""
    return CARD in trail(title)


# the card's screens on the project's files: their buttons run on the project itself (bot/routers/projects/
# card.py); the card's others (🤖, 💬) run on its workers
PROJECT_FILES = (COLLECT, BASE, MAILING, MANAGE)
ON_WORKERS = ("addcontacts", "pmmailing", "followup")  # the card's functions run by the workers, not on one account


# Every function exposed through the bot, in menu order. All run on worker accounts; RISKY ones
# additionally require at least one worker (see WorkerPool). Scraping entries run
# through their own router (not WorkerPool) but still use a worker's session string.
BOT_FUNCTIONS = [
    # a project's card (bot/routers/projects/card.py) runs these on the project's files:
    # 📥 Сбор — a group's members as a base, then the check of the scrape's files
    BotFunction("members", "", "👥 Участники групп", SAFE, COLLECT,
                "собрать всех участников групп, включая молчащих, — сразу база для рассылки"),
    BotFunction("verify", "", "🔍 Найти пропуски", SAFE, COLLECT,
                "сверить файл парсинга с каналом и найти пропущенные посты"),
    BotFunction("analysis", "", "🔬 Анализ файлов", SAFE, COLLECT,
                "утилиты для файлов парсинга: ссылки на каналы, поиск по словам, просмотр"),
    # 📣 Рассылки: the contacts first — a mailing then writes to each person from the worker that added them
    BotFunction("addcontacts", "AddContactsFunc", "📇 Добавить в контакты", RISKY, MAILING,
                "добавляет людей из базы в контакты воркеров; рассылка потом пишет им с того же воркера"),
    BotFunction("pmmailing", "PmMailingFunc", "📨 Рассылка в ЛС", RISKY, MAILING,
                "личные сообщения людям из базы проекта или списка; помнит, кому уже писали, и делит людей "
                "между воркерами"),
    BotFunction("followup", "FollowupFunc", "🔁 Дожим", RISKY, MAILING,
                "одно повторное сообщение тем, кто не ответил на рассылку, — от того же воркера, в тот же чат"),
    # 💬 Активность: ✍️ every worker writes to one target, 👋 the actions in chats, 🚨 the reports
    BotFunction("pm", "PmBroadcastFunc", "✉️ Написать человеку", RISKY, WRITE,
                "все воркеры пишут одному человеку (по username или номеру)"),
    BotFunction("comments", "CommentsBroadcastFunc", "🗨 Коммент к посту", RISKY, WRITE,
                "воркеры пишут комментарии под постом канала"),
    BotFunction("watch", "CommentsWatchFunc", "🆕 Комменты к новым постам", RISKY, WRITE,
                "воркеры следят за каналами и по очереди комментируют каждый новый пост — до ⏹ Стоп"),
    BotFunction("instant", "InstantBroadcastFunc", "⚡ В чат сразу", RISKY, WRITE,
                "воркеры сразу отправляют сообщения в чат или группу"),
    BotFunction("chat", "BroadcastChatFunc", "🔔 В чат по сигналу", RISKY, WRITE,
                "воркеры ждут в чате кодовое слово — ваш сигнал — и после него начинают писать"),
    BotFunction("join", "JoinerFunc", "🚪 Вступить в чат", RISKY, IN_CHATS,
                "воркеры вступают в канал/группу, умеют проходить капчу"),
    BotFunction("reactions", "ReactionsFunc", "❤️ Реакции", RISKY, IN_CHATS,
                "каждый воркер ставит реакцию на сообщение или пост — или убирает свою"),
    BotFunction("poll", "PollVoteFunc", "🗳 Голосовать", RISKY, IN_CHATS,
                "воркеры голосуют за выбранный вариант"),
    BotFunction("invite", "InvitingFunc", "🤝 Пригласить в чат", RISKY, IN_CHATS,
                "воркеры приглашают участников одного чата в другой"),
    BotFunction("report", "ReportFunc", "🚩 Жалоба на пост", RISKY, REPORTS,
                "жалоба на посты; путь жалобы выбираете один раз, остальные воркеры повторяют"),
    BotFunction("reportuser", "ReportUserFunc", "📛 Жалоба на аккаунт", RISKY, REPORTS,
                "жалоба на аккаунт от всех воркеров"),
    # 🤖 Аккаунты → 📋 Все аккаунты: the check of the accounts, after its poll
    BotFunction("status", "SpamBlockFunc", "🩺 Ограничения", SAFE, ACCOUNT_LIST,
                "есть ли у воркеров ограничения Telegram (спрашивает @SpamBot); бессрочно ограниченных исключает из "
                "рассылки, мёртвые сессии убирает", CHECKS_GROUP),
    # 🔥 Прогрев
    BotFunction("warmup", "WarmupFunc", "▶️ Прогреть сейчас", RISKY, WARMUP,
                "запустить день прогрева аккаунтам, ещё не прогретым и не прогревавшимся сегодня"),
    # 🤖 Аккаунты → 🪪 Профиль
    BotFunction("name", "ChangeNameFunc", "✏️ Имя", SAFE, PROFILE,
                "одно имя выбранным воркерам или случайное из списка"),
    BotFunction("username", "ChangeUsernameFunc", "🔤 Username", SAFE, PROFILE,
                "по основе со случайным числом (base24, base3071…) или из списка"),
    BotFunction("bio", "ChangeBioFunc", "📝 Bio", SAFE, PROFILE,
                "один текст «о себе» выбранным воркерам или случайный из списка"),
    BotFunction("photo", "ChangeProfilePhotoFunc", "🖼 Фото", SAFE, PROFILE,
                "одно фото выбранным воркерам или случайные из photos/ региона проекта"),
    BotFunction("setchannel", "SetPersonalChannelFunc", "📺 Канал в профиль", SAFE, PROFILE,
                "канал воркера как у канала поста (название, описание, аватар — можно свои) с этим постом — в "
                "профиль, его @username — в конец bio (можно выключить); созданный раньше обновляется, а не "
                "создаётся заново"),
    BotFunction("clearchannel", "ClearPersonalChannelFunc", "📺 Убрать канал", SAFE, PROFILE,
                "снимает личный канал, закреплённый в профиле, и его @username из bio"),
    # 🤖 Аккаунты → 🔐 Безопасность: the account's protection and privacy, then the irreversible wipe
    BotFunction("2fa", "SetPasswordFunc", "🔒 Пароль 2FA", SAFE, SECURITY,
                "ставит облачный пароль выбранным воркерам"),
    BotFunction("terminate", "TerminateSessionsFunc", "📴 Выйти с устройств", SAFE, SECURITY,
                "выкидывает из аккаунта все чужие устройства и сессии, кроме бота"),
    BotFunction("reissue", "ReissueSessionFunc", "🗝 Новая сессия", SAFE, SECURITY,
                "вход заново тем же устройством — невозможное сменится на реальное (код — в приложении); сессия, "
                "общая с продавцом, закрывается"),
    BotFunction("reserve", "ReserveSessionFunc", "🛟 Запасная сессия", SAFE, SECURITY,
                "отложить сессию в запас: если Telegram завершит рабочую, бот выпустит новую через запасную; "
                "чужие сессии сбрасываются. Делайте после «🗝 Новая сессия»"),
    BotFunction("lastseen", "HideLastSeenFunc", "🙈 Скрыть онлайн", SAFE, SECURITY,
                "«был(а) недавно» вместо точного времени"),
    BotFunction("hidephone", "HidePhoneFunc", "📵 Скрыть номер", SAFE, SECURITY,
                "номер не виден никому, найти по нему могут только контакты; новым воркерам — сразу при добавлении"),
    BotFunction("clear", "ClearDialogsFunc", "🧨 Стереть диалоги", RISKY, SECURITY,
                "удаляет переписки у обеих сторон и выходит из всех каналов. Необратимо"),
]

BOT_FUNCTIONS_BY_KEY = {function.key: function for function in BOT_FUNCTIONS}


def emojis() -> set[str]:
    """The emoji the bot's screens, buttons and functions start with (U+FE0F dropped: ⚙️ is ⚙)."""
    titles = [*SCREENS, *(button.title for screen in SCREENS.values() for button in screen.buttons),
              *(function.title for function in BOT_FUNCTIONS)]
    return {title.split(" ", 1)[0].replace("\ufe0f", "") for title in titles}


RISK_NOTE = "⚠️ — действия от имени воркеров: при частом использовании Telegram может ограничить аккаунт."


def all_risky(title: str) -> bool:
    """Every button of the screen acts on behalf of the workers: ⚠️ once, on its title. Its actions (Button:
    a list's upload, a base's clearing…), its view's own buttons and the screens opened from it never do, so a
    screen with any is marked on its risky functions."""
    screen, functions = SCREENS[title], by_category(title)
    return bool(functions) and not (screen.buttons or screen.own_buttons or children(title)) \
        and all(f.risk == RISKY for f in functions)


def risk_marker(function: BotFunction) -> str:
    """ ⚠️ after a risky function's title, as after a screen's — unless its whole screen is risky (all_risky): the
    mark is then once, on the screen's title, and marking every button would say nothing."""
    return " ⚠️" if function.risk == RISKY and not all_risky(function.category) else ""


@dataclass(frozen=True)
class Entry:
    """A screen's button as its message and its keyboard show it (bot/services/screens.py, bot/keyboards/menu.py)."""
    key: str        # a Button's action, or a BotFunction's key
    label: str
    hint: str
    group: str
    marker: str     # risk_marker
    function: bool  # a BotFunction (FunctionCB), else a screen's action (MenuCB)


def entries(title: str, hidden=(), titles: dict | None = None) -> list[Entry]:
    """The screen's actions (`titles` in place of their own), then its functions; without the `hidden` (their action
    or key). Those under one subheading together, where its first one is: a group may hold an action and a function
    (📋 Все аккаунты's checks), with other actions between them."""
    titles = titles or {}
    found = [*(Entry(button.action, titles.get(button.action, button.title), button.hint, button.group, "", False)
              for button in SCREENS[title].buttons if button.action not in hidden),
            *(Entry(function.key, function.title, function.hint, function.group, risk_marker(function), True)
              for function in by_category(title) if function.key not in hidden)]
    order = list(dict.fromkeys(entry.group for entry in found))
    return sorted(found, key=lambda entry: order.index(entry.group))


def screen_of(key: str) -> str:
    """The screen a function (its registry key) or a screen's action is on."""
    return _place(key)[0]


def _place(key: str) -> tuple[str, str]:
    """(its screen, its title) of a function (its registry key) or a screen's action; a screen's (its title):
    (its parent, its title)."""
    if key in SCREENS:
        return SCREENS[key].parent, key
    if key in BOT_FUNCTIONS_BY_KEY:
        return BOT_FUNCTIONS_BY_KEY[key].category, BOT_FUNCTIONS_BY_KEY[key].title
    for title, screen in SCREENS.items():
        for button in screen.buttons:
            if button.action == key:
                return title, button.title
    raise KeyError(f"«{key}» нет в меню (modules/registry.py)")


def title(key: str) -> str:
    """A function's or a screen's action's title, as its button has it: for messages that name the button,
    so they can't outlive it renamed."""
    return _place(key)[1]


def menu_path(key: str) -> str:
    """Where a function (its registry key) or a screen's action is in the bot's menu, for messages that send
    the operator there: "📁 Проекты → проект → 🤖 Аккаунты → 📋 Все аккаунты → 🩺 Ограничения"."""
    screen, name = _place(key)
    return " → ".join(CARD_IN_PATH if part == CARD else part for part in [*trail(screen), name])


# a function that runs on the workers, tapped in a project without any (the bot's pop-up)
NO_WORKERS = f"У проекта нет воркеров. Добавьте: {menu_path(ADD)}."


def by_category(category: str) -> list[BotFunction]:
    return [function for function in BOT_FUNCTIONS if function.category == category]


def missing_classes(functions: dict) -> list[str]:
    """Registry classnames with no discovered instance (would KeyError at runtime)."""
    return [function.classname for function in BOT_FUNCTIONS
            if function.classname and function.classname not in functions]
