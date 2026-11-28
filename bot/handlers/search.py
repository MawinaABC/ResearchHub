from __future__ import annotations

import datetime as dt
import re

import aiohttp
from aiogram import F, Router
from aiogram.types import LinkPreviewOptions, Message

from bot.config import Settings
from bot.services.aggregator import ResearchAggregator
from bot.state import BotStateStore
from bot.ui.formatters import format_filters_panel, format_search_page
from bot.ui.keyboards import build_filters_keyboard, build_search_results_keyboard

router = Router(name="search")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

YEAR_INPUT_RE = re.compile(
    r"^\s*(?:(\d{4})\s*-\s*(\d{4})|(\d{4})\s*\+|-\s*(\d{4})|(\d{4}))\s*$"
)


def parse_year_range_input(raw: str) -> tuple[int | None, int | None] | None:
    """
    Parses user custom year input:
      - '2022'       -> (2022, 2022)
      - '2021+'      -> (2021, None)
      - '-2019'      -> (None, 2019)
      - '2018-2024'  -> (2018, 2024)
    Returns None if text does not look like a year specification.
    """
    m = YEAR_INPUT_RE.match(raw)
    if not m:
        return None

    max_yr = dt.date.today().year + 1

    def _valid(y: int) -> bool:
        return 1800 <= y <= max_yr

    if m.group(1) and m.group(2):
        y1, y2 = int(m.group(1)), int(m.group(2))
        if not (_valid(y1) and _valid(y2)):
            return None
        return (min(y1, y2), max(y1, y2))
    if m.group(3):
        y = int(m.group(3))
        return (y, None) if _valid(y) else None
    if m.group(4):
        y = int(m.group(4))
        return (None, y) if _valid(y) else None
    if m.group(5):
        y = int(m.group(5))
        return (y, y) if _valid(y) else None
    return None


@router.message(F.text & ~F.text.startswith("/"))
async def handle_text_search(
    message: Message,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    user_id = message.from_user.id if message.from_user else 0
    text = (message.text or "").strip()
    if not text:
        return

    # Check if user is entering a custom year range from the filter panel
    if state_store.is_awaiting_year(user_id):
        pending_sid = state_store.pop_awaiting_year(user_id) or "0"
        parsed_yr = parse_year_range_input(text)
        if parsed_yr is not None:
            filters = state_store.get_filters(user_id)
            filters.year_from, filters.year_to = parsed_yr
            saved_session = state_store.get_session(pending_sid) if pending_sid != "0" else None
            active_q = saved_session.response.original_query if saved_session else None
            await message.answer(
                f"✅ Период публикации установлен: <b>{filters.year_label()}</b>\n\n"
                + format_filters_panel(filters, active_query=active_q),
                reply_markup=build_filters_keyboard(filters, session_id=pending_sid),
                link_preview_options=NO_PREVIEW,
            )
            return
        # If text is not a year expression, treat it seamlessly as a new topic search!

    if len(text) < 2:
        await message.answer("Пожалуйста, введите более осмысленную тему (минимум 2 символа).")
        return

    if len(text) > 350:
        text = text[:350]

    user_filters = state_store.get_filters(user_id)
    status_msg = await message.answer(
        "🔎 <i>Ищу и сопоставляю научные работы в 5 базах (OpenAlex, Semantic Scholar, Crossref, arXiv, Europe PMC)...</i>"
    )

    response = await aggregator.search_papers(text, user_filters, http_session)
    saved = state_store.save_session(user_id, response)

    await status_msg.edit_text(
        format_search_page(response, page=0, page_size=settings.page_size),
        reply_markup=build_search_results_keyboard(
            saved.session_id, response, page=0, page_size=settings.page_size
        ),
        link_preview_options=NO_PREVIEW,
    )
