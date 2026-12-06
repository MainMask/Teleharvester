from aiogram.fsm.state import State, StatesGroup

from modules.registry import (ACCOUNT_LIST, ADD, AUTOREPLY, BASE, BOT_FUNCTIONS_BY_KEY, COLLECT, FUNNEL, HYPOTHESES,
                              IN_CHATS, INBOX, MAILING, MANAGE, PROFILE, PROJECTS, PROXIES, REPORTS, RESULTS, SECURITY,
                              SETTINGS, STOP_LIST, WARMUP, WARMUP_STEPS, WRITE, screen_of)


class PmBroadcast(StatesGroup):
    peer = State()  # a @username, a link or a number: which, the bot sees (functions/pmbroadcast.is_phone)
    message = State()


class Invite(StatesGroup):
    source = State()
    destination = State()


class Join(StatesGroup):
    mode = State()
    link = State()


class PickWorkers(StatesGroup):
    marks = State()


class MoveWorkers(StatesGroup):
    free = State()    # the free accounts ticked into the project
    out = State()     # the project's workers ticked to move out
    target = State()  # where they go


class ProfileText(StatesGroup):
    text = State()  # a name, a username's base or a bio (FSM data "pick_key" says which): typed or a list


class ProfileChannel(StatesGroup):
    link = State()   # the post each worker forwards to its channel
    card = State()   # the channel's fields (as the post's channel's, each changeable), then ▶️
    value = State()  # a field's own value (FSM data "channel_field" says which)


class ChangePhoto(StatesGroup):
    photo = State()


class SetPassword(StatesGroup):
    password = State()
    confirm = State()


class SetProxy(StatesGroup):
    input = State()
    spare = State()  # the optional proxies for the permanently restricted workers, after the pool's
    term = State()  # 📅 Срок: the days the proxies are paid till (bot/routers/accounts/proxy_list.py)


class SetSetting(StatesGroup):
    value = State()  # FSM data "setting": which one (bot/routers/settings.py)


class SetAutoreplyText(StatesGroup):
    input = State()


class StopListAdd(StatesGroup):
    input = State()  # 🚫 Стоп-лист's ➕: a list, typed or a .txt


class ManualReply(StatesGroup):
    text = State()  # ✍️ Ответить's text (FSM data: the worker and the person: bot/routers/replies.py)


class LeadReason(StatesGroup):
    text = State()  # ❌ Lost's reason typed (FSM data: the lead: bot/routers/leads.py)


class Payment(StatesGroup):
    who = State()     # 💰 Отметить оплату's person, typed (bot/routers/results.py)
    amount = State()  # 💰 Оплата's amount (FSM data: the worker and the person: bot/routers/replies.py)


class Hypotheses(StatesGroup):
    new = State()  # ➕ a new hypothesis's text (FSM data: the one it goes on from, 🔁, if any)
    metric = State()  # 🎯 its target's metric picked (FSM data: a new one's text and parent, or an existing one's id)
    target = State()  # 🎯 the target's value typed (FSM data: as at metric, the metric and its baseline too)
    insight = State()  # 🏁 a hypothesis's insight, as it is concluded (FSM data: its id and verdict)
    text = State()  # its text anew, ✏️ (FSM data: its id)


class Costs(StatesGroup):
    entry = State()  # 💸 Расходы: an amount and a note (modules/costs.py, bot/routers/results.py)


class SetWarmupNumber(StatesGroup):
    value = State()  # data: field — 📅 days or 🧵 threads


class SetWarmupPost(StatesGroup):
    link = State()  # the post the warmup's 📺 channel step makes the worker's channel like (🧩 Шаги прогрева)


class AddByPhone(StatesGroup):
    no_proxy = State()  # a worker's, with no proxy list: added all the same, or the proxies uploaded first
    batch = State()  # a worker's: 🏷 its batch — its price and seller, or none (modules/batches.py)
    phone = State()
    code = State()
    password = State()


class ImportFiles(StatesGroup):
    no_proxy = State()  # with no proxy list: imported all the same, or the proxies uploaded first
    batch = State()  # 🏷 the batch the files are: its price and name, or none (modules/batches.py)
    files = State()  # tdata ZIPs, .session / .json files, ZIPs of them (FSM data "batch": their batch's name)
    password = State()  # a tdata's 2FA password (FSM data "queue": the tdata ZIPs waiting)


class Reactions(StatesGroup):
    link = State()


class PollVote(StatesGroup):
    link = State()
    option = State()


class AddContacts(StatesGroup):
    path = State()
    confirm = State()  # its summary: ▶️ Запустить (bot/routers/_common.ask_go)


