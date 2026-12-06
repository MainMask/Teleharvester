"""modules/alert.py: the failed unit's journal tail, to every admin, plain text."""
import io
import json

from modules import alert


def test_the_alert_reaches_every_admin_with_the_journal_tail(monkeypatch):
    sent = []

    def urlopen(request, timeout):
        sent.append((request.full_url, json.loads(request.data)))
        return io.BytesIO(b'{"ok": true}')

    monkeypatch.setattr(alert.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(alert, "journal_tail", lambda unit: "Traceback: boom")
    assert alert.send("1:x", ["111", "222"], alert.message("teleharvester-bot.service")) is True
    assert [url for url, _ in sent] == ["https://api.telegram.org/bot1:x/sendMessage"] * 2
    assert [body["chat_id"] for _, body in sent] == [111, 222]
    text = sent[0][1]["text"]
    assert text.startswith("🔴 teleharvester-bot.service остановилась") and "Traceback: boom" in text
    assert "parse_mode" not in sent[0][1]  # journal lines are never markup


def test_an_unreachable_api_is_not_a_crash(monkeypatch):
    def urlopen(request, timeout):
        raise OSError("no network")

    monkeypatch.setattr(alert.urllib.request, "urlopen", urlopen)
    assert alert.send("1:x", ["111"], "x") is False
