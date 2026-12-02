"""How a scraper job ends short of its result: exceptions the bot takes as any other (a SystemExit would stop the
bot, were one ever left uncaught), passed back as they are from the job's child process (bot/services/scraping.py)."""


class ScrapeError(Exception):
    """What the job was given can't be worked on — a bad date, no posts file, a resume or a top-up that doesn't match
    the run before, an account no longer signed in: its text says why, for the operator."""


class ScrapeInterrupted(Exception):
    """The run stopped before its end — ⏹, the network, a flood wait —: a scrape's checkpoint is kept to continue it."""
