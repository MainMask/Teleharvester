"""A project's scrape and top-up in the bot (bot/routers/projects/card.py), continued after a bot restart."""
import asyncio
import html
import os
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB
from bot.keyboards.common import cancel_kb, choice_kb, stop_kb
from bot.keyboards.menu import back_kb
from bot.routers._common import any_message_of, ask_again, message_of, require_text, typed_channels
from bot.routers.scraping import common
from bot.services import scraping, screens
from bot.services.delegation import WorkerPool
from bot.services.jobs import JobManager
from bot.services.screens import head
from bot.states import Scrape
from modules import json_file, project_card, projects, scraped_files
from modules.registry import COLLECT, title
from modules.scraper_creds import build_credentials
from scraper.channels import parse_channels, started
from scraper.errors import ScrapeError, ScrapeInterrupted
from scraper.scrape import ScrapeParams, parse_date, pending_resume, resume_params

router = Router()

SCRAPE = title("scrape")
MORE = "🎛 Дополнительно"  # the summary's button: the run's options
TO_SUMMARY = "⬅️ К сводке"  # 🎛's way back to the summary, what was set kept
KEYWORD = "🔎 Фильтр по слову"
MAX_POSTS = "🔢 Максимум постов"


# A bot scrape in progress (scraped_files.SCRAPE_MARKER), continued automatically after a bot
# restart (see resume_after_restart): kept on an interruption or a shutdown, dropped once the
# scrape ends for good (finished, stopped by the operator, bad input).
# automatic resumes in a row that made no progress before auto-resume gives up: a run killed
# at the same spot each time (e.g. out of memory in its final step) must not crash-loop the bot
MAX_STALLED_RESUMES = 2


_resume_tasks: set = set()  # resume_after_restart's runs, kept referenced (the loop's weak ref lets GC drop them)


# A project scrapes one at a time: its marker is under its folder (pool.storage.home), in one file
# with the other projects' (scraped_files.scrape_markers).

def _write_marker(key: str, marker: dict):
    json_file.save(scraped_files.SCRAPE_MARKER, {**scraped_files.scrape_markers(), key: marker})


def _read_marker(key: str) -> dict | None:
    return scraped_files.scrape_markers().get(key)


def _drop_marker(key: str):
    markers = scraped_files.scrape_markers()
    if markers.pop(key, None) is None:
        return
    if markers:
        json_file.save(scraped_files.SCRAPE_MARKER, markers)
    else:
        try:
            os.remove(scraped_files.SCRAPE_MARKER)
        except OSError:
            pass


async def scrape_project(message: Message, state: FSMContext, project, deps: dict):
    """A project's scrape (bot/routers/projects/card.py): its name and channels are the project's,
    the channels are named on the chosen account as if typed, the rest is asked as usual."""
    await state.clear()
    await state.update_data(name=project.name, out_dir=common.DEFAULT_OUT, channels=", ".join(project.channels))
    await _scrape_named(message, state, deps)


async def topup_project(message: Message, state: FSMContext, project, plan, deps: dict):
    """A project's top-up (bot/routers/projects/card.py): the previous scrape's channels, keyword and
    dates come from its posts file (modules/projects.topup); the account is asked, then the summary."""
    if pending_resume(common.DEFAULT_OUT, project.name) is not None:  # a fresh run would drop its checkpoint
        await common.to_collect(message, f"У проекта незавершённый парсинг — сначала продолжите его: «{SCRAPE}».",
                                deps["scrapes"])
        return
    await state.clear()
    await state.update_data(name=project.name, out_dir=common.DEFAULT_OUT, channels=", ".join(plan.channels),
                            date_min=f"{plan.date_min:%d.%m.%Y}", date_max=f"{plan.date_max:%d.%m.%Y}",
                            keyword=plan.keyword, extend=plan.posts)
    await common.choose_account(message, state, "topup", **deps)


