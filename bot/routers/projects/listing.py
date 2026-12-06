"""📁 Проекты: the list, a new project (its name, then its channels), one made from a finished scrape's files.

A project's scrape runs through the scrape flow (scraping.scrape_project) under the project's name, so its
files, and an interrupted scrape to continue, are found by that name."""
import asyncio
import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks import ChoiceCB
from bot.keyboards.common import cancel_kb, choice_kb, page_of
from bot.routers._common import (ask_again, back_answer, left_flow, menu_answer, message_of, pick_from, require_text,
                                 stale_tap, typed_channels)
from bot.routers.projects import manage, views
from bot.services import screens
from bot.services.screens import head
from bot.services.workspaces import Workspaces
from bot.states import Projects
from modules import project_card, projects
from modules.registry import CARD, PROJECTS

router = Router()


@screens.view(PROJECTS)
async def projects_screen(message: Message, state: FSMContext, edit: bool, **_):
    await views.show_list(message, state, edit=edit)


@screens.view(CARD)  # ⬅️ from its screens: its project's card (ProjectMiddleware made it the current one)
async def card_screen(message: Message, state: FSMContext, edit: bool, workspaces: Workspaces, **_):
    project = await views.current(message, state, workspaces)
    if project is not None:
        await views.show_card(message, state, workspaces, project, edit=edit)


@router.callback_query(ChoiceCB.filter(F.scope == "prj"))
async def project_pick(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext, workspaces: Workspaces):
    if callback_data.value not in ("new", "import") and page_of(callback_data.value) is None:  # a project's
        name = pick_from((await state.get_data()).get("project_names", []), callback_data.value)
        if (project := await views.find(callback, state, name)) is not None:
            await callback.answer()
            await views.show_card(message_of(callback), state, workspaces, project, edit=True)
        return
    await callback.answer()
    if callback_data.value == "new":
        await state.set_state(Projects.name)
        await message_of(callback).answer(f"{head(views.NEW_PROJECT)} — пришлите имя проекта, оно же имя его файлов "
                                          "парсинга (например, GreenBase). Готовые файлы с этим именем сразу "
                                          "окажутся в проекте:", parse_mode="HTML",
                                          reply_markup=cancel_kb(Projects.name))
        return
    if callback_data.value == "import":
        await _offer_import(message_of(callback), state)
        return
    # ◀️ · 📄 · ▶️: another page, the list read again (📄, the page shown: SafeEdit)
    await views.show_list(message_of(callback), state, edit=True, page=page_of(callback_data.value) or 0)


async def _offer_import(message: Message, state: FSMContext):
    try:  # reads the posts files' channels: off the event loop
        found = await asyncio.to_thread(projects.importable)
    except ValueError as err:  # an unreadable projects file
        await state.clear()
        await menu_answer(message, f"⚠️ {err}")
        return
    if not found:
        await message.edit_text(f"{head(views.FROM_SCRAPE)} — не из чего сделать проект: у готовых парсингов уже есть "
                                "проекты, или в их файлах не записаны каналы (такой проект создайте через "
                                f"«{views.NEW_PROJECT}»).", parse_mode="HTML",
                                reply_markup=choice_kb("prj_imp", [("⬅️ Назад", "back")]))
        return
    await state.update_data(import_items=found)  # buttons carry an index into this
    await message.edit_text(  # in the list's place, as a card
        f"{head(views.FROM_SCRAPE)} — парсинги, у которых ещё нет проекта: проект получит имя и каналы "
        "парсинга, его файлы — сразу в проекте.", parse_mode="HTML",
        reply_markup=choice_kb("prj_imp", [*[(project_card.label(projects.Project(name, channels)), str(i))
                                             for i, (name, channels) in enumerate(found)],
                                           ("⬅️ Назад", "back")]))


@router.callback_query(ChoiceCB.filter(F.scope == "prj_imp"))
async def project_import(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext,
                         workspaces: Workspaces):
    item = pick_from((await state.get_data()).get("import_items", []), callback_data.value)
    if item is None and callback_data.value != "back":  # a stale button
        await callback.answer(views.STALE_LIST, show_alert=True)
        return
    await callback.answer()
    if callback_data.value == "back":
        await views.show_list(message_of(callback), state, edit=True)
        return
    name, channels = item
    try:
        project = projects.add(name, channels)
    except (ValueError, OSError) as err:  # e.g. made meanwhile from the same scrape
        await back_answer(callback.message, f"⚠️ Проект не создан: {err}", PROJECTS)
        return
    await views.show_card(message_of(callback), state, workspaces, project, edit=True, note=_created(project))


def _created(project: projects.Project) -> str:
    """The note over a new project's card."""
    return f"✅ Проект «{project.name}» создан."


@router.message(Projects.name)
async def project_name(message: Message, state: FSMContext):
    name = await require_text(message)
    if name is None:
        return
    items = await views.load(message, state)
    if items is None:
        return
    if problem := projects.name_problem(name, items):
        await ask_again(message, f"Не подходит: {problem}. Пришлите другое имя:")
        return
    await state.update_data(new_name=name)
    await state.set_state(Projects.channels)
    await message.answer(f"{head(views.NEW_PROJECT)} «{html.escape(name)}» — каналы для парсинга.\n\n"
                         f"{views.CHANNELS_ASK}\n\nНет каналов? Нажмите «{views.NO_CHANNELS['new'][1]}» — база "
                         "будет из участников групп или списка.", parse_mode="HTML",
                         reply_markup=views.channels_kb("new"))


@router.message(Projects.channels)
async def project_channels(message: Message, state: FSMContext, workspaces: Workspaces):
    channels = await typed_channels(message)
    if channels is not None:
        await _create(message, state, workspaces, channels)


async def _create(message: Message, state: FSMContext, workspaces: Workspaces, channels: list[str],
                  edit: bool = False):
    """The new project (its name asked before), then its card — `edit`: in the prompt's place (📭's); none (`[]`)
    by its button."""
    try:
        project = projects.add((await state.get_data())["new_name"], channels)
    except (ValueError, OSError) as err:
        await state.clear()
        await back_answer(message, f"⚠️ Проект не создан: {err}", PROJECTS)
        return
    await views.show_card(message, state, workspaces, project, edit=edit, note=_created(project))


@router.callback_query(ChoiceCB.filter(F.scope == "prj_none"))
async def project_without_channels(callback: CallbackQuery, callback_data: ChoiceCB, state: FSMContext,
                                   workspaces: Workspaces):
    """📭 under the channels' prompt (a new project's, or 📢 Каналы'): only while the chat is still at its step."""
    if callback_data.value not in views.NO_CHANNELS:
        await stale_tap(callback)
        return
    step, _ = views.NO_CHANNELS[callback_data.value]
    if await left_flow(callback, state, step):
        return
    await callback.answer()
    if callback_data.value == "edit":  # every channel dropped: asked first, in the prompt's buttons' place
        await message_of(callback).edit_reply_markup(reply_markup=views.channels_kb("edit_ok"))
        return
    save = _create if step is Projects.channels else manage.save_channels
    await save(message_of(callback), state, workspaces, [], edit=True)
