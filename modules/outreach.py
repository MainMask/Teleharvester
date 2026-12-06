"""Outreach analytics for the PM mailing, as HADI cycles: hypotheses, the mailing runs under them, who each run
wrote to (by which worker) and who answered — and a Markdown report of it all, for a person or an AI to read.

A project keeps its own, in its folder (projects.home): outreach.json (the hypotheses and the runs), and
append-only logs, a line per send (outreach_sends.jsonl), per message of the dialogs that follow
(outreach_dialogs.jsonl: what people wrote, what the worker answered — the auto-reply, an admin's ✍️), per read
seen (outreach_reads.jsonl: the worker's messages read up to an id) and per payment marked
(outreach_payments.jsonl: by an admin, or synced from Toolsy — sync_payments) and per person joined by an invite
link of the mailing's text (outreach_joins.jsonl, gathered by the main account: bot/services/joins.py) and per
refusal (outreach_refusals.jsonl: «не интересно», by the replies' check or an admin's 🙅). A person's first message
is their reply: it belongs to the last send to them by that worker before it, and so do the dialog after it and their
payment; a join belongs to the last send to them with its link before it. Mailings before these logs are not in
them, nor is what people answer a worker once it has moved to another project: that is logged there, where its
earlier sends are not.

A run may be an A/B test: two texts, each person given one at random — each worker sends both, so the two meet the
same time, base and workers, and their difference is the text's (compare). A test is its pair of texts: a run
again with the same two goes on with it.
"""
import math
import os
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta

from modules import costs, json_file, stop_list

STATE_NAME = "outreach.json"
SENDS_NAME = "outreach_sends.jsonl"
DIALOGS_NAME = "outreach_dialogs.jsonl"
READS_NAME = "outreach_reads.jsonl"
PAYMENTS_NAME = "outreach_payments.jsonl"
JOINS_NAME = "outreach_joins.jsonl"
REFUSALS_NAME = "outreach_refusals.jsonl"
STAGES_NAME = "outreach_stages.jsonl"
# a soft no: a refusal, not a lead (a request to stop writing is one too: modules/stop_list.wants_out)
# (?<!\w): a word's start — «мне интересно», «мне нужно» hold «не …» and are no refusal
_REFUSES = re.compile(r"(?<!\w)(?:не\s*интерес|неинтерес|нет[,.!\s]*спасибо|не\s*надо|не\s*нужно|не\s*актуальн|"
                      r"не\s*подходит|no,?\s*thanks|not\s+interested)", re.IGNORECASE)
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
# a lead's way after its answer, as outreach CRMs name it: a refusal is NOT_INTERESTED, any other answer is NEW by
# itself; then marked by an admin on its card (🔖, bot/routers/leads.py), each a step further; LOST apart, with its
# reason; NEW marked takes a mistaken mark back; WON (PAID_STAGE) is the payments' (_paid), never marked here. The keys
# are the log's: kept as they were
NEW, INTEREST, QUALIFIED, INVOICE, LOST = "new", "interest", "qualified", "invoice", "lost"
STAGES = {NEW: "🆕 New", INTEREST: "💡 Interested", QUALIFIED: "🏅 Qualified", INVOICE: "🧾 Offer sent",
          LOST: "❌ Lost"}
STEPS = (INTEREST, QUALIFIED, INVOICE)  # in order: one marked further has passed the ones before
PAID_STAGE = "💰 Won"
NOT_INTERESTED = "🙅 Not interested"
LOST_REASONS = ("💸 Price", "⏳ Timing", "👻 Ghosted", "🧩 Not a fit")  # or one typed
_OLD_REASONS = {"💸 дорого": "💸 Price", "⏳ не сейчас": "⏳ Timing", "👻 пропал": "👻 Ghosted"}  # marked before
FIRST_HOUR, LAST_HOUR = 10, 21  # people are written to only between these hours, Moscow time (modules/moscow_time.py)
REPLY_HOURS = 72  # an answer counts within this after the send: hypotheses compare alike
REPLY_WINDOW = timedelta(hours=REPLY_HOURS)
UNSEEN_DAYS = 7  # a send not seen read in this long: the person blocked the worker or archived the chat, likely
UNSEEN = timedelta(days=UNSEEN_DAYS)
ATTRIBUTION_DAYS = 30  # a Toolsy payment counts for the mailing if its first came within this after the send
ATTRIBUTION = timedelta(days=ATTRIBUTION_DAYS)
MIN_SENDS = 1000  # fewer sends counted: a difference of a few points is noise (5% against 8% needs ~1050 each)
Z95 = 1.96  # the 95% confidence interval's
Z_POWER = 0.84  # 80% power: a real difference of that size is found 4 times of 5
VARIANTS = ("A", "B")
PRIOR_SENDS = 50  # a source's rate is pulled to the project's as if by this many sends of it (source_scores)
TOP_MIN_SENDS = 30  # a source shown among the best only with this many counted sends
LEADS, REVENUE = "leads", "revenue"  # what a source is ranked by (source_scores)
MIN_PAYERS = 20  # paid-for sends among the counted ones: from then on the sources are ranked by the revenue
SRM_P = 0.001  # the sends' split this unlikely by chance: a variant is cut on the way (a strict bar: no false alarms)
INVITE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:\+|joinchat/)([\w-]+)")
SHOWN_VARIANT = 30  # of a variant's text, in a test's title
MAX_REPLY_TEXT = 1000  # of a reply's text, kept
MAX_REPORT_REPLIES = 50  # dialogs per hypothesis, in the report
MAX_DIALOG_MESSAGES = 20  # per dialog, in the report
# a hypothesis's HADI cycle, each letter a stage (stage): H — worded, with its target, no mailing under it yet; A — its
# mailings go; D — their data are enough to judge it (its metric's CI wholly above or below the target: suggested);
# I — concluded: its result (VERDICTS: the keys kept from before) and insight, the next hypothesis ↳ from it
HADI = {"H": "H · Hypothesis", "A": "A · Action", "D": "D · Data", "I": "I · Insights"}
VERDICTS = {"yes": "✅ Confirmed", "no": "❌ Rejected", "unclear": "🤷 Inconclusive"}
# a hypothesis's primary metric — the one its target is set on, before it runs —: (hits, out of) in _numbers, of the
# sends whose result is final (measure): RR, OR — past REPLY_WINDOW; CR — past ATTRIBUTION
METRICS = {"RR": ("replied", "counted"), "OR": ("read", "readable"), "CR": ("settled_paid", "settled")}
FORMULA = "«Если <что меняем>, то <метрика> дойдёт до <цели>, потому что <почему>»"  # how a hypothesis is worded
EXAMPLE = "«Если начать с вопроса о канале, RR вырастет с 3% до 5%, потому что это не похоже на спам»"
NO_HYPOTHESIS = "Без гипотезы"
FOLLOWUP = "followup"  # a follow-up's run (add_run's kind)
FOLLOW_READ, FOLLOW_UNREAD, FOLLOW_ALL = "read", "unread", "all"  # whom a follow-up takes (pick)
# ✈️ Автопилот stops (guard) once its last GUARD_WINDOW sends (GUARD_MIN at least) have this share or more:
GUARD_WINDOW, GUARD_MIN = 300, 100
STOP_MAX = 0.02  # of people who asked not to be written to
NEGATIVE_MAX = 0.05  # of refusals and those
UNSEEN_MAX = 0.5  # of sends never read in UNSEEN_DAYS, among those that old
# a source's workers' restrictions per send, their part (_blocks): its people go last (source_verdicts)
BLOCKS_MAX = 0.01
# a worker is paused sooner by its own sends (worker_verdicts): this many of its last WORKER_WINDOW people asked to
# stop — GUARD_MIN would take it a week and more at a daily cap, and Telegram restricts it sooner
WORKER_WINDOW, WORKER_STOPS = 30, 2
# a hypothesis's first mailings are its pilot (pilot) until PILOT_MIN sends, to judge by: this many people at most a
# run, then PILOT_WAIT before the next one, which goes on only if the pilot's sends are within guard's bars
PILOT_SIZE, PILOT_MIN = 100, 50
PILOT_BLOCKS = 2  # its workers restricted by Telegram: the pilot failed (one may be a weak account's own fault)
PILOT_HOURS = 24
PILOT_WAIT = timedelta(hours=PILOT_HOURS)
# the metrics as every screen and the report name them: (abbreviation, what it is, how it is counted)
GLOSSARY = (
    ("Sent", "отправлено", "сообщения рассылки, дошедшие до Telegram"),
    ("OR", "Open Rate, прочтения", f"прочитали за {REPLY_HOURS} ч / отправки, чьё прочтение видно"),
    ("RR", "Reply Rate, ответы-лиды", f"лиды за {REPLY_HOURS} ч / отправки старше {REPLY_HOURS} ч"),
    ("RTR", "Reply-to-Read (как CTOR в email)", "лиды / прочитавшие: сила тела и призыва, без превью; "
            "показывается, когда видны прочтения без ответа (последние 100 чатов воркера), иначе был бы 100%"),
    ("JR", "Join Rate, вступления", "вступили по ссылке t.me/+… / получили её"),
    ("Not interested", "отказы", "ответы-отказы («не интересно», «не пишите») / отправки"),
    (f"Unread {UNSEEN_DAYS}d", "не прочитали", f"не прочитано за {UNSEEN_DAYS} дн.: блок воркера или архив"),
    ("Leads", "лиды", "ответы за всё время, кроме отказов"),
    ("Customers", "клиенты", "оплатившие (Toolsy или отметка)"),
    ("Funnel", "путь лида",
     f"ответ-отказ — {NOT_INTERESTED}, любой другой — сам {STAGES[NEW]} → {STAGES[INTEREST]} → "
     f"{STAGES[QUALIFIED]} → {STAGES[INVOICE]} (отмечает админ в карточке 🔖; {STAGES[NEW]} там — отмена ошибочной "
     f"отметки) → {PAID_STAGE} (по оплатам); {STAGES[LOST]} — с причиной; в строке воронки от Leads, каждый шаг — "
     f"доля от предыдущего"),
    ("CR", "Conversion Rate, сквозная", "клиенты / отправки (в email CR считают от кликов — у нас это L2C)"),
    ("L2C", "Lead-to-Customer", "оплатившие лиды / лиды"),
    ("LTV", "Lifetime Value, выручка с клиента", "Revenue / клиенты — все оплаты клиента на сегодня, продления тоже"),
    ("RPS", "Revenue per Send", "Revenue / отправки — главная итоговая метрика"),
    ("RPL", "Revenue per Lead (как EPC в email)",
     "Revenue / лиды: сколько приносит лид; CPL ниже RPL — лиды окупаются"),
    ("Spend", "расходы", "внесено в «💸 Расходы»"),
    ("Revenue", "выручка", "сумма оплат"),
    ("Profit", "прибыль", "Revenue − Spend"),
    ("ROI", "Return on Investment", "(Revenue − Spend) / Spend"),
    ("CPM", "цена 1000 отправок", "Spend / отправки × 1000"),
    ("CPL", "Cost per Lead", "Spend / лиды"),
    ("CAC", "Customer Acquisition Cost", "Spend / клиенты; окупается, пока CAC < LTV"),
    ("Payback", "окупаемость", "в минусе: сколько ещё отправок без новых расходов вернут Spend — −Profit / RPS"),
    ("CI", "95% доверительный интервал", "по Уилсону: где почти наверняка истинная доля"),
    ("TTR", "Time to Reply", "медиана времени от отправки до ответа"),
    ("Uplift", "прирост B к A", "(B − A) / A; 🏆 — по RR, строка CR показывает, в ту ли сторону идут деньги"),
    ("p", "p-value", "вероятность получить такую разницу случайно; < 0.05 — значимо"),
)


def legend(text: str) -> str:
    """«RR — Reply Rate, ответы-лиды · …»: the GLOSSARY's names of the abbreviations `text` shows (each as a word of
    its own: OR is not ROI's), for the line under the numbers; "" if it shows none."""
    return " · ".join(f"{abbr} — {name}" for abbr, name, _ in GLOSSARY
                      if re.search(rf"(?<![\w-]){re.escape(abbr)}(?![\w-])", text))


def _lines(home: str, name: str) -> list[dict]:
    """The project's log `name` (a *_NAME), as logged."""
    return json_file.load_lines(os.path.join(home, name))


def _append(home: str, name: str, entry: dict):
    json_file.append_line(os.path.join(home, name), entry)


def _now() -> str:
    return datetime.now().strftime(TIME_FORMAT)


class Unreadable(ValueError):
    """STATE_NAME edited by hand so that it can't be read: said where it is used, never rewritten (its hypotheses
    would be lost) — every change here reads it first."""