async def _scrape_named(message: Message, state: FSMContext, deps: dict):
    """The scrape's name is set: offer to continue an interrupted scrape under it, else ask the account."""
    data = await state.get_data()
    meta = pending_resume(common.DEFAULT_OUT, data["name"])
    if meta is not None:  # an interrupted scrape under this name: offer to continue it
        # a fresh scrape reads the project's channels: with none (all removed since), only the continuing
        fresh = bool(parse_channels(data["channels"]))
        await state.set_state(Scrape.resume)
        await message.edit_text(  # in 📥 Сбор's place, as the account's question
            f"{head(SCRAPE)} — есть незавершённый парсинг «{html.escape(meta['name'])}».\n\n"
            f"Каналы:\n\n{project_card.chat_list(projects.find(data['name']), meta['channels'])}\n\n"
            f"Период: {meta['date_min'][:10]} – {meta['date_max'][:10]}\n"
            f"Уже собрано постов: {meta.get('t_index', 0)}"
            + ("" if fresh else f"\n\n🆕 Начать заново нельзя. {projects.NO_CHANNELS_TEXT}"),
            parse_mode="HTML",
            reply_markup=cancel_kb(Scrape.resume, choice_kb("scrape_resume", [
                ("▶️ Продолжить", "continue"),
                *([("🆕 Заново (собранное удалится)", "fresh")] if fresh else []),
            ])),
        )
        return
    await common.choose_account(message, state, "project", **deps)


@router.callback_query(Scrape.resume, ChoiceCB.filter(F.scope == "scrape_resume"))
async def scrape_resume(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext,
                        pool: WorkerPool, personal, scrapes: JobManager):
    await callback.answer()
    deps = {"pool": pool, "personal": personal, "scrapes": scrapes}
    data = await state.get_data()
    if callback_data.value == "fresh":  # a project's scrape keeps its channels
        await common.choose_account(message_of(callback), state, "project", **deps)
        return
    await state.clear()
    if (params := await _resume_params(message_of(callback), data, scrapes)) is None:
        return
    if not params.account:  # a checkpoint from before accounts were stored: ask, then continue
        await state.update_data(**data)
        await common.choose_account(message_of(callback), state, "scrape_resume", **deps)
        return
    await _run_scrape(callback.bot, any_message_of(callback).chat.id, scrapes, pool, personal, params)


async def _resume_params(message: Message, data: dict, scrapes: JobManager) -> ScrapeParams | None:
    """The unfinished scrape's params from its checkpoint; None, said so, if it was finished or removed meanwhile."""
    meta = pending_resume(data["out_dir"], data["name"])
    if meta is None:
        await common.to_collect(message, "Незавершённый парсинг уже не найден.", scrapes)
        return None
    return resume_params(meta, data["out_dir"])


async def _resume_on_chosen(message: Message, state: FSMContext, deps: dict):
    """scrape_resume, for a checkpoint with no account stored: on the account just chosen."""
    data = await state.get_data()
    await state.clear()
    if (params := await _resume_params(message, data, deps["scrapes"])) is None:
        return
    params.account = data["account"]
    await _run_scrape(message.bot, message.chat.id, deps["scrapes"], deps["pool"], deps["personal"], params)


@router.message(Scrape.channels)
async def scrape_channels(message: Message, state: FSMContext, pool: WorkerPool, personal):
    channels = await typed_channels(message)
    if channels is None:
        return
    assert message.text is not None  # typed_channels took it
    await state.update_data(channels=message.text.strip())
    # a list corrected for this run: those of the project's own channels in it get named on its card
    if await common.check_chats(message, state, pool, personal, channels, (await state.get_data()).get("name")):
        await _ask_date_min(message, state)


