"""Joining a chat (functions/joiner.py): the link forms, the join result, a captcha bot."""

import asyncio
import types
from types import SimpleNamespace as ns

import pytest

from fakes import Storage, Worker, collect


class TestJoinResult:
    def _join(self, link, mode, reply):
        from functions.joiner import JoinerFunc

        class _S:
            async def __call__(self, request):
                return reply(request)

        fn = JoinerFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        _, report = collect()
        return asyncio.run(fn.join(_S(), link, 0, mode, report))

    def test_an_invite_link_is_a_join(self):
        assert self._join("https://t.me/joinchat/abc", "1", lambda r: ns(chats=[ns(id=5)])) is True

    def test_invite_of_a_chat_already_joined_is_a_join(self):
        """USER_ALREADY_PARTICIPANT on an invite: the worker is in the chat — a join."""
        from telethon.errors import UserAlreadyParticipantError

        def reply(request):
            raise UserAlreadyParticipantError(request=request)

        assert self._join("https://t.me/+abc", "1", reply) is True

    def test_mode2_joins_the_linked_chat(self):
        from telethon.tl.functions.channels import GetFullChannelRequest, JoinChannelRequest

        linked, joined = ns(id=9), []

        def reply(request):
            if isinstance(request, GetFullChannelRequest):
                return ns(full_chat=ns(linked_chat_id=9), chats=[ns(id=1), linked])
            if isinstance(request, JoinChannelRequest):
                joined.append(request.channel)
            return ns(chats=[])

        assert self._join("@channel", "2", reply) is True and joined == [linked]

    def test_an_error_is_not_a_join(self):
        def reply(request):
            raise ValueError("нет такого чата")

        assert self._join("@chan", "1", reply) is False

    def test_webview_join_is_not_counted(self):
        # the join waits for a confirmation in the chat's bot web app: not joined
        from telethon.tl.types.messages import ChatInviteJoinResultWebView

        webview = ChatInviteJoinResultWebView(bot_id=1, query_id=2, users=[])
        assert self._join("@chan", "1", lambda r: webview) is False


class TestCaptchaHandler:
    def _run(self, buttons):
        from functions.joiner import JoinerFunc

        clicked = []

        async def click(data=None):
            clicked.append(data)

        async def get_buttons():
            return buttons

        msg = ns(mentioned=True, get_buttons=get_buttons, click=click)
        asyncio.run(JoinerFunc(Storage(), ns(delay=[0], worker_gap=[0])).on_message(msg))
        return clicked

    def test_url_or_reply_button_ignored(self):
        assert self._run([[ns(data=None)]]) == []  # MessageButton.data is None there
        assert self._run(None) == []

    def test_callback_button_clicked_with_raw_bytes(self):
        data = b"\xff\x01captcha"  # not UTF-8
        assert self._run([[ns(data=data)]]) == [data]

    def test_real_layer_button_data(self):
        from telethon.tl import types as tl
        from telethon.tl.custom.messagebutton import MessageButton

        # the installed layer: KeyboardButton(text, type=InlineButtonTypeCallback(data))
        button = tl.KeyboardButton("go", tl.InlineButtonTypeCallback(data=b"\x01x"))
        assert MessageButton(None, button, None, None, 1).data == b"\x01x"

    def test_returns_whether_clicked(self):
        from functions.joiner import JoinerFunc

        async def click(data=None):
            pass

        def msg(mentioned, buttons):
            async def get_buttons():
                return buttons
            return ns(mentioned=mentioned, get_buttons=get_buttons, click=click)

        fn = JoinerFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        assert asyncio.run(fn.on_message(msg(True, [[ns(data=b"x")]]))) is True
        assert asyncio.run(fn.on_message(msg(True, [[ns(data=None)]]))) is False
        assert asyncio.run(fn.on_message(msg(False, [[ns(data=b"x")]]))) is False


