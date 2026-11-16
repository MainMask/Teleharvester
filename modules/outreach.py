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
from collections import defaultdict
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
# a lead's way after its answer, marked by an admin on its card (🔖, bot/routers/leads.py): each a step further; LOST
# apart, with its reason; the payment (💰) is the payments' (_paid), never marked here
INTEREST, QUALIFIED, INVOICE, LOST = "interest", "qualified", "invoice", "lost"
STAGES = {INTEREST: "💡 Интерес", QUALIFIED: "🏅 Квалифицирован", INVOICE: "🧾 Ссылка/счёт", LOST: "❌ Потерян"}
STEPS = (INTEREST, QUALIFIED, INVOICE)  # in order: one marked further has passed the ones before
PAID_STAGE = "💰 Оплатил"
LOST_REASONS = ("💸 дорого", "⏳ не сейчас", "👻 пропал")  # or one typed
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
VERDICTS = {"yes": "✅ подтвердилась", "no": "❌ не подтвердилась", "unclear": "🤷 мало данных / неясно"}
NO_HYPOTHESIS = "Без гипотезы"
FOLLOWUP = "followup"  # a follow-up's run (add_run's kind)
FOLLOW_READ, FOLLOW_UNREAD, FOLLOW_ALL = "read", "unread", "all"  # whom a follow-up takes (pick)
# ✈️ Автопилот stops (guard) once its last GUARD_WINDOW sends (GUARD_MIN at least) have this share or more:
GUARD_WINDOW, GUARD_MIN = 300, 100
STOP_MAX = 0.02  # of people who asked not to be written to
NEGATIVE_MAX = 0.05  # of refusals and those
UNSEEN_MAX = 0.5  # of sends never read in UNSEEN_DAYS, among those that old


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


def add_hypothesis(home: str, text: str) -> int:
    """Its number: never one given before, a deleted one's neither — an older card's button, a mailing step or a
    report naming #N means that one hypothesis."""
    state = load(home)
    number = max([state.get("last_hypothesis", 0), *(h["id"] for h in state["hypotheses"])]) + 1
    state["last_hypothesis"] = number
    state["hypotheses"].append({"id": number, "text": text, "created": _now()})
    _save(home, state)
    return number


def open_hypotheses(home: str) -> list[dict]:
    return [h for h in load(home)["hypotheses"] if not h.get("closed")]


def _find(state: dict, number: int) -> dict | None:
    return next((h for h in state["hypotheses"] if h["id"] == number), None)


def find_hypothesis(home: str, number: int) -> dict | None:
    return _find(load(home), number)


def edit_hypothesis(home: str, number: int, text: str) -> bool:
    """Its text anew (a typo, a sharper wording); False if there is no such hypothesis."""
    state = load(home)
    found = _find(state, number)
    if found is None:
        return False
    found["text"] = text
    _save(home, state)
    return True


def has_runs(home: str, number: int) -> bool:
    return any(run.get("hypothesis") == number for run in load(home)["runs"])


def delete_hypothesis(home: str, number: int) -> bool:
    """Gone, if no mailing ran under it (one that did is data: it is closed instead); False if not deleted."""
    if has_runs(home, number):
        return False
    state = load(home)
    kept = [h for h in state["hypotheses"] if h["id"] != number]
    if len(kept) == len(state["hypotheses"]):
        return False
    state["hypotheses"] = kept
    _save(home, state)
    return True


def close_hypothesis(home: str, number: int, verdict: str, insight: str = "") -> bool:
    """Its verdict (VERDICTS) and the insight drawn; False if there is no such open hypothesis."""
    state = load(home)
    found = _find(state, number)
    if found is None or found.get("closed"):
        return False
    found.update(verdict=verdict, insight=insight, closed=_now())
    _save(home, state)
    return True


def invite_links(text: str, urls: list[str] = ()) -> list[str]:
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


def run_hypothesis(home: str, run: int) -> int | None:
    """The hypothesis the run went under (a new one typed in its flow: made when it started)."""
    return next((r.get("hypothesis") for r in load(home)["runs"] if r["id"] == run), None)


def sends(home: str) -> list[dict]:
    """The project's sends (log_send's entries), as logged."""
    return json_file.load_lines(os.path.join(home, SENDS_NAME))


def usernames(home: str) -> dict[tuple[str, int], str]:
    """{(worker, person): their @username as the last send that knew it logged it}."""
    return {(s["worker"], s["user"]): s["username"] for s in sends(home) if s.get("username")}


def dialogs(home: str) -> list[dict]:
    """The project's dialogs' messages (log_message's entries), as logged."""
    return json_file.load_lines(os.path.join(home, DIALOGS_NAME))


def log_send(home: str, run: int, worker: str, user: int, username: str | None, variant: str | None = None,
             msg: int | None = None, source: str | None = None):
    """`worker`: its session file's name; `variant`: an A/B run's (VARIANTS); `msg`: the sent message's id, for its
    read (log_read); `source`: the channel or group the person was found in (the base's Group), for the report's
    sources."""
    entry = {"run": run, "worker": worker, "user": user, "username": username, "at": _now()}
    if variant:
        entry["variant"] = variant
    if msg:
        entry["msg"] = msg
    if source:
        entry["source"] = source
    json_file.append_line(os.path.join(home, SENDS_NAME), entry)


