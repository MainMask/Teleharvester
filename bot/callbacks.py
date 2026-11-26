from enum import Enum

from aiogram.filters.callback_data import CallbackData


class MenuAction(str, Enum):
    # the screens' actions (modules/registry.py SCREENS); a project's card's (bot/routers/projects/card.py):
    SCRAPE = "scrape"          # scrape the project's channels, or continue its unfinished scrape
    TOPUP = "topup"            # what is new since the last scrape, into the same files
    UPLOAD = "upload"          # add to the project's list of @usernames / links / numbers
    CHANNELS = "channels"      # the project's channels
    REGION = "region"          # the project's region: its content's (modules/content.py), cycled
    ICON = "icon"              # the project's emoji in place of 📁, typed in
    RENAME = "rename"          # the project's name, its files renamed with it
    CLEAR_BASE = "clearbase"   # its group members' base or its list, to <name>_previous/
    EXPORT_BASE = "exportbase"  # 📚 its whole base, each person once, as a file
    DELETE = "delete"          # the project, its files kept
    # the project's accounts'
    PROXY = "proxy"            # 🌐 Прокси' upload of the project's proxy list
    PROXY_CHECK = "proxycheck"  # 🌐 Прокси' check of every proxy (and proxy6.net's terms)
    PROXY_TERM = "proxyterm"   # 🌐 Прокси' days the proxies are paid till, typed in
    MOVE = "move"              # move the project's workers to another project or the free ones
    POLL = "profiles"          # every worker asked for its profile (📋 Все аккаунты's)
    BATCHES = "batches"        # 🏷 Партии: the workers by the batch they were bought in, what each gave
    # ➕ Добавить's: an account added
    BY_PHONE = "byphone"       # a worker, by phone number + code
    PERSONAL = "personal"      # a personal account (all the projects', scrapes only), by phone number + code
    FILES = "files"            # workers uploaded: tdata ZIPs, .session (+ .json) files
    FREE = "free"              # accounts in no project taken into this one
    # the settings'
    DELAY = "delay"            # set the delay between actions (config.toml)
    PROFILE_PAUSE = "ppause"   # set the pause between accounts for profile changes (config.toml)
    WORKER_GAP = "worker_gap"  # set the pause between one worker's contact adds, invites (config.toml [limits])
    PM_GAP = "pm_gap"          # set the pause between one worker's PMs: the mailing's, the follow-up's
    #                            (config.toml [limits])
    CAP_PM = "cap_pm"              # the per-account daily caps (config.toml [limits]): PM mailing,
    CAP_INVITE = "cap_invite"      # inviting,
    CAP_CONTACTS = "cap_contacts"  # adding to contacts,
    CAP_COMMENTS = "cap_comments"  # post comments,
    CAP_FOLLOWUP = "cap_followup"  # follow-ups (within the PM mailing's)
    CROSS_DAYS = "cross_days"      # days another project's people are left out of a mailing (config.toml [limits])
    INACTIVE_DAYS = "inactive_days"  # days offline past which a base's people are left out of a mailing (same)


# A project's screen's button carries its project (`project`, its id): it acts on that project, whichever the
# chat is in now — the chat goes into it (bot/services/workspaces.py ProjectMiddleware); 0: the current one.

class MenuCB(CallbackData, prefix="menu"):
    action: MenuAction
    project: int = 0


class NavCB(CallbackData, prefix="nav"):
    screen: str  # the title of the screen to open (a key of registry.SCREENS), its ⬅️ Назад too
    project: int = 0
    fresh: bool = False  # as a new message: the button's own (a job's report) stays as it is


class FunctionCB(CallbackData, prefix="fn"):
    key: str  # registry key of the function to run
    project: int = 0


class ChoiceCB(CallbackData, prefix="ch"):
    scope: str  # which step the choice belongs to, e.g. "pm_mode", "pm_media", "join_mode"
    value: str


class WarmupCB(CallbackData, prefix="wu"):
    """🔥 Прогрев's own buttons (bot/routers/warmup.py): a setting's next value, the reset of the warmup."""
    action: str  # "set" (value: a setting or a step), "number" (value: "days" or "threads"), "post" (📺's post),
                 # "reset", "resetok"
    value: str = ""  # the setting or the step (modules/warmup.py)
    project: int = 0


class ReserveCB(CallbackData, prefix="rs"):
    """🛡's 🛟 button (bot/services/security_daily.py, bot/routers/profile.py): the project's workers with no reserve
    asked about, then given one."""
    action: str  # "ask", "go"
    project: int = 0


class AutoreplyCB(CallbackData, prefix="ar"):
    """📬 Автоответ' own buttons (bot/routers/autoreply.py): its on/off, its text, every worker's replies."""
    action: str  # "toggle", "text", "workers"
    project: int = 0


