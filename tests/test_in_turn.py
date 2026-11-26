"""The workers in turn (functions/base/base.run_in_turn), each worker_gap (a PM mailing's: pm_gap) apart: the PM
mailing's (tests/test_pmmailing.py), 📇 Добавить в контакты' and 🤝 Пригласить в чат's; a new account's ramp in the last
two."""
import asyncio
import contextlib
from datetime import datetime, timedelta
from types import SimpleNamespace as ns

from functions.base.base import AccountLimited
from functions.base.telethon import TelethonFunction


class _Worker:
    def __init__(self, name):
        self.name, self.connects, self.released = name, 0, 0


def _fn(workers, gap=0, cls=TelethonFunction, settings=None):
    @contextlib.asynccontextmanager
    async def connected(worker):
        worker.connects += 1
        yield
        worker.released += 1

    storage = ns(sessions=list(workers), ainitialize_session=connected, get_session_path=lambda w: None,
                 jsessions_paths={})
    return cls(storage, settings or ns(delay=[0], worker_gap=[gap]))


def test_the_workers_alternate_each_its_own_queue_first():
    a, b = _Worker("A"), _Worker("B")
    done = []

    async def action(worker, row):
        done.append((worker.name, row))

    queues = [[[a], ["a1", "a2"], 0], [[a, b], ["s1", "s2", "s3"], 0]]
    processed = asyncio.run(_fn([a, b]).run_in_turn(queues, action, None))

    assert done == [("A", "a1"), ("B", "s1"), ("A", "a2"), ("B", "s2"), ("A", "s3")]
    assert processed == 5 and [queue[2] for queue in queues] == [2, 3]
    assert (a.connects, a.released, b.connects, b.released) == (1, 1, 1, 1)  # each connected once for the run


def test_a_worker_out_leaves_its_row_to_the_others_and_says_so():
    a, b = _Worker("A"), _Worker("B")
    done, outs = [], []

    async def action(worker, row):
        if worker is b:
            raise AccountLimited("дневной лимит 1 исчерпан")
        done.append((worker.name, row))

    async def on_out(worker, err, queues):
        outs.append((worker.name, str(err), queues[0][2]))

    queues = [[[a, b], ["x", "y", "z"], 0]]
    processed = asyncio.run(_fn([a, b]).run_in_turn(queues, action, on_out))

    assert done == [("A", "x"), ("A", "y"), ("A", "z")]  # y, B's when it ran out, stayed first: A took it
    assert outs == [("B", "дневной лимит 1 исчерпан", 1)] and processed == 3
    assert b.released == 1  # released once out, not at the end only


def test_the_next_worker_waits_the_delay_after_one_out_too(monkeypatch):
    """A worker out may have reached Telegram (PeerFlood on its send): the next one acts no sooner than `delay`."""
    import functions.base.base as base

    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    async def on_out(worker, err, queues):
        pass

    monkeypatch.setattr(base.asyncio, "sleep", sleep)
    a, b = _Worker("A"), _Worker("B")

    async def action(worker, row):
        if worker is a:
            raise AccountLimited("PeerFlood")

    asyncio.run(_fn([a, b], settings=ns(delay=[5], worker_gap=[0])).run_in_turn([[[a, b], [1], 0]], action, on_out))
    assert len(waits) == 1 and 4 < waits[0] <= 5


def test_each_worker_waits_its_own_pause(monkeypatch):
    import functions.base.base as base

    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(base.asyncio, "sleep", sleep)
    a, b = _Worker("A"), _Worker("B")

    async def action(worker, row):
        pass

    asyncio.run(_fn([a, b], gap=100).run_in_turn([[[a, b], [1, 2, 3, 4], 0]], action, None))
    assert len(waits) == 2 and all(99 < seconds <= 100 for seconds in waits)  # A's second, B's second