def log_read(home: str, worker: str, user: int, max_id: int):
    """The person read the worker's messages up to `max_id` (seen now, by the replies' poll)."""
    json_file.append_line(os.path.join(home, READS_NAME),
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
    sends = sorted(json_file.load_lines(os.path.join(home, SENDS_NAME)), key=lambda s: s["at"])
    # the person's id: a send that knew their username tells it to the others (a base row may have had none)
    users = {send["user"] for send in sends if str(send["user"]) == who or (send.get("username") or "").lower() == who}
    found = [send for send in sends if send["user"] in users]
    return (found[-1]["worker"], found[-1]["user"]) if found else None


def log_payment(home: str, worker: str, user: int, amount: float | None, at: datetime | None = None,
                toolsy: bool = False):
    """The person paid (`amount`, None: not given); the last mark stands — 0 takes it off. `at`: when (else now);
    `toolsy`: synced from Toolsy (sync_payments), which outranks an admin's mark (_paid)."""
    entry = {"worker": worker, "user": user, "amount": amount,
             "at": at.astimezone().strftime(TIME_FORMAT) if at else _now()}
    if toolsy:
        entry["toolsy"] = True
    json_file.append_line(os.path.join(home, PAYMENTS_NAME), entry)


def synced_payment(home: str, user: int) -> float | None:
    """The person's sum synced from Toolsy (0: refunded), which an admin's mark can't change, whichever worker's
    (_paid); None if none."""
    last = {m["worker"]: m["amount"] for m in json_file.load_lines(os.path.join(home, PAYMENTS_NAME))
            if m.get("toolsy") and m["user"] == user}  # a pair each: the one moved from holds 0
    return sum(last.values()) if last else None


def _attributed(home: str, payments: list[dict]) -> tuple[dict, dict]:
    """({person: [their sends, in order]}, {person: (their sum, first payment, the send it goes to)}): the last send
    to them before their first payment if it came within ATTRIBUTION of it (paid before any send: a customer
    already, not the mailing's)."""
    by_user = {}  # person -> [sum, first payment]
    for payment in payments:
        total = by_user.setdefault(payment["user"], [0.0, payment["at"]])
        total[0] += payment["amount"]
        total[1] = min(total[1], payment["at"])
    sends = defaultdict(list)
    for send in sorted(json_file.load_lines(os.path.join(home, SENDS_NAME)), key=lambda s: s["at"]):
        sends[send["user"]].append(send)
    found = {}
    for user, (total, first) in by_user.items():
        when = first.astimezone().strftime(TIME_FORMAT)  # local, as the sends' times
        before = [send for send in sends[user] if send["at"] <= when]
        if before and _time(when) - _time(before[-1]["at"]) <= ATTRIBUTION:
            found[user] = (round(total, 2), first, before[-1])
    return sends, found


def claims(home: str, payments: list[dict]) -> dict[int, str]:
    """{person: when the send their payments would go to went}: where two projects claim one, the later send's takes
    them (bot/services/toolsy_sync.py)."""
    return {user: send["at"] for user, (_, _, send) in _attributed(home, payments)[1].items()}


def sync_payments(home: str, payments: list[dict]) -> tuple[int, list[dict]]:
    """Toolsy's payments (modules/toolsy.fetch) as payment marks: a person's sum, to the send _attributed gives. A
    mark only where the sum differs from the pair's last synced one; a pair synced before whose payments are gone
    (refunded, or taken by another project) gets 0. (people matched, the marks written: each {"user", "username",
    "amount", "was": the sum before, "hypothesis", "variant": its send's}); Unreadable for STATE_NAME edited badly."""
    runs = {run["id"]: run for run in load(home)["runs"]}
    sends, found = _attributed(home, payments)
    wanted = {(send["worker"], user): (total, first, send) for user, (total, first, send) in found.items()}
    synced = {(m["worker"], m["user"]): m for m in json_file.load_lines(os.path.join(home, PAYMENTS_NAME))
              if m.get("toolsy")}  # in the file's order: the last one

    def change(user: int, send: dict | None, amount: float, was: float) -> dict:
        send = send or {}
        return {"user": user, "username": send.get("username"), "amount": amount, "was": was,
                "hypothesis": runs.get(send.get("run"), {}).get("hypothesis"), "variant": send.get("variant")}

    changes = []
    for (worker, user), (total, first, send) in wanted.items():
        was = synced[(worker, user)]["amount"] if (worker, user) in synced else 0
        if was != total:
            log_payment(home, worker, user, total, first, toolsy=True)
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
    json_file.append_line(os.path.join(home, REFUSALS_NAME), {"worker": worker, "user": user, "at": _now(), "on": on})


def refused_pairs(home: str) -> set[tuple[str, int]]:
    """(worker, person) whose last refusal mark is on."""
    last = {}
    for mark in json_file.load_lines(os.path.join(home, REFUSALS_NAME)):
        last[(mark["worker"], mark["user"])] = mark.get("on", True)
    return {pair for pair, on in last.items() if on}


def log_stage(home: str, worker: str, user: int, stage: str, reason: str | None = None):
    """The lead (the person's answer to the worker) marked at `stage` (STAGES; LOST with its `reason`)."""
    entry = {"worker": worker, "user": user, "stage": stage, "at": _now()}
    if reason:
        entry["reason"] = reason
    json_file.append_line(os.path.join(home, STAGES_NAME), entry)


def lead_stages(home: str) -> dict[tuple[str, int], dict]:
    """{(worker, person): {"stage": the last marked, "at": when, "reason": LOST's, "reached": how many of STEPS they
    got through at most}}."""
    found = {}
    for mark in json_file.load_lines(os.path.join(home, STAGES_NAME)):
        pair = (mark["worker"], mark["user"])
        step = STEPS.index(mark["stage"]) + 1 if mark["stage"] in STEPS else 0
        found[pair] = {"stage": mark["stage"], "at": mark["at"], "reason": mark.get("reason"),
                       "reached": max(step, found.get(pair, {}).get("reached", 0))}
    return found


def stage_moves(home: str, day: str) -> dict[str, int]:
    """{stage: how many leads were marked at it on `day` ("YYYY-MM-DD")}, for the evening's summary."""
    moves = defaultdict(int)
    for mark in json_file.load_lines(os.path.join(home, STAGES_NAME)):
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
    json_file.append_line(os.path.join(home, DIALOGS_NAME), entry)


def guard(home: str, followup: bool, hypothesis: int | None, since: str, now: datetime | None = None) -> str | None:
    """Why ✈️ Автопилот's mailing (`followup`: its follow-up) should stop, by its last GUARD_WINDOW sends under
    `hypothesis` from `since` on: too many of the people asked to stop (STOP_MAX), refused or asked to stop
    (NEGATIVE_MAX), or never read it in UNSEEN_DAYS — blocked or archived (UNSEEN_MAX, among those that old); None
    while they are fine or fewer than GUARD_MIN."""
    now = now or datetime.now()
    runs = {run["id"]: run for run in load(home)["runs"]}

    def ours(send) -> bool:
        run = runs.get(send["run"], {})
        return (run.get("hypothesis") == hypothesis and (run.get("kind") == FOLLOWUP) == followup
                and send["at"] >= since)

    return _verdict([s for s in _joined(home, runs) if ours(s)][-GUARD_WINDOW:], now)  # in time order


def worker_verdicts(home: str, since: dict[str, str], now: datetime | None = None) -> dict[str, str]:
    """{worker (its session file's name): why} of the workers whose own last GUARD_WINDOW sends — the mailing's and the
    follow-up's, from `since` ({worker: when}: its last ▶️ Вернуть) on — are past guard's bars (_verdict); the fine
    ones and those with fewer than GUARD_MIN sends left out."""
    now = now or datetime.now()
    runs = {run["id"]: run for run in load(home)["runs"]}
    by_worker = defaultdict(list)
    for send in _joined(home, runs):  # in time order
        if send["at"] >= since.get(send["worker"], ""):
            by_worker[send["worker"]].append(send)
    return {worker: why for worker, sends in by_worker.items() if (why := _verdict(sends[-GUARD_WINDOW:], now))}


def _verdict(sends: list[dict], now: datetime) -> str | None:
    """Why writing should stop, by these sends (_joined's, in time order): too many of their people asked to stop
    (STOP_MAX), refused or asked to stop (NEGATIVE_MAX), or never read it in UNSEEN_DAYS — blocked or archived
    (UNSEEN_MAX, among those that old); None while they are fine or fewer than GUARD_MIN."""
    if len(sends) < GUARD_MIN:
        return None
    stopped = stop_list.load()
    asked = [s for s in sends if stopped.get(str(s["user"]), {}).get("at", "") >= s["at"]]
    negative = {id(s) for s in asked} | {id(s) for s in sends if s["reply"] and s["refused"]}
    old = [s for s in sends if s.get("msg") and now - _time(s["at"]) >= UNSEEN]
    unseen = [s for s in old if s["read"] is None and not s["reply"]]
    found = [(len(asked), len(sends), STOP_MAX, "попросили не писать"),
             (len(negative), len(sends), NEGATIVE_MAX, "отказались или попросили не писать")]
    if len(old) >= GUARD_MIN:
        found.append((len(unseen), len(old), UNSEEN_MAX, f"не прочитали за {UNSEEN_DAYS} дн. (заблокировали?)"))
    for hits, total, limit, what in found:
        if hits / total >= limit:
            return f"{what} {hits / total * 100:.1f}% из {total} последних отправок (порог {limit * 100:g}%)"
    return None


def unanswered(home: str) -> list[dict]:
    """The dialogs where the person wrote after the worker's last answer by a person (an admin's ✍️; the auto-reply
    is no answer), their answer not a refusal: [{"worker", "user", "username", "since": their first message since
    that answer, "last": their last one, "text": its text}], the longest waiting first."""
    pending = {}  # (worker, person) -> their messages since the last answer by a person
    for message in sorted(json_file.load_lines(os.path.join(home, DIALOGS_NAME)), key=lambda m: m["at"]):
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


def _time(value: str) -> datetime:
    return datetime.strptime(value, TIME_FORMAT)


def _links(run: dict | None, variant: str | None) -> list[str]:
    """The invite links a send of `run` carried: its variant's, else the run's."""
    if run is None:
        return []
    if variant and run.get("variants"):
        return run["variants"][VARIANTS.index(variant)].get("links", [])
    return run.get("links", [])


def _joined(home: str, runs: dict) -> list[dict]:
    """Every send, with its reply (`reply`: the entry, `delay`: how long after the send) if the person answered
    it — a worker and person's earliest message, to their last send before it, once — and the dialog from there
    (`dialog`: the messages both ways, whatever was sent to them later); `read`: how long after the send it was
    seen read (an answer is a read too), `payment`: the person's payment mark (_paid); `links`: the invite links it
    carried (`runs`: id -> run), `joined`: when the person joined by one (_joins)."""
    sends = sorted(json_file.load_lines(os.path.join(home, SENDS_NAME)), key=lambda s: s["at"])
    by_pair = defaultdict(list)
    for send in sends:
        send["reply"], send["dialog"], send["read"], send["payment"] = None, [], None, None
        send["refused"], send["stage"] = False, None
        send["links"], send["joined"] = _links(runs.get(send["run"]), send.get("variant")), None
        by_pair[(send["worker"], send["user"])].append(send)
    answered = {}  # (worker, person) -> the send they replied to
    for message in sorted(json_file.load_lines(os.path.join(home, DIALOGS_NAME)), key=lambda m: m["at"]):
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


def followup_candidates(home: str, days: float, now: datetime | None = None) -> list[dict]:
    """Whom a follow-up may write to: each person a worker mailed and who never answered it (no message of theirs in
    the dialogs after its first send), whose last send from it is `days` old or older, and who got no follow-up from it
    yet — one each. [{"user_id", "username", "worker", "read": the last send seen read}], the earliest mailed first;
    pick takes whom of them."""
    now = now or datetime.now()
    runs = {run["id"]: run for run in load(home)["runs"]}
    pairs = defaultdict(list)
    for send in _joined(home, runs):  # in time order
        pairs[(send["worker"], send["user"])].append(send)
    found = []
    for (worker, user), sends in pairs.items():
        last = sends[-1]
        if any(s["reply"] for s in sends) or any(runs.get(s["run"], {}).get("kind") == FOLLOWUP for s in sends):
            continue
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
    for join in sorted(json_file.load_lines(os.path.join(home, JOINS_NAME)), key=lambda j: j["at"]):
        if (join["link"], join["user"]) in seen:
            continue
        seen.add((join["link"], join["user"]))
        before = [s for s in by_user.get(join["user"], []) if join["link"] in s["links"] and s["at"] <= join["at"]]
        if before and before[-1]["joined"] is None:
            before[-1]["joined"] = join["at"]


def _read_marks(home: str, by_pair: dict):
    """Each send with its message's id: read at the first read seen up to it (or its answer, if sooner)."""
    for mark in sorted(json_file.load_lines(os.path.join(home, READS_NAME)), key=lambda m: m["at"]):
        for send in by_pair.get((mark["worker"], mark["user"]), []):
            if send.get("msg") and send["msg"] <= mark["max_id"] and send["at"] <= mark["at"]:
                delay = _time(mark["at"]) - _time(send["at"])
                send["read"] = delay if send["read"] is None else min(send["read"], delay)


def paid_pairs(home: str) -> dict[tuple[str, int], dict]:
    """{(worker, person): their payment mark} of those who paid: a pair's last mark (an amount of 0: taken off). A
    person synced from Toolsy: the pair's last synced mark, in the file's order (its `at` is the first payment's), and
    no admin's mark of theirs, whichever worker's — or they would count twice."""
    marks = json_file.load_lines(os.path.join(home, PAYMENTS_NAME))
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
    matured = [s for s in sends if now - _time(s["at"]) >= REPLY_WINDOW]
    counted = matured or sends
    # a lead: an answer within the window that is no refusal; the refusals counted apart
    replied = sum(1 for s in counted if s["reply"] and s["delay"] <= REPLY_WINDOW and not s["refused"])
    delays = [s["delay"] for s in sends if s["reply"]]
    readable = [s for s in counted if s.get("msg")]  # a send logged with its message's id: its read can be seen
    paid = [s for s in sends if s["payment"]]
    revenue = sum(s["payment"].get("amount") or 0 for s in paid)
    # Telegram takes a message to one who blocked the worker as sent: never read, it is the only sign
    unseen = sum(1 for s in sends if s.get("msg") and s["read"] is None and not s["reply"]
                 and now - _time(s["at"]) >= UNSEEN)
    linked = [s for s in sends if s["links"]]
    return {
        "funnel": _funnel(sends),
        "sent": len(sends),
        "counted": len(counted),
        "replied": replied,
        "replied_all": len(delays),
        "refused": sum(1 for s in sends if s["reply"] and s["refused"]),
        "leads": sum(1 for s in sends if s["reply"] and not s["refused"]),  # at any time: what the money bought
        "rate": replied / len(counted) * 100 if counted else 0.0,
        "interval": interval(replied, len(counted)),
        "median": statistics.median(delays) if delays else None,
        "fresh": len(matured) < len(sends),
        "matured": bool(matured),
        "readable": len(readable),
        "read": sum(1 for s in readable if s["read"] is not None and s["read"] <= REPLY_WINDOW),
        "paid": len(paid),
        "revenue": revenue,
        "linked": len(linked),
        "joined": sum(1 for s in linked if s["joined"]),
        "unseen": unseen,
    }


def _funnel(sends: list[dict]) -> dict | None:
    """How far the people who answered went (their stages: lead_stages): `answered`, `reached` — how many got to each
    of STEPS (a payer to all of them) —, `paid`, `lost` with {reason: how many} (`reasons`); None while no one's
    stage is marked."""
    answered = [s for s in sends if s["reply"]]
    if not any(s["stage"] for s in answered):
        return None
    payers = {(s["worker"], s["user"]) for s in sends if s["payment"]}
    reached, reasons = [0] * len(STEPS), defaultdict(int)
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


def funnel_line(funnel: dict) -> str:
    """The funnel in a line: «ответили 40 → 💡 12 → 🏅 7 → 🧾 4 → 💰 2 · ❌ 5 (💸 дорого 3, ⏳ не сейчас 2)»."""
    steps = " → ".join(f"{STAGES[step].split()[0]} {n}" for step, n in zip(STEPS, funnel["reached"]))
    lost = (f" · ❌ {funnel['lost']} ({', '.join(f'{why} {n}' for why, n in funnel['reasons'].items())})"
            if funnel["lost"] else "")
    return f"ответили {funnel['answered']} → {steps} → 💰 {funnel['paid']}{lost}"


def _pair(run: dict) -> tuple:
    """An A/B run's test: its two texts (and media counts)."""
    return tuple((v["text"], v.get("media", 0)) for v in run["variants"])


def stats(home: str, now: datetime | None = None) -> dict:
    """{hypothesis id (None: runs under none): its numbers (_numbers), `sends` and, with A/B runs under it, `ab`:
    its tests in the order they began, each {"texts": (A's, B's), "source": the last run's variants' sources,
    variant: the numbers of its sends of it}}."""
    now = now or datetime.now()
    runs = {run["id"]: run for run in load(home)["runs"]}
    grouped = defaultdict(list)
    for send in _joined(home, runs):
        grouped[runs.get(send["run"], {}).get("hypothesis")].append(send)
    result = {}
    for key, sends in grouped.items():
        result[key] = {**_numbers(sends, now), "sends": sends}
        tests = {}  # pair -> (its last run, its sends), in the order they began
        for send in sends:
            run = runs.get(send["run"])
            if send.get("variant") and run and run.get("variants"):
                tests.setdefault(_pair(run), [run, []])[1].append(send)
                tests[_pair(run)][0] = max(tests[_pair(run)][0], run, key=lambda r: r["id"])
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
    matured = [s for s in sends if now - _time(s["at"]) >= REPLY_WINDOW]
    if not matured:
        return {}, 0.0, LEADS

    def paid(send) -> float:
        return (send["payment"] or {}).get("amount") or 0

    by = REVENUE if sum(1 for s in matured if paid(s) > 0) >= MIN_PAYERS else LEADS

    def value(send) -> float:
        if by == REVENUE:
            return paid(send)
        return float(bool(send["reply"] and send["delay"] <= REPLY_WINDOW and not send["refused"]))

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
        sends = _joined(home, {run["id"]: run for run in load(home)["runs"]})
    return _scores(sends, now or datetime.now(), lambda send: send.get("source") or None)


def hour_scores(home: str, now: datetime | None = None, sends: list[dict] | None = None
                ) -> tuple[dict[int, tuple[float, int]], float, str]:
    """_scores of the hours the sends went at (0–23) — when ✈️ Автопилот runs (bot/services/autopilot_daily.py).
    `sends`: as source_scores'."""
    if sends is None:
        sends = _joined(home, {run["id"]: run for run in load(home)["runs"]})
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


def rank(recipients: list, scores: dict[str, tuple[float, int]], p0: float) -> list:
    """The people of the sources whose people answer (or pay) more first (source_scores); a source not mailed yet, and
    a list's line, at the project's value. Stable: within a source, the order they came in (the most recently active
    first)."""
    def score(person) -> float:
        found = scores.get(person.get("group")) if isinstance(person, dict) else None
        return found[0] if found else p0
    return sorted(recipients, key=score, reverse=True)


def top_sources(scores: dict[str, tuple[float, int]], n: int = 3) -> list[tuple[str, float, int]]:
    """The `n` best sources of at least TOP_MIN_SENDS counted sends: (source, value, sends)."""
    known = [(source, rate, sent) for source, (rate, sent) in scores.items() if sent >= TOP_MIN_SENDS]
    return sorted(known, key=lambda item: -item[1])[:n]


def sources_line(scores: dict[str, tuple[float, int]], by: str = LEADS) -> str | None:
    """«X — 7.1% (120), Y — …» of top_sources (by REVENUE: «X — 25 на отправку (120)»); None while none has enough
    sends."""
    def shown(value: float) -> str:
        return f"{money(round(value, 2))} на отправку" if by == REVENUE else f"{value * 100:.1f}%"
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
    "linked"), in a line: which is better (_better); ahead so far, while the sends are fewer than MIN_SENDS; else
    how many sends it would take."""
    if not a[total] or not b[total]:
        return "данных пока нет"
    rate_a, rate_b = a[hits] / a[total], b[hits] / b[total]
    p = p_value(a[hits], a[total], b[hits], b[total])
    high, low = max(rate_a, rate_b), min(rate_a, rate_b)
    ahead, behind = ("B", "A") if rate_b > rate_a else ("A", "B")
    if p < 0.05:
        shown = f"p={p:.3f}" if p >= 0.001 else "p<0.001"
        if _better(a, b, hits, total):
            return f"{ahead} лучше {behind}: {high * 100:.1f}% против {low * 100:.1f}% ({shown})"
        return (f"предварительно {ahead} впереди: {high * 100:.1f}% против {low * 100:.1f}% ({shown}) — итог после "
                f"{MIN_SENDS} на вариант (сейчас {min(a[total], b[total])})")
    line = f"A {rate_a * 100:.1f}%, B {rate_b * 100:.1f}% — разница не значима (p={p:.2f})"
    need = needed(rate_a, rate_b)
    if need:
        line += f", чтобы её проверить, нужно ~{need} на вариант (сейчас {min(a[total], b[total])})"
    return line


def short(text: str, limit: int = SHOWN_VARIANT) -> str:
    """A text in one line, cut to `limit`."""
    text = " ".join((text or "(без текста)").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def test_title(number: int, test: dict) -> str:
    texts = " / ".join(f"{v} «{short(text)}»" for v, text in zip(VARIANTS, test["texts"]))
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
    lines.append(f"💬 Ответы: {compare(a, b, 'replied', 'counted')}")
    if a["readable"] and b["readable"]:
        lines.append(f"👁 Прочтения: {compare(a, b, 'read', 'readable')}")
    if a["linked"] and b["linked"]:
        lines.append(f"🔗 Вступления: {compare(a, b, 'joined', 'linked')}")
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
        found.append(f"{numbers['sent'] - numbers['counted']} отправок моложе {REPLY_HOURS} ч ещё не в доле")
    elif numbers["fresh"]:
        found.append("ответы ещё приходят — доля предварительная")
    return ", ".join(found)


def with_flags(line: str, numbers: dict) -> str:
    """`line` with the numbers' flags after it, if any."""
    noted = flags(numbers)
    return line + (f" · ⚠️ {noted}" if noted else "")