async def _check_project_channels(message: Message, state: FSMContext, deps: dict):
    """A project's scrape: its channels are checked on the chosen account as if just typed (a
    corrected list sent now is for this run only)."""
    data = await state.get_data()
    channels = parse_channels(data["channels"])
    if not channels:  # an old «🆕 Начать заново», or the checkpoint gone meanwhile
        await state.clear()
        await common.to_collect(message, projects.NO_CHANNELS_TEXT, deps["scrapes"])
        return
    await state.set_state(Scrape.channels)
    if await common.check_chats(message, state, deps["pool"], deps["personal"], channels, data.get("name")):
        await _ask_date_min(message, state)


async def _ask_date_min(message: Message, state: FSMContext, deps: dict | None = None):
    await common.ask_date_min(message, state, Scrape.date_min)


@router.message(Scrape.date_min)
async def scrape_dmin(message: Message, state: FSMContext):
    await common.date_min_given(message, state, Scrape.date_max)


def _scrape_params(data: dict) -> ScrapeParams:
    """ScrapeError / ValueError on bad input."""
    return ScrapeParams(
        channels=parse_channels(data["channels"]),
        date_min=parse_date(data["date_min"]),
        date_max=parse_date(data["date_max"], end_of_day=True),
        name=data["name"],
        keyword=data.get("keyword", ""),
        max_messages=data.get("max_messages") or ScrapeParams.max_messages,
        out_dir=Path(data["out_dir"]),
        with_comments=data.get("comments", True),
        with_reactors=data.get("reactors", True),
        with_participants=data.get("participants", True),
        account=data["account"],
        chat_labels=data.get("chat_labels"),
        extend=data.get("extend", ""),
    )


@router.message(Scrape.date_max)
async def scrape_run(message: Message, state: FSMContext):
    date_max = await require_text(message)
    if date_max is None:
        return

    if not await common.date_or_ask(message, date_max, end_of_day=True):
        return
    data = {**await state.get_data(), "date_max": date_max}
    try:
        params = _scrape_params(data)
    except Exception as err:
        await ask_again(message, f"⚠️ Неверные параметры: {err}. Пришлите дату «по» ещё раз:")  # the step stays
        return

    if params.date_min > params.date_max:
        await ask_again(message, common.DATES_REVERSED)
        return

    await state.update_data(date_max=date_max)
    await _ask_go(message, state)


async def _ask_go(message: Message, state: FSMContext, deps: dict | None = None, edit: bool = False):
    """The summary before a scrape starts: ▶️ Запустить or 🎛 Дополнительно (a top-up's, too); `edit`: in the
    message's place (🎛's ⬅️ К сводке)."""
    data = await state.get_data()
    await state.set_state(Scrape.confirm)
    folder = html.escape(f"{data['out_dir']}/{data['name']}")
    if data.get("extend"):  # its keyword is the previous scrape's: no filter to set
        files = (f"Дособор к {html.escape(os.path.basename(data['extend']))}: новое вольётся в файлы проекта, "
                 f"заменённые уйдут в {folder}_previous/\n\n"
                 f"«{MORE}» — комментарии, реакции, база участников, лимит постов.")
    else:
        files = (f"Файлы: {folder}_…\n\n"
                 f"«{MORE}» — комментарии, реакции, база участников, фильтр по слову, лимит постов.")
    await screens.send(message, edit)(
        f"{head(title('topup') if data.get('extend') else SCRAPE)} — каналы:\n\n"
        f"{project_card.chat_list(projects.find(data['name']), parse_channels(data['channels']))}"
        "\n\n"
        f"Период: {html.escape(data['date_min'])} – {html.escape(data['date_max'])}\n" + files,
        parse_mode="HTML",
        reply_markup=cancel_kb(Scrape.confirm, choice_kb("scrape_go", [("▶️ Запустить", "run"),
                                                                      (MORE, "more")], widths=(2,))),
    )