class AccountBaseCB(CallbackData, prefix="ab"):
    """📋 Все аккаунты's own buttons (bot/routers/accounts/base.py): a category's accounts, its ZIP, its deletion."""
    action: str  # "cat", "zip", "del", "delok"
    value: str = ""  # the category (modules/warmup.CATEGORIES, or PERSONAL), or "all" for the whole base's ZIP
    project: int = 0
    fmt: str = ""  # a ZIP's format (base.FORMATS); "": asked first


class StopListCB(CallbackData, prefix="sl"):
    """🚫 Стоп-лист' own buttons (bot/routers/stopped.py): the person taken off the stop list (`key`, theirs in
    modules/stop_list.py), or ◀️ · 📄 · ▶️ (`key` ""); the screen then shows `page`. `add`: ➕, a list put on it."""
    key: str = ""
    page: int = 0
    add: bool = False
    ok: bool = False  # ↩️'s question answered: the person taken off


class ReleaseCB(CallbackData, prefix="release"):
    user_id: int  # the permanently restricted worker whose contacts go to the other workers
    people: int = 0  # how many: on the button
    step: str = ""  # "": asked first (it can't be undone), "ok": given, "no": the offer back


class ReplyCB(CallbackData, prefix="rp"):
    """✍️ Ответить under a forwarded mailing reply (bot/services/autoreply.py): an answer from that worker."""
    project: int
    worker: str  # its session file's name in the project's sessions/
    user: int    # whom to answer
    edit: bool = False  # its prompt in the message's place (📮's screen: ✖️ brings it back); else a new one (a notice)


class PayCB(CallbackData, prefix="pay"):
    """💰 Оплата under a forwarded mailing reply (bot/services/autoreply.py): the person's payment marked
    (bot/routers/replies.py), for the outreach report (modules/outreach.py)."""
    project: int
    worker: str  # its session file's name in the project's sessions/
    user: int    # who paid


class StopCB(CallbackData, prefix="stop"):
    """🚫 Не писать / ↩️ Снова писать under a forwarded mailing reply (bot/services/autoreply.py): the person
    put on the stop list or taken off it (modules/stop_list.py, bot/routers/replies.py)."""
    project: int
    user: int
    on: bool  # True: put on it


class RefuseCB(CallbackData, prefix="rf"):
    """🙅 Отказ / ↩️ Не отказ under a forwarded mailing reply (bot/services/autoreply.py): the person's answer to the
    worker marked a refusal or not (modules/outreach.log_refusal, bot/routers/replies.py)."""
    project: int
    worker: str  # its session file's name in the project's sessions/
    user: int
    on: bool  # True: a refusal


class LeadCB(CallbackData, prefix="ld"):
    """🔖 a lead's card and its buttons (bot/routers/leads.py): its stage, ⏰, why it was lost."""
    project: int
    worker: str  # its session file's name in the project's sessions/
    user: int
    action: str  # "card", "stage", "lost" (its reasons offered), "why" (one picked, or "custom": typed), "remind"
    value: str = ""  # the stage, the reason's index, the days
    origin: str = ""  # where the card was opened: "ib" 📮, "fn" 🗂 (in their place, ⬅️ back there); "": a notice's


class InboxCB(CallbackData, prefix="ib"):
    """📮 Входящие' ✅ (a person taken off the queue) and 🙋 Беру under a forwarded mailing reply (the admin takes
    them): modules/inbox.py, bot/routers/inbox.py."""
    project: int
    worker: str  # its session file's name in the project's sessions/
    user: int
    action: str  # "close" or "claim"


class AutopilotCB(CallbackData, prefix="ap"):
    """✈️ Автопилот's own button (bot/routers/autopilot.py): its mailing's or follow-up's daily run switched off —
    asked first (`ok`: confirmed), turned on again only by a whole run."""
    project: int
    kind: str  # modules/autopilot.KINDS
    ok: bool = False


class HypothesisCB(CallbackData, prefix="hy"):
    """🧪 Гипотезы' own buttons (bot/routers/hypotheses.py): a hypothesis's card and what it does."""
    action: str  # "card", "new" (id: the hypothesis it goes on from, 🔁, or 0), "target", "metric" (value:
    # modules/outreach.METRICS' key), "close" (value: "" to ask the result, else outreach.VERDICTS' key), "edit",
    # "delete" (value: "yes" once asked)
    id: int = 0
    value: str = ""
    project: int = 0


class ResultsCB(CallbackData, prefix="re"):  # "rs": ReserveCB's
    """📈 Итоги' own buttons (bot/routers/results.py)."""
    action: str  # "pay", "joins", "toolsy", "tp" (value: a Toolsy project's id to choose or no longer), "cost",
    # "report", "period" (value: the days, 0 — all the time)
    value: str = ""
    project: int = 0