def economy(spent: float, numbers: dict) -> dict:
    """What `spent` bought, by the sends' numbers (_numbers): the revenue, the ROI (%), a send's, a lead's (an answer
    that is no refusal) and a payer's price; None where there is nothing to divide by."""
    def per(count):
        return spent / count if count and spent else None

    return {"spent": spent, "revenue": numbers["revenue"],
            "roi": (numbers["revenue"] - spent) / spent * 100 if spent > 0 else None,
            "send": per(numbers["sent"]), "lead": per(numbers["leads"]), "payer": per(numbers["paid"])}


def _priced(value: float | None) -> str:
    return "—" if value is None else money(round(value, 2))


def economy_line(eco: dict) -> str:
    """The economy in a line (📈 Итоги' screen, the report's)."""
    roi = "—" if eco["roi"] is None else f"{eco['roi']:+.0f}%"
    return (f"💸 потрачено {money(eco['spent'])} · выручка {money(eco['revenue'])} · ROI {roi} · отправка "
            f"≈{_priced(eco['send'])} · лид ≈{_priced(eco['lead'])} · платящий ≈{_priced(eco['payer'])}")


def overall(numbers: dict, now: datetime) -> dict:
    """The numbers (_numbers) of every send of the project, over all its hypotheses (`numbers`: stats')."""
    return _numbers(sorted((s for group in numbers.values() for s in group["sends"]), key=lambda s: s["at"]), now)