def load(home: str) -> dict:
    try:
        return json_file.load(os.path.join(home, STATE_NAME), {"hypotheses": [], "runs": []})
    except ValueError as err:
        raise Unreadable(str(err)) from err


def _save(home: str, state: dict):
    json_file.save(os.path.join(home, STATE_NAME), state)


def add_hypothesis(home: str, text: str, target: dict | None = None, parent: int | None = None) -> int:
    """Its number: never one given before, a deleted one's neither — an older card's button, a mailing step or a
    report naming #N means that one hypothesis. `target`: {"metric": METRICS' key, "value": the % it is to reach,
    "baseline": the project's then (baseline)}; `parent`: the hypothesis it iterates on."""
    state = load(home)
    number = max([state.get("last_hypothesis", 0), *(h["id"] for h in state["hypotheses"])]) + 1
    state["last_hypothesis"] = number
    hypothesis = {"id": number, "text": text, "created": _now()}
    if target:
        hypothesis["target"] = target
    if parent is not None:
        hypothesis["parent"] = parent
    state["hypotheses"].append(hypothesis)
    _save(home, state)
    return number


def baseline(home: str, metric: str) -> float | None:
    """A metric (METRICS) of the project now, in %, over every send: what a hypothesis's target is set against; None
    with none to count."""
    measured = measure(project_numbers(home), metric)
    return round(measured[0], 1) if measured else None


def set_target(home: str, number: int, target: dict) -> bool:
    """Its target anew — while it has none (one made before targets, or with ⏭ Без цели: a first one may come after
    its runs) or no mailing ran under it: one changed after the data is seen is fitted to them; False if not set (no
    such open hypothesis, or it has a target and ran)."""
    state = load(home)
    found = _find(state, number)
    if found is None or found.get("closed") or (found.get("target") and _ran(state, number)):
        return False
    found["target"] = target
    _save(home, state)
    return True


def open_hypotheses(home: str) -> list[dict]:
    return [h for h in load(home)["hypotheses"] if not h.get("closed")]


def _find(state: dict, number: int) -> dict | None:
    return next((h for h in state["hypotheses"] if h["id"] == number), None)


def find_hypothesis(home: str, number: int) -> dict | None:
    return _find(load(home), number)


def edit_hypothesis(home: str, number: int, text: str) -> bool:
    """Its text anew (a typo, a sharper wording) — only while no mailing ran under it: its numbers are of the text it
    had; False if not changed (no such hypothesis, or it ran)."""
    state = load(home)
    found = _find(state, number)
    if found is None or _ran(state, number):
        return False
    found["text"] = text
    _save(home, state)
    return True


def _ran(state: dict, number: int) -> bool:
    return any(run.get("hypothesis") == number for run in state["runs"])


def has_runs(home: str, number: int) -> bool:
    return _ran(load(home), number)


def delete_hypothesis(home: str, number: int) -> bool:
    """Gone, if no mailing ran under it (one that did is data: it is closed instead); False if not deleted."""
    state = load(home)
    if _ran(state, number):
        return False
    kept = [h for h in state["hypotheses"] if h["id"] != number]
    if len(kept) == len(state["hypotheses"]):
        return False
    state["hypotheses"] = kept
    _save(home, state)
    return True


def close_hypothesis(home: str, number: int, verdict: str, insight: str = "") -> bool:
    """Concluded (I): its result (VERDICTS) and the insight drawn; False if there is no such open hypothesis."""
    state = load(home)
    found = _find(state, number)
    if found is None or found.get("closed"):
        return False
    found.update(verdict=verdict, insight=insight, closed=_now())
    _save(home, state)
    return True


def invite_links(text: str, urls: Sequence[str] = ()) -> list[str]:
    """The invite links (t.me/+hash, t.me/joinchat/hash) in a text and its hidden links, as Telegram exports them."""
    hashes = INVITE.findall(" ".join([text or "", *urls]))
    return [f"https://t.me/+{h}" for h in dict.fromkeys(hashes)]


def add_run(home: str, hypothesis: int | None, segment: str, text: str, media: int, planned: int,
            variants: list[dict] | None = None, links: list[str] | None = None, kind: str | None = None) -> int:
    """A mailing run under `hypothesis` (None: under none): what it sent and to whom; its number for log_send.
    `variants`: an A/B run's texts ({text, media, links, source} each, VARIANTS' order; `source`: where the message
    was sent to the bot, for the winner's reuse); `text` and `media` are A's then. `links`: its invite links.
    `kind`: FOLLOWUP for a follow-up's run (followup_candidates)."""
    state = load(home)
    number = max((r["id"] for r in state["runs"]), default=0) + 1
    run = {"id": number, "hypothesis": hypothesis, "started": _now(), "segment": segment, "text": text,
           "media": media, "planned": planned}
    if variants:
        run["variants"] = variants
    if links:
        run["links"] = links
    if kind:
        run["kind"] = kind
    state["runs"].append(run)
    _save(home, state)
    return number


def _mark_run(home: str, run: int, mark):
    state = load(home)
    if (entry := next((r for r in state["runs"] if r["id"] == run), None)) is not None:
        mark(entry)
        _save(home, state)


def log_block(home: str, run: int, worker: str):
    """A worker of the run out by Telegram's restriction for spam (functions/pmmailing.py): run["blocked"]."""
    _mark_run(home, run, lambda entry: entry.setdefault("blocked", []).append(worker))


def mark_stopped(home: str, run: int, why: str):
    """The run stopped as too many of its workers were restricted: run["stopped"] (guard brakes ✈️ Автопилот)."""
    _mark_run(home, run, lambda entry: entry.update(stopped=why))


def mark_cancelled(home: str, run: int):
    """The run stopped by ⏹: run["cancelled"] — the report says so; no guard nor pilot takes it for a bad sign."""
    _mark_run(home, run, lambda entry: entry.update(cancelled=True))


def blocked_line(runs: list[dict], sent: int = 0) -> str | None:
    """The runs' Telegram restrictions in a line (📈 Итоги, a hypothesis's card and report), per 1000 of their `sent`
    sends too — comparable between hypotheses and over time —; None if there were none. Not by an A/B test's variant:
    each worker sends both."""
    blocked = [run for run in runs if run.get("blocked")]
    if not blocked:
        return None
    count = sum(len(run["blocked"]) for run in blocked)
    stopped = sum(1 for run in runs if run.get("stopped"))
    return (f"🚫 Ограничений Telegram у воркеров: {count} "
            f"(в запусках: {len(blocked)}" + (f", остановлено: {stopped}" if stopped else "") + ")"
            + (f" — {count * 1000 / sent:.1f} на 1000 отправок" if sent else ""))


def run_hypothesis(home: str, run: int) -> int | None:
    """The hypothesis the run went under (a new one typed in its flow: made when it started)."""
    return next((r.get("hypothesis") for r in load(home)["runs"] if r["id"] == run), None)


def sends(home: str) -> list[dict]:
    """The project's sends (log_send's entries), as logged."""
    return _lines(home, SENDS_NAME)


_names: dict[str, tuple[tuple[int, int, int] | None, dict]] = {}  # home -> (its sends log's stamp, usernames')


def usernames(home: str) -> dict[tuple[str, int], str]:
    """{(worker, person): their @username as the last send that knew it logged it}. The log is read again only once
    it changed: a lead card, a reply, the inbox and the stop list ask on every tap."""
    stamp = json_file.stamp(os.path.join(home, SENDS_NAME))
    cached = _names.get(home)
    if cached is None or cached[0] != stamp:
        cached = _names[home] = (stamp, {(s["worker"], s["user"]): s["username"] for s in sends(home)
                                         if s.get("username")})
    return dict(cached[1])


def dialogs(home: str) -> list[dict]:
    """The project's dialogs' messages (log_message's entries), as logged."""
    return _lines(home, DIALOGS_NAME)


def log_send(home: str, run: int, worker: str, user: int, username: str | None, variant: str | None = None,
             msg: int | None = None, source: str | None = None, premium: bool | None = None):
    """`worker`: its session file's name; `variant`: an A/B run's (VARIANTS); `msg`: the sent message's id, for its
    read (log_read); `source`: the channel or group the person was found in (the base's Group), for the report's
    sources; `premium`: whether the person has Telegram Premium (the base's Premium; None: not known), for the
    report's Premium against the rest."""
    entry = {"run": run, "worker": worker, "user": user, "username": username, "at": _now()}
    if variant:
        entry["variant"] = variant
    if msg:
        entry["msg"] = msg
    if source:
        entry["source"] = source
    if premium is not None:
        entry["premium"] = premium
    _append(home, SENDS_NAME, entry)


def log_read(home: str, worker: str, user: int, max_id: int):
    """The person read the worker's messages up to `max_id` (seen now, by the replies' poll)."""
    _append(home, READS_NAME,
                          {"worker": worker, "user": user, "max_id": max_id, "at": _now()})


def run_links(home: str) -> list[str]:
    """Every invite link of the project's runs: whose joins to gather."""
    links = []
    for run in load(home)["runs"]:
        links += run.get("links", [])
        for variant in run.get("variants", []):
            links += variant.get("links", [])
    return list(dict.fromkeys(links))


def log_joins(home: str, link: str, joined: list[tuple[int, datetime]]) -> int:
    """Who joined by `link` and when (Telegram's time, in UTC): those not logged yet; how many they were."""
    path = os.path.join(home, JOINS_NAME)
    known = {entry["user"] for entry in json_file.load_lines(path) if entry["link"] == link}
    new = 0
    for user, at in joined:
        if user in known:
            continue
        known.add(user)
        json_file.append_line(path, {"link": link, "user": user, "at": at.astimezone().strftime(TIME_FORMAT)})
        new += 1
    return new


def find_mailed(home: str, who: str) -> tuple[str, int] | None:
    """(worker, person) of the last send to `who` (an id, @username or username), or None if none was mailed."""
    who = who.strip().lstrip("@").lower()
    if not who:
        return None
    sends = sorted(_lines(home, SENDS_NAME), key=lambda s: s["at"])
    # the person's id: a send that knew their username tells it to the others (a base row may have had none)
    users = {send["user"] for send in sends if str(send["user"]) == who or (send.get("username") or "").lower() == who}
    found = [send for send in sends if send["user"] in users]
    return (found[-1]["worker"], found[-1]["user"]) if found else None


def log_payment(home: str, worker: str, user: int, amount: float | None, at: datetime | None = None,
                toolsy: bool = False, currency: str = ""):
    """The person paid (`amount`, None: not given); the last mark stands — 0 takes it off. `at`: when (else now);
    `toolsy`: synced from Toolsy (sync_payments), which outranks an admin's mark (_paid); `currency`: Toolsy's code
    of it («RUB», «RUB/USD» for a person's payments in both)."""
    entry = {"worker": worker, "user": user, "amount": amount,
             "at": at.astimezone().strftime(TIME_FORMAT) if at else _now()}
    if toolsy:
        entry["toolsy"] = True
    if currency:
        entry["currency"] = currency
    _append(home, PAYMENTS_NAME, entry)


def synced_payment(home: str, user: int) -> float | None:
    """The person's sum synced from Toolsy (0: refunded), which an admin's mark can't change, whichever worker's
    (_paid); None if none."""
    last = {m["worker"]: m["amount"] for m in _lines(home, PAYMENTS_NAME)
            if m.get("toolsy") and m["user"] == user}  # a pair each: the one moved from holds 0
    return sum(last.values()) if last else None


def _attributed(home: str, payments: list[dict]) -> tuple[dict, dict]:
    """({person: [their sends, in order]}, {person: (their sum, first payment, the send it goes to, its currency)}):
    the last send to them before their first payment if it came within ATTRIBUTION of it (paid before any send: a
    customer already, not the mailing's); the currency: their payments' codes, «RUB/USD» if several."""
    by_user: dict = {}  # person -> [sum, first payment, currencies]
    for payment in payments:
        total = by_user.setdefault(payment["user"], [0.0, payment["at"], set()])
        total[0] += payment["amount"]
        total[1] = min(total[1], payment["at"])
        if payment.get("currency"):
            total[2].add(payment["currency"])
    sends = defaultdict(list)
    for send in sorted(_lines(home, SENDS_NAME), key=lambda s: s["at"]):
        sends[send["user"]].append(send)
    found = {}
    for user, (total, first, codes) in by_user.items():
        when = first.astimezone().strftime(TIME_FORMAT)  # local, as the sends' times
        before = [send for send in sends[user] if send["at"] <= when]
        if before and _time(when) - _time(before[-1]["at"]) <= ATTRIBUTION:
            found[user] = (round(total, 2), first, before[-1], "/".join(sorted(codes)))
    return sends, found


