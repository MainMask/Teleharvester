"""🔥 Прогрев (its views and buttons): the project's warmup — its state and settings, ▶️, its reset, the steps
(🧩 Шаги). The warmup itself: functions/warmup.py; its data: modules/warmup.py; its daily run:
bot/services/warmup_daily.py. The accounts by category: 🤖 Аккаунты (accounts/base.py)."""
import datetime
import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.callbacks import FunctionCB, WarmupCB
from bot.keyboards.common import button
from bot.keyboards.menu import back_kb, nav_button, screen_kb
from bot.routers._common import (any_message_of, ask_again, busy_tap, confirm_late, ensure_workers, message_of,
                                 require_channel_post, require_text, resolve, stale_tap, start_form)
from bot.services import screens, warmup_daily
from bot.services.screens import head
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.workspaces import Workspace
from bot.states import SetWarmupNumber, SetWarmupPost
from modules import content, projects, warmup
from modules.registry import MANAGE, WARMUP, WARMUP_STEPS, title

router = Router()

NOTHING_DUE = ("Некого прогревать сегодня: все аккаунты прогреты, уже прогревались сегодня, ограничены или без "
               "прокси.")
MODES = {warmup.OFF: "⬜", warmup.ON: "✅", warmup.KEEP: "🛡"}
POST_BUTTON = "🔗 Пост"  # 📺 Канал's post, next to the step's button
# 📅 and 🧵: typed, any whole number from 1 — the button's title, what the prompt asks for
NUMBERS = {"days": ("📅 Дней", "сколько дней греть аккаунт"),
           "threads": ("🧵 Потоков", "сколько аккаунтов греть одновременно")}
RESET = "♻️ Сбросить прогрев"
DAILY = "🗓 Автозапуск"  # its on/off button, as its status line names it
# 🔥 Прогрев's own buttons, each with what it does (screens.screen_text's `own`)
OWN_BUTTONS = ((NUMBERS["days"][0], "сколько дней греть аккаунт, раз в день; прогрет — когда пройдены все"),
               (NUMBERS["threads"][0], "сколько аккаунтов греются одновременно — с одного прокси всегда по одному"),
               (DAILY, "прогрев сам раз в день в случайное время"),
               (RESET, "все аккаунты проекта начнут прогрев с первого дня"))


def _button(text: str, action: str, value: str, project: int) -> InlineKeyboardButton:
    return button(text, WarmupCB(action=action, value=value, project=project))


def _markup(rows: list) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


# --- 🔥 Прогрев ---

def _state_line(manager: JobManager, settings: dict, project: int) -> str:
    """Whether it runs now (the project's job slot), and when the daily run is."""
    if not manager.active:
        now = "⏸ Прогрев не идёт"
    elif manager.label == title("warmup"):
        now = "▶️ Идёт прогрев"
    else:
        now = f"⏳ Слот проекта занят: «{html.escape(manager.label)}»"
    today = datetime.datetime.now()
    if not settings["daily"]:
        daily = "⭕ выкл"
    elif settings["auto_day"] == today.date().isoformat():
        daily = "сегодня уже был"
    elif today.hour >= warmup_daily.LAST_HOUR:  # past its window: it waits for tomorrow
        daily = "завтра"
    else:
        daily = f"сегодня ~{warmup_daily.planned(project, today):%H:%M}"
    return f"{now} · 🗓 Автозапуск: {daily}"


def _warmup_view(pool: WorkerPool, manager: JobManager, project: int) -> tuple[str, InlineKeyboardMarkup]:
    settings = warmup.load_settings(pool.storage.home)
    header = "\n".join([
        screens.title_line(WARMUP, screens.project_name(project)),
        "",
        _state_line(manager, settings, project),
        html.escape(warmup.summary(pool.storage)) or "Аккаунтов нет.",  # escaped, as 🤖 Аккаунты has it
        f"{html.escape(warmup.region_title(pool.storage.home))} — меняется в «{MANAGE}»",
    ])
    # its settings under ▶️ Прогреть, before 🧩 Шаги › (screen_kb's `own`)
    own = [
        [_button(f"{name}: {settings[field]}", "number", field, project) for field, (name, _) in NUMBERS.items()],
        [_button(f"{DAILY}: {'✅ вкл' if settings['daily'] else '⭕ выкл'}", "set", "daily", project)],
        [_button(RESET, "reset", "", project)],
    ]
    return screens.screen_text(WARMUP, header, own=OWN_BUTTONS), screen_kb(WARMUP, project, own=own)


