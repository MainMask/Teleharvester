"""🧊 3 FloodWaits of 500 s or more within a day put a worker on quarantine for a day."""
from modules import flood_quarantine as fq

PATH = "sessions/a.jsession"
HOUR = 3600


def test_two_long_waits_are_no_quarantine():
    assert fq.record(PATH, now=0) is None
    assert fq.record(PATH, now=HOUR) is None
    assert fq.until(PATH, now=HOUR) is None


def test_the_third_within_a_day_starts_one_for_a_day():
    fq.record(PATH, now=0)
    fq.record(PATH, now=HOUR)
    assert fq.record(PATH, now=2 * HOUR) == 26 * HOUR
    assert fq.until(PATH, now=2 * HOUR) == 26 * HOUR
    assert fq.until("sessions/b.jsession", now=2 * HOUR) is None  # another worker's own count


def test_waits_more_than_a_day_apart_do_not_add_up():
    fq.record(PATH, now=0)
    fq.record(PATH, now=12 * HOUR)
    assert fq.record(PATH, now=25 * HOUR) is None  # the first one is a day old by then


def test_it_ends_after_a_day_and_counts_afresh():
    for at in (0, 1, 2):
        fq.record(PATH, now=at)
    assert fq.until(PATH, now=2 + 24 * HOUR) is None
    assert fq.record(PATH, now=3 + 24 * HOUR) is None  # the waits that started it count no more


def test_a_rest_lasts_the_wait_and_a_buffer():
    assert fq.rest(PATH, 400, now=0) is False
    assert fq.resting(PATH, now=400 + fq.BUFFER - 1) == 400 + fq.BUFFER
    assert fq.resting(PATH, now=400 + fq.BUFFER) is None
    assert fq.until(PATH, now=0) is None  # a rest is no quarantine: the admins are not told of it


def test_the_same_wait_again_while_resting_is_told_apart():
    fq.rest(PATH, 3000, now=0)
    assert fq.rest(PATH, 2000, now=1000) is True  # what was left of it, met by another run
    assert fq.resting(PATH, now=1000) == 3000 + fq.BUFFER  # never shortened
    assert fq.rest(PATH, 600, now=3000 + fq.BUFFER) is False  # a new one, once the rest is over


def test_resting_is_a_quarantine_too():
    for at in (0, 1, 2):
        fq.record(PATH, now=at)
    assert fq.resting(PATH, now=2) == 2 + fq.REST