def claims(home: str, payments: list[dict]) -> dict[int, str]:
    """{person: when the send their payments would go to went}: where two projects claim one, the later send's takes
    them (bot/services/toolsy_sync.py)."""
    return {user: send["at"] for user, (_, _, send, _) in _attributed(home, payments)[1].items()}


def sync_payments(home: str, payments: list[dict]) -> tuple[int, list[dict]]:
    """Toolsy's payments (modules/toolsy.fetch) as payment marks: a person's sum, to the send _attributed gives. A
    mark only where the sum differs from the pair's last synced one; a pair synced before whose payments are gone
    (refunded, or taken by another project) gets 0. (people matched, the marks written: each {"user", "username",
    "amount", "was": the sum before, "hypothesis", "variant": its send's}); Unreadable for STATE_NAME edited badly."""
    runs = _runs(home)
    sends, found = _attributed(home, payments)
    wanted = {(send["worker"], user): (total, first, send, code) for user, (total, first, send, code) in found.items()}
    synced = {(m["worker"], m["user"]): m for m in _lines(home, PAYMENTS_NAME)
              if m.get("toolsy")}  # in the file's order: the last one

    def change(user: int, send: dict | None, amount: float, was: float) -> dict:
        send = send or {}
        return {"user": user, "username": send.get("username"), "amount": amount, "was": was,
                "hypothesis": runs.get(send.get("run"), {}).get("hypothesis"), "variant": send.get("variant")}

    changes = []
    for (worker, user), (total, first, send, code) in wanted.items():
        mark = synced.get((worker, user), {})
        was = mark.get("amount", 0)
        # a mark made before its currency was kept: written again, no news to tell
        if was != total or (code and mark.get("currency") != code):
            log_payment(home, worker, user, total, first, toolsy=True, currency=code)
        if was != total:
            changes.append(change(user, send, total, was))
    for (worker, user), mark in synced.items():
        if mark["amount"] and (worker, user) not in wanted:
            log_payment(home, worker, user, 0, toolsy=True)
            send = next((s for s in reversed(sends[user]) if s["worker"] == worker and s["at"] <= mark["at"]), None)
            changes.append(change(user, send, 0, mark["amount"]))
    return len(wanted), changes


def refuses(text: str) -> bool:
    """What a person wrote is a soft no («не интересно», «нет, спасибо»): their answer is a refusal, not a lead."""
    return bool(_REFUSES.search(text or ""))


def log_refusal(home: str, worker: str, user: int, on: bool = True):
    """The person's answer to the worker marked a refusal (`on`), or the mark taken off; the last mark stands."""
    _append(home, REFUSALS_NAME, {"worker": worker, "user": user, "at": _now(), "on": on})


def refusals(home: str) -> dict[tuple[str, int], str]:
    """{(worker, person): when} of those whose last refusal mark is on."""
    last = {}
    for mark in _lines(home, REFUSALS_NAME):
        last[(mark["worker"], mark["user"])] = mark
    return {pair: mark["at"] for pair, mark in last.items() if mark.get("on", True)}


def refused_pairs(home: str) -> set[tuple[str, int]]:
    """(worker, person) whose last refusal mark is on."""
    return set(refusals(home))


def log_stage(home: str, worker: str, user: int, stage: str, reason: str | None = None):
    """The lead (the person's answer to the worker) marked at `stage` (STAGES; LOST with its `reason`). A stage on the
    way (STEPS) takes a refusal mark off, as ↩️ Не отказ does: the person is a lead after all."""
    if stage in STEPS and (worker, user) in refused_pairs(home):
        log_refusal(home, worker, user, on=False)
    entry = {"worker": worker, "user": user, "stage": stage, "at": _now()}
    if reason:
        entry["reason"] = reason
    _append(home, STAGES_NAME, entry)


def lead_stages(home: str) -> dict[tuple[str, int], dict]:
    """{(worker, person): {"stage": the last marked, "at": when, "reason": LOST's, "reached": how many of STEPS they
    got through at most — since the last NEW, which takes a mistaken mark back}}."""
    found: dict = {}
    for mark in _lines(home, STAGES_NAME):
        pair = (mark["worker"], mark["user"])
        step = STEPS.index(mark["stage"]) + 1 if mark["stage"] in STEPS else 0
        reason = mark.get("reason")
        found[pair] = {"stage": mark["stage"], "at": mark["at"], "reason": _OLD_REASONS.get(reason or "", reason),
                       "reached": 0 if mark["stage"] == NEW else max(step, found.get(pair, {}).get("reached", 0))}
    return found


def stage_moves(home: str, day: str) -> dict[str, int]:
    """{stage: how many leads were marked at it on `day` ("YYYY-MM-DD")}, for the evening's summary."""
    moves: defaultdict = defaultdict(int)
    for mark in _lines(home, STAGES_NAME):
        if mark["at"].startswith(day):
            moves[mark["stage"]] += 1
    return dict(moves)


def log_message(home: str, worker: str, user: int, text: str, out: bool = False, auto: bool = False,
                at: datetime | None = None):
    """A message of the dialog between the worker and the person: theirs, or (`out`) the worker's — the auto-reply
    (`auto`) or an admin's answer. `at`: when it was written (Telegram's time, in UTC), else now."""
    when = at.astimezone().strftime(TIME_FORMAT) if at else _now()  # local, as the sends' times
    entry = {"worker": worker, "user": user, "at": when, "text": text[:MAX_REPLY_TEXT]}
    if out:
        entry.update(dir="out", auto=auto)
    _append(home, DIALOGS_NAME, entry)


def guard(home: str, followup: bool, hypothesis: int | None, since: str, now: datetime | None = None) -> str | None:
    """Why ✈️ Автопилот's mailing (`followup`: its follow-up) should stop, by its last GUARD_WINDOW sends under
    `hypothesis` from `since` on: too many of the people asked to stop (STOP_MAX), refused or asked to stop
    (NEGATIVE_MAX), never read it in UNSEEN_DAYS — blocked or archived (UNSEEN_MAX, among those that old) — or carry
    BLOCKS_MAX of its workers' restrictions (_blocked: scattered over runs none of which stopped); or its last run since
    then stopped by its workers' restrictions; None while they are fine or fewer than GUARD_MIN."""
    now = now or datetime.now()
    runs = _runs(home)

    def mine(run) -> bool:
        return run.get("hypothesis") == hypothesis and (run.get("kind") == FOLLOWUP) == followup

    # its last run stopped by its workers' restrictions (functions/pmmailing.py): its text or base burns accounts
    last = max((run for run in runs.values() if mine(run) and run["started"] >= since), key=lambda r: r["id"],
               default=None)
    if last is not None and last.get("stopped"):
        return f"последний запуск остановлен: {last['stopped']}"

    def ours(send) -> bool:
        return mine(runs.get(send["run"], {})) and send["at"] >= since

    window = [s for s in _joined(home) if ours(s)][-GUARD_WINDOW:]  # in time order
    return _verdict(window, now) or _blocked(window)


def worker_verdicts(home: str, since: dict[str, str], now: datetime | None = None) -> dict[str, str]:
    """{worker (its session file's name): why} of the workers whose own last GUARD_WINDOW sends — the mailing's and the
    follow-up's, from `since` ({worker: when}: its last ▶️ Вернуть) on — are past guard's bars (_verdict), or whose
    last WORKER_WINDOW have WORKER_STOPS people who asked to stop (_stops); the fine ones left out."""
    now = now or datetime.now()
    by_worker = defaultdict(list)
    for send in _joined(home):  # in time order
        if send["at"] >= since.get(send["worker"], ""):
            by_worker[send["worker"]].append(send)
    stopped = stop_list.load()
    return {worker: why for worker, sends in by_worker.items()
            if (why := _verdict(sends[-GUARD_WINDOW:], now, stopped=stopped)
                or _stops(sends[-WORKER_WINDOW:], stopped))}


def source_verdicts(sends: list[dict], now: datetime) -> dict[str, str]:
    """{source (the base's Group): why} of the sources whose people's last GUARD_WINDOW sends (`sends`: all_sends')
    are past guard's bars (_verdict) or carry BLOCKS_MAX of the workers' restrictions (_blocks) — the mailing takes
    them last (rank); the fine ones and those with fewer than GUARD_MIN sends left out."""
    by_source = defaultdict(list)
    for send in sends:  # in time order
        if send.get("source"):
            by_source[send["source"]].append(send)
    stopped = stop_list.load()
    return {source: why for source, group in by_source.items()
            if (why := _verdict(group[-GUARD_WINDOW:], now, stopped=stopped) or _blocked(group[-GUARD_WINDOW:]))}


def _blocked(sends: list[dict]) -> str | None:
    """Why writing to these sends' people (or with their text) should wait: their part of the workers' restrictions is
    BLOCKS_MAX or more; None below it or with fewer than GUARD_MIN sends."""
    if len(sends) < GUARD_MIN:
        return None
    share = sum(s["block"] for s in sends) / len(sends)
    if share < BLOCKS_MAX:
        return None
    return (f"ограничений Telegram {share * 1000:.1f} на 1000 из {len(sends)} последних отправок "
            f"(порог {BLOCKS_MAX * 1000:g})")


def pilot(home: str, hypothesis: int | None, now: datetime | None = None
          ) -> tuple[bool, timedelta | None, str | None]:
    """(the next mailing under `hypothesis` is its pilot — PILOT_SIZE people at most —, how long its pilot still waits
    — PILOT_WAIT from its last run's start —, why no more mailing should go under it — a run of its pilot stopped by
    its workers' restrictions, PILOT_BLOCKS of its workers restricted though none was, or its sends past guard's bars).
    Its pilot: its first runs until their sends are PILOT_MIN, to judge by — a day's run of few workers may send fewer:
    the next one is the pilot still. Its follow-ups are no mailing; one under none has no pilot, nor one past its pilot
    — a mailing under it after a failed one too (🧪 warns of it): the guard's then. A run stopped by ⏹ before
    PILOT_MIN sends is as if not run."""
    if hypothesis is None:
        return False, None, None
    runs = [run for run in load(home)["runs"] if run.get("hypothesis") == hypothesis and run.get("kind") != FOLLOWUP]
    if not runs:
        return True, None, None
    # the sends counted from their log alone: all_sends (every log joined) only once the pilot is judged
    sent = Counter(s["run"] for s in sends(home))
    # ⏹ before PILOT_MIN sends: nothing tested
    runs = [run for run in runs if not run.get("cancelled") or sent[run["id"]] >= PILOT_MIN]
    pilot_runs, total, blocked, failed = [], 0, set(), None
    for run in runs:
        if total >= PILOT_MIN or failed:
            return False, None, None  # past its pilot
        pilot_runs.append(run)
        total += sent[run["id"]]
        blocked |= set(run.get("blocked", []))
        if run.get("stopped"):
            failed = run["stopped"]
        elif len(blocked) >= PILOT_BLOCKS:
            failed = f"{len(blocked)} воркеров получили ограничение Telegram"
    if not pilot_runs:
        return True, None, None
    if failed:
        return False, None, f"пробная рассылка: {failed}"
    now = now or datetime.now()
    if (left := _time(pilot_runs[-1]["started"]) + PILOT_WAIT - now) > timedelta(0):
        return False, left, None
    if total < PILOT_MIN:  # too few to judge yet
        return True, None, None
    pilot_ids = {run["id"] for run in pilot_runs}
    why = _verdict([s for s in all_sends(home) if s["run"] in pilot_ids], now, PILOT_MIN)
    return False, None, why and f"пробная рассылка: {why}"


def _asked(sends: list[dict], stopped: dict) -> list[dict]:
    """The sends whose person was put on the stop list (`stopped`: stop_list.load's) after it — by themselves or 🚫,
    not by a list sent to the bot: that says nothing of the worker; nor a chat found closed: no one asked, and its send
    is the unseen's already."""
    return [s for s in sends if (entry := stopped.get(str(s["user"]), {})).get("at", "") >= s["at"]
            and stop_list.asked(entry)]


def _stops(sends: list[dict], stopped: dict) -> str | None:
    """Why the worker of these sends (its last WORKER_WINDOW) should pause: WORKER_STOPS of their people asked to
    stop (`stopped`: stop_list.load's) — each once, though written to twice (a follow-up); None below it."""
    asked = len({s["user"] for s in _asked(sends, stopped)})
    if asked < WORKER_STOPS:
        return None
    return f"попросили не писать {asked} из {len(sends)} последних отправок (порог {WORKER_STOPS})"


