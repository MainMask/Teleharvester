"""🩺 Ограничения's daily run (bot/services/status_daily.py): every project's workers checked once a day from AT, its
slot free, the button's job, its report to the first admin."""
import asyncio
import datetime
from types import SimpleNamespace as ns

from bot.services import status_daily

MORNING = datetime.datetime(2026, 11, 20, 9, 5)


class _Manager:
    def __init__(self, active=False):
        self.active, self.runs = active, []

    async def run(self, bot, chat, pool, instance, bot_function, job, header):
        self.runs.append((chat, instance, bot_function.key, header))
        return True


def _workspace(tmp_path, workers=1, active=False):
    pool = ns(storage=ns(home=str(tmp_path)), count=lambda: workers)
    return ns(project_id=1, pool=pool, manager=_Manager(active), functions={"SpamBlockFunc": lambda: "func"})


def _run(workspace, now=MORNING):
    asyncio.run(status_daily.run_due(None, ns(all=lambda: [workspace]), {9, 5}, now))


def test_it_runs_once_a_day_from_its_hour_reporting_to_the_first_admin(tmp_path):
    workspace = _workspace(tmp_path)
    _run(workspace, MORNING.replace(hour=8))
    assert workspace.manager.runs == []  # not its time yet

    _run(workspace)
    _run(workspace, MORNING.replace(hour=15))  # a restart the same day
    assert workspace.manager.runs == [(5, "func", "status", "🗓 Ежедневная проверка SpamBot…")]

    _run(workspace, MORNING + datetime.timedelta(days=1))
    assert len(workspace.manager.runs) == 2


def test_a_busy_slot_is_tried_again_and_a_project_of_no_workers_skipped(tmp_path):
    busy = _workspace(tmp_path, active=True)
    _run(busy)
    assert busy.manager.runs == []
    busy.manager.active = False
    _run(busy, MORNING.replace(hour=12))  # the slot free later that day
    assert len(busy.manager.runs) == 1

    empty = _workspace(tmp_path / "other", workers=0)
    _run(empty)
    assert empty.manager.runs == []