def option_items(options: dict, extend: bool) -> list[tuple[str, str]]:
    """🎛 Дополнительно's items (label, key) — the bot's buttons — from
    the run's options so far (each on by default, no keyword, every post); a top-up
    (`extend`) keeps the previous scrape's keyword (scraper.scrape.run refuses another)."""
    def mark(key):
        return "✅" if options.get(key, True) else "❌"
    keyword = options.get("keyword") or "—"
    limit = options.get("max_messages") or "все"
    return [
        (f"🗨 Комментарии {mark('comments')}", "comments"),
        (f"❤️ Реакции (медленно) {mark('reactors')}", "reactors"),
        (f"👥 База участников {mark('participants')}", "participants"),
        *([] if extend else [(f"{KEYWORD}: {keyword[:16]}", "keyword")]),  # its whole: on the summary
        (f"{MAX_POSTS}: {limit}", "max"),
    ]


def _settings_kb(data: dict):
    return cancel_kb(Scrape.confirm, choice_kb("scrape_opt", [*option_items(data, bool(data.get("extend"))),
                                                              ("▶️ Запустить", "run"), (TO_SUMMARY, "summary")]))


async def _show_settings(message: Message, state: FSMContext, edit: bool = False):
    """🎛 Дополнительно: in the summary's place (`edit`), or after a typed value as a new message."""
    await state.set_state(Scrape.confirm)
    await screens.send(message, edit)(f"{head(MORE)} — нажмите, чтобы изменить:", parse_mode="HTML",
                                      reply_markup=_settings_kb(await state.get_data()))


@router.callback_query(Scrape.confirm, ChoiceCB.filter(F.scope == "scrape_go"))
async def scrape_go(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext,
                    pool: WorkerPool, personal, scrapes: JobManager):
    await callback.answer()
    if callback_data.value == "more":
        await _show_settings(message_of(callback), state, edit=True)
        return
    await _start_scrape(callback, state, pool, personal, scrapes)


@router.callback_query(Scrape.confirm, ChoiceCB.filter(F.scope == "scrape_opt"))
async def scrape_option(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext,
                        pool: WorkerPool, personal, scrapes: JobManager):
    await callback.answer()
    option = callback_data.value
    if option in ("comments", "reactors", "participants"):
        data = await state.get_data()
        await state.update_data({option: not data.get(option, True)})
        # in place: toggling must not pile up messages
        await message_of(callback).edit_reply_markup(reply_markup=_settings_kb(await state.get_data()))
    elif option == "keyword":
        await state.set_state(Scrape.keyword)
        await message_of(callback).edit_text(f"{head(KEYWORD)} — только посты с ним. Пришлите слово или нажмите "
                                             "«⏭ Без фильтра»:", parse_mode="HTML",
                                             reply_markup=cancel_kb(Scrape.keyword, choice_kb(
                                             "scrape_any", [("⏭ Без фильтра", "keyword")])))
    elif option == "max":
        await state.set_state(Scrape.max_messages)
        await message_of(callback).edit_text(f"{head(MAX_POSTS)} — пришлите число или нажмите «♾ Все»:",
                                             parse_mode="HTML", reply_markup=cancel_kb(Scrape.max_messages, choice_kb(
                                             "scrape_any", [("♾ Все", "max_messages")])))
    elif option == "summary":  # ⬅️ К сводке: the summary again, what was set kept
        await _ask_go(message_of(callback), state, edit=True)
    elif option == "run":
        await _start_scrape(callback, state, pool, personal, scrapes)


@router.callback_query(StateFilter(Scrape.keyword, Scrape.max_messages), ChoiceCB.filter(F.scope == "scrape_any"))
async def scrape_any(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext):
    """⏭ Без фильтра, ♾ Все: the setting off, the settings again in the prompt's place."""
    await callback.answer()
    await state.update_data({callback_data.value: "" if callback_data.value == "keyword" else None})
    await _show_settings(message_of(callback), state, edit=True)


@router.message(Scrape.keyword)
async def scrape_keyword(message: Message, state: FSMContext):
    keyword = await require_text(message)
    if keyword is None:
        return
    await state.update_data(keyword="" if keyword.strip() == "-" else keyword.strip())
    await _show_settings(message, state)