def resting(home: str, worker: str, now: datetime | None = None) -> str | None:
    """Why the worker (its session file's name) writes to no one more today: a person it wrote to asked today not to
    be written to (_asked) — the day a person complains, others report it as spam; None while no one has."""
    today = (now or datetime.now()).strftime("%Y-%m-%d")
    stopped = {user: entry for user, entry in stop_list.load().items()
               if entry.get("at", "") >= today and stop_list.asked(entry)}
    if not stopped:  # most days: the sends are not read at all
        return None
    mine = [s for s in sends(home) if s["worker"] == worker]
    if not _asked(mine, stopped):
        return None
    return "сегодня человек попросил не писать — отдыхает до завтра"


def _verdict(sends: list[dict], now: datetime, least: int = GUARD_MIN, stopped: dict | None = None) -> str | None:
    """Why writing should stop, by these sends (_joined's, in time order): too many of their people asked to stop
    (STOP_MAX), refused or asked to stop (NEGATIVE_MAX), or never read it in UNSEEN_DAYS — blocked or archived
    (UNSEEN_MAX, among those that old); None while they are fine or fewer than `least`. `stopped`: stop_list.load's,
    if the caller judges many groups by it."""
    if len(sends) < least:
        return None
    asked = _asked(sends, stop_list.load() if stopped is None else stopped)
    negative = {id(s) for s in asked} | {id(s) for s in sends if s["reply"] and s["refused"]}
    cut = _until(now, UNSEEN)
    old = [s for s in sends if s.get("msg") and s["at"] <= cut]
    unseen = [s for s in old if s["read"] is None and not s["reply"]]
    found = [(len(asked), len(sends), STOP_MAX, "попросили не писать"),
             (len(negative), len(sends), NEGATIVE_MAX, "отказались или попросили не писать")]
    if len(old) >= least:
        found.append((len(unseen), len(old), UNSEEN_MAX, f"не прочитали за {UNSEEN_DAYS} дн. (заблокировали?)"))
    for hits, total, limit, what in found:
        if hits / total >= limit:
            return f"{what} {hits / total * 100:.1f}% из {total} последних отправок (порог {limit * 100:g}%)"
    return None


_queues: dict[str, tuple[tuple, list[dict]]] = {}  # home -> (its logs' stamps, unanswered's)


def unanswered(home: str) -> list[dict]:
    """The dialogs where the person wrote after the worker's last answer by a person (an admin's ✍️; the auto-reply
    is no answer), their answer not a refusal: [{"worker", "user", "username", "since": their first message since
    that answer, "last": their last one, "text": its text}], the longest waiting first. The logs are read again only
    once one changed: the inbox's reminder asks every few minutes, each project card too."""
    stamps = tuple(json_file.stamp(os.path.join(home, name)) for name in (DIALOGS_NAME, REFUSALS_NAME, SENDS_NAME))
    cached = _queues.get(home)
    if cached is None or cached[0] != stamps:
        cached = _queues[home] = (stamps, _unanswered(home))
    return [dict(entry) for entry in cached[1]]


def _unanswered(home: str) -> list[dict]:
    pending: dict = {}  # (worker, person) -> their messages since the last answer by a person
    for message in sorted(dialogs(home), key=lambda m: m["at"]):
        pair = (message["worker"], message["user"])
        if message.get("dir") != "out":
            pending.setdefault(pair, []).append(message)
        elif not message.get("auto"):
            pending.pop(pair, None)
    refused = refused_pairs(home)
    names = usernames(home)
    found = [{"worker": worker, "user": user, "username": names.get((worker, user)), "since": messages[0]["at"],
              "last": messages[-1]["at"], "text": messages[-1].get("text", "")}
             for (worker, user), messages in pending.items() if (worker, user) not in refused]
    return sorted(found, key=lambda entry: entry["since"])


def _runs(home: str) -> dict:
    """The project's runs by their ids."""
    return {run["id"]: run for run in load(home)["runs"]}


def _time(value: str) -> datetime:
    return datetime.strptime(value, TIME_FORMAT)


def _until(now: datetime, age: timedelta) -> str:
    """The stamp a send at least `age` old is at or before: compared as text, no send's stamp parsed."""
    return (now - age).strftime(TIME_FORMAT)


def _links(run: dict | None, variant: str | None) -> list[str]:
    """The invite links a send of `run` carried: its variant's, else the run's."""
    if run is None:
        return []
    if variant and run.get("variants"):
        return run["variants"][VARIANTS.index(variant)].get("links", [])
    return run.get("links", [])


_JOINED_FROM = (SENDS_NAME, DIALOGS_NAME, REFUSALS_NAME, STAGES_NAME, READS_NAME, PAYMENTS_NAME, JOINS_NAME,
                STATE_NAME)  # what _joined reads (the runs: STATE_NAME's)
_joins_read: dict[str, tuple[tuple, list[dict]]] = {}  # home -> (_JOINED_FROM's stamps, _joined's sends)


def _joined(home: str) -> list[dict]:
    """_join's sends, the logs read again only once one changed: the autopilot's start, a hypothesis card, 📈, 🧪, 🗂
    and 🏷 each ask for them, several times over. Each send a copy of its own."""
    stamps = tuple(json_file.stamp(os.path.join(home, name)) for name in _JOINED_FROM)
    cached = _joins_read.get(home)
    if cached is None or cached[0] != stamps:
        # the runs read after the stamps: ones a caller read before could be older than STATE_NAME's stamp
        cached = _joins_read[home] = (stamps, _join(home, _runs(home)))
    return [dict(send) for send in cached[1]]


def _join(home: str, runs: dict) -> list[dict]:
    """Every send, with its reply (`reply`: the entry, `delay`: how long after the send) if the person answered
    it — a worker and person's earliest message, to their last send before it, once — and the dialog from there
    (`dialog`: the messages both ways, whatever was sent to them later); `read`: how long after the send it was
    seen read (an answer is a read too), `payment`: the person's payment mark (_paid); `links`: the invite links it
    carried (`runs`: id -> run), `joined`: when the person joined by one (_joins)."""
    sends = sorted(_lines(home, SENDS_NAME), key=lambda s: s["at"])
    by_pair = defaultdict(list)
    for send in sends:
        send["reply"], send["dialog"], send["read"], send["payment"] = None, [], None, None
        send["refused"], send["stage"] = False, None
        send["links"], send["joined"] = _links(runs.get(send["run"]), send.get("variant")), None
        send["block"] = 0.0
        by_pair[(send["worker"], send["user"])].append(send)
    _blocks(sends, runs)
    answered: dict = {}  # (worker, person) -> the send they replied to
    for message in sorted(dialogs(home), key=lambda m: m["at"]):
        pair = (message["worker"], message["user"])
        if pair in answered:
            answered[pair]["dialog"].append(message)
            continue
        before = [send for send in by_pair.get(pair, []) if send["at"] <= message["at"]]
        if before and message.get("dir") != "out":  # the worker's own message first: no one's reply
            send = answered[pair] = before[-1]
            send["reply"], send["delay"] = message, _time(message["at"]) - _time(send["at"])
            send["read"] = send["delay"]
            send["dialog"].append(message)
    for pair in refused_pairs(home) & answered.keys():  # the answer they gave is a refusal: no lead
        answered[pair]["refused"] = True
    for pair, stage in lead_stages(home).items():  # how far the lead went after its answer
        if pair in answered:
            answered[pair]["stage"] = stage
    _read_marks(home, by_pair)
    _paid(home, by_pair, answered)
    _joins(home, sends)
    return sends


def _blocks(sends: list[dict], runs: dict):
    """A worker's Telegram restriction in a run (run["blocked"]) shared by its sends in that run alike — `block`: 1/N
    each —, so a source's people carry their part of it: no send of it comes after the restriction (it writes no more
    that run). One restricted before its first send of the run has none to share it."""
    by_run_worker = defaultdict(list)
    for send in sends:
        by_run_worker[(send["run"], send["worker"])].append(send)
    for run in runs.values():
        for worker in run.get("blocked", []):
            mine = by_run_worker.get((run["id"], worker), [])
            for send in mine:
                send["block"] += 1 / len(mine)


def all_sends(home: str) -> list[dict]:
    """Every send of the project, as _joined gives them: the logs read once for all their uses."""
    return _joined(home)


def followup_candidates(home: str, days: float, now: datetime | None = None) -> list[dict]:
    """Whom a follow-up may write to: each person mailed who never answered any worker (no message of theirs in the
    dialogs after its first send) and got no follow-up from any yet — one follow-up a person, from the worker that
    wrote to them last, its last send `days` old or older. [{"user_id", "username", "worker", "read": the last send
    seen read}], the earliest mailed first; pick takes whom of them."""
    now = now or datetime.now()
    runs = _runs(home)
    pairs = defaultdict(list)
    for send in _joined(home):  # in time order
        pairs[(send["worker"], send["user"])].append(send)
    done = {user for (_, user), sends in pairs.items()
            if any(s["reply"] for s in sends) or any(runs.get(s["run"], {}).get("kind") == FOLLOWUP for s in sends)}
    latest: dict = {}  # a person -> (worker, its sends): the worker that wrote to them last
    for (worker, user), sends in pairs.items():
        if user not in done and (user not in latest or sends[-1]["at"] > latest[user][1][-1]["at"]):
            latest[user] = (worker, sends)
    found = []
    for user, (worker, sends) in latest.items():
        last = sends[-1]
        if now - _time(last["at"]) < timedelta(days=days):
            continue
        username = next((s["username"] for s in reversed(sends) if s.get("username")), None)
        found.append({"user_id": user, "username": username, "worker": worker, "read": last["read"] is not None,
                      "at": last["at"]})
    found.sort(key=lambda person: person.pop("at"))
    return found


def pick(candidates: list[dict], who: str) -> list[dict]:
    """followup_candidates' `who`: FOLLOW_READ — the last send seen read, FOLLOW_UNREAD — not seen read, FOLLOW_ALL —
    either."""
    return [p for p in candidates if who == FOLLOW_ALL or p["read"] == (who == FOLLOW_READ)]


def _joins(home: str, sends: list[dict]):
    """A person's join by a link to their last send with it before the join (whichever worker sent it)."""
    by_user = defaultdict(list)
    for send in sends:
        if send["links"]:
            by_user[send["user"]].append(send)
    seen = set()
    for join in sorted(_lines(home, JOINS_NAME), key=lambda j: j["at"]):
        if (join["link"], join["user"]) in seen:
            continue
        seen.add((join["link"], join["user"]))
        before = [s for s in by_user.get(join["user"], []) if join["link"] in s["links"] and s["at"] <= join["at"]]
        if before and before[-1]["joined"] is None:
            before[-1]["joined"] = join["at"]


def _read_marks(home: str, by_pair: dict):
    """Each send with its message's id: read at the first read seen up to it (or its answer, if sooner)."""
    for mark in sorted(_lines(home, READS_NAME), key=lambda m: m["at"]):
        for send in by_pair.get((mark["worker"], mark["user"]), []):
            if send.get("msg") and send["msg"] <= mark["max_id"] and send["at"] <= mark["at"]:
                delay = _time(mark["at"]) - _time(send["at"])
                send["read"] = delay if send["read"] is None else min(send["read"], delay)


def paid_pairs(home: str) -> dict[tuple[str, int], dict]:
    """{(worker, person): their payment mark} of those who paid: a pair's last mark (an amount of 0: taken off). A
    person synced from Toolsy: the pair's last synced mark, in the file's order (its `at` is the first payment's), and
    no admin's mark of theirs, whichever worker's — or they would count twice."""
    marks = _lines(home, PAYMENTS_NAME)
    synced = {(mark["worker"], mark["user"]): mark for mark in marks if mark.get("toolsy")}
    synced_users = {user for _, user in synced}
    last = {}
    for mark in sorted(marks, key=lambda m: m["at"]):
        if mark["user"] not in synced_users:
            last[(mark["worker"], mark["user"])] = mark
    last.update(synced)
    return {pair: mark for pair, mark in last.items() if mark.get("amount") != 0}


def _paid(home: str, by_pair: dict, answered: dict):
    """Each payment (paid_pairs) to the send they answered, else their last send before it."""
    for pair, mark in paid_pairs(home).items():
        # a synced payment's time is known: the send before it, though they answered a later one
        send = (None if mark.get("toolsy") else answered.get(pair)) or next(
            (s for s in reversed(by_pair.get(pair, [])) if s["at"] <= mark["at"]), None)
        if send is not None:
            send["payment"] = mark


