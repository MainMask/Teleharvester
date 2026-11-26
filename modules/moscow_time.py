"""Moscow time for the whole process whatever the server's clock (UTC+3, no DST): the hours people are written to
(outreach.FIRST_HOUR..LAST_HOUR), the daily caps' midnight, the logs' times — compared as text, so every process that
writes them (the bot, sessions/add_session.py and login.py) sets it before any is written. A child process (the
scraper) inherits it."""
import os
import time


def use():
    os.environ["TZ"] = "MSK-3"
    time.tzset()