@router.message(Scrape.max_messages)
async def scrape_max(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if raw == "-":
        await state.update_data(max_messages=None)
    elif raw.isdecimal() and int(raw) > 0:
        await state.update_data(max_messages=int(raw))
    else:
        await ask_again(message, "Нужно число больше 0 — или «♾ Все» выше. Пришлите ещё раз:")
        return
    await _show_settings(message, state)


async def _start_scrape(callback: CallbackQuery, state: FSMContext, pool: WorkerPool, personal,
                        scrapes: JobManager):
    data = await state.get_data()
    await state.clear()
    await message_of(callback).edit_reply_markup(reply_markup=None)  # ▶️ pressed once: one scrape
    try:
        params = _scrape_params(data)
    except Exception as err:
        await common.to_collect(message_of(callback), f"⚠️ Неверные параметры: {err}", scrapes)
        return
    await _run_scrape(callback.bot, any_message_of(callback).chat.id, scrapes, pool, personal, params)


async def _run_scrape(bot, chat_id: int, scrapes: JobManager, pool: WorkerPool, personal,
                      params: ScrapeParams, resumes: dict | None = None):
    """resumes: the automatic-resume record kept in the marker (see resume_after_restart)."""
    async def menu(text):  # the run's last message: ⬅️ to the project's 📥 Сбор
        await bot.send_message(chat_id, text, reply_markup=back_kb(COLLECT, scrapes.project_id))

    account = common.run_account(pool, personal, params.account)
    if account is None:
        await menu(f"⚠️ Аккаунт {Path(params.account).stem} не найден: парсинг с него можно продолжить только "
                   "на нём.")
        return

    out_dir = str(params.out_dir)
    # before acquire: a failing snapshot must not hold the non-cancelable slot
    try:
        before = scraping.dir_snapshot(out_dir)
    except OSError as err:
        await menu(f"⚠️ Папка вывода недоступна: {err}")
        return

    progress = await common.take_slot(scrapes, pool, account, SCRAPE, menu)
    if progress is None:
        return
    params.on_progress = lambda frac, eta, posts: progress.set(frac, eta, f"Постов: {posts}")
    stop = params.stop = scrapes.soft_stop()
    status = None
    try:  # from here on, any error frees the slot and the worker (see finally)
        _write_marker(pool.storage.home, {"out_dir": out_dir, "name": params.name, "account": params.account,
                                          "chat_id": chat_id, **(resumes or {})})
        status = await bot.send_message(
            chat_id, f"{started(head(SCRAPE), html.escape(account.label))}\n"
                     f"Остальные функции бота доступны{'' if account.personal else ' — без этого воркера'}.",
            parse_mode="HTML", reply_markup=stop_kb(scrapes.key, "scrape_stop"))
        await scraping.do_scrape(build_credentials(account.client), params)
    except ScrapeError as err:  # an input it can't work on, with its reason
        _drop_marker(pool.storage.home)
        await menu(f"⚠️ Парсинг не выполнен: {err}")
        return
    except ScrapeInterrupted:  # ended before any output file is written
        if stop.is_set() and not common.shutting_down:  # the operator's ⏹
            _drop_marker(pool.storage.home)
            await menu(f"⏹ Парсинг остановлен. Собранное сохранено: нажмите «{SCRAPE}» — бот предложит продолжить.")
        elif not common.shutting_down:  # interrupted: the marker stays for a restart to continue it
            await menu(f"⚠️ Парсинг прерван (сеть / флуд-бан). Собранное сохранено: нажмите «{SCRAPE}» — бот "
                       "предложит продолжить.")
        return
    except Exception as err:  # e.g. the scrape's process killed (out of memory)
        _drop_marker(pool.storage.home)
        saved = (f" Собранное сохранено: нажмите «{SCRAPE}» — бот предложит продолжить."
                 if pending_resume(out_dir, params.name) else "")
        await menu(f"⚠️ Ошибка: {err}.{saved}")
        return
    finally:
        await common.free_slot(scrapes, pool, status)

    _drop_marker(pool.storage.home)
    files = scraping.new_files(out_dir, before, tuple(f"{params.name}{marker}"
                                                      for marker in ("_posts", "_reactors", "_participants")))
    if files:
        await common.send_files(bot, chat_id, files)
        await menu(f"✅ Парсинг завершён. Файлов: {len(files)} — выше.")
    else:
        await menu("✅ Парсинг завершён, но новых файлов нет.")


async def resume_after_restart(bot, workspaces, personal):
    """Bot startup: continue the scrapes a restart interrupted, each in its project (see
    scraped_files.SCRAPE_MARKER)."""
    for workspace in workspaces.all():
        await _resume(bot, workspace.scrapes, workspace.pool, personal)


async def _resume(bot, scrapes: JobManager, pool: WorkerPool, personal):
    key = pool.storage.home
    marker = _read_marker(key)
    if marker is None:
        return
    meta = pending_resume(marker["out_dir"], marker["name"])
    if meta is None:  # finished or removed meanwhile
        _drop_marker(key)
        return
    # progress since the last automatic resume, by the checkpoint's post count; a clean
    # shutdown (systemd / needrestart restarts) is no crash and doesn't count as a stall
    t_index = meta.get("t_index", 0)
    clean = marker.pop("clean_shutdown", False)
    stalls = marker.get("stalls", 0) + (not clean) if marker.get("t_index") == t_index else 0
    if stalls >= MAX_STALLED_RESUMES:
        _drop_marker(key)
        try:
            await bot.send_message(
                marker["chat_id"],
                f"⚠️ Автопродолжение парсинга «{marker['name']}» отключено: он падал при каждом запуске "
                "на одном месте (вероятно, не хватает памяти на финальную сборку). Собранное сохранено — "
                f"продолжите вручную: «{SCRAPE}».", reply_markup=back_kb(COLLECT, scrapes.project_id))
        except Exception:
            pass
        return

    params = resume_params(meta, marker["out_dir"])
    params.account = params.account or marker.get("account", "")
    if common.run_account(pool, personal, params.account) is None:
        _drop_marker(key)  # its account is gone for good: _run_scrape says so once, no retries
    else:  # counted now: a run that returns before writing its own marker must still count
        _write_marker(key, {**marker, "t_index": t_index, "stalls": stalls})

    async def run():
        try:
            await bot.send_message(marker["chat_id"], f"🔄 Бот перезапущен — продолжаю парсинг «{params.name}».")
        except Exception:
            pass
        await _run_scrape(bot, marker["chat_id"], scrapes, pool, personal, params,
                          resumes={"t_index": t_index, "stalls": stalls})

    # don't hold up the bot's start
    task = asyncio.create_task(run())
    _resume_tasks.add(task)
    task.add_done_callback(_resume_tasks.discard)


async def stop_for_shutdown(workspaces):
    """Bot shutdown: stop every project's scraper slot's job; a scrape checkpoints and its marker
    stays, so the next start continues it."""
    common.shutting_down = True
    for key, marker in scraped_files.scrape_markers().items():  # see _resume: a crash never gets here
        _write_marker(key, {**marker, "clean_shutdown": True})
    stopping = [workspace.scrapes for workspace in workspaces.all() if await workspace.scrapes.stop()]
    # their last bot call (common.free_slot) must come before aiogram closes the bot's session, or
    # it opens a new one nobody closes; within systemd's TimeoutStopSec (30 s)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + scraping.CHILD_STOP_GRACE + 5
    while any(scrapes.active for scrapes in stopping) and loop.time() < deadline:
        await asyncio.sleep(0.1)


common.FLOW_NEXT.update(scrape_resume=_resume_on_chosen, project=_check_project_channels, topup=_ask_go)
common.CHATS_NEXT[Scrape.channels.state] = _ask_date_min
