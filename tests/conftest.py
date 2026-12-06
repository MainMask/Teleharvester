import pytest

HOME = None  # the test's project folder (projects.home): see home()


def home() -> str | None:
    """The project folder of the test's fake storages: their mailing stats, contacts ledger, proxies."""
    return HOME


@pytest.fixture(autouse=True)
def _project_home(tmp_path):
    global HOME
    HOME = str(tmp_path / "home")


@pytest.fixture(autouse=True)
def _isolated_id_dates(monkeypatch, tmp_path):
    """No test may read or write the real stats/telegram_id_dates.json (the weekly update's): the bundled table."""
    from modules import account_age

    monkeypatch.setattr(account_age, "UPDATED_PATH", str(tmp_path / "stats_id_dates" / "telegram_id_dates.json"))
    account_age._points.cache_clear()  # not another test's table


@pytest.fixture(autouse=True)
def _no_night_pause(monkeypatch):
    """No test run at night stops for it (functions/pmmailing.check_daytime): every hour is daytime."""
    from modules import outreach

    monkeypatch.setattr(outreach, "FIRST_HOUR", 0)
    monkeypatch.setattr(outreach, "LAST_HOUR", 24)


@pytest.fixture(autouse=True)
def _no_period_kept(monkeypatch):
    """No test sees another's 📈 Итоги period (bot/routers/results._PERIOD, kept in memory)."""
    from bot.routers import results

    monkeypatch.setattr(results, "_PERIOD", {})


@pytest.fixture(autouse=True)
def _no_list_kept(monkeypatch):
    """No test sees another's list on screen (bot/services/lists.py, kept in memory)."""
    from bot.services import lists

    monkeypatch.setattr(lists, "_kept", {})


def pytest_configure(config):
    config.addinivalue_line("markers", "unwarmed: the workers are not taken as warmed for PMs (_workers_warmed)")


@pytest.fixture(autouse=True)
def _workers_warmed(request, monkeypatch):
    """The tests' workers, fakes never warmed, may write PMs all the same (functions/base/telethon.daily_limited's
    warmed_only off): the gate itself is tested where marked `unwarmed`."""
    if request.node.get_closest_marker("unwarmed"):
        return
    from functions.base.telethon import TelethonFunction

    limited = TelethonFunction.daily_limited
    monkeypatch.setattr(TelethonFunction, "daily_limited",
                        lambda self, *args, warmed_only=False, **kwargs: limited(self, *args, **kwargs))


@pytest.fixture(autouse=True)
def _no_scraper_pauses(monkeypatch):
    """No test waits out the scraper's politeness pauses, nor a whole second for a stop to be noticed."""
    from scraper import scrape

    monkeypatch.setattr(scrape, "CHANNEL_PAUSE", 0)
    monkeypatch.setattr(scrape, "REACTOR_CALL_DELAY", 0)
    monkeypatch.setattr(scrape, "STOP_POLL", 0.01)


@pytest.fixture(autouse=True)
def _no_proxy_geo_lookups(monkeypatch):
    """No test may ask the geo service through a proxy (modules/proxy_geo.lookup): no country known, at once."""
    from modules import proxy_geo

    async def lookup(proxy):
        return None

    monkeypatch.setattr(proxy_geo, "lookup", lookup)
    monkeypatch.setattr(proxy_geo, "_failed", {})  # not another test's failed checks


@pytest.fixture(autouse=True)
def _isolated_restricted_workers(monkeypatch, tmp_path):
    """No test may read or write the real stats/restricted.json, spambot_status.json, released.json or dead.json."""
    from modules import restricted_workers

    monkeypatch.setattr(restricted_workers, "RESTRICTED_PATH", str(tmp_path / "restricted.json"))
    monkeypatch.setattr(restricted_workers, "STATUS_PATH", str(tmp_path / "spambot_status.json"))
    monkeypatch.setattr(restricted_workers, "RELEASED_PATH", str(tmp_path / "released.json"))
    monkeypatch.setattr(restricted_workers, "DEAD_PATH", str(tmp_path / "dead.json"))


@pytest.fixture(autouse=True)
def _isolated_flood_quarantine(monkeypatch, tmp_path):
    """No test may read or write the real stats/flood_quarantine.json."""
    from modules import flood_quarantine

    monkeypatch.setattr(flood_quarantine, "PATH", str(tmp_path / "flood_quarantine.json"))