def project_economy(home: str, numbers: dict, now: datetime) -> tuple[dict | None, list[dict]]:
    """(the project's economy over all its sends — None while no expense is entered —, the expenses)."""
    entries = costs.load(home)
    if not entries:
        return None, entries
    return economy(costs.total(entries), overall(numbers, now)), entries


def _economy_section(numbers: dict, state: dict, eco: dict | None, entries: list[dict], now: datetime) -> list[str]:
    """## Экономика: the whole, then each hypothesis's and each source's share of the spending — by its share of the
    sends (≈: the accounts and proxies worked for all of them alike) — against what it brought; the expenses."""
    lines = ["## Экономика", ""]
    if eco is None:
        return lines + ["Расходы не внесены — «💸 Расходы» в 📈 Итогах: сумма и комментарий.", ""]
    total_sent = sum(group["sent"] for group in numbers.values())
    lines += [f"- {economy_line(eco)}", "- Расходы по гипотезам и источникам — доля от всех по доле их отправок (≈).",
              ""]
    head = "| Отправлено | Расходы ≈ | Выручка | ROI | Лид ≈ | Платящий ≈ |"

    def row(label: str, n: dict) -> str:
        part = economy(eco["spent"] * n["sent"] / total_sent if total_sent else 0, n)
        roi = "—" if part["roi"] is None else f"{part['roi']:+.0f}%"
        return (f"| {_cell(label)} | {n['sent']} | {money(round(part['spent'], 2))} | {money(n['revenue'])} | {roi} | "
                f"{_priced(part['lead'])} | {_priced(part['payer'])} |")

    texts = {h["id"]: f"#{h['id']} {h['text']}" for h in state["hypotheses"]}
    lines += [f"| Гипотеза {head}", "|---|---|---|---|---|---|---|"]
    lines += [row(texts.get(key, NO_HYPOTHESIS), group) for key, group in numbers.items()]
    by_source = defaultdict(list)
    for group in numbers.values():
        for send in group["sends"]:
            if send.get("source"):
                by_source[send["source"]].append(send)
    if by_source:
        lines += ["", f"| Канал / группа {head}", "|---|---|---|---|---|---|---|"]
        lines += [row(source, _numbers(sorted(sends, key=lambda s: s["at"]), now))
                  for source, sends in sorted(by_source.items(), key=lambda item: -len(item[1]))]
    lines += ["", "### Расходы", "", *(f"- {entry['at'][:10]} · {money(entry['amount'])} · {_cell(entry['note'])}"
                                       for entry in entries), ""]
    return lines


