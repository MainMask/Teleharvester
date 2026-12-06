"""Offline tests for broadcast message capture and temp-file lifecycle."""
import asyncio
import glob
import os
import tempfile
from types import SimpleNamespace
from types import SimpleNamespace as ns

import pytest

from bot.routers._common import build_content
from bot.services.capture import capture
from modules.rich_message import RichContent


def msg(**kw):
    """A fake aiogram message with every media slot empty unless overridden."""
    base = {
        "text": None, "caption": None, "caption_entities": None, "entities": None,
        "photo": None, "video": None, "animation": None, "voice": None,
        "video_note": None, "audio": None, "sticker": None, "document": None,
    }
    base.update(kw)
    return SimpleNamespace(**base)


class _Bot:
    def __init__(self, fail=False):
        self.fail = fail

    async def download(self, source, destination=None, timeout=30):
        if self.fail:
            raise RuntimeError("file is too big")  # mimics the Bot API ~20 MB cap
        with open(destination, "w") as fileobj:
            fileobj.write("x")


class TestCleanup:
    def test_cleanup_removes_temp_dir(self):
        directory = tempfile.mkdtemp(prefix="bcast_test_")
        path = os.path.join(directory, "f.bin")
        with open(path, "w") as fileobj:
            fileobj.write("x")

        content = RichContent(text="", temp_paths=[path], temp_dir=directory)
        content.cleanup()

        assert not os.path.exists(path)
        assert not os.path.exists(directory)  # the dir itself is gone, not just its files


class TestCapture:
    def test_text_only_creates_no_temp_dir(self):
        content = asyncio.run(capture(msg(text="hi"), _Bot(), None))
        assert content.text == "hi"
        assert content.media == []
        assert content.temp_dir is None  # lazy: nothing on disk for text-only sends

    def test_photo_downloaded(self):
        message = msg(caption="pic", photo=[SimpleNamespace()])
        content = asyncio.run(capture(message, _Bot(), None))
        assert content.text == "pic"
        assert len(content.media) == 1
        assert os.path.exists(content.media[0].path)
        content.cleanup()

    def test_failed_download_cleans_up(self):
        before = set(glob.glob(os.path.join(tempfile.gettempdir(), "bcast_*")))

        message = msg(caption="pic", photo=[SimpleNamespace()])
        with pytest.raises(RuntimeError):
            asyncio.run(capture(message, _Bot(fail=True), None))

        after = set(glob.glob(os.path.join(tempfile.gettempdir(), "bcast_*")))
        assert after == before  # no leftover temp dir on failure


class TestClearOrphanTemp:
    def test_removes_leftover_broadcast_dirs(self, monkeypatch, tmp_path):
        from bot.services.capture import BROADCAST_TMP_DIR, clear_orphan_temp

        monkeypatch.chdir(tmp_path)  # never the real tmp/broadcast of a running bot

        os.makedirs(BROADCAST_TMP_DIR, exist_ok=True)
        orphan = tempfile.mkdtemp(prefix="bcast_", dir=BROADCAST_TMP_DIR)  # a killed run's leftover
        with open(os.path.join(orphan, "f.bin"), "w") as fileobj:
            fileobj.write("x")

        clear_orphan_temp()

        assert not os.path.exists(orphan)
        assert not os.path.exists(BROADCAST_TMP_DIR)


class TestBuildContent:
    def _message(self, bot, **kw):
        replies = []
        message = msg(bot=bot, **kw)
        message.answer = lambda text, **_: replies.append(text) or _noop()
        message._replies = replies
        return message

    def test_rejects_empty_message(self):
        # e.g. a poll/contact/location: no text and no recognizable media.
        before = set(glob.glob(os.path.join(tempfile.gettempdir(), "bcast_*")))
        message = self._message(_Bot())

        result = asyncio.run(build_content(message, None))

        assert result is None
        assert any("нельзя разослать" in r for r in message._replies)
        assert set(glob.glob(os.path.join(tempfile.gettempdir(), "bcast_*"))) == before

    def test_reports_download_failure(self):
        message = self._message(_Bot(fail=True), caption="pic", photo=[SimpleNamespace()])

        result = asyncio.run(build_content(message, None))

        assert result is None
        assert any("Не удалось" in r for r in message._replies)

    def test_passes_through_valid_text(self):
        message = self._message(_Bot(), text="hi")

        result = asyncio.run(build_content(message, None))

        assert result is not None and result.text == "hi"
        assert message._replies == []


async def _noop():
    return None


class TestVideoSticker:
    def test_saved_as_webm(self):
        from bot.services.capture import _source_and_flags

        sticker = ns(is_video=True, is_animated=False)
        msg = ns(photo=None, video=None, animation=None, voice=None, video_note=None,
                 audio=None, sticker=sticker, document=None)
        assert _source_and_flags(msg)[1] == "sticker.webm"


class TestGifSentAsAnimation:
    def test_capture_marks_animation(self):
        from bot.services.capture import _source_and_flags

        msg = ns(photo=None, video=None, animation=ns(file_name=None), voice=None,
                 video_note=None, audio=None, sticker=None, document=None)
        found = _source_and_flags(msg)
        assert found[1] == "animation.mp4" and found[-1] is True

    def test_send_passes_animated_attribute(self):
        from telethon import types as tl

        from modules.rich_message import MediaItem, RichContent, _send_once

        calls = []

        class _S:
            async def send_file(self, peer, path, **kw):
                calls.append(kw)

        async def safe_call(make, session=None):
            return await make()

        content = RichContent(text="", media=[MediaItem(path="a.mp4", animated=True)])
        asyncio.run(_send_once(_S(), "peer", content, [], safe_call))
        assert isinstance(calls[0]["attributes"][0], tl.DocumentAttributeAnimated)


class TestCaptureTimeout:
    def test_download_gets_long_timeout(self, tmp_path):
        from bot.services.capture import _download

        seen = {}

        class _Bot:
            async def download(self, source, destination=None, timeout=30):
                seen["timeout"] = timeout

        asyncio.run(_download(_Bot(), str(tmp_path), 0, ("src", "a.mp4", False, False, False, False)))
        assert seen["timeout"] >= 300
