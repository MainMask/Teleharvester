"""End-of-job report: TelegramReporter.finish puts the totals and the menu into the job's own message — one, not a
second under it."""

import asyncio
import time
from types import SimpleNamespace as ns

from bot.services.progress import Progress
from bot.services.runner import TelegramReporter
from modules.registry import BOT_FUNCTIONS_BY_KEY

from fakes import Bot, no_sleep


def test_finish_puts_the_counts_and_the_menu_into_the_job_s_message():
    bot = Bot()
    markup = object()
    progress = Progress()
    reporter = TelegramReporter(
        bot, 1, header="Рассылка…", min_interval=0,
        job_label="Рассылка", workers=5, final_markup=markup, progress=progress,
    )

    async def scenario():
        await reporter.start()
        progress.ok, progress.failed = 2, 1  # as the function counted them
        await reporter("[A] отправлено: user1")
        await reporter.finish("Готово ✅")

    asyncio.run(scenario())

    assert len(bot.sent) == 1  # the status message only: no second one
    report_text, report_markup = bot.edits[-1], bot.edit_markups[-1]
    assert report_markup is markup
    assert report_text.startswith("Готово ✅") and "[A] отправлено: user1" in report_text
    assert "Задача: Рассылка" in report_text
    assert "Воркеров: 5" in report_text
    assert "Успешно: 2" in report_text
    assert "Ошибок: 1" in report_text
    assert "Время:" in report_text


def test_no_report_before_start():
    # finish() without start() (job never ran) must not send a report message
    bot = Bot()
    reporter = TelegramReporter(bot, 1, header="X", min_interval=0)

    asyncio.run(reporter.finish("⏹ Остановлено"))

    assert bot.sent == []


def test_report_omits_zero_counters():
    bot = Bot()
    reporter = TelegramReporter(bot, 1, header="Задача", min_interval=0, workers=2)

    async def scenario():
        await reporter.start()
        await reporter.finish("Готово ✅")

    asyncio.run(scenario())

    report_text = bot.edits[-1]
    assert "Успешно" not in report_text
    assert "Ошибок" not in report_text
    assert "Воркеров: 2" in report_text


def test_job_manager_run_emits_report():
    from bot.services.jobs import JobManager

    class _Pool:
        @property
        def workers(self):
            return ["w1", "w2"]

        async def run(self, instance, bot_function, factory, report, only=None):
            instance.sessions = self.workers  # as WorkerPool.delegate
            await factory(instance)

    async def scenario():
        m = JobManager()
        bot = Bot()

        async def job(f, r):
            await r("[A] sent. done")

        await m.run(bot, 1, _Pool(), ns(), BOT_FUNCTIONS_BY_KEY["status"], job, "Инвайт", "Готово ✅")
        await asyncio.sleep(0.05)
        return bot

    bot = asyncio.run(scenario())
    # the job is named as its button, not by its progress header
    assert f"Задача: {BOT_FUNCTIONS_BY_KEY['status'].title}" in bot.edits[-1]
    assert "Воркеров: 2" in bot.edits[-1]


def test_line_wording_does_not_count():
    # the counts are the function's own (progress_ok / progress_failed), not guessed from the
    # text: a total like "Готово. Добавлено…" or "3 ошибки подряд" adds nothing
    bot = Bot()
    reporter = TelegramReporter(bot, 1, header="Задача", min_interval=0, progress=Progress())

    async def scenario():
        await reporter.start()
        for line in ("Готово. Добавлено контактов: 4", "[A] 3 ошибки подряд, остановка.",
                     "[A] отправлено, всего: 3", "[!] FloodWait"):
            await reporter(line)
        await reporter.finish("Готово ✅")

    asyncio.run(scenario())

    report_text = bot.edits[-1]
    assert "Успешно" not in report_text and "Ошибок" not in report_text