def interval(replied: int, counted: int) -> tuple[float, float]:
    """The rate's 95% confidence interval, in % (Wilson's: sound for small counts and rates near 0)."""
    if not counted:
        return 0.0, 0.0
    rate, z2 = replied / counted, Z95 ** 2
    center = (rate + z2 / (2 * counted)) / (1 + z2 / counted)
    margin = Z95 * math.sqrt(rate * (1 - rate) / counted + z2 / (4 * counted ** 2)) / (1 + z2 / counted)
    return max(0.0, center - margin) * 100, min(1.0, center + margin) * 100


def _numbers(sends: list[dict], now: datetime) -> dict:
    """The sends' numbers. The rate counts the sends whose REPLY_WINDOW is over (`counted`), an answer within it
    (`replied`): a younger send's answer may still come — while none is that old, all of them (`fresh` says so).
    `replied_all`: answered at all; the median delay of those."""
    window, unseen_at, attribution = (_until(now, age) for age in (REPLY_WINDOW, UNSEEN, ATTRIBUTION))
    matured = [s for s in sends if s["at"] <= window]
    counted = matured or sends
    # a lead: an answer within the window that is no refusal; the refusals counted apart
    replied = sum(map(_lead, counted))
    delays = [s["delay"] for s in sends if s["reply"]]
    readable = [s for s in counted if s.get("msg")]  # a send logged with its message's id: its read can be seen
    paid = [s for s in sends if s["payment"]]
    revenue = sum(s["payment"].get("amount") or 0 for s in paid)
    # Telegram takes a message to one who blocked the worker as sent: never read, it is the only sign
    unseen = sum(1 for s in sends if s.get("msg") and s["read"] is None and not s["reply"]
                 and s["at"] <= unseen_at)
    linked = [s for s in sends if s["links"]]
    settled = [s for s in sends if s["at"] <= attribution]  # their payments in: CR's final (measure)
    return {
        "funnel": _funnel(sends),
        "current": _current(sends),
        "sent": len(sends),
        "counted": len(counted),
        "replied": replied,
        "replied_all": len(delays),
        "refused": sum(1 for s in sends if s["reply"] and s["refused"]),
        "leads": len(_answered(sends)),  # at any time: what the money bought
        "rate": replied / len(counted) * 100 if counted else 0.0,
        "interval": interval(replied, len(counted)),
        "median": statistics.median(delays) if delays else None,
        "fresh": len(matured) < len(sends),
        "matured": bool(matured),
        "readable": len(readable),
        "read": sum(1 for s in readable if s["read"] is not None and s["read"] <= REPLY_WINDOW),
        # of the readable ones read, those answered within the window, no refusal (an answer is a read: _joined)
        "read_replied": sum(map(_lead, readable)),
        "paid": len(paid),
        "paid_leads": len(_answered(paid)),
        "settled": len(settled),
        "settled_paid": sum(1 for s in settled if s["payment"]),
        "revenue": revenue,
        # Toolsy's codes of the payments («RUB/USD»: a person's in both); a mark by hand has none
        "currencies": sorted({code for s in paid for code in (s["payment"].get("currency") or "").split("/")
                              if code}),
        "linked": len(linked),
        "joined": sum(1 for s in linked if s["joined"]),
        "unseen": unseen,
        "blocks": sum(s["block"] for s in sends),  # the workers' restrictions, their part (_blocks)
    }


def _funnel(sends: list[dict]) -> dict | None:
    """How far the leads (an answer that is no refusal) went (their stages: lead_stages): `answered`, `reached` — how
    many got to each of STEPS (a payer to all of them) —, `paid`, `lost` with {reason: how many} (`reasons`); None
    while no one's stage is marked."""
    answered = _answered(sends)
    if not any(s["stage"] for s in answered):
        return None
    payers = _payers(sends)
    reached = [0] * len(STEPS)
    reasons: defaultdict = defaultdict(int)
    for send in answered:
        paid = (send["worker"], send["user"]) in payers
        stage = send["stage"] or {}
        for step in range(len(STEPS) if paid else stage.get("reached", 0)):
            reached[step] += 1
        if stage.get("stage") == LOST and not paid:
            reasons[stage.get("reason") or "без причины"] += 1
    return {"answered": len(answered), "reached": reached,
            "paid": sum(1 for s in answered if (s["worker"], s["user"]) in payers),
            "lost": sum(reasons.values()), "reasons": dict(reasons)}


def _answered(sends: list[dict]) -> list[dict]:
    """The leads: the sends answered with no refusal."""
    return [s for s in sends if s["reply"] and not s["refused"]]


def _lead(send: dict) -> bool:
    """A lead within the window: answered within REPLY_WINDOW, no refusal."""
    return bool(send["reply"] and send["delay"] <= REPLY_WINDOW and not send["refused"])


def _payers(sends: list[dict]) -> set[tuple[str, int]]:
    return {(s["worker"], s["user"]) for s in sends if s["payment"]}


def _current(sends: list[dict]) -> dict[str, int]:
    """{stage: how many leads are at it now} — PAID_STAGE: the payers whatever their mark, NEW: no stage marked (or
    NEW), NOT_INTERESTED: the refusals —, the funnel's people (_funnel), so the two agree."""
    payers = _payers(sends)
    found = dict.fromkeys(STAGES, 0) | {PAID_STAGE: 0, NOT_INTERESTED: 0}
    for send in _answered(sends):
        stage = PAID_STAGE if (send["worker"], send["user"]) in payers else (send["stage"] or {}).get("stage", NEW)
        found[stage] += 1
    found[NOT_INTERESTED] = sum(1 for s in sends if s["reply"] and s["refused"])
    return found


def funnel_line(funnel: dict) -> str:
    """The funnel in a line, from every lead (it entered as 🆕 New), each step with its share of the one before:
    «💬 Leads 40 → 💡 Interested 12 (30%) → 🏅 Qualified 7 (58%) → 🧾 Offer sent 4 (57%) → 💰 Won 2 (50%) · ❌ Lost 5
    (💸 Price 3, ⏳ Timing 2)»."""
    counts = [funnel["answered"], *funnel["reached"], funnel["paid"]]
    names = [STAGES[step] for step in STEPS] + [PAID_STAGE]
    steps = " → ".join(f"{name} {n} ({pct(n, before, 0)})"
                       for name, n, before in zip(names, counts[1:], counts, strict=False))
    lost = (f" · {STAGES[LOST]} {funnel['lost']} ({', '.join(f'{why} {n}' for why, n in funnel['reasons'].items())})"
            if funnel["lost"] else "")
    return f"💬 Leads {funnel['answered']} → {steps}{lost}"


def _pair(run: dict) -> tuple:
    """An A/B run's test: its two texts (and media counts)."""
    return tuple((v["text"], v.get("media", 0)) for v in run["variants"])


def stats(home: str, now: datetime | None = None, since: datetime | None = None) -> dict:
    """{hypothesis id (None: runs under none): its numbers (_numbers), `sends` and, with A/B runs under it, `ab`:
    its tests in the order they began, each {"texts": (A's, B's), "source": the last run's variants' sources,
    variant: the numbers of its sends of it}}. `since`: only the sends from then on, with what they brought whenever
    it came."""
    now = now or datetime.now()
    start = since.strftime(TIME_FORMAT) if since else ""
    runs = _runs(home)
    grouped = defaultdict(list)
    for send in _joined(home):
        if send["at"] >= start:
            grouped[runs.get(send["run"], {}).get("hypothesis")].append(send)
    result = {}
    for key, sends in grouped.items():
        result[key] = {**_numbers(sends, now), "sends": sends}
        tests: dict = {}  # pair -> (its last run, its sends), in the order they began
        for send in sends:
            run = runs.get(send["run"])
            if send.get("variant") and run and run.get("variants"):
                entry = tests.setdefault(_pair(run), [run, []])
                entry[1].append(send)
                entry[0] = max(entry[0], run, key=lambda r: r["id"])
        if tests:
            result[key]["ab"] = [
                {"texts": tuple(text for text, _ in pair), "source": [v.get("source") for v in run["variants"]],
                 **{v: _numbers([s for s in group if s["variant"] == v], now) for v in VARIANTS}}
                for pair, (run, group) in tests.items()]
    return result


def _scores(sends: list[dict], now: datetime, key) -> tuple[dict, float, str]:
    """({key(send): (its value per send, smoothed, its counted sends)}, the project's, by what) over the sends whose
    REPLY_WINDOW is over; a send whose key is None left out. By the leads (LEADS: an answer within the window, no
    refusal); once MIN_PAYERS of those sends are paid for, by the revenue (REVENUE: what was paid, per send) — what the
    mailing is for, too noisy before. Smoothed towards the project's by PRIOR_SENDS sends of it: a group of 3 sends and
    1 answer is not taken for the best. No such sends yet: ({}, 0.0, LEADS)."""
    window = _until(now, REPLY_WINDOW)
    matured = [s for s in sends if s["at"] <= window]
    if not matured:
        return {}, 0.0, LEADS

    def paid(send) -> float:
        return (send["payment"] or {}).get("amount") or 0

    by = REVENUE if sum(1 for s in matured if paid(s) > 0) >= MIN_PAYERS else LEADS

    def value(send) -> float:
        if by == REVENUE:
            return paid(send)
        return float(_lead(send))

    p0 = sum(map(value, matured)) / len(matured)
    grouped = defaultdict(list)
    for send in matured:
        if (group := key(send)) is not None:
            grouped[group].append(send)
    return {group: ((sum(map(value, sends)) + PRIOR_SENDS * p0) / (len(sends) + PRIOR_SENDS), len(sends))
            for group, sends in grouped.items()}, p0, by


def source_scores(home: str, now: datetime | None = None, sends: list[dict] | None = None
                  ) -> tuple[dict[str, tuple[float, int]], float, str]:
    """_scores of the sources (the base's Group) — the mailing's order (rank). `sends`: the project's as stats gives
    them, not read again."""
    if sends is None:
        sends = all_sends(home)
    return _scores(sends, now or datetime.now(), lambda send: send.get("source") or None)


def hour_scores(home: str, now: datetime | None = None, sends: list[dict] | None = None
                ) -> tuple[dict[int, tuple[float, int]], float, str]:
    """_scores of the hours the sends went at (0–23) — when ✈️ Автопилот runs (bot/services/autopilot_daily.py).
    `sends`: as source_scores'."""
    if sends is None:
        sends = all_sends(home)
    return _scores(sends, now or datetime.now(), lambda send: _time(send["at"]).hour)


def day_numbers(sends: list[dict], day: str) -> dict:
    """The project's day (`day`: "YYYY-MM-DD") for the evening's summary (bot/services/digest.py), from its sends as
    stats gives them: `sent` that day, `replied` (leads) and `refused` — answers written that day, to any send —,
    `paid` and `revenue` — payments marked or synced that day."""
    answers = [s for s in sends if s["reply"] and s["reply"]["at"].startswith(day)]
    paid = [s for s in sends if s["payment"] and s["payment"].get("at", "").startswith(day)]
    return {"sent": sum(1 for s in sends if s["at"].startswith(day)),
            "replied": sum(1 for s in answers if not s["refused"]), "refused": sum(1 for s in answers if s["refused"]),
            "paid": len(paid), "revenue": sum(s["payment"].get("amount") or 0 for s in paid)}


def rank(recipients: list, scores: dict[str, tuple[float, int]], p0: float, last=()) -> list:
    """The Premium people first (a richer audience), whatever their source; then the people of the sources whose
    people answer (or pay) more (source_scores); a source not mailed yet, and a list's line, at the project's value;
    those of the sources in `last` (source_verdicts') after everyone, Premium or not. Stable: within these, the order
    they came in (the most recently active first)."""
    def score(person) -> tuple[bool, bool, float]:
        group = person.get("group") if isinstance(person, dict) else None
        found = scores.get(group) if group is not None else None
        return group not in last, is_premium(person), found[0] if found else p0
    return sorted(recipients, key=score, reverse=True)


def is_premium(person) -> bool:
    """A base's person known to have Telegram Premium (scraper: its Premium column); a list's line never."""
    return isinstance(person, dict) and person.get("premium") is True


def top_sources(scores: dict[str, tuple[float, int]], n: int = 3) -> list[tuple[str, float, int]]:
    """The `n` best sources of at least TOP_MIN_SENDS counted sends: (source, value, sends)."""
    known = [(source, rate, sent) for source, (rate, sent) in scores.items() if sent >= TOP_MIN_SENDS]
    return sorted(known, key=lambda item: -item[1])[:n]