@pytest.fixture(autouse=True)
def _isolated_ramp_restarts(monkeypatch, tmp_path):
    """No test may read or write the real stats/ramp_restart.json."""
    from modules import account_limits

    monkeypatch.setattr(account_limits, "RESTARTS_PATH", str(tmp_path / "ramp_restart.json"))


@pytest.fixture(autouse=True)
def _isolated_batches(monkeypatch, tmp_path):
    """No test may read or write the real stats/batches.json (🏷 Партии)."""
    from modules import batches

    monkeypatch.setattr(batches, "PATH", str(tmp_path / "batches.json"))


@pytest.fixture(autouse=True)
def _isolated_digest(monkeypatch, tmp_path):
    """No test may read or write the real stats/digest.json (the day the evening's summary went)."""
    from bot.services import digest

    monkeypatch.setattr(digest, "PATH", str(tmp_path / "digest.json"))


@pytest.fixture(autouse=True)
def _isolated_daily_limits(monkeypatch, tmp_path):
    """No test may read or write the real stats/*_limits.json: the PM, follow-up, contact and invite counters count
    with no cap too (a new account's ramp), so every run of one would write there."""
    from functions import add_contacts, followup, inviting, pmmailing

    for module in (pmmailing, followup, add_contacts, inviting):
        monkeypatch.setattr(module, "LIMITS_PATH", str(tmp_path / f"{module.__name__.rsplit('.', 1)[-1]}_limits.json"))


@pytest.fixture(autouse=True)
def _isolated_security_check(monkeypatch, tmp_path):
    """No test may read or write the real stats/security_check.json (the day the workers' 2FA was last checked)."""
    from bot.services import security_daily

    monkeypatch.setattr(security_daily, "DONE_PATH", str(tmp_path / "security_check.json"))


@pytest.fixture(autouse=True)
def _isolated_stop_list(monkeypatch, tmp_path):
    """No test may read or write the real stats/stop_list.json."""
    from modules import stop_list

    monkeypatch.setattr(stop_list, "PATH", str(tmp_path / "stop_list.json"))


@pytest.fixture(autouse=True)
def _isolated_replies_ledger(monkeypatch, tmp_path):
    """No test may write the real stats/auto_replies.json (who answered a mailing): a worker's move rewrites it."""
    from bot.services import autoreply

    monkeypatch.setattr(autoreply, "REPLIED_PATH", str(tmp_path / "auto_replies.json"))
    monkeypatch.setattr(autoreply, "_due", {})  # not another test's timers nor live dialogs (heat)
    monkeypatch.setattr(autoreply, "_hot", {})


@pytest.fixture(autouse=True)
def _isolated_personal_accounts(monkeypatch, tmp_path):
    """No test may load the real personal_sessions/ (the user's own accounts)."""
    from modules import scraper_creds

    monkeypatch.setattr(scraper_creds, "PERSONAL_DIR", str(tmp_path / "personal_sessions"))


@pytest.fixture(autouse=True)
def _isolated_broadcast_temp(monkeypatch, tmp_path):
    """No test may create the real tmp/broadcast/ (as root it would be left root-owned)."""
    from bot.services import capture

    monkeypatch.setattr(capture, "BROADCAST_TMP_DIR", str(tmp_path / "broadcast"))


