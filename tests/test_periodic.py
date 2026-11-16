"""The background rounds (bot/services/periodic.py): every few seconds, a failed one logged and the next goes on."""
import asyncio
import datetime

from bot.services import periodic


def test_a_failed_round_is_logged_and_the_next_goes_on_until_stop(caplog):
    rounds = []

    async def round_():
        rounds.append(len(rounds))
        if len(rounds) == 1:
            raise RuntimeError("boom")

    async def main():
        loop = periodic.Periodic("test rounds", 0)
        loop.start(round_)
        while len(rounds) < 3:
            await asyncio.sleep(0)
        await loop.stop()
        await asyncio.sleep(0)
        return len(rounds)

    stopped_at = asyncio.run(main())
    assert stopped_at >= 3 and "test rounds" in caplog.text and "boom" in caplog.text


def test_a_daily_thing_is_due_from_its_time_once_a_day(tmp_path):
    path, at = str(tmp_path / "day.json"), datetime.time(4, 0)
    now = datetime.datetime(2026, 11, 17, 4, 30)
    assert not periodic.daily_due(path, at, now.replace(hour=3))
    assert periodic.daily_due(path, at, now)
    periodic.daily_done(path, now)
    assert not periodic.daily_due(path, at, now.replace(hour=23))
    assert periodic.daily_due(path, at, now + datetime.timedelta(days=1))