class TestJoinerBotCaptcha:
    class _S:
        """Worker session: joins fine; optionally posts a captcha right after the join."""

        def __init__(self, captcha):
            self.captcha, self.handlers, self.clicked = captcha, [], []

        def add_event_handler(self, cb, ev):
            self.handlers.append(cb)

        def remove_event_handler(self, cb, ev):
            self.handlers.remove(cb)

        async def __call__(self, request):
            if self.captcha:
                async def get_buttons():
                    return [[ns(data=b"ok")]]

                async def click(data=None):
                    self.clicked.append(data)

                msg = ns(mentioned=True, get_buttons=get_buttons, click=click)
                for handler in list(self.handlers):
                    asyncio.ensure_future(handler(msg))
            return ns(chats=[ns(id=5)])

    def _run(self, monkeypatch, session, captcha):
        from functions import joiner

        monkeypatch.setattr(joiner, "CAPTCHA_WAIT", 0.05)
        fn = joiner.JoinerFunc(Storage(), ns(delay=[0], worker_gap=[0]))
        fn.sessions = [session]
        msgs, report = collect()
        asyncio.run(fn.run("1", "@chat", report, captcha=captcha))
        return msgs

    @pytest.mark.parametrize("shown, said, clicked", [
        pytest.param(True, "капча пройдена", [b"ok"], id="captcha_clicked"),
        pytest.param(False, "капчи не было", [], id="no_captcha_times_out"),
    ])
    def test_the_captcha_wait(self, monkeypatch, shown, said, clicked):
        s = self._S(captcha=shown)
        msgs = self._run(monkeypatch, s, captcha=True)
        assert getattr(s, "clicked", []) == clicked
        assert any(said in m for m in msgs)
        assert "Итого: 1/1 воркеров" in msgs and "[воркер 1] вступил" in msgs
        assert s.handlers == []

    def test_disabled_registers_no_handler(self, monkeypatch):
        s = self._S(captcha=True)
        msgs = self._run(monkeypatch, s, captcha=False)
        assert s.clicked == []
        assert not any("captcha" in m for m in msgs)


@pytest.mark.parametrize("link, request_name, arg", [
    ("https://t.me/name/", "JoinChannelRequest", "@name"),
    ("t.me/name/123", "JoinChannelRequest", "@name"),
    ("https://t.me/name?x=1", "JoinChannelRequest", "@name"),
    ("@name", "JoinChannelRequest", "@name"),
    ("https://t.me/joinchat/AbC/", "ImportChatInviteRequest", "AbC"),
    ("https://t.me/+AbC", "ImportChatInviteRequest", "AbC"),
])
def test_joiner_link_forms(link, request_name, arg):
    from functions.joiner import JoinerFunc

    session = Worker(ns(id=1, first_name="w"))
    fn = JoinerFunc(Storage([session]), ns(delay=[0], worker_gap=[0]))
    msgs, report = collect()

    asyncio.run(fn.join(session, link, 0, "1", report))
    request = session.requests[0]
    assert type(request).__name__ == request_name
    assert (request.channel if request_name == "JoinChannelRequest" else request.hash) == arg


class _JoinSession:
    """A fake Telethon client: calling it records the request and succeeds."""

    def __init__(self):
        self.requests = []

    def __call__(self, request):
        async def _c():
            self.requests.append(request)
            return "ok"
        return _c()


def test_joiner_run_reports_and_delegates():
    from functions.joiner import JoinerFunc

    fn = JoinerFunc(Storage(), types.SimpleNamespace(delay=[0], worker_gap=[0]))
    fn.sessions = [_JoinSession()]

    messages = []

    async def report(text):
        messages.append(text)

    asyncio.run(fn.run("1", "@channel", report))

    assert fn.sessions[0].requests, "join request should have been sent on the worker"
    assert any("вступил" in m for m in messages)


def test_joiner_waits_between_accounts_not_after_the_last():
    from functions.joiner import JoinerFunc

    fn = JoinerFunc(Storage(), types.SimpleNamespace(delay=[0], worker_gap=[0]))
    fn.sessions = [_JoinSession(), _JoinSession(), _JoinSession()]
    delays = []

    async def delay():
        delays.append(1)

    async def report(text):
        pass

    fn.gap = delay
    asyncio.run(fn.run("1", "@channel", report))
    assert len(delays) == 2