def money(value: float) -> str:
    """An amount without trailing zeros: 1500, 9.9."""
    return f"{value:.2f}".rstrip("0").rstrip(".") or "0"


def summary(numbers: dict) -> str:
    """The numbers in a line (the screen's, the report's): sent, read (if seen), replied, joined (if a link was
    sent), paid (if any)."""
    low, high = numbers["interval"]
    read = (f" · прочитали {numbers['read']} из {numbers['readable']} "
            f"({numbers['read'] / numbers['readable'] * 100:.1f}%)") if numbers["readable"] else ""
    joined = (f" · 🔗 вступили {numbers['joined']} из {numbers['linked']} "
              f"({numbers['joined'] / numbers['linked'] * 100:.1f}%)") if numbers["linked"] else ""
    paid = (f" · 💰 оплатили {numbers['paid']}, доход {money(numbers['revenue'])} "
            f"({money(numbers['revenue'] / numbers['sent'])} на отправку)") if numbers["paid"] else ""
    unseen = f" · 🙈 не прочитали за {UNSEEN_DAYS} дн. {numbers['unseen']}" if numbers.get("unseen") else ""
    refused = f" · 🙅 отказов {numbers['refused']}" if numbers.get("refused") else ""
    funnel = f" · воронка: {funnel_line(numbers['funnel'])}" if numbers.get("funnel") else ""
    return (f"отправлено {numbers['sent']}{read} · ответили за {REPLY_HOURS} ч {numbers['replied']} из "
            f"{numbers['counted']} ({numbers['rate']:.1f}%, 95% ДИ {low:.1f}–{high:.1f}%){refused}{joined}{paid}"
            f"{unseen}{funnel}")