def sources_line(scores: dict[str, tuple[float, int]], by: str = LEADS) -> str | None:
    """«X — RR 7.1% (120), Y — …» of top_sources (by REVENUE: «X — RPS 25 (120)»); None while none has enough
    sends."""
    def shown(value: float) -> str:
        return f"RPS {money(round(value, 2))}" if by == REVENUE else f"RR {value * 100:.1f}%"
    return ", ".join(f"{source} — {shown(rate)} ({sent})" for source, rate, sent in top_sources(scores)) or None


def p_value(hits_a: int, total_a: int, hits_b: int, total_b: int) -> float:
    """Two rates' difference, by the two-proportion z-test: how likely it is by chance alone."""
    if not total_a or not total_b:
        return 1.0
    pooled = (hits_a + hits_b) / (total_a + total_b)
    spread = math.sqrt(pooled * (1 - pooled) * (1 / total_a + 1 / total_b))
    if not spread:
        return 1.0
    z = abs(hits_a / total_a - hits_b / total_b) / spread
    return math.erfc(z / math.sqrt(2))


def needed(rate_a: float, rate_b: float) -> int | None:
    """Sends per variant for a difference of this size to show (95%, power 80%); None for no difference."""
    if rate_a == rate_b:
        return None
    mean = (rate_a + rate_b) / 2
    top = (Z95 * math.sqrt(2 * mean * (1 - mean)) + Z_POWER * math.sqrt(rate_a * (1 - rate_a) + rate_b * (1 - rate_b)))
    return math.ceil((top / (rate_a - rate_b)) ** 2)


def _better(a: dict, b: dict, hits: str, total: str) -> str | None:
    """The variant that is better by `hits` of `total` for good: the difference not chance (p < 0.05) and each
    with MIN_SENDS counted — a test watched day by day and stopped at its first «better» would crown chance."""
    if min(a[total], b[total]) < MIN_SENDS or p_value(a[hits], a[total], b[hits], b[total]) >= 0.05:
        return None
    return "B" if b[hits] / b[total] > a[hits] / a[total] else "A"


def winner(test: dict) -> str | None:
    """A test's winner by replies (_better), or None while there is none."""
    return _better(test["A"], test["B"], "replied", "counted")


def compare(a: dict, b: dict, hits: str, total: str) -> str:
    """A and B's numbers (_numbers) by `hits` of `total` ("replied" of "counted", "read" of "readable", "joined" of
    "linked"), in a line — «A 5.0% · B 8.0% · Uplift +60% · p=0.003 → 🏆 B»: which is better (_better); ahead so
    far, while the sends are fewer than MIN_SENDS; else how many sends it would take."""
    if not a[total] or not b[total]:
        return "данных пока нет"
    rate_a, rate_b = a[hits] / a[total], b[hits] / b[total]
    p = p_value(a[hits], a[total], b[hits], b[total])
    ahead = "B" if rate_b > rate_a else "A"
    uplift = f" · Uplift {(rate_b - rate_a) / rate_a * 100:+.0f}%" if rate_a else ""
    shown = f"p={p:.3f}" if p >= 0.001 else "p<0.001"
    line = f"A {rate_a * 100:.1f}% · B {rate_b * 100:.1f}%{uplift} · {shown} → "
    fewer = min(a[total], b[total])
    if p < 0.05:
        if _better(a, b, hits, total):
            return line + f"🏆 {ahead}"
        return line + f"предварительно {ahead}, итог после {MIN_SENDS} на вариант (n {fewer}/{MIN_SENDS})"
    need = needed(rate_a, rate_b)
    return line + "не значимо" + (f", нужно ~{need} на вариант (сейчас {fewer})" if need else "")


def short(text: str, limit: int = SHOWN_VARIANT) -> str:
    """A text in one line, cut to `limit`."""
    text = " ".join((text or "(без текста)").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def test_title(number: int, test: dict) -> str:
    texts = " / ".join(f"{v} «{short(text)}»" for v, text in zip(VARIANTS, test["texts"], strict=False))
    return f"🆎 Тест {number}: {texts}"


def imbalance(test: dict) -> str | None:
    """A warning if A and B went out unequally: the people were split in halves, the sends logged are the ones that
    went through — a gap past chance (SRM_P) means Telegram cuts one text (a link, media) and the halves compared
    are no longer alike."""
    sent_a, sent_b = test["A"]["sent"], test["B"]["sent"]
    if not sent_a or not sent_b:
        return None
    p = math.erfc(abs(sent_a - sent_b) / math.sqrt(sent_a + sent_b) / math.sqrt(2))
    if p >= SRM_P:
        return None
    return (f"⚠️ Варианты ушли неравно (A {sent_a}, B {sent_b}): Telegram режет один из текстов (ссылка, медиа?) — "
            "сравнение ненадёжно")


def ab_lines(test: dict) -> list[str]:
    """An A/B test's numbers: a warning if they went out unequally (imbalance), each variant's, then the comparison
    of replies, of reads and of joins (if seen)."""
    a, b = test["A"], test["B"]
    lines = [warning] if (warning := imbalance(test)) else []
    lines += [f"{v}: {with_flags(summary(test[v]), test[v])}" for v in VARIANTS]
    lines.append(f"💬 RR: {compare(a, b, 'replied', 'counted')}")
    if a["readable"] and b["readable"]:
        lines.append(f"👁 OR: {compare(a, b, 'read', 'readable')}")
    if a["linked"] and b["linked"]:
        lines.append(f"🔗 JR: {compare(a, b, 'joined', 'linked')}")
    if a["paid"] or b["paid"]:
        lines.append(f"💰 CR: {compare(a, b, 'paid', 'sent')}")
    return lines


def last_winner(home: str) -> tuple[str, list | None, str] | None:
    """The latest A/B test with a winner (winner): (its label, its source, its text); None if there is none."""
    found = None
    for numbers in stats(home).values():
        for test in numbers.get("ab", []):
            label = winner(test)
            if label:
                index = VARIANTS.index(label)
                found = (label, test["source"][index], test["texts"][index])
    return found


def _hours(delay: timedelta | None) -> str:
    if delay is None:
        return "—"
    hours = delay.total_seconds() / 3600
    return f"{hours * 60:.0f} мин" if hours < 1 else f"{hours:.1f} ч"


def flags(numbers: dict) -> str:
    """Why the numbers may mislead yet: too few sends, answers still coming."""
    found = []
    if numbers["counted"] < MIN_SENDS:
        found.append("мало данных")
    if numbers["fresh"] and numbers["matured"]:
        found.append(f"{numbers['sent'] - numbers['counted']} отправок моложе {REPLY_HOURS} ч ещё не в RR")
    elif numbers["fresh"]:
        found.append("ответы ещё приходят — RR предварительный")
    return ", ".join(found)


def with_flags(line: str, numbers: dict) -> str:
    """`line` with the numbers' flags after it, if any."""
    noted = flags(numbers)
    return line + (f" · ⚠️ {noted}" if noted else "")


def economy(spent: float, numbers: dict) -> dict:
    """What `spent` bought, by the sends' numbers (_numbers): the revenue, the profit, the ROI (%), CPM (1000 sends'
    price), CPL (a lead's: an answer that is no refusal) and CAC (a payer's) — None where there is nothing to divide
    by —; `payback`: while in the red, the sends that at the RPS so far bring the spending back with none spent anew
    (None: nothing earned yet to tell, or nothing spent to bring back), 0 once it is back; the payments'
    `currencies`."""
    def per(count):
        return spent / count if count and spent else None

    cpm, profit = per(numbers["sent"]), numbers["revenue"] - spent
    payback = None
    if profit < 0 and numbers["revenue"] > 0:
        payback = math.ceil(-profit / (numbers["revenue"] / numbers["sent"]))
    elif profit >= 0 and spent > 0:
        payback = 0
    return {"spent": spent, "revenue": numbers["revenue"], "profit": profit,
            "roi": profit / spent * 100 if spent > 0 else None,
            "cpm": cpm * 1000 if cpm is not None else None, "cpl": per(numbers["leads"]), "cac": per(numbers["paid"]),
            "payback": payback, "currencies": numbers.get("currencies", [])}


def _priced(value: float | None) -> str:
    return "—" if value is None else money(round(value, 2))


def _roi(eco: dict) -> str:
    return "—" if eco["roi"] is None else f"{eco['roi']:+.0f}%"


def _signed(value: float) -> str:
    """An amount with its sign: +1500, -9.9."""
    return ("+" if value > 0 else "-" if value < 0 else "") + money(round(abs(value), 2))


def currency(codes: list[str]) -> str:
    """After an amount (in rubles): a warning of Toolsy's payments in another currency, counted as rubles; "" else."""
    if other := [code for code in codes if code != "RUB"]:
        return f" ⚠️ оплаты в {'+'.join(other)} посчитаны как рубли — ROI неточен"
    return ""


def _payback(eco: dict) -> str:
    if eco["payback"] is None:
        return ""
    return " · Payback ✅" if eco["payback"] == 0 else f" · Payback ≈{eco['payback']} отправок"


def economy_line(eco: dict) -> str:
    """The economy in a line (📈 Итоги' screen, the report's, the evening's summary)."""
    return (f"💸 Spend {money(eco['spent'])} · Revenue {money(eco['revenue'])}{currency(eco['currencies'])} · "
            f"Profit {_signed(eco['profit'])} · ROI {_roi(eco)} · CPM {_priced(eco['cpm'])} · "
            f"CPL {_priced(eco['cpl'])} · CAC {_priced(eco['cac'])}{_payback(eco)}")


def _sends_since(numbers: dict, since: datetime | None) -> list[dict]:
    """Every send of the project, over all its hypotheses (`numbers`: stats'), in their order; `since`: only the
    sends from then on."""
    start = since.strftime(TIME_FORMAT) if since else ""
    return sorted((s for group in numbers.values() for s in group["sends"] if s["at"] >= start), key=lambda s: s["at"])


def project_numbers(home: str) -> dict:
    """The numbers (_numbers) of every send of the project now — overall's of all the time, without stats' per
    hypothesis and A/B first."""
    return _numbers(all_sends(home), datetime.now())


def overall(numbers: dict, now: datetime, since: datetime | None = None) -> dict:
    """The numbers (_numbers) of every send of the project, over all its hypotheses (`numbers`: stats'); `since`:
    only the sends from then on (what they brought, whenever)."""
    return _numbers(_sends_since(numbers, since), now)


PREMIUM_NAMES = {True: "⭐ Premium", False: "👤 Без Premium"}  # a send's recipient, by its premium (log_send)


def premium_line(numbers: dict, now: datetime, since: datetime | None = None) -> str | None:
    """Premium against the rest, in a line (📈 Итоги' screen): «⭐ Premium: Sent 500 · RR 8.0% (…) · Customers 6 ·
    RPS 60 | 👤 Без Premium: …», of the sends whose recipient's Premium was known (as overall's: `since`); None until
    both have some — is the richer audience worth writing to first (rank)?"""
    sends = _sends_since(numbers, since)
    groups = {flag: [s for s in sends if s.get("premium") is flag] for flag in PREMIUM_NAMES}
    if not all(groups.values()):
        return None
    parts = []
    for flag, group in groups.items():
        n = _numbers(group, now)
        low, high = n["interval"]
        part = f"{PREMIUM_NAMES[flag]}: Sent {n['sent']} · RR {n['rate']:.1f}% (CI {low:.1f}–{high:.1f}%)"
        if n["paid"]:
            part += f" · Customers {n['paid']} · RPS {_rps(n)}"
        parts.append(part)
    return " | ".join(parts)


def project_economy(home: str, numbers: dict, now: datetime, since: datetime | None = None,
                    total: dict | None = None) -> tuple[dict | None, list[dict]]:
    """(the project's economy over all its sends — None while no expense is entered —, the expenses); `since`: the
    sends and the expenses from then on (a cohort: what that period's sends brought against what it cost); `total`:
    their overall numbers, if the caller has them already."""
    entries = costs.load(home)
    if not entries:
        return None, entries
    if since:
        entries = [entry for entry in entries if entry["at"] >= since.strftime(TIME_FORMAT)]
    return economy(costs.total(entries), total if total is not None else overall(numbers, now, since)), entries


def _economy_section(numbers: dict, state: dict, eco: dict | None, entries: list[dict], now: datetime) -> list[str]:
    """## Экономика: the whole, then each hypothesis's and each source's share of the spending — by its share of the
    sends (≈: the accounts and proxies worked for all of them alike) — against what it brought; the expenses."""
    lines = ["## Экономика", ""]
    if eco is None:
        return lines + ["Расходы не внесены — «💸 Расходы» в 📈 Итогах: сумма и комментарий.", ""]
    total_sent = sum(group["sent"] for group in numbers.values())
    lines += [f"- {economy_line(eco)}", "- Spend по гипотезам и источникам — доля от всех по доле их отправок (≈).",
              ""]
    head = "| Sent | Spend ≈ | Revenue | Profit ≈ | ROI | CPL ≈ | CAC ≈ |"

    def row(label: str, n: dict) -> str:
        part = economy(eco["spent"] * n["sent"] / total_sent if total_sent else 0, n)
        return (f"| {_cell(label)} | {n['sent']} | {money(round(part['spent'], 2))} | {money(n['revenue'])} | "
                f"{_signed(part['profit'])} | {_roi(part)} | {_priced(part['cpl'])} | {_priced(part['cac'])} |")

    texts = {h["id"]: f"#{h['id']} {h['text']}" for h in state["hypotheses"]}
    lines += [f"| Гипотеза {head}", "|---|---|---|---|---|---|---|---|"]
    lines += [row(texts.get(key, NO_HYPOTHESIS), group) for key, group in numbers.items()]
    by_source = defaultdict(list)
    for group in numbers.values():
        for send in group["sends"]:
            if send.get("source"):
                by_source[send["source"]].append(send)
    if by_source:
        lines += ["", f"| Канал / группа {head}", "|---|---|---|---|---|---|---|---|"]
        lines += [row(source, _numbers(sorted(sends, key=lambda s: s["at"]), now))
                  for source, sends in sorted(by_source.items(), key=lambda item: -len(item[1]))]
    lines += ["", "### Расходы", "", *(f"- {entry['at'][:10]} · {money(entry['amount'])} · {_cell(entry['note'])}"
                                       for entry in entries), ""]
    return lines


def shown_time(stamp: str, with_time: bool = True) -> str:
    """A stored time ("2026-11-20 14:05[:33]", or a date alone) as the bot shows dates: "20.11.2026 14:05"
    (`with_time` False: "20.11.2026"); as it is if it isn't one."""
    date, _, time = stamp.partition(" ")
    parts = date.split("-")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return stamp
    shown = f"{parts[2]}.{parts[1]}.{parts[0]}"
    return f"{shown} {time[:5]}" if with_time and time else shown


def money(value: float) -> str:
    """An amount in rubles without trailing zeros: 1500 ₽, 9.9 ₽."""
    return (f"{value:.2f}".rstrip("0").rstrip(".") or "0") + " ₽"


def pct(part: float, whole: float, digits: int = 1) -> str:
    """A share in %, `digits` decimals (one by default): «7.1%»; «—» of nothing."""
    return f"{part / whole * 100:.{digits}f}%" if whole else "—"


def _rps(n: dict) -> str:
    """Revenue per send, «—» while no one paid."""
    return _priced(n["revenue"] / n["sent"] if n["paid"] else None)


def summary(numbers: dict) -> str:
    """The numbers in a line (the screen's, the report's), named as GLOSSARY: Sent, OR (if seen), RR with its CI,
    RTR (if read), Not interested (if any), JR (if a link was sent), the payers' (if any), Unread, the funnel."""
    def per(value: float, count: int) -> float | None:
        return value / count if count else None

    n = numbers
    low, high = n["interval"]
    parts = [f"Sent {n['sent']}"]
    if n["readable"]:
        parts.append(f"OR {pct(n['read'], n['readable'])} ({n['read']}/{n['readable']})")
    parts.append(f"RR {n['rate']:.1f}% ({n['replied']}/{n['counted']}, CI {low:.1f}–{high:.1f}%)")
    if n["readable"] and n["read"] > n["read_replied"]:  # reads seen apart from the answers: else 100% says nothing
        parts.append(f"RTR {pct(n['read_replied'], n['read'])}")
    if n.get("refused"):
        parts.append(f"{NOT_INTERESTED} {pct(n['refused'], n['sent'])} ({n['refused']})")
    if n["linked"]:
        parts.append(f"🔗 JR {pct(n['joined'], n['linked'])} ({n['joined']}/{n['linked']})")
    if n["paid"]:
        parts.append(f"💰 Customers {n['paid']} · Revenue {money(n['revenue'])}{currency(n['currencies'])} · "
                     f"CR {pct(n['paid'], n['sent'])} · "
                     f"L2C {pct(n['paid_leads'], n['leads'])} · LTV {money(round(n['revenue'] / n['paid'], 2))} · "
                     f"RPS {_rps(n)} · RPL {_priced(per(n['revenue'], n['leads']))}")
    if n.get("unseen"):
        parts.append(f"🙈 Unread {UNSEEN_DAYS}d {n['unseen']}")
    if n.get("funnel"):
        parts.append(f"Funnel: {funnel_line(n['funnel'])}")
    return " · ".join(parts)


def _cell(text: str) -> str:
    """A table cell: one line, no column break."""
    return " ".join(text.split()).replace("|", "\\|")


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in (text or "(без текста)").splitlines() or [""])


