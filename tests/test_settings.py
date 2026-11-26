"""Settings: secrets come from the environment (.env), behaviour from config.toml."""

import asyncio
import os

import pytest
import toml

from bot.callbacks import ChoiceCB, MenuAction, MenuCB
from bot.config import BotConfig
from modules.settings import Settings

from fakes import Callback, Message, State

BROADCAST = '[broadcast]\nmessages = ["hi"]\ndelay = [1, 2]\nmessages_count = 0\ntrigger = "go"\n'


@pytest.fixture
def cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_reads_api_keys_from_env(monkeypatch, cwd):
    (cwd / "config.toml").write_text(BROADCAST)
    monkeypatch.setenv("TG_API_ID", "42")
    monkeypatch.setenv("TG_API_HASH", "abc")
    settings = Settings()
    assert (settings.api_id, settings.api_hash) == (42, "abc")
    assert settings.delay == [1, 2]


@pytest.mark.parametrize("api_id, api_hash", [("", "abc"), ("42", ""), ("x42", "abc")])
def test_missing_or_bad_env_exits(monkeypatch, cwd, api_id, api_hash):
    (cwd / "config.toml").write_text(BROADCAST)
    monkeypatch.setenv("TG_API_ID", api_id)
    monkeypatch.setenv("TG_API_HASH", api_hash)
    with pytest.raises(SystemExit):
        Settings()


@pytest.mark.parametrize("config", [
    pytest.param('[sessions]\napi_id = 42\napi_hash = "abc"\n\n' + BROADCAST, id="legacy_sessions_section"),
    pytest.param(BROADCAST.replace("delay = [1, 2]", "delay = [1, 2, 3]"), id="bad_delay"),
])
def test_a_bad_config_exits(monkeypatch, cwd, config):
    (cwd / "config.toml").write_text(config)
    monkeypatch.setenv("TG_API_ID", "42")
    monkeypatch.setenv("TG_API_HASH", "abc")
    with pytest.raises(SystemExit):
        Settings()


def test_initial_setup_writes_keys_to_env_not_toml(monkeypatch, cwd):
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.delenv("TG_API_HASH", raising=False)
    monkeypatch.setattr(Settings, "setup_sessions", staticmethod(lambda: (42, "abc")))
    monkeypatch.setattr(Settings, "setup_broadcast", staticmethod(lambda: ([1, 2], "go")))
    Settings.initial_setup()
    env = (cwd / ".env").read_text()
    assert "TG_API_ID='42'" in env and "TG_API_HASH='abc'" in env
    assert "sessions" not in (cwd / "config.toml").read_text()


def test_setup_sessions_reasks_non_numeric_api_id(monkeypatch):
    answers = iter(["abc", "42", "hash"])
    monkeypatch.setattr("modules.settings.console.input", lambda *_: next(answers))
    assert Settings.setup_sessions() == (42, "hash")


@pytest.mark.parametrize("extra", [
    "[autoreply]\ninterval = 0\n",           # would poll every worker without a pause
    "[autoreply]\ninterval = 30\n",
    "[autoreply]\ninterval = [30, 1200]\n",  # its shortest too
    "[autoreply]\ninterval = []\n",
    "[limits]\nprofile_pause = []\n",        # IndexError mid-job
    "[limits]\nworker_gap = [-1, 5]\n",
    "[limits]\npm_gap = []\n",
    '[autoreply]\nenabled = "false"\n',     # a non-empty string: auto-reply silently on
    "[autoreply]\ntext = 123\n",
    '[limits]\nper_account_daily = "30"\n',  # TypeError mid-job
    "[limits]\nper_account_daily = [0, 30]\n",  # some days no limit at all
    "[limits]\nper_account_daily = [30, 20]\n",
    "[limits]\nper_account_daily = []\n",
    "[limits]\nfollowup_per_account_daily = [0, 5]\n",
    "[limits]\ncomments_per_account_daily = [5, 3]\n",
    "[limits]\ninvite_per_account_daily = -1\n",
    "[limits]\ninactive_days = -1\n",
])
def test_bad_pause_or_interval_exits(monkeypatch, cwd, extra):
    (cwd / "config.toml").write_text(BROADCAST + extra)
    monkeypatch.setenv("TG_API_ID", "42")
    monkeypatch.setenv("TG_API_HASH", "abc")
    with pytest.raises(SystemExit):
        Settings()