def _cell(text: str) -> str:
    """A table cell: one line, no column break."""
    return " ".join(text.split()).replace("|", "\\|")


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in (text or "(без текста)").splitlines() or [""])


def status(hypothesis: dict) -> str:
    """🔄 while open, its verdict once closed."""
    return VERDICTS.get(hypothesis.get("verdict"), "") if hypothesis.get("closed") else "🔄 в работе"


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
    """Replied of counted | % | the 95% interval: a table's cells."""
    low, high = n["interval"]
    return f"{n['replied']} из {n['counted']} | {n['rate']:.1f} | {low:.1f}–{high:.1f}"


def _section(title: str, hypothesis: dict | None, runs: list[dict], numbers: dict | None) -> list[str]:
    lines = [f"## {title}", ""]
    if hypothesis is not None:
        lines += [_quote(hypothesis["text"]), "", f"- **Статус:** {status(hypothesis)}"]
        if hypothesis.get("insight"):
            lines.append(f"- **Вывод:** {hypothesis['insight']}")
    if numbers:
        lines.append(with_flags(f"- {summary(numbers)} · всего ответов {numbers['replied_all']} · "
                                f"медиана до ответа {_hours(numbers['median'])}", numbers))
    else:
        lines.append("- Отправок пока нет.")
    lines.append("")
    for number, test in enumerate(numbers.get("ab", []) if numbers else [], 1):
        lines += [f"### {test_title(number, test)}", "", *(f"- {line}" for line in ab_lines(test)), ""]

    if runs:
        by_run = defaultdict(list)
        for send in numbers["sends"] if numbers else []:
            by_run[send["run"]].append(send)
        lines += ["### Запуски", ""]
        for run in runs:  # what was planned, what went out (caps, privacy, Premium-only cut it), when
            sent = by_run[run["id"]]
            lines.append(f"- {_time(run['started']):%d.%m.%Y %H:%M} · сегмент: {run['segment']} · "
                         f"отправлено {len(sent)} из {run['planned']}" + (f" · {_period(sent)}" if sent else ""))
        lines.append("")
        texts = list(dict.fromkeys(
            (label, variant["text"], variant.get("media", 0))
            for run in runs
            for label, variant in (zip(VARIANTS, run["variants"]) if run.get("variants") else [("", run)])))
        lines += ["### Текст сообщения" + ("" if len(texts) == 1 else f" (вариантов: {len(texts)})"), ""]
        for label, text, media in texts:
            lines += [*([f"**Вариант {label}:**", ""] if label else []), _quote(text),
                      *([f"\n_+ медиа: {media}_"] if media else []), ""]

    paid = [s for s in numbers["sends"] if s["payment"]] if numbers else []
    if paid:
        lines += [f"### Оплаты ({len(paid)})", "", *(_payment(send) for send in paid[:MAX_REPORT_REPLIES])]
        if len(paid) > MAX_REPORT_REPLIES:
            lines.append(f"- … и ещё {len(paid) - MAX_REPORT_REPLIES}")
        lines.append("")

    replies = [s for s in numbers["sends"] if s["reply"]] if numbers else []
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
    refused = " — 🙅 отказ" if send["refused"] else ""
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


