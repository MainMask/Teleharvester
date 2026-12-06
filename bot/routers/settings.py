import asyncio
import html
from collections.abc import Callable
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB, MenuAction, MenuCB
from bot.keyboards.common import choice_kb
from bot.keyboards.menu import screen_kb
from bot.routers._common import STALE_STEP, ask_again, back_answer, left_flow, message_of, stale_tap, start_form
from bot.services import screens
from bot.services.screens import head
from bot.states import SetSetting
from modules import selfcheck
from modules.registry import CAPS, DIAGNOSTICS, FILTERS, PAUSES, SCREENS, SETTINGS, screen_of, title
from modules.settings import Settings, daily_text, parse_daily, parse_seconds, seconds_text

router = Router()

# ⚙️ Настройки' screens (🕰 Паузы, 📏 Лимиты в день, 🔕 Кому не писать): the values the bot writes back to
# config.toml; the auto-reply is each project's own (📮 Входящие → 📬 Автоответ, bot/routers/autoreply.py). The chat
# campaign's trigger and messages per worker are asked (and saved) by 🔔 В чат по сигналу itself
# (bot/routers/chat_broadcasts.py).


@dataclass(frozen=True)
class _Setting:
    shown: Callable  # the value as the screen shows it (HTML)
    current: Callable  # the value now, from the settings
    ask: str  # what to send (HTML)
    parse: Callable[[str], object]  # None: asked again
    retry: str
    save: Callable  # (settings, the parsed value) -> None
    unlimited: bool = False  # [0] means no limit: a button says so
    applies: str = "Действует сразу."  # when the new value applies, said once it is saved
    how: str = ""  # how the value works (HTML): folded under `ask`, with what the button sets


# the per-account daily caps, [limits] in config.toml: a number or a range (modules/settings.DAILY_CAPS)
DAILY_CAPS = {MenuAction.CAP_PM: "per_account_daily", MenuAction.CAP_INVITE: "invite_per_account_daily",
              MenuAction.CAP_CONTACTS: "contacts_per_account_daily",
              MenuAction.CAP_COMMENTS: "comments_per_account_daily",
              MenuAction.CAP_FOLLOWUP: "followup_per_account_daily"}


UNLIMITED = "♾ Без лимита"
# a run reads its cap as it starts; 🆕 Комменты к новым постам, which runs until ⏹, at each round
CAP_APPLIES = "Действует для задач, запущенных после этого."
WATCH_APPLIES = f" «{title('watch')}» — уже со следующей проверки."
# the PM cap's prompt: cold PMs are what Telegram bans an account for
PM_CAP_TIP = "💡 Больше <b>30</b> лучше не ставить: чем больше ЛС с воркера в сутки, тем выше риск бана."
CAP_ASK = ("Пришлите число на воркера в сутки: <code>20-30</code> или <code>25</code>. Или нажмите "
           f"«{UNLIMITED}»:")
# every cap's: the same number every day, on every account, looks automated
CAP_HOW = "Диапазон — у каждого воркера каждый день своё число в нём: меньше похоже на бота."


def _count(raw: str) -> int | None:
    return int(raw) if raw.strip().isdecimal() else None


RUNNING_APPLIES = "Действует сразу, и в идущих задачах."


def _pause(key: str, example: str, one: int, applies: str = _Setting.applies) -> _Setting:
    """A [limits] pause in seconds (Settings.set_limit): `example` a range, `one` a number of it."""
    return _Setting(
        seconds_text, lambda settings: getattr(settings, key),
        f"Пришлите новую паузу в секундах: <code>{example}</code> (случайная в диапазоне) или <code>{one}</code>:",
        parse_seconds, f"Нужно число или диапазон, например {example} или {one}. Пришлите ещё раз:",
        lambda settings, value: settings.set_limit(key, value), applies=applies)


def _days_text(days: int) -> str:
    return "⭕ выкл" if days == 0 else f"{days} дн."


VALUES = {
    MenuAction.DELAY: _Setting(
        seconds_text, lambda settings: settings.delay,
        "Пришлите новую паузу в секундах: <code>5-10</code> (случайная в диапазоне) или <code>7</code>:",
        parse_seconds, "Нужно число или диапазон, например 5-10 или 7. Пришлите ещё раз:",
        lambda settings, value: settings.set_delay(value)),
    MenuAction.WORKER_GAP: _pause("worker_gap", "60-180", 120, RUNNING_APPLIES),
    MenuAction.PM_GAP: _pause("pm_gap", "600-1200", 900, RUNNING_APPLIES),
    MenuAction.PROFILE_PAUSE: _pause("profile_pause", "60-180", 120),
    **{action: _Setting(
        daily_text, lambda settings, key=key: getattr(settings, key),
        CAP_ASK,
        parse_daily, f"Нужно число или диапазон от 1, например 20-30 или 25, или «{UNLIMITED}». Пришлите ещё раз:",
        lambda settings, value, key=key: settings.set_daily_cap(key, value), unlimited=True,
        applies=CAP_APPLIES + (WATCH_APPLIES if key == "comments_per_account_daily" else ""),
        how=CAP_HOW + (f"\n\n{PM_CAP_TIP}" if key == "per_account_daily" else ""))
       for action, key in DAILY_CAPS.items()},
    MenuAction.CROSS_DAYS: _Setting(
        _days_text, lambda settings: settings.cross_project_days,
        "Пришлите число дней. <code>0</code> — выключить:",
        _count, "Нужно целое число дней, 0 — выключить. Пришлите ещё раз:",
        lambda settings, value: settings.set_limit("cross_project_days", value), applies=CAP_APPLIES,
        how="Столько дней рассылка и дожим проекта не пишут человеку, которому писал другой проект."),
    MenuAction.INACTIVE_DAYS: _Setting(
        _days_text, lambda settings: settings.inactive_days,
        "Пришлите число дней. <code>0</code> — выключить:",
        _count, "Нужно целое число дней, 0 — выключить. Пришлите ещё раз:",
        lambda settings, value: settings.set_limit("inactive_days", value), applies=CAP_APPLIES,
        how="Рассылка не пишет тем, кто не был в сети дольше, — по базе, на момент её сбора (старая база отсеет "
            "больше)."),
}
VALUE_SCREENS = (PAUSES, CAPS, FILTERS)  # each value's button on one of them
_BUTTONS = {button.action: button for screen in VALUE_SCREENS for button in SCREENS[screen].buttons}


