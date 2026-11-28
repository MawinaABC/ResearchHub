from __future__ import annotations

import aiohttp
from aiogram import Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import LinkPreviewOptions, Message

from bot.config import Settings
from bot.models import SortMode
from bot.services.aggregator import ResearchAggregator
from bot.state import BotStateStore
from bot.ui.formatters import (
    format_filters_panel,
    format_help,
    format_search_page,
    format_welcome,
)
from bot.ui.keyboards import (
    build_filters_keyboard,
    build_search_results_keyboard,
    build_welcome_keyboard,
)

router = Router(name="commands")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


@router.message(CommandStart())
async def cmd_start(message: Message, state_store: BotStateStore) -> None:
    if message.from_user:
        state_store.pop_awaiting_year(message.from_user.id)
    await message.answer(
        format_welcome(),
        reply_markup=build_welcome_keyboard(),
        link_preview_options=NO_PREVIEW,
    )


@router.message(Command("help"))
async def cmd_help(message: Message, state_store: BotStateStore) -> None:
    if message.from_user:
        state_store.pop_awaiting_year(message.from_user.id)
    await message.answer(format_help(), link_preview_options=NO_PREVIEW)


@router.message(Command("filters"))
async def cmd_filters(message: Message, state_store: BotStateStore) -> None:
    user_id = message.from_user.id if message.from_user else 0
    state_store.pop_awaiting_year(user_id)
    filters = state_store.get_filters(user_id)
    await message.answer(
        format_filters_panel(filters),
        reply_markup=build_filters_keyboard(filters, session_id="0"),
        link_preview_options=NO_PREVIEW,
    )


@router.message(Command("reset"))
async def cmd_reset(message: Message, state_store: BotStateStore) -> None:
    user_id = message.from_user.id if message.from_user else 0
    state_store.pop_awaiting_year(user_id)
    filters = state_store.get_filters(user_id)
    filters.reset()
    await message.answer(
        "🧹 Все фильтры сброшены к настройкам по умолчанию!\n"
        "Отправьте любую тему для поиска или откройте /filters.",
    )


@router.message(Command("curate"))
async def cmd_curate(
    message: Message,
    command: CommandObject,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    user_id = message.from_user.id if message.from_user else 0
    state_store.pop_awaiting_year(user_id)
    topic = (command.args or "").strip()

    if not topic:
        filters = state_store.get_filters(user_id)
        filters.sort_by = SortMode.CURATED
        await message.answer(
            "🧭 Включён <b>режим умной подборки</b> (Обзоры + Классика + Свежие тренды)!\n"
            "Теперь просто отправьте интересующую вас тему сообщением.",
        )
        return

    filters = state_store.get_filters(user_id).clone()
    filters.sort_by = SortMode.CURATED

    status_msg = await message.answer(
        "🧭 <i>Формирую подборку (обзоры, классика и свежие тренды) по 5 научным базам...</i>"
    )
    response = await aggregator.search_papers(topic, filters, http_session)
    saved = state_store.save_session(user_id, response)

    await status_msg.edit_text(
        format_search_page(response, page=0, page_size=settings.page_size),
        reply_markup=build_search_results_keyboard(
            saved.session_id, response, page=0, page_size=settings.page_size
        ),
        link_preview_options=NO_PREVIEW,
    )