def _breakdown(numbers: dict, title: str, column: str, key, names: dict[str, str], now: datetime,
               money_cells: bool = False) -> list[str]:
    """Every send over all the hypotheses, by `key(send)` (a row each, the most sends first; None: no row) — one
    per hypothesis is noise: this shows a worker that drags any hypothesis down, a source whose people answer or pay.
    `names`: how to name a key; `money_cells`: the payments' columns too."""
    grouped = defaultdict(list)
    for group in numbers.values():
        for send in group["sends"]:
            if (value := key(send)) is not None:
                grouped[value].append(send)
    if not grouped:
        return []
    extra = (" | Оплат | Доход на отправку", "|---|---") if money_cells else ("", "")
    lines = [f"## {title}", "", f"| {column} | Отправлено | Ответили за {REPLY_HOURS} ч | % | 95% ДИ{extra[0]} |",
             f"|---|---|---|---|---{extra[1]}|"]
    for value, sends in sorted(grouped.items(), key=lambda item: -len(item[1])):
        sends.sort(key=lambda s: s["at"])
        n = _numbers(sends, now)
        paid = f" | {n['paid']} | {money(n['revenue'] / n['sent']) if n['paid'] else '—'}" if money_cells else ""
        lines.append(f"| {_cell(names.get(value, value))} | {n['sent']} | {_rate_cells(n)}{paid} |")
    return lines + [""]