@pytest.mark.parametrize("old, new", [
    ("messages_count = 0", "messages_count = -1"),
    ("messages_count = 0", 'messages_count = "5"'),
    ('trigger = "go"', "trigger = 1"),
])
def test_bad_messages_count_or_trigger_exits(monkeypatch, cwd, old, new):
    (cwd / "config.toml").write_text(BROADCAST.replace(old, new))
    monkeypatch.setenv("TG_API_ID", "42")
    monkeypatch.setenv("TG_API_HASH", "abc")
    with pytest.raises(SystemExit):
        Settings()


def test_the_interval_is_a_range_10_to_20_minutes_by_default(monkeypatch, cwd):
    (cwd / "config.toml").write_text(BROADCAST + "[autoreply]\ninterval = [300, 900]\n")
    monkeypatch.setenv("TG_API_ID", "42")
    monkeypatch.setenv("TG_API_HASH", "abc")
    assert Settings().autoreply_interval == [300, 900]
    (cwd / "config.toml").write_text(BROADCAST)
    assert Settings().autoreply_interval == [600, 1200]


def test_valid_pauses_and_interval_pass(monkeypatch, cwd):
    (cwd / "config.toml").write_text(
        BROADCAST + "[limits]\nworker_gap = [60, 30]\nprofile_pause = [0]\n[autoreply]\ninterval = 60\n"
    )
    monkeypatch.setenv("TG_API_ID", "42")
    monkeypatch.setenv("TG_API_HASH", "abc")
    settings = Settings()
    assert settings.profile_pause == [0] and settings.autoreply_interval == [60]  # an older config's number
    assert settings.pm_gap == [600, 1200]  # not in the config: 10–20 min


@pytest.mark.parametrize("key, written, daily", [
    ("per_account_daily", "30", [30]), ("per_account_daily", "[20, 30]", [20, 30]), ("per_account_daily", "0", [0]),
    ("per_account_daily", "[25]", [25]), ("invite_per_account_daily", "[10, 15]", [10, 15]),
    ("contacts_per_account_daily", "20", [20]), ("comments_per_account_daily", "[3, 5]", [3, 5]),
    ("followup_per_account_daily", "0", [0]),
])
def test_a_daily_cap_is_a_number_or_a_range(monkeypatch, cwd, key, written, daily):
    (cwd / "config.toml").write_text(BROADCAST + f"[limits]\n{key} = {written}\n")
    monkeypatch.setenv("TG_API_ID", "42")
    monkeypatch.setenv("TG_API_HASH", "abc")
    assert getattr(Settings(), key) == daily


class TestSetupBroadcast:
    def test_reasks_a_delay_of_more_than_two_parts(self, monkeypatch):
        from modules.settings import Settings

        # "1-2-3" would be written to config.toml and then rejected by Settings() on the next start
        answers = iter(["1-2-3", "2-5", "go"])
        monkeypatch.setattr("modules.settings.console.input", lambda *_: next(answers))
        assert Settings.setup_broadcast() == ([2, 5], "go")


def _settings(tmp_path, monkeypatch):
    from modules.settings import Settings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TG_API_ID", "1")
    monkeypatch.setenv("TG_API_HASH", "h")
    (tmp_path / "config.toml").write_text(toml.dumps({
        "broadcast": {"messages": ["hi"], "messages_count": 0, "trigger": "go", "delay": [5, 10]},
        "limits": {"per_account_daily": 99, "worker_gap": [1, 2]},
    }))
    return Settings()