@screens.view(WARMUP)
async def warmup_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, manager: JobManager,
                        workspace: Workspace, **_):
    text, markup = _warmup_view(pool, manager, workspace.project_id)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(FunctionCB.filter(F.key == "warmup"))
async def warmup_run(callback: CallbackQuery, pool: WorkerPool, functions: dict, manager: JobManager):
    # not the one the scraper runs on: the warmup runs without it (WorkerPool.delegate)
    paths = [path for path in pool.storage.full_sessions if not pool.scraped(path)]
    if pool.count() and not warmup.due(pool.storage, paths):
        await callback.answer(NOTHING_DUE, show_alert=True)
        return
    if await busy_tap(callback, manager):
        return
    if not await ensure_workers(callback, pool):
        return
    instance, bot_function = resolve(functions, "warmup")
    await manager.run(callback.bot, any_message_of(callback).chat.id, pool, instance, bot_function,
                      lambda f, r: f.run(r), "Прогрев…")


@router.callback_query(WarmupCB.filter(F.action == "number"))
async def number_ask(callback: CallbackQuery, callback_data: WarmupCB, state: FSMContext, pool: WorkerPool):
    """📅 and 🧵: the number typed, its prompt in 🔥's place."""
    field = callback_data.value
    name, ask = NUMBERS[field]
    prompt = (f"{head(name)} — сейчас <b>{warmup.load_settings(pool.storage.home)[field]}</b>. "
              f"Пришлите, {ask} (целое число от 1).")
    if field == "threads":
        prompt += "\n\n" + screens.fold(
            "С одного прокси аккаунты всегда греются по одному, так что одновременно греется не больше, чем прокси у "
            f"аккаунтов проекта (сейчас <b>{warmup.proxy_count(pool.storage)}</b>): больше потоков не ускорит прогрев.")
    await start_form(callback, state, SetWarmupNumber.value, prompt, data={"field": field})


@router.message(SetWarmupNumber.value)
async def number_typed(message: Message, state: FSMContext, pool: WorkerPool, manager: JobManager,
                       workspace: Workspace):
    raw = await require_text(message)
    if raw is None:
        return
    if not raw.isdecimal() or int(raw) < 1:
        await ask_again(message, "Нужно целое число от 1. Пришлите ещё раз:")
        return
    field = (await state.get_data())["field"]
    settings = warmup.load_settings(pool.storage.home)
    settings[field] = int(raw)
    warmup.save_settings(pool.storage.home, settings)
    await state.clear()
    # 🔥 Прогрев again, with the new value: the one above still shows the old
    text, markup = _warmup_view(pool, manager, workspace.project_id)
    await message.answer(f"✅ {NUMBERS[field][0]}: {int(raw)}. Действует со следующего запуска прогрева.\n\n{text}",
                         parse_mode="HTML", reply_markup=markup)


@router.callback_query(WarmupCB.filter(F.action == "reset"))
async def reset_ask(callback: CallbackQuery, pool: WorkerPool, workspace: Workspace):
    state = warmup.load_state()
    if not any(warmup.key(pool.storage, path) in state for path in projects.account_files(pool.storage.directory)):
        await callback.answer("Сбрасывать нечего: аккаунты проекта ещё не прогревались.", show_alert=True)
        return
    await callback.answer()
    project = workspace.project_id
    await message_of(callback).edit_text(  # in 🔥's place: ✖️ brings it back
        f"{head(RESET)} всех аккаунтов проекта? Они начнут прогрев с первого дня (оформление — заново).",
        parse_mode="HTML",
        reply_markup=_markup([[_button("♻️ Да, сбросить", "resetok", "", project),
                               nav_button("✖️ Отмена", WARMUP, project)]]))


@router.callback_query(WarmupCB.filter(F.action == "resetok"))
async def reset_run(callback: CallbackQuery, pool: WorkerPool, manager: JobManager, workspace: Workspace):
    if await confirm_late(callback, RESET):
        return
    if await busy_tap(callback, manager):  # a running warmup would write its day over the reset
        return
    await callback.answer()
    paths = projects.account_files(pool.storage.directory)
    warmup.forget([warmup.key(pool.storage, path) for path in paths])
    await message_of(callback).edit_text(f"✅ Прогрев сброшен: аккаунтов {len(paths)} начнут с первого дня.",
                                         reply_markup=back_kb(WARMUP, workspace.project_id, fresh=False))


# --- 🧩 Шаги ---

def _random_label(field: str, value) -> str:
    if field == "avatars":
        return f"🎲 {value.replace('-', '–')} фото"
    if field == "channels_count":
        return f"🎲 {value.replace('-', '–')} в день"
    return f"🎲 {value}%"