def report_md(home: str, project: str, earlier: int = 0, workers: dict[str, str] | None = None,
              now: datetime | None = None) -> str:
    """The project's outreach as Markdown: how to read it; a table of the hypotheses (whom each went to, when, its
    numbers); the workers over all of them; then each hypothesis — its runs, texts, the dialogs —, the runs under
    none. `earlier`: how many people were written to before these logs; `workers`: a session file's name -> how to
    name the worker (its @username)."""
    now = now or datetime.now()
    state, numbers, workers = load(home), stats(home, now), workers or {}
    runs = defaultdict(list)
    for run in state["runs"]:
        runs[run.get("hypothesis")].append(run)

    lines = [f"# Аутрич: {project} — отчёт на {now:%d.%m.%Y %H:%M}", "", "**Как читать**", "",
             "- Лид — ответ человека, кроме отказа («не интересно», «нет, спасибо», «не пишите» или 🙅 под ответом): "
             "отказы — отдельной цифрой, в доле ответов (и в A/B) их нет. Ответ относится к последнему сообщению ему "
             "от того же воркера.",
             f"- «Ответили за {REPLY_HOURS} ч» — среди отправок старше {REPLY_HOURS} ч: у более свежих ответ ещё "
             "может прийти (пока таких нет — среди всех, доля предварительная).",
             "- 95% ДИ — доверительный интервал доли: если интервалы двух гипотез перекрываются, разница между "
             f"ними может быть случайной. Меньше {MIN_SENDS} учтённых отправок — «мало данных».",
             "- Гипотезы честно сравнимы, только если у них один сегмент и близкий период: иначе разница может "
             "быть в аудитории или во времени, а не в тексте.",
             "- A/B-тест (🆎 при запуске рассылки) сравнивает два текста честно: каждому человеку случайно один, "
             "каждый воркер шлёт оба. Тест — пара текстов: запуск с теми же двумя продолжает его. p < 0.05 — разница "
             "не случайна; иначе отчёт скажет, сколько отправок нужно. «Лучше» — только когда у обоих вариантов "
             f"по {MIN_SENDS} учтённых отправок, до того «предварительно»: тест, который смотрят каждый день и "
             "останавливают на первом «лучше», часто выбирает случайность. Меняйте одну вещь за раз; победитель — "
             "вариант A следующего теста (🏆 при 🆎). «Варианты ушли неравно» — отправок A и B заметно не поровну, "
             "хотя люди поделены пополам: Telegram режет один из текстов, и сравнение ненадёжно.",
             "- «Прочитали» — две галочки у сообщения рассылки, замечены при проверке ответов (раз в 10–20 мин, "
             "среди последних 100 чатов воркера: более ранние не видны, доля занижена одинаково для A и B).",
             "- 🔗 «Вступили» — по пригласительной ссылке (t.me/+…) из текста рассылки, среди тех, кому она ушла; "
             "собирает основной аккаунт-админ кнопкой «🚪 Вступления» в 📈 Итогах.",
             "- 💰 — оплаты из Toolsy (сами, раз в час: все оплаты человека, если первая пришла в течение "
             f"{ATTRIBUTION_DAYS} дней после отправки; главнее ручной отметки) или отмеченные кнопкой «💰 Оплатил» "
             "под ответом или «💰 Отметить оплату» в 📈 Итогах; доход на отправку — сумма оплат на одно "
             "сообщение. В «Оплатах» гипотезы — каждая: сумма, откуда, вариант, был ли ответ.",
             "- Как читать воронку: больше прочитали — сработали превью и первая строка; прочитали одинаково, "
             "ответили по-разному — тело и призыв; ответов мало, вступлений много — текст ведёт в канал, а не в "
             "диалог; ответов или вступлений много, оплат мало — оффер или аудитория; мало прочитали у всех — "
             "доставляемость (архив, спамблок воркеров), а не текст.",
             f"- 🙈 «Не прочитали за {UNSEEN_DAYS} дн.» — сообщение так и не прочитано: человек скорее всего "
             "заблокировал воркера или убрал чат в архив (Telegram об этом не говорит и считает сообщение "
             "доставленным). Их много у одного воркера — проверьте его на спамблок.",
             "- В диалогах: ← пишет человек, → отвечает воркер (🤖 — автоответ).", ""]
    if earlier:
        lines += [f"До учёта гипотез рассылка написала {earlier} людям — в отчёт они не входят.", ""]

    lines += ["## Сводка", "",
              f"| # | Гипотеза | Статус | Сегмент | Период | Отправлено | Прочитали % | Ответили за {REPLY_HOURS} ч | "
              "% | 95% ДИ | Всего ответов | Вступили % | Оплат | Доход на отправку | Пометки |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]

    def row(n: dict | None, segment_runs: list[dict]) -> str:
        head = f"{_cell(_segments(segment_runs))} | {_period(n['sends']) if n else '—'}"
        if not n:
            return f"{head} | 0 | — | — | — | — | 0 | — | 0 | — | нет отправок"
        read = f"{n['read'] / n['readable'] * 100:.1f}" if n["readable"] else "—"
        joined = f"{n['joined'] / n['linked'] * 100:.1f}" if n["linked"] else "—"
        per_send = money(n["revenue"] / n["sent"]) if n["paid"] else "—"
        return (f"{head} | {n['sent']} | {read} | {_rate_cells(n)} | {n['replied_all']} | {joined} | {n['paid']} | "
                f"{per_send} | {flags(n)}")

    for hypothesis in state["hypotheses"]:
        lines.append(f"| {hypothesis['id']} | {_cell(hypothesis['text'])} | {status(hypothesis)} | "
                     f"{row(numbers.get(hypothesis['id']), runs[hypothesis['id']])} |")
    if None in numbers:
        lines.append(f"| — | {NO_HYPOTHESIS} | — | {row(numbers[None], runs[None])} |")
    lines.append("")
    if numbers:
        lines += _breakdown(numbers, "Воркеры (все гипотезы)", "Воркер", lambda send: send["worker"], workers, now)
        # where the people were found (the base's channel or group; sends before it was kept have none): whose
        # audience answers and pays — which to collect more of
        lines += _breakdown(numbers, "Источники (каналы, все гипотезы)", "Канал / группа",
                            lambda send: send.get("source"), {}, now, money_cells=True)
    lines += _economy_section(numbers, state, *project_economy(home, numbers, now), now)

    for hypothesis in state["hypotheses"]:
        lines += _section(f"Гипотеза #{hypothesis['id']}", hypothesis, runs[hypothesis["id"]],
                          numbers.get(hypothesis["id"]))
    if None in numbers or runs[None]:
        lines += _section(NO_HYPOTHESIS, None, runs[None], numbers.get(None))
    return "\n".join(lines).rstrip() + "\n"