def _on_button(setting: _Setting, value) -> str:
    """The value as its button shows it: no limit as ♾, short enough to share a row."""
    return "♾" if setting.unlimited and value == [0] else setting.shown(value)


def _titles(settings: Settings) -> dict:
    """Each button with its value on it — ⏱ Общая пауза: 5–10 с, 📨 ЛС: ♾ —, as 🔥 Прогрев's are (screens.show's
    `titles`)."""
    return {action.value: f"{_BUTTONS[action.value].title}: {_on_button(setting, setting.current(settings))}"
            for action, setting in VALUES.items()}


def _header(screen: str) -> str:
    return f"{screens.title_line(screen)} — общие для всех проектов"


def _view(screen: str):
    """A value screen's view: its buttons with their values on them."""
    async def settings_screen(message: Message, state: FSMContext, edit: bool, settings: Settings, **_):
        await screens.show(message, screen, edit, _header(screen), titles=_titles(settings))
    return settings_screen


for _screen in VALUE_SCREENS:
    screens.view(_screen)(_view(_screen))


@router.callback_query(MenuCB.filter(F.action.in_(VALUES)))
async def setting_start(callback: CallbackQuery, callback_data: MenuCB, state: FSMContext, settings: Settings):
    setting, button = VALUES[callback_data.action], _BUTTONS[callback_data.action.value]
    # the button names its setting: under another setting's prompt (the same step) it is stale
    markup = choice_kb("set_unlim", [(UNLIMITED, callback_data.action.value)]) if setting.unlimited else None
    await start_form(callback, state, SetSetting.value,
                     f"{head(button.title)} — сейчас <b>{setting.shown(setting.current(settings))}</b>.\n\n"
                     f"{setting.ask}\n\n{screens.fold(html.escape(button.hint), setting.how)}", markup=markup,
                     data={"setting": callback_data.action.value})


@router.message(SetSetting.value)
async def setting_typed(message: Message, state: FSMContext, settings: Settings):
    await _apply(message, state, settings, message.text or "")


@router.callback_query(ChoiceCB.filter(F.scope == "set_unlim"))
async def setting_unlimited(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, settings: Settings):
    """♾ Без лимита under a cap's prompt: as a typed 0, only while the chat is still at its step for its cap."""
    if await left_flow(callback, state, SetSetting.value):
        return
    if (await state.get_data()).get("setting") != callback_data.value:  # an older cap's prompt: 0 is no delay
        await stale_tap(callback)
        return
    await callback.answer()
    await _apply(message_of(callback), state, settings, "0", edit=True)


async def _apply(message: Message, state: FSMContext, settings: Settings, raw: str, edit: bool = False):
    """The value saved, the settings screen with it: in the prompt's place (`edit`: ♾'s), else under the typed
    value — the prompt took the old screen's place, so none above shows the old value."""
    action = (await state.get_data()).get("setting")
    if action not in _BUTTONS or MenuAction(action) not in VALUES:
        await state.clear()
        await back_answer(message, STALE_STEP, SETTINGS)
        return
    setting = VALUES[MenuAction(action)]
    value = setting.parse(raw)
    if value is None:
        await ask_again(message, setting.retry)
        return

    try:
        setting.save(settings, value)
    except (OSError, ValueError) as err:  # ValueError: a config.toml broken by hand meanwhile
        await ask_again(message, f"⚠️ Настройка не сохранена (файл config.toml): {err}")
        return
    await state.clear()
    name = _BUTTONS[action].title.split(" ", 1)[1]
    titles, screen = _titles(settings), screen_of(action)  # back on the screen of the value set
    await screens.send(message, edit)(f"✅ {name}: {setting.shown(value)}. {setting.applies}\n\n"
                                      f"{screens.screen_text(screen, _header(screen), titles=titles)}",
                                      parse_mode="HTML", reply_markup=screen_kb(screen, titles=titles))


@screens.view(DIAGNOSTICS)  # 🩻 Диагностика: modules/selfcheck, read-only; its 🔄 checks again
async def diagnostics(message: Message, state: FSMContext, edit: bool, **_):
    checks = await asyncio.to_thread(selfcheck.run)  # getMe and systemctl: off the event loop
    lines = [screens.title_line(DIAGNOSTICS), selfcheck.summary(checks), "", *(html.escape(c.line()) for c in checks)]
    await screens.show(message, DIAGNOSTICS, edit, "\n".join(lines))