def stage(hypothesis: dict, ran: bool, numbers: dict | None) -> str:
    """Its HADI stage (HADI's key): H while no mailing ran under it (`ran`), A while they go, D once their data
    judge it against its target (suggested: confirmed or rejected), I once concluded."""
    if hypothesis.get("closed"):
        return "I"
    if not ran:
        return "H"
    return "D" if suggested(hypothesis, numbers) in ("yes", "no") else "A"


def status(hypothesis: dict, ran: bool, numbers: dict | None) -> str:
    """Its stage named (stage), its result too once concluded: «I · ❌ Rejected»."""
    key = stage(hypothesis, ran, numbers)
    return f"I · {VERDICTS.get(hypothesis.get('verdict') or '', '')}" if key == "I" else HADI[key]


def due(home: str, numbers: dict) -> list[int]:
    """The open hypotheses whose data judge them (D): their result is due. `numbers`: stats'."""
    state = load(home)
    ran = {run.get("hypothesis") for run in state["runs"]}
    return [h["id"] for h in state["hypotheses"] if stage(h, h["id"] in ran, numbers.get(h["id"])) == "D"]


def measure(numbers: dict | None, metric: str) -> tuple[float, float, float, int] | None:
    """A metric (METRICS) of the sends whose result is final: (its value in %, its 95% CI's low and high, out of how
    many sends); None with none such — a hypothesis is not judged by answers or payments still to come (RR and OR
    count every send while none is past REPLY_WINDOW: not then)."""
    hits, out_of = METRICS[metric]
    if not numbers or not (metric == "CR" or numbers["matured"]):
        return None
    total = numbers[out_of]
    if not total:
        return None
    return (numbers[hits] / total * 100, *interval(numbers[hits], total), total)


def suggested(hypothesis: dict, numbers: dict | None) -> str | None:
    """The result its numbers show against its target (VERDICTS' key): confirmed once even the CI's low end reaches
    it, rejected once even the high end falls short, inconclusive in between; None without a target or data."""
    target = hypothesis.get("target")
    if not target:
        return None
    measured = measure(numbers, target["metric"])
    if measured is None:
        return None
    _, low, high, _ = measured
    return "yes" if low >= target["value"] else "no" if high < target["value"] else "unclear"


def goal_line(hypothesis: dict) -> str | None:
    """Its target (H): «🎯 Цель: RR ≥ 5% (было по проекту 3.2%)»; None without one."""
    target = hypothesis.get("target")
    if not target:
        return None
    baseline = target.get("baseline")
    return (f"🎯 Цель: {target['metric']} ≥ {target['value']:g}%"
            + (f" (было по проекту {baseline:g}%)" if baseline is not None else ""))


def result_line(hypothesis: dict, numbers: dict | None) -> str | None:
    """Its target's metric now against it (D): «RR 4.1% (CI 2.9–5.6%, n=320) → пока 🤷 Inconclusive» («пока» while
    open), or why there is nothing to judge by yet; None without a target."""
    target = hypothesis.get("target")
    if not target:
        return None
    measured = measure(numbers, target["metric"])
    if measured is None:
        wait = f"{ATTRIBUTION_DAYS} дн." if target["metric"] == "CR" else f"{REPLY_HOURS} ч"
        return f"{target['metric']}: данных для итога ещё нет — считаются отправки старше {wait}"
    value, low, high, total = measured
    verdict = suggested(hypothesis, numbers)
    assert verdict is not None  # measured above: suggested() judges by the same
    so_far = "пока " if verdict == "unclear" and not hypothesis.get("closed") else ""
    return f"{target['metric']} {value:.1f}% (CI {low:.1f}–{high:.1f}%, n={total}) → {so_far}{VERDICTS[verdict]}"


def _day(at: str) -> str:
    return f"{_time(at):%d.%m}"


def _period(sends: list[dict]) -> str:
    """From the first send's day to the last's (sends in time order)."""
    if not sends:
        return "—"
    first, last = _day(sends[0]["at"]), _day(sends[-1]["at"])
    return first if first == last else f"{first}–{last}"


def _segments(runs: list[dict]) -> str:
    return ", ".join(dict.fromkeys(run["segment"] for run in runs)) or "—"


def _rate_cells(n: dict) -> str:
    """Replied/counted | RR % | its CI: a table's cells."""
    low, high = n["interval"]
    return f"{n['replied']}/{n['counted']} | {n['rate']:.1f}% | {low:.1f}–{high:.1f}%"


def _section(title: str, hypothesis: dict | None, runs: list[dict], numbers: dict | None) -> list[str]:
    lines = [f"## {title}", ""]
    sends = numbers["sends"] if numbers else []
    if hypothesis is not None:
        lines += [_quote(hypothesis["text"]), "", f"- **Этап:** {status(hypothesis, bool(runs), numbers)}"]
        if hypothesis.get("parent"):
            lines.append(f"- ↳ из #{hypothesis['parent']}")
        if goal := goal_line(hypothesis):
            lines.append(f"- {goal} · сейчас {result_line(hypothesis, numbers)}")
        if hypothesis.get("insight"):
            lines.append(f"- **Insight:** {hypothesis['insight']}")
    if numbers:
        lines.append(with_flags(f"- {summary(numbers)} · Leads {numbers['leads']} · ответов всего "
                                f"{numbers['replied_all']} · TTR {_hours(numbers['median'])}", numbers))
    else:
        lines.append("- Отправок пока нет.")
    lines.append("")
    for number, test in enumerate((numbers or {}).get("ab", []), 1):
        lines += [f"### {test_title(number, test)}", "", *(f"- {line}" for line in ab_lines(test)), ""]

    if runs:
        by_run = defaultdict(list)
        for send in sends:
            by_run[send["run"]].append(send)
        lines += ["### Запуски", ""]
        for run in runs:  # what was planned, what went out (caps, privacy, Premium-only cut it), when
            sent = by_run[run["id"]]
            lines.append(f"- {_time(run['started']):%d.%m.%Y %H:%M} · сегмент: {run['segment']} · "
                         f"отправлено {len(sent)} из {run['planned']}" + (f" · {_period(sent)}" if sent else "")
                         + (f" · 🚫 ограничений: {len(run['blocked'])}" if run.get("blocked") else "")
                         + (f" · 🛑 остановлен: {run['stopped']}" if run.get("stopped") else "")
                         + (" · ⏹ остановлен вручную" if run.get("cancelled") else ""))
        if blocked := blocked_line(runs, numbers["sent"] if numbers else 0):
            lines.append(f"- {blocked}")
        lines.append("")
        texts = list(dict.fromkeys(
            (label, variant["text"], variant.get("media", 0))
            for run in runs
            for label, variant in (zip(VARIANTS, run["variants"], strict=False) if run.get("variants")
                                   else [("", run)])))
        lines += ["### Текст сообщения" + ("" if len(texts) == 1 else f" (вариантов: {len(texts)})"), ""]
        for label, text, media in texts:
            lines += [*([f"**Вариант {label}:**", ""] if label else []), _quote(text),
                      *([f"\n_+ медиа: {media}_"] if media else []), ""]

    paid = [s for s in sends if s["payment"]]
    if paid:
        lines += [f"### Оплаты ({len(paid)})", "", *(_payment(send) for send in paid[:MAX_REPORT_REPLIES])]
        if len(paid) > MAX_REPORT_REPLIES:
            lines.append(f"- … и ещё {len(paid) - MAX_REPORT_REPLIES}")
        lines.append("")

    replies = [s for s in sends if s["reply"]]
    if replies:
        lines += [f"### Диалоги ({len(replies)})", ""]
        for send in replies[:MAX_REPORT_REPLIES]:
            lines += _dialog(send)
        if len(replies) > MAX_REPORT_REPLIES:
            lines.append(f"- … и ещё {len(replies) - MAX_REPORT_REPLIES}")
        lines.append("")
    return lines