def _steps_view(pool: WorkerPool, project: int) -> tuple[str, InlineKeyboardMarkup]:
    settings = warmup.load_settings(pool.storage.home)
    # the post seen (a step off without it); how the steps work, each one, where their lists are folded
    header = (f"{screens.title_line(WARMUP_STEPS, screens.project_name(project))}\n\n"
              f"Пост для 📺 Канала: {html.escape(settings['channel_post']) or 'не задан — шаг не включится'}.")
    reference = [
        "Нажатие переключает шаг: ⬜ выключен · ✅ включён · 🛡 только если поле пустое (заполненное не "
        "перезаписывается). 🎲 рядом — сколько или с каким шансом. Безопасность — в первый день, оформление — "
        "по частям на остальные дни прогрева (не вышедший шаг — снова на следующий); при прогреве в 1 день — всё "
        "сразу.",
        *("\n".join([f"<i>{group}</i>", *(f"<b>{name}</b> — {html.escape(hint)}" for _, name, hint in steps)])
          for group, steps in warmup.GROUPS),
        f"Списки и файлы — в {html.escape(content.path(settings['region'], ''))} (файлы музыки: "
        "«Исполнитель - Название.mp3»).",
    ]
    rows = []
    for step, step_title in warmup.STEPS.items():
        row = [_button(f"{MODES[settings['steps'][step]]} {step_title}", "set", step, project)]
        if field := warmup.RANDOM.get(step):
            row.append(_button(_random_label(field, settings[field]), "set", field, project))
        if step == "channel":
            row.append(_button(POST_BUTTON, "post", "", project))
        rows.append(row)
    return f"{header}\n\n{screens.fold(*reference)}", screen_kb(WARMUP_STEPS, project, own=rows)


@router.callback_query(WarmupCB.filter(F.action == "post"))
async def post_ask(callback: CallbackQuery, state: FSMContext, pool: WorkerPool):
    """📺's post: typed, its prompt in 🧩's place."""
    current = warmup.load_settings(pool.storage.home)["channel_post"]
    await start_form(callback, state, SetWarmupPost.link,
                     f"{head(warmup.STEPS['channel'])} — пост сейчас: {html.escape(current) or 'не задан'}. Пришлите "
                     "ссылку на пост канала (t.me/канал/123).\n\n"
                     + screens.fold("Канал каждого прогреваемого воркера оформится как канал этого поста, пост "
                                    "перешлётся туда, канал встанет в профиль."))


@router.message(SetWarmupPost.link)
async def post_typed(message: Message, state: FSMContext, pool: WorkerPool, workspace: Workspace):
    link = await require_channel_post(message)
    if link is None:
        return
    settings = warmup.load_settings(pool.storage.home)
    settings["channel_post"] = link
    warmup.save_settings(pool.storage.home, settings)
    await state.clear()
    text, markup = _steps_view(pool, workspace.project_id)  # 🧩 again, with the post: the one above has the old
    await message.answer(f"✅ Пост для канала: {html.escape(link)}. Включите шаг {warmup.STEPS['channel']}, если он "
                         f"выключен.\n\n{text}", parse_mode="HTML", reply_markup=markup)


@screens.view(WARMUP_STEPS)
async def steps_screen(message: Message, state: FSMContext, edit: bool, pool: WorkerPool, workspace: Workspace, **_):
    text, markup = _steps_view(pool, workspace.project_id)
    await screens.send(message, edit)(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(WarmupCB.filter(F.action == "set"))
async def setting_next(callback: CallbackQuery, callback_data: WarmupCB, pool: WorkerPool, manager: JobManager,
                       workspace: Workspace):
    field = callback_data.value
    if field not in warmup.STEPS and field not in warmup.CYCLES:  # an older message's (📅 Дней cycled once)
        await stale_tap(callback)
        return
    settings = warmup.load_settings(pool.storage.home)
    if field == "channel" and not settings["channel_post"] and settings["steps"]["channel"] == warmup.OFF:
        await callback.answer(f"Сначала задайте пост для канала — кнопка {POST_BUTTON}.", show_alert=True)
        return
    settings = warmup.cycle(settings, field)
    if field == "daily" and settings["daily"]:
        settings["chat"] = any_message_of(callback).chat.id  # the daily run reports here
    warmup.save_settings(pool.storage.home, settings)
    await callback.answer()
    if field in warmup.STEPS or field in warmup.RANDOM.values():
        text, markup = _steps_view(pool, workspace.project_id)
    else:
        text, markup = _warmup_view(pool, manager, workspace.project_id)
    await message_of(callback).edit_text(text, parse_mode="HTML", reply_markup=markup)