def test_a_pm_mailing_s_worker_waits_pm_gap_the_others_worker_gap(monkeypatch):
    import functions.base.base as base
    from functions.pmmailing import PmMailingFunc

    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(base.asyncio, "sleep", sleep)

    async def action(worker, row):
        pass

    settings = ns(delay=[0], worker_gap=[100], pm_gap=[1000])
    for cls, gap in ((TelethonFunction, 100), (PmMailingFunc, 1000)):  # the follow-up's: PmMailingFunc's own
        a = _Worker("A")
        waits.clear()
        asyncio.run(_fn([a], cls=cls, settings=settings).run_in_turn([[[a], [1, 2], 0]], action, None))
        assert len(waits) == 1 and gap - 1 < waits[0] <= gap


# --- 📇 Добавить в контакты ---

def test_contacts_alternate_and_a_new_account_adds_its_ramp_s_share(tmp_path):
    from test_bases import _contacts, _Session, _WorkerStorage

    new, old = _Session(1, "new.jsession"), _Session(2, "old.jsession")
    storage = _WorkerStorage([new, old])
    storage.jsessions_paths["new.jsession"].account.account.added_at = (
        datetime.now() - timedelta(days=4)).timestamp()  # with the bot 4 days: 5 a day
    rows = [{"ID": i, "Access Hash": i, "Username": f"u{i}"} for i in range(1, 15)]
    msgs = _contacts([new, old], rows, tmp_path, storage)

    assert len(new.added) == 5 and len(old.added) == 9
    assert "[w1] новый аккаунт (у бота 4 дн.): сегодня до 5 контактов — в этом запуске больше не добавляет" in msgs
    assert "Готово. Добавлено контактов: 14" in msgs


# --- 🤝 Пригласить в чат ---

class _Inviter:
    def __init__(self, uid):
        self.uid, self.invited = uid, []

    async def get_me(self):
        return ns(id=self.uid, first_name=f"w{self.uid}")

    async def get_entity(self, destination):
        return ns()

    async def iter_participants(self, source):
        for uid in range(1, 9):
            yield ns(id=uid, bot=False, deleted=False, is_self=False)

    async def __call__(self, request):
        self.invited.append(request.users[0].id)
        return ns(missing_invitees=[])


def _invite(workers, storage, monkeypatch):
    import functions.inviting as inviting

    sleeps, gaps, reports = [], [], []

    async def sleep(seconds):
        sleeps.append(seconds)

    async def gap():
        gaps.append(1)

    async def targets(link, report):
        return list(range(1, 9))

    async def source(session, link):
        return None

    async def report(text):
        reports.append(text)

    monkeypatch.setattr(inviting.asyncio, "sleep", sleep)
    fn = inviting.InvitingFunc(storage, ns(delay=[7], worker_gap=[0], invite_per_account_daily=[0]))
    fn.parse_targets, fn.resolve_source, fn.gap = targets, source, gap
    asyncio.run(fn.run("src", "dst", report))
    return sleeps, gaps, reports


def _invite_storage(workers, added):
    @contextlib.asynccontextmanager
    async def connected(worker):
        yield

    paths = {id(worker): f"w{worker.uid}.jsession" for worker in workers}
    return ns(sessions=list(workers), ainitialize_session=connected, get_session_path=lambda w: paths[id(w)],
              jsessions_paths={paths[id(w)]: ns(account=ns(account=ns(added_at=added.get(w.uid, 0)),
                                                         registered_at=None, registration_month=None))
                               for w in workers})


def test_invites_go_worker_gap_apart_the_workers_starting_one_after_another(monkeypatch):
    a, b = _Inviter(1), _Inviter(2)
    sleeps, gaps, _ = _invite([a, b], _invite_storage([a, b], {}), monkeypatch)

    assert a.invited == [1, 2, 3, 4] and b.invited == [5, 6, 7, 8]  # each its share
    assert gaps == [1] * 6  # between a worker's invites: worker_gap (gap()), none after its last
    assert sleeps == [7]  # the second worker starts one delay after the first


def test_a_new_account_invites_its_ramp_s_share(monkeypatch):
    new = _Inviter(1)
    added = {1: (datetime.now() - timedelta(days=4)).timestamp()}  # with the bot 4 days: 5 a day
    _, _, reports = _invite([new], _invite_storage([new], added), monkeypatch)

    assert len(new.invited) == 5
    assert "[w1] новый аккаунт (у бота 4 дн.): сегодня до 5 инвайтов, стоп" in reports