def test_job_manager_reports_the_functions_counts():
    from bot.services.jobs import JobManager

    class _Pool:
        workers = ["w1"]

        async def run(self, instance, bot_function, factory, report, only=None):
            instance.sessions = self.workers
            await factory(instance)

    async def scenario():
        bot = Bot()

        async def job(func, reporter):
            func.progress.ok += 3  # what BaseFunction.progress_ok does
            func.progress.failed += 1

        await JobManager().run(bot, 1, _Pool(), ns(), BOT_FUNCTIONS_BY_KEY["status"], job, "Инвайт", "Готово ✅")
        await asyncio.sleep(0.05)
        return bot

    report_text = asyncio.run(scenario()).edits[-1]
    assert "Успешно: 3" in report_text and "Ошибок: 1" in report_text


def test_report_counts_the_workers_the_job_got():
    """A worker the scraper holds is left out of the job, and out of the summary's count."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    from bot.services.delegation import WorkerPool
    from bot.services.jobs import JobManager

    async def scenario():
        bot = Bot()
        a, b = (TelegramClient(StringSession(), 1, "x") for _ in range(2))
        paths = {id(a): "sessions/a.jsession", id(b): "sessions/b.jsession"}
        pool = WorkerPool(ns(sessions=[a, b], get_session_path=lambda c: paths[id(c)]))
        pool.scraping = ns(path="sessions/a.jsession", label="A")

        async def job(f, r):
            await r("[B] sent. done")

        await JobManager().run(bot, 1, pool, ns(), BOT_FUNCTIONS_BY_KEY["status"], job, "Инвайт", "Готово ✅")
        await asyncio.sleep(0.05)
        return bot

    bot = asyncio.run(scenario())
    assert "Воркеров: 1" in bot.edits[-1]


def test_a_huge_error_still_fits_the_report_in_one_message():
    bot = Bot()
    reporter = TelegramReporter(bot, 1, header="Задача", min_interval=0)

    async def scenario():
        await reporter.start()
        await reporter.finish("⚠️ Ошибка: " + "x" * 5000)

    asyncio.run(scenario())
    report_text = bot.edits[-1]
    # Telegram refuses a longer message: the report and its menu would be lost
    assert len(report_text) <= 4096 and "Время:" in report_text


def test_the_report_is_html_with_the_ids_copyable():
    """A function's lines are plain text (the terminal prints them too): escaped here, "🆔 123" in <code>."""
    bot = Bot()
    reporter = TelegramReporter(bot, 1, header="Инвайтинг <1>", min_interval=0)

    async def scenario():
        await reporter.start()
        await reporter("[A&B] приглашён 🆔 123456789, всего: 1")
        await reporter("[!] 🆔 -1001234567890: <ошибка>")
        await reporter.finish("Готово ✅")

    asyncio.run(scenario())
    text = bot.edits[-1]
    assert "[A&amp;B] приглашён 🆔 <code>123456789</code>, всего: 1" in text
    assert "[!] 🆔 <code>-1001234567890</code>: &lt;ошибка&gt;" in text
    assert "Задача: Инвайтинг &lt;1&gt;" in text


class TestReporterLength:
    def test_text_capped_at_4096(self):
        from bot.services.runner import TelegramReporter

        sent = []

        class _Bot:
            async def edit_message_text(self, text, **k):
                sent.append(text)

        reporter = TelegramReporter(_Bot(), 1, header="H")
        reporter.message_id = 1
        reporter.lines = ["x" * 500] * 25
        asyncio.run(reporter.finish("Готово"))

        assert sent and len(sent[-1]) <= 4096
        assert sent[-1].startswith("Готово")

    def test_a_status_message_sent_anew_is_edited_from_then_on(self):
        """SafeEdit sends the text as a new message once the status message is gone: the next edits go
        to that one, not to the gone one (each would be one more new message)."""
        import datetime

        from aiogram.types import Chat, Message

        from bot.services.runner import TelegramReporter

        edited = []

        class _Bot:
            async def edit_message_text(self, text, message_id, **k):
                edited.append(message_id)
                if message_id == 1:  # gone: SafeEdit's new message instead
                    return Message(message_id=7, date=datetime.datetime.now(), chat=Chat(id=1, type="private"))
                return True

        reporter = TelegramReporter(_Bot(), 1, header="H", min_interval=0)
        reporter.message_id = 1
        asyncio.run(reporter("a"))
        asyncio.run(reporter("b"))
        assert edited == [1, 7] and reporter.message_id == 7