@pytest.fixture(autouse=True)
def _isolated_projects(monkeypatch, tmp_path):
    """No test may read or write the real stats/projects.json, projects/ (the projects' workers, stats,
    proxies) or the free workers in sessions/."""
    from modules import projects

    monkeypatch.setattr(projects, "PATH", str(tmp_path / "projects.json"))
    monkeypatch.setattr(projects, "PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setattr(projects, "FREE_DIR", str(tmp_path / "free_sessions"))


@pytest.fixture(autouse=True)
def _isolated_bot_scrape(monkeypatch, tmp_path):
    """No test may write the real stats/bot_scrape.json; the router's scrape state starts clean."""
    from bot.routers.scraping import common
    from modules import scraped_files

    monkeypatch.setattr(scraped_files, "SCRAPE_MARKER", str(tmp_path / "bot_scrape.json"))
    monkeypatch.setattr(common, "shutting_down", False)


REAL_DO_ANALYSIS = None


@pytest.fixture(autouse=True)
def _analysis_in_process(monkeypatch):
    """The bot runs an analysis tool in a child process, which wouldn't see a test's patches
    of scraper.analysis: the flow tests run it here. The child process itself is tested
    with REAL_DO_ANALYSIS."""
    global REAL_DO_ANALYSIS
    from bot.services import scraping
    from modules import analysis_tools

    REAL_DO_ANALYSIS = REAL_DO_ANALYSIS or scraping.do_analysis

    async def in_process(tool, path, data):
        return analysis_tools.run(tool, path, data)

    monkeypatch.setattr(scraping, "do_analysis", in_process)


REAL_CHECK_WORKERS = None


@pytest.fixture(autouse=True)
def _no_spambot_preflight(monkeypatch):
    """Stub workers can't talk to @SpamBot: runs only apply the saved exclusions.
    Tests of the preflight itself restore REAL_CHECK_WORKERS."""
    global REAL_CHECK_WORKERS
    from functions.base.base import BaseFunction

    REAL_CHECK_WORKERS = REAL_CHECK_WORKERS or BaseFunction.check_workers

    async def apply_saved(self, report):
        if dropped := self.drop_restricted():
            await report(f"Пропущено бессрочно ограниченных и замороженных воркеров: {dropped}")

    monkeypatch.setattr(BaseFunction, "check_workers", apply_saved)


REAL_WORKER_GONE = None


@pytest.fixture(autouse=True)
def _no_spambot_mid_run(monkeypatch):
    """Stub workers can't talk to @SpamBot: a worker stopped mid-run is never 'gone'.
    Tests of it restore REAL_WORKER_GONE."""
    global REAL_WORKER_GONE
    from functions.base.base import BaseFunction

    REAL_WORKER_GONE = REAL_WORKER_GONE or BaseFunction.worker_gone

    async def never(self, session, report):
        return False

    monkeypatch.setattr(BaseFunction, "worker_gone", never)


@pytest.fixture(autouse=True)
def _isolated_profile_done(monkeypatch, tmp_path):
    """No test may read or write the real stats/profile_done.json."""
    from modules import profile_done

    monkeypatch.setattr(profile_done, "PATH", str(tmp_path / "profile_done.json"))


@pytest.fixture(autouse=True)
def _isolated_warmup(monkeypatch, tmp_path):
    """No test may read or write the real stats/warmup.json, nor read the real content (assets/content/)."""
    from modules import content, warmup

    monkeypatch.setattr(warmup, "STATE_PATH", str(tmp_path / "warmup.json"))
    monkeypatch.setattr(content, "DIR", str(tmp_path / "content"))


REAL_BOT_LOOKUP = None


@pytest.fixture(autouse=True)
def _no_chat_lookup(monkeypatch):
    """Stub accounts can't resolve chats: the flows go on with the input as typed, as when a
    lookup can't be made. Tests of the lookup restore REAL_BOT_LOOKUP."""
    global REAL_BOT_LOOKUP
    from bot.routers.scraping import common

    REAL_BOT_LOOKUP = REAL_BOT_LOOKUP or common.lookup

    async def no_lookup(message, pool, personal, path, chats):
        return None

    monkeypatch.setattr(common, "lookup", no_lookup)


class Workspaces:
    """bot/services/workspaces.Workspaces holding one workspace — of `pool` and these slots —, whichever
    project is opened in it (the bot's routers take the project's from it)."""

    def __init__(self, pool=None, scrapes=None, manager=None, analyses=None):
        import types

        from bot.services.delegation import WorkerPool
        from bot.services.jobs import JobManager
        from bot.services.workspaces import Workspace

        pool = pool or WorkerPool(types.SimpleNamespace(sessions=[], jsessions_paths={}, home=home(),
                                                        directory=f"{home()}/sessions",
                                                        get_session_path=lambda client: None))
        self.workspace = Workspace(1, pool, {}, manager or JobManager(), scrapes or JobManager(),
                                   analyses or JobManager())
        self.current, self.removed = {}, []

    def open(self, chat_id, project):
        self.workspace.project_id = self.current[chat_id] = project.id
        return self.workspace

    def get(self, project_id):
        return self.workspace if project_id == self.workspace.project_id else None

    def remove(self, project_id):
        self.removed.append(project_id)

    def all(self):
        return [self.workspace]

    def of_chat(self, chat_id):
        return self.workspace if chat_id in self.current else None

    def slot(self, key):
        return next((slot for slot in self.workspace.slots if slot.key == key), None)


@pytest.fixture(autouse=True)
def _isolated_backup(monkeypatch, tmp_path):
    """No test may read or write the real stats/backup.json (the day the backup went), nor zip the real data."""
    from bot.services import backup

    monkeypatch.setattr(backup, "PATH", str(tmp_path / "backup.json"))