def test_set_delay_keeps_every_other_setting(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    settings.set_delay([2, 4])

    config = toml.load(tmp_path / "config.toml")
    assert config["broadcast"]["delay"] == [2, 4] and settings.delay == [2, 4]
    assert config["limits"] == {"per_account_daily": 99, "worker_gap": [1, 2]}
    assert config["broadcast"]["messages"] == ["hi"]


def test_set_delay_keeps_the_files_mode(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    os.chmod(tmp_path / "config.toml", 0o600)
    settings.set_delay([2, 4])
    assert (tmp_path / "config.toml").stat().st_mode & 0o777 == 0o600


def test_every_config_write_backs_up_the_previous_file(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    os.chmod(tmp_path / "config.toml", 0o600)  # it holds the bot's admin whitelist
    before = (tmp_path / "config.toml").read_text()
    settings.set_delay([2, 4])

    backup = tmp_path / "config.toml.bak"
    assert backup.read_text() == before and backup.stat().st_mode & 0o777 == 0o600
    settings.set_trigger("start")
    assert toml.loads(backup.read_text())["broadcast"]["delay"] == [2, 4]  # the write before this one


def test_set_delay_keeps_the_files_comments(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text(
        "[bot]\n"
        "# admins = Telegram user IDs allowed to control the bot\n"
        "admins = [1]\n\n"
        "[broadcast]\n"
        "messages = []\n"
        "delay = [5, 10]  # seconds\n"
        "messages_count = 0   # 0 = unlimited\n"
        'trigger = ""\n\n'
        "[limits]\n"
        "delay = [7, 7]\n"  # another section's key of the same name stays
    )
    settings.set_delay([2, 4])

    text = (tmp_path / "config.toml").read_text()
    assert "delay = [2, 4]  # seconds\n" in text
    assert "# admins = Telegram user IDs" in text and "# 0 = unlimited" in text
    assert toml.loads(text)["limits"]["delay"] == [7, 7]
    assert not (tmp_path / "config.toml.tmp").exists()


def test_set_limit_writes_limits_and_keeps_others(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    settings.set_limit("profile_pause", [90, 240])

    config = toml.load(tmp_path / "config.toml")
    assert config["limits"]["profile_pause"] == [90, 240] and settings.profile_pause == [90, 240]
    assert config["limits"]["per_account_daily"] == 99  # other limits untouched
    assert config["broadcast"]["delay"] == [5, 10]      # other sections untouched


def test_set_limit_rewrites_only_its_line(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text(
        "[broadcast]\n"
        "delay = [5, 10]  # seconds\n"
        "messages = []\n"
        "messages_count = 0\n"
        'trigger = ""\n\n'
        "[limits]\n"
        "profile_pause = [60, 180]  # keep me\n"
    )
    settings.set_limit("profile_pause", [90, 240])

    text = (tmp_path / "config.toml").read_text()
    assert "profile_pause = [90, 240]  # keep me\n" in text
    assert "delay = [5, 10]  # seconds\n" in text  # the [broadcast] delay line is left alone
    assert not (tmp_path / "config.toml.tmp").exists()


def test_set_trigger_and_messages_count_rewrite_their_lines(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text(
        "[broadcast]\n"
        "messages = []\n"
        "delay = [5, 10]\n"
        "messages_count = 0   # 0 = unlimited\n"
        'trigger = ""\n'
    )
    settings.set_trigger('старт "go"')
    settings.set_messages_count(3)

    text = (tmp_path / "config.toml").read_text()
    assert "messages_count = 3   # 0 = unlimited\n" in text
    assert toml.loads(text)["broadcast"]["trigger"] == 'старт "go"'
    assert (settings.trigger, settings.messages_count) == ('старт "go"', 3)


def test_bot_delay_reports_a_broken_config(tmp_path, monkeypatch):
    from bot.routers import settings as screen

    settings = _settings(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text("[broadcast\ndelay = [5, 10]\n")  # broken by hand meanwhile
    msg = Message(text="2-4")
    asyncio.run(screen.setting_typed(msg, State({"setting": "delay"}), settings))
    assert "Настройка не сохранена (файл config.toml)" in msg.shown[0][0] and settings.delay == [5, 10]


def test_bot_delay_button(tmp_path, monkeypatch):
    from bot.routers import settings as screen

    settings = _settings(tmp_path, monkeypatch)
    state, callback = State(), Callback()
    asyncio.run(screen.setting_start(callback, MenuCB(action=MenuAction.DELAY), state, settings))
    assert "5–10 с" in callback.message.shown[0][0]

    for bad in ("abc", "1-2-3", "", "-5"):
        msg = Message(text=bad)
        asyncio.run(screen.setting_typed(msg, state, settings))
        assert "Пришлите ещё раз" in msg.shown[0][0]
    assert settings.delay == [5, 10]

    msg = Message(text="7")
    asyncio.run(screen.setting_typed(msg, state, settings))
    assert settings.delay == [7] and toml.load(tmp_path / "config.toml")["broadcast"]["delay"] == [7]


def test_bot_profile_pause_rejects_bad_input_and_saves_a_range(tmp_path, monkeypatch):
    from bot.routers import settings as screen

    settings = _settings(tmp_path, monkeypatch)
    state = State({"setting": "ppause"})
    for bad in ("abc", "1-2-3", "", "-5"):
        msg = Message(text=bad)
        asyncio.run(screen.setting_typed(msg, state, settings))
        assert "Пришлите ещё раз" in msg.shown[0][0]

    msg = Message(text="90 - 240")
    asyncio.run(screen.setting_typed(msg, state, settings))
    assert settings.profile_pause == [90, 240]
    assert toml.load(tmp_path / "config.toml")["limits"]["profile_pause"] == [90, 240]


@pytest.mark.parametrize("action, bad, typed, section, key, saved", [
    (MenuAction.INACTIVE_DAYS, "-3", "30", "limits", "inactive_days", 30),
    (MenuAction.PM_GAP, "x", "900-1800", "limits", "pm_gap", [900, 1800]),
])
def test_a_setting_is_set_from_its_screen(tmp_path, monkeypatch, action, bad, typed, section, key, saved):
    from bot.routers import settings as screen

    settings = _settings(tmp_path, monkeypatch)
    callback, state = Callback(), State()
    asyncio.run(screen.setting_start(callback, MenuCB(action=action), state, settings))
    assert "сейчас" in callback.message.edits[0][0]  # in the screen's place

    retry = Message(bad)
    asyncio.run(screen.setting_typed(retry, state, settings))
    assert "Пришлите ещё раз" in retry.answers[0][0] and state.state is not None

    done = Message(typed)
    asyncio.run(screen.setting_typed(done, state, settings))
    config = toml.load(tmp_path / "config.toml")
    assert getattr(settings, key) == saved and config[section][key] == saved
    assert config["broadcast"]["delay"] == [5, 10] and config["limits"]["worker_gap"] == [1, 2]  # the rest kept
    text, markup = done.answers[0]
    assert text.startswith("✅ ") and state.state is None
    # the settings again, the new value on its button
    shown = f"{screen._BUTTONS[action.value].title}: {screen._on_button(screen.VALUES[action], saved)}"  # 0: ♾
    assert shown in [b.text for row in markup.inline_keyboard for b in row] and f"<b>{shown}</b>" in text


@pytest.mark.parametrize("action, key, typed, daily, written, shown", [
    (MenuAction.CAP_PM, "per_account_daily", "40", [40], 40, "40"),
    (MenuAction.CAP_PM, "per_account_daily", "30 - 20", [20, 30], [20, 30], "20–30"),  # in either order
    (MenuAction.CAP_INVITE, "invite_per_account_daily", "0", [0], 0, "без лимита"),
    (MenuAction.CAP_CONTACTS, "contacts_per_account_daily", "15", [15], 15, "15"),
    (MenuAction.CAP_COMMENTS, "comments_per_account_daily", "5-10", [5, 10], [5, 10], "5–10"),
    (MenuAction.CAP_FOLLOWUP, "followup_per_account_daily", "3-5", [3, 5], [3, 5], "3–5"),
])
def test_a_daily_cap_is_set_to_a_number_or_a_range_from_its_screen(tmp_path, monkeypatch, action, key, typed, daily,
                                                                   written, shown):
    from bot.routers import settings as screen

    settings = _settings(tmp_path, monkeypatch)
    before = getattr(settings, key)
    callback, state = Callback(), State()
    asyncio.run(screen.setting_start(callback, MenuCB(action=action), state, settings))
    prompt = callback.message.edits[0][0]
    assert "сейчас" in prompt and "20-30" in prompt and ("риск бана" in prompt) == (action == MenuAction.CAP_PM)

    for bad in ("-1", "0-30", "1-2-3", "x", ""):
        retry = Message(bad)
        asyncio.run(screen.setting_typed(retry, state, settings))
        assert "Пришлите ещё раз" in retry.answers[0][0] and getattr(settings, key) == before

    done = Message(typed)
    asyncio.run(screen.setting_typed(done, state, settings))
    config = toml.load(tmp_path / "config.toml")
    assert getattr(settings, key) == daily and config["limits"][key] == written
    assert config["broadcast"]["delay"] == [5, 10] and config["limits"]["worker_gap"] == [1, 2]  # the rest kept
    text, markup = done.answers[0]
    title = screen._BUTTONS[action.value].title
    assert text.startswith(f"✅ {title.split(' ', 1)[1]}: {shown}.") and state.state is None
    # the settings again, the new value on its button (♾ for no limit)
    assert f"{title}: {screen._on_button(screen.VALUES[action], daily)}" in [b.text for row in markup.inline_keyboard
                                                                            for b in row]


@pytest.mark.parametrize("action, applies", [
    (MenuAction.DELAY, "Действует сразу."),  # read before each pause
    (MenuAction.CAP_PM, "Действует для задач, запущенных после этого."),  # a run reads its cap as it starts
    (MenuAction.CAP_COMMENTS, "«🆕 Комменты к новым постам» — уже со следующей проверки."),  # read each round
])
def test_a_changed_setting_says_when_it_applies(tmp_path, monkeypatch, action, applies):
    from bot.routers import settings as screen

    settings = _settings(tmp_path, monkeypatch)
    state = State()
    asyncio.run(screen.setting_start(Callback(), MenuCB(action=action), state, settings))
    done = Message("7")
    asyncio.run(screen.setting_typed(done, state, settings))
    assert applies in done.answers[0][0]
    assert ("Действует сразу" in done.answers[0][0]) == (action == MenuAction.DELAY)


def test_a_cap_is_made_unlimited_by_its_button(tmp_path, monkeypatch):
    from bot.routers import settings as screen
    from bot.states import SetSetting

    settings = _settings(tmp_path, monkeypatch)
    callback, state = Callback(), State()
    asyncio.run(screen.setting_start(callback, MenuCB(action=MenuAction.CAP_PM), state, settings))
    labels = [b.text for row in callback.message.edits[0][1].inline_keyboard for b in row]
    assert labels == [screen.UNLIMITED, "✖️ Отмена"]

    unlimited = ChoiceCB.unpack(callback.message.edits[0][1].inline_keyboard[0][0].callback_data)
    tap = Callback()
    asyncio.run(screen.setting_unlimited(tap, unlimited, state, settings))
    assert settings.per_account_daily == [0] and state.state is None
    assert tap.message.edits[0][0].startswith("✅ ")  # in the prompt's place

    stale = Callback()  # the step left: the button does nothing
    state.state = None
    asyncio.run(screen.setting_unlimited(stale, unlimited, state, settings))
    assert settings.per_account_daily == [0] and not stale.message.answers
    assert SetSetting.value  # (the step it belongs to)


def test_a_cap_s_unlimited_button_under_another_setting_s_prompt_is_stale(tmp_path, monkeypatch):
    # 📨 ЛС's prompt left unanswered, ⏱ Общая пауза's asked: the older ♾ must not make the delay 0
    from bot.routers import settings as screen
    from bot.routers._common import STALE_BUTTON

    settings = _settings(tmp_path, monkeypatch)
    cap, delay, state = Callback(), Callback(), State()
    asyncio.run(screen.setting_start(cap, MenuCB(action=MenuAction.CAP_PM), state, settings))
    asyncio.run(screen.setting_start(delay, MenuCB(action=MenuAction.DELAY), state, settings))
    unlimited = ChoiceCB.unpack(cap.message.edits[0][1].inline_keyboard[0][0].callback_data)

    tap = Callback()
    asyncio.run(screen.setting_unlimited(tap, unlimited, state, settings))
    assert tap.alerts == [STALE_BUTTON] and not tap.message.answers and state.state is not None
    assert settings.delay == [5, 10] and toml.load(tmp_path / "config.toml")["broadcast"]["delay"] == [5, 10]


def test_the_chat_campaign_s_values_are_not_settings_buttons():
    """🔔 В чат по сигналу asks for its trigger and messages count itself, and saves them: no second place."""
    from bot.routers import settings as screen

    assert not screen._BUTTONS.keys() & {"trigger", "count"}


class TestBotConfig:
    def test_env_overrides(self, monkeypatch):
        monkeypatch.setenv("BOT_TOKEN", "123:abc")
        monkeypatch.setenv("BOT_ADMINS", "1, 2 3")
        cfg = BotConfig(path="does-not-exist.toml")
        assert cfg.token == "123:abc"
        assert cfg.admins == {1, 2, 3}

    def test_validate_empty_exits(self, monkeypatch):
        monkeypatch.delenv("BOT_TOKEN", raising=False)
        monkeypatch.delenv("BOT_ADMINS", raising=False)
        cfg = BotConfig(path="does-not-exist.toml")
        with pytest.raises(SystemExit):
            cfg.validate()

    def test_non_numeric_admin_exits_with_a_message(self, monkeypatch):
        monkeypatch.setenv("BOT_ADMINS", "1,abc")
        with pytest.raises(SystemExit, match="числовыми"):
            BotConfig(path="does-not-exist.toml")

    def test_token_in_toml_is_rejected(self, tmp_path):
        path = tmp_path / "config.toml"
        path.write_text('[bot]\ntoken = "123:abc"\nadmins = [1]\n')
        with pytest.raises(SystemExit, match="BOT_TOKEN"):
            BotConfig(path=str(path))