class TestReporterTrailingFlush:
    def test_burst_tail_is_shown(self):
        from bot.services.runner import TelegramReporter

        sent = []

        class _Bot:
            async def edit_message_text(self, text, **k):
                sent.append(text)

        async def scenario():
            r = TelegramReporter(_Bot(), 1, header="H", min_interval=0.05)
            r.message_id = 1
            await r("first")
            await r("second")  # inside min_interval
            await asyncio.sleep(0.1)

        asyncio.run(scenario())
        assert "second" in sent[-1]


class TestReporterLimits:
    def _reporter(self, sent, fail_with=None):
        from bot.services.runner import TelegramReporter

        class _Bot:
            async def edit_message_text(self, text, **k):
                if fail_with is not None:
                    raise fail_with
                sent.append(text)

        r = TelegramReporter(_Bot(), 1, header="H")
        r.message_id = 1
        return r

    def test_utf16_and_huge_header_fit(self):
        sent = []
        r = self._reporter(sent)
        r.lines = ["😀" * 300] * 25  # 600 UTF-16 units per line
        asyncio.run(r.finish("⚠️ Ошибка: " + "x" * 5000))

        text = sent[-1]
        assert len(text.encode("utf-16-le")) // 2 <= 4096
        assert text.startswith("⚠️ Ошибка: xxx")

    def test_retry_after_pauses_progress_edits(self):
        from aiogram.exceptions import TelegramRetryAfter

        sent = []
        err = TelegramRetryAfter(method=None, message="flood", retry_after=30)
        r = self._reporter(sent, fail_with=err)

        async def scenario():
            await r("one")  # hits flood control
            return r._last

        import time
        last = asyncio.run(scenario())
        assert last > time.monotonic() + 20  # next progress edit only after the wait


class TestReporterFloodRetries:
    def test_final_survives_two_retry_afters(self, monkeypatch):
        from aiogram.exceptions import TelegramRetryAfter

        from bot.services import runner as runner_mod
        from bot.services.runner import TelegramReporter

        monkeypatch.setattr(runner_mod.asyncio, "sleep", no_sleep)
        failures = [TelegramRetryAfter(method=None, message="flood", retry_after=1)] * 2
        sent = []

        class _Bot:
            async def edit_message_text(self, text, **k):
                if failures:
                    raise failures.pop()
                sent.append(text)

        r = TelegramReporter(_Bot(), 1, header="H")
        r.message_id = 1
        asyncio.run(r.finish("Готово ✅"))
        assert sent and sent[-1].startswith("Готово ✅")

    def test_progress_retry_after_schedules_flush(self):
        from aiogram.exceptions import TelegramRetryAfter

        from bot.services.runner import TelegramReporter

        failures = [TelegramRetryAfter(method=None, message="flood", retry_after=0)]
        sent = []

        class _Bot:
            async def edit_message_text(self, text, **k):
                if failures:
                    raise failures.pop()
                sent.append(text)

        async def scenario():
            r = TelegramReporter(_Bot(), 1, header="H", min_interval=0.01)
            r.message_id = 1
            await r("tail line")  # hits flood control, held back
            await asyncio.sleep(0.1)

        asyncio.run(scenario())
        assert sent and "tail line" in sent[-1]


def test_a_job_s_time_is_shown_past_an_hour():
    from bot.services.runner import TelegramReporter

    reporter = TelegramReporter(None, 1, job_label="x")
    reporter._started = time.monotonic() - 3 * 3600
    assert "⏱ Время: 00:03:00:00" in reporter._build_report()