class ReportUser(StatesGroup):
    username = State()
    comment = State()


class PmMailing(StatesGroup):
    path = State()
    limit = State()
    hypothesis = State()  # 🧪: an open one by button, a new one typed (modules/outreach.py)
    goal = State()  # 🎯 a new one's target: its metric by button, or none
    target = State()  # 🎯 its % typed
    daily = State()  # 🗓 every day by itself (a base's run: modules/autopilot.py), or only now
    message = State()
    confirm = State()  # its summary: ▶️ Запустить (bot/routers/_common.ask_go)


class FollowUp(StatesGroup):
    """🔁 Дожим (bot/routers/followup.py)."""
    days = State()  # how long after the last send, by button or typed
    who = State()  # read and silent, not read, or both
    hypothesis = State()  # as the mailing's
    goal = State()  # as the mailing's
    target = State()  # as the mailing's
    daily = State()  # 🗓 every day by itself, or only now
    message = State()
    confirm = State()  # its summary: ▶️ Запустить (bot/routers/_common.ask_go)


class ChatPost(StatesGroup):
    """🗨 Комменты к посту, 🆕 к новым постам, ⚡ В чат сразу, 🔔 В чат по сигналу
    (bot/routers/chat_broadcasts.py); FSM data "flow" says which."""
    mode = State()  # stays through the mentions' taps
    sticker = State()
    link = State()
    channels = State()  # 🆕's: the channels watched, the comments under a post, the pause between them
    per_post = State()
    gap = State()
    trigger = State()
    count = State()
    message = State()


class ReportMessage(StatesGroup):
    link = State()
    ids = State()
    comment = State()


class Scrape(StatesGroup):
    resume = State()
    channels = State()
    date_min = State()
    date_max = State()
    confirm = State()
    keyword = State()
    max_messages = State()


class Projects(StatesGroup):
    name = State()
    channels = State()
    edit = State()
    rename = State()
    icon = State()
    upload = State()


class Members(StatesGroup):
    chats = State()


class Verify(StatesGroup):
    input = State()
    channel = State()
    date_min = State()
    date_max = State()


class Analysis(StatesGroup):
    file = State()
    keywords = State()


# where each form was started from: its ✖️ Отмена and /cancel lead back there (bot/routers/menu.py)
_ORIGINS = {
    WRITE: (PmBroadcast, ChatPost),
    IN_CHATS: (Invite, Join, Reactions, PollVote),
    REPORTS: (ReportUser, ReportMessage),
    ACCOUNT_LIST: (MoveWorkers,),
    PROXIES: (SetProxy,),
    ADD: (AddByPhone, ImportFiles),
    SECURITY: (SetPassword,),
    PROFILE: (ProfileText, ProfileChannel, ChangePhoto),
    AUTOREPLY: (SetAutoreplyText,),
    INBOX: (ManualReply,),
    STOP_LIST: (StopListAdd,),
    RESULTS: (Costs, Payment),
    HYPOTHESES: (Hypotheses,),
    FUNNEL: (LeadReason,),
    WARMUP: (SetWarmupNumber,),
    WARMUP_STEPS: (SetWarmupPost,),  # 📺 Канал's post: its 🔗 Пост is on 🧩 Шаги прогрева
    COLLECT: (Scrape, Members, Verify, Analysis),
    MAILING: (AddContacts, PmMailing, FollowUp),
}
ORIGINS = {group.__name__: screen for screen, groups in _ORIGINS.items() for group in groups}


def origin(step: str | None, data: dict) -> str | None:
    """The screen the form at `step` (a state's name, "Group:step") was started from; None: the main menu's. A form
    started from several places keeps its own in its data (`back_to`): 💰's, ❌'s reason."""
    if data.get("back_to"):
        return data["back_to"]
    group, _, name = (step or "").partition(":")
    if group == PickWorkers.__name__:  # a profile's or a security's function: its own screen
        function = BOT_FUNCTIONS_BY_KEY.get(data.get("pick_key") or "")
        return function.category if function else None
    if group == SetSetting.__name__:  # a value's: the screen of its button (🕰 Паузы, 📏 Лимиты в день…)
        try:
            return screen_of(data.get("setting", ""))
        except KeyError:
            return SETTINGS
    if group == MoveWorkers.__name__ and name == "free":  # the free accounts taken in: ➕ Добавить's
        return ADD
    if group == Projects.__name__:  # a new project's name and channels: the list; the others: their screen
        return {"name": PROJECTS, "channels": PROJECTS, "upload": BASE, "edit": COLLECT}.get(name, MANAGE)
    return ORIGINS.get(group)