def who(entry: dict) -> str:
    """The person (a send's, an entry's with "username" and "user"), as every line names them: @username or the id."""
    return f"@{entry['username']}" if entry.get("username") else f"🆔 {entry['user']}"


def _dialog(send: dict) -> list[str]:
    """A person's dialog after the send: who, how soon they answered, then the messages both ways."""
    refused = f" — {NOT_INTERESTED}" if send["refused"] else ""
    stage = send["stage"] or {}
    if stage:
        refused += f" — {STAGES[stage['stage']]}" + (f" ({stage['reason']})" if stage.get("reason") else "")
    lines = [f"- **{who(send)}** — ответ через {_hours(send['delay'])}{refused}:"]
    for message in send["dialog"][:MAX_DIALOG_MESSAGES]:
        arrow = ("→ 🤖" if message.get("auto") else "→") if message.get("dir") == "out" else "←"
        lines.append(f"  - {arrow} {_cell(message['text']) or '[медиа]'}")
    if len(send["dialog"]) > MAX_DIALOG_MESSAGES:
        lines.append(f"  - … и ещё {len(send['dialog']) - MAX_DIALOG_MESSAGES} сообщений")
    return lines


def _payment(send: dict) -> str:
    """A payer: how much, from where (Toolsy's: how soon after the send its first payment came), the variant, answered
    or not."""
    mark = send["payment"]
    source = (f"Toolsy, через {_hours(_time(mark['at']) - _time(send['at']))} после отправки" if mark.get("toolsy")
              else "отмечено вручную")
    return " · ".join([f"- **{who(send)}** — {money(mark['amount']) if mark.get('amount') else 'сумма не указана'}",
                       source, *([f"вариант {send['variant']}"] if send.get("variant") else []),
                       "ответил" if send["reply"] else "без ответа"])


def _breakdown(numbers: dict, title: str, column: str, key, names: dict, now: datetime,
               money_cells: bool = False, blocks_cells: bool = False) -> list[str]:
    """Every send over all the hypotheses, by `key(send)` (a row each, the most sends first; None: no row) — one
    per hypothesis is noise: this shows a worker that drags any hypothesis down, a source whose people answer or pay.
    `names`: how to name a key; `money_cells`: the payments' columns too; `blocks_cells`: the workers' restrictions
    per 1000 sends (_blocks) too."""
    grouped = defaultdict(list)
    for group in numbers.values():
        for send in group["sends"]:
            if (value := key(send)) is not None:
                grouped[value].append(send)
    if not grouped:
        return []
    extra = (" | Customers | CR | RPS", "|---|---|---") if money_cells else ("", "")
    if blocks_cells:
        extra = (f"{extra[0]} | 🚫 на 1000", f"{extra[1]}|---")
    lines = [f"## {title}", "", f"| {column} | Sent | Лиды за {REPLY_HOURS} ч | RR | CI{extra[0]} |",
             f"|---|---|---|---|---{extra[1]}|"]
    for value, sends in sorted(grouped.items(), key=lambda item: -len(item[1])):
        sends.sort(key=lambda s: s["at"])
        n = _numbers(sends, now)
        paid = (f" | {n['paid']} | {pct(n['paid'], n['sent'])} | "
                f"{_rps(n)}") if money_cells else ""
        if blocks_cells:
            paid += f" | {n['blocks'] * 1000 / n['sent']:.1f}" if n["blocks"] else " | —"
        lines.append(f"| {_cell(names.get(value, value))} | {n['sent']} | {_rate_cells(n)}{paid} |")
    return lines + [""]


def period_runs(runs: list[dict], sends: list[dict], since: datetime | None) -> list[dict]:
    """The runs of the period from `since` (every one without it): started in it or with sends in it — 📈 Итоги' and
    the 📄 report's alike."""
    start = since.strftime(TIME_FORMAT) if since else ""
    mailed = {send["run"] for send in sends if send["at"] >= start}
    return [run for run in runs if run["started"] >= start or run["id"] in mailed]


def report_md(home: str, project: str, earlier: int = 0, workers: dict[str, str] | None = None,
              now: datetime | None = None, since: datetime | None = None) -> str:
    """The project's outreach as Markdown: how to read it; a table of the hypotheses (whom each went to, when, its
    numbers); the workers over all of them; then each hypothesis — its runs, texts, the dialogs —, the runs under
    none. `earlier`: how many people were written to before these logs; `workers`: a session file's name -> how to
    name the worker (its @username); `since`: the sends from then on (what they brought, whenever) against the
    expenses entered from then on — only the hypotheses and runs with sends in it."""
    now = now or datetime.now()
    state, numbers, workers = load(home), stats(home, now, since), workers or {}
    hypotheses = [h for h in state["hypotheses"] if not since or h["id"] in numbers]
    runs = defaultdict(list)
    for run in period_runs(state["runs"], [send for group in numbers.values() for send in group["sends"]], since):
        runs[run.get("hypothesis")].append(run)

    period = (f" за {(now - since).days} дн. (отправки с {since:%d.%m.%Y})" if since else "")
    lines = [f"# Аутрич: {project} — отчёт{period} на {now:%d.%m.%Y %H:%M}", "",
             *([f"Отправки с {since:%d.%m.%Y %H:%M} и всё, что они принесли — ответы и оплаты, когда бы они ни "
                "поступили; Spend — расходы, внесённые с той же даты.", ""] if since else []),
             "**Метрики**", "",
             "| Метрика | Что это | Как считается |", "|---|---|---|",
             *(f"| **{abbr}** | {name} | {formula} |" for abbr, name, formula in GLOSSARY), "",
             "**Как читать**", "",
             "- Гипотезы — циклы HADI, каждая буква — этап: H · Hypothesis — сформулирована по формуле "
             f"{FORMULA}, с 🎯 целью (метрика и %, заданные до запуска; «было по проекту» — её значение тогда); "
             "A · Action — под ней идут рассылки; D · Data — данных хватает для итога: доверительный интервал "
             f"метрики целиком выше или ниже цели (RR и OR — по отправкам старше {REPLY_HOURS} ч, CR — старше "
             f"{ATTRIBUTION_DAYS} дн.: ответы и оплаты по ним уже получены); I · Insights — итог подведён: "
             "✅ Confirmed (даже нижняя граница CI не ниже цели), ❌ Rejected (даже верхняя ниже), 🤷 Inconclusive — "
             "и вывод; «↳ из #N» — следующая гипотеза цикла.",
             "- Лид — ответ человека, кроме отказа («не интересно», «нет, спасибо», «не пишите» или 🙅 под ответом): "
             "отказы — отдельной цифрой (Not interested), в RR (и в A/B) их нет. Ответ относится к последнему "
             "сообщению ему от того же воркера.",
             f"- RR — среди отправок старше {REPLY_HOURS} ч: у более свежих ответ ещё может прийти (пока таких нет — "
             "среди всех, RR предварительный).",
             "- CI — доверительный интервал: если интервалы двух гипотез перекрываются, разница между ними может "
             f"быть случайной. Меньше {MIN_SENDS} учтённых отправок — «мало данных».",
             "- Гипотезы честно сравнимы, только если у них один сегмент и близкий период: иначе разница может "
             "быть в аудитории или во времени, а не в тексте.",
             "- A/B-тест (🆎 при запуске рассылки) сравнивает два текста честно: каждому человеку случайно один, "
             "каждый воркер шлёт оба. Тест — пара текстов: запуск с теми же двумя продолжает его. Строка теста: "
             "доля у A и B, Uplift (насколько B больше или меньше A), p и итог. p < 0.05 — разница не случайна; "
             "иначе «не значимо» и сколько отправок нужно. 🏆 — только когда у обоих вариантов "
             f"по {MIN_SENDS} учтённых отправок, до того «предварительно»: тест, который смотрят каждый день и "
             "останавливают на первом «лучше», часто выбирает случайность. Меняйте одну вещь за раз; победитель — "
             "вариант A следующего теста (🏆 при 🆎). «Варианты ушли неравно» — отправок A и B заметно не поровну, "
             "хотя люди поделены пополам: Telegram режет один из текстов, и сравнение ненадёжно.",
             "- OR — две галочки у сообщения рассылки, замечены при проверке ответов (раз в 10–20 мин, "
             "среди последних 100 чатов воркера: более ранние не видны, OR занижен одинаково для A и B).",
             "- 🔗 JR — по пригласительной ссылке (t.me/+…) из текста рассылки, среди тех, кому она ушла; "
             "собирает личный аккаунт — админ чата — кнопкой «🚪 Вступления» в 📈 Итогах.",
             "- 💰 Customers — оплатившие: оплаты из Toolsy (сами, раз в час: все оплаты человека, если первая "
             f"пришла в течение {ATTRIBUTION_DAYS} дней после отправки; главнее ручной отметки) или отмеченные "
             "кнопкой «💰 Оплата» под ответом или «💰 Отметить оплату» в 📈 Итогах. В «Оплатах» гипотезы — каждая: "
             "сумма, откуда, вариант, был ли ответ.",
             "- Как читать воронку: выше OR — сработали превью и первая строка; OR одинаковый, RR разный — тело и "
             "призыв (это и показывает RTR); RR низкий, JR высокий — текст ведёт в канал, а не в диалог; RR или JR "
             "высокие, CR низкий — оффер или аудитория; OR низкий у всех — доставляемость (архив, спамблок "
             "воркеров), а не текст. Итог сравнивают по RPS: он учитывает и ответы, и оплаты.",
             "- ROI: Profit = Revenue − Spend, ROI = Profit / Spend. Окупаемость: CAC меньше LTV; лимит на лида — "
             "CPL не выше RPL.",
             f"- 🙈 Unread {UNSEEN_DAYS}d — сообщение так и не прочитано: человек скорее всего "
             "заблокировал воркера или убрал чат в архив (Telegram об этом не говорит и считает сообщение "
             "доставленным). Их много у одного воркера — проверьте его на спамблок.",
             "- В диалогах: ← пишет человек, → отвечает воркер (🤖 — автоответ).", ""]
    if earlier and not since:
        lines += [f"До учёта гипотез рассылка написала {earlier} людям — в отчёт они не входят.", ""]

    lines += ["## Сводка", "",
              f"| # | Гипотеза | Статус | Сегмент | Период | Sent | OR | Лиды за {REPLY_HOURS} ч | RR | CI | Leads | "
              "JR | Customers | CR | RPS | Пометки |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]

    def row(n: dict | None, segment_runs: list[dict]) -> str:
        head = f"{_cell(_segments(segment_runs))} | {_period(n['sends']) if n else '—'}"
        if not n:
            return f"{head} | 0 | — | — | — | — | 0 | — | 0 | — | — | нет отправок"
        return (f"{head} | {n['sent']} | {pct(n['read'], n['readable'])} | {_rate_cells(n)} | {n['leads']} | "
                f"{pct(n['joined'], n['linked'])} | {n['paid']} | {pct(n['paid'], n['sent'])} | {_rps(n)} | "
                f"{flags(n)}")

    for hypothesis in hypotheses:
        shown = status(hypothesis, bool(runs[hypothesis["id"]]), numbers.get(hypothesis["id"]))
        lines.append(f"| {hypothesis['id']} | {_cell(hypothesis['text'])} | {shown} | "
                     f"{row(numbers.get(hypothesis['id']), runs[hypothesis['id']])} |")
    if None in numbers:
        lines.append(f"| — | {NO_HYPOTHESIS} | — | {row(numbers[None], runs[None])} |")
    lines.append("")
    if numbers:
        lines += _breakdown(numbers, "Воркеры (все гипотезы)", "Воркер", lambda send: send["worker"], workers, now)
        # where the people were found (the base's channel or group; sends before it was kept have none): whose
        # audience answers and pays — which to collect more of
        lines += _breakdown(numbers, "Источники (каналы, все гипотезы)", "Канал / группа",
                            lambda send: send.get("source"), {}, now, money_cells=True, blocks_cells=True)
        # whether the Premium people, mailed first (rank), do answer and pay more; sends of no known Premium left out
        lines += _breakdown(numbers, "Premium и остальные (все гипотезы)", "Аудитория",
                            lambda send: send.get("premium"), PREMIUM_NAMES, now, money_cells=True)
    lines += _economy_section(numbers, state, *project_economy(home, numbers, now, since), now)

    for hypothesis in hypotheses:
        lines += _section(f"Гипотеза #{hypothesis['id']}", hypothesis, runs[hypothesis["id"]],
                          numbers.get(hypothesis["id"]))
    if None in numbers or runs[None]:
        lines += _section(NO_HYPOTHESIS, None, runs[None], numbers.get(None))
    return "\n".join(lines).rstrip() + "\n"
