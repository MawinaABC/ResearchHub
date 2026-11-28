from __future__ import annotations

import html

import aiohttp
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, LinkPreviewOptions

from bot.config import Settings
from bot.models import SortMode, SourceId
from bot.services.aggregator import ResearchAggregator
from bot.state import BotStateStore
from bot.ui.formatters import (
    format_filters_panel,
    format_paper_detail,
    format_search_page,
)
from bot.ui.keyboards import (
    DEMO_TOPICS,
    build_filters_keyboard,
    build_paper_detail_keyboard,
    build_search_results_keyboard,
)

router = Router(name="callbacks")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


async def _safe_edit(
    callback: CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if not callback.message:
        return
    try:
        await callback.message.edit_text(
            text,
            reply_markup=reply_markup,
            link_preview_options=NO_PREVIEW,
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data.startswith("fcl:"))
async def cb_close_filters(callback: CallbackQuery, state_store: BotStateStore) -> None:
    user_id = callback.from_user.id
    filters = state_store.get_filters(user_id)
    await callback.answer("Фильтры сохранены!")
    await _safe_edit(
        callback,
        f"✅ <b>Фильтры сохранены:</b> {html.escape(filters.summary_tags())}\n\n"
        "Отправьте любую тему сообщением, чтобы начать поиск.",
        reply_markup=None,
    )


@router.callback_query(F.data.startswith("demo:"))
async def cb_demo_topic(
    callback: CallbackQuery,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    key = (callback.data or "").split(":", 1)[-1]
    topic = DEMO_TOPICS.get(key)
    if not topic:
        await callback.answer("Пример не найден")
        return

    await callback.answer(f"Ищу: {topic[:40]}")
    user_id = callback.from_user.id
    user_filters = state_store.get_filters(user_id)

    await _safe_edit(
        callback,
        f"🔎 <i>Ищу статьи по теме «{html.escape(topic)}»...</i>",
    )
    response = await aggregator.search_papers(topic, user_filters, http_session)
    saved = state_store.save_session(user_id, response)
    await _safe_edit(
        callback,
        format_search_page(response, page=0, page_size=settings.page_size),
        reply_markup=build_search_results_keyboard(
            saved.session_id, response, page=0, page_size=settings.page_size
        ),
    )


@router.callback_query(F.data.startswith("pg:"))
async def cb_page(
    callback: CallbackQuery,
    state_store: BotStateStore,
    settings: Settings,
) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer()
        return
    _, sid, page_str = parts
    session = state_store.get_session(sid)
    if not session:
        await callback.answer(
            "Сессия поиска устарела. Пожалуйста, отправьте запрос заново.",
            show_alert=True,
        )
        return

    page = int(page_str) if page_str.lstrip("-").isdigit() else 0
    session.page = max(0, page)
    await callback.answer()
    await _safe_edit(
        callback,
        format_search_page(session.response, page=session.page, page_size=settings.page_size),
        reply_markup=build_search_results_keyboard(
            sid, session.response, page=session.page, page_size=settings.page_size
        ),
    )


@router.callback_query(F.data.startswith("dt:"))
async def cb_paper_detail(
    callback: CallbackQuery,
    state_store: BotStateStore,
) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer()
        return
    _, sid, idx_str, page_str = parts
    session = state_store.get_session(sid)
    if not session:
        await callback.answer("Сессия поиска устарела. Отправьте тему заново.", show_alert=True)
        return

    idx = int(idx_str) if idx_str.isdigit() else 0
    back_page = int(page_str) if page_str.isdigit() else 0
    if not (0 <= idx < len(session.response.papers)):
        await callback.answer("Статья не найдена")
        return

    paper = session.response.papers[idx]
    await callback.answer()
    await _safe_edit(
        callback,
        format_paper_detail(paper, idx + 1, len(session.response.papers)),
        reply_markup=build_paper_detail_keyboard(sid, paper, idx, back_page),
    )


@router.callback_query(F.data.startswith("bib:"))
async def cb_bibtex(
    callback: CallbackQuery,
    state_store: BotStateStore,
) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer()
        return
    _, sid, idx_str = parts
    session = state_store.get_session(sid)
    if not session:
        await callback.answer("Сессия поиска устарела.", show_alert=True)
        return

    idx = int(idx_str) if idx_str.isdigit() else 0
    if not (0 <= idx < len(session.response.papers)):
        await callback.answer("Статья не найдена")
        return

    paper = session.response.papers[idx]
    bib = paper.to_bibtex()
    await callback.answer("BibTeX отправлен сообщением ниже")
    if callback.message:
        await callback.message.answer(
            f"📋 <b>BibTeX для цитирования:</b>\n<pre>{html.escape(bib)}</pre>",
            link_preview_options=NO_PREVIEW,
        )


@router.callback_query(F.data.startswith("sim:"))
async def cb_similar_papers(
    callback: CallbackQuery,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer()
        return
    _, sid, idx_str = parts
    session = state_store.get_session(sid)
    if not session:
        await callback.answer("Сессия поиска устарела. Отправьте тему заново.", show_alert=True)
        return

    idx = int(idx_str) if idx_str.isdigit() else 0
    if not (0 <= idx < len(session.response.papers)):
        await callback.answer("Статья не найдена")
        return

    seed = session.response.papers[idx]
    user_id = callback.from_user.id
    user_filters = state_store.get_filters(user_id)

    await callback.answer("Подбираю похожие работы...")
    await _safe_edit(
        callback,
        f"🔗 <i>Подбираю похожие и связанные статьи для «{html.escape(seed.title[:90])}»...</i>",
    )

    sim_resp = await aggregator.find_similar_papers(seed, user_filters, http_session)
    new_session = state_store.save_session(user_id, sim_resp)
    await _safe_edit(
        callback,
        format_search_page(sim_resp, page=0, page_size=settings.page_size),
        reply_markup=build_search_results_keyboard(
            new_session.session_id, sim_resp, page=0, page_size=settings.page_size
        ),
    )


@router.callback_query(F.data.startswith("flt:"))
async def cb_open_filters(
    callback: CallbackQuery,
    state_store: BotStateStore,
) -> None:
    sid = (callback.data or "").split(":", 1)[-1]
    user_id = callback.from_user.id
    state_store.pop_awaiting_year(user_id)
    filters = state_store.get_filters(user_id)

    session = state_store.get_session(sid) if sid != "0" else None
    active_sid = sid if session else "0"
    active_query = session.response.original_query if session else None

    await callback.answer()
    await _safe_edit(
        callback,
        format_filters_panel(filters, active_query=active_query),
        reply_markup=build_filters_keyboard(filters, session_id=active_sid),
    )


@router.callback_query(F.data.startswith("fa:"))
async def cb_filter_action(
    callback: CallbackQuery,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer()
        return
    _, sid, kind, val = parts
    user_id = callback.from_user.id
    filters = state_store.get_filters(user_id)

    if kind == "srt":
        try:
            filters.sort_by = SortMode(val)
        except ValueError:
            pass
    elif kind == "yr":
        if val == "all":
            filters.year_from = None
            filters.year_to = None
        elif val == "custom":
            state_store.set_awaiting_year(user_id, sid)
            await callback.answer()
            await _safe_edit(
                callback,
                "✏️ <b>Введите год или диапазон лет сообщением:</b>\n\n"
                "• <code>2024</code> — только за 2024 год\n"
                "• <code>2021+</code> — начиная с 2021 года\n"
                "• <code>2018-2023</code> — диапазон с 2018 по 2023 год\n"
                "• <code>-2019</code> — классические работы до 2019 года",
                reply_markup=None,
            )
            return
        elif val.isdigit():
            filters.year_from = int(val)
            filters.year_to = None
    elif kind == "cit":
        if val.isdigit():
            filters.min_citations = int(val)
    elif kind == "pdf":
        filters.only_pdf = not filters.only_pdf
    elif kind == "rev":
        filters.only_reviews = not filters.only_reviews
    elif kind == "tr":
        filters.auto_translate = not filters.auto_translate
    elif kind == "src":
        if val == "all":
            filters.sources = set(SourceId)
        else:
            try:
                src_enum = SourceId(val)
                if src_enum in filters.sources:
                    if len(filters.sources) <= 1:
                        await callback.answer(
                            "Должна оставаться включённой хотя бы одна база!",
                            show_alert=True,
                        )
                        return
                    filters.sources.remove(src_enum)
                else:
                    filters.sources.add(src_enum)
            except ValueError:
                pass
    elif kind == "rst":
        filters.reset()
        await callback.answer("Фильтры сброшены")
    elif kind == "rst_go":
        filters.reset()
        session = state_store.get_session(sid)
        if session:
            await callback.answer("Сбрасываю фильтры и обновляю выдачу...")
            await _rerun_session_search(
                callback, sid, session.response.original_query, user_id,
                state_store, aggregator, http_session, settings,
            )
            return

    session = state_store.get_session(sid) if sid != "0" else None
    active_sid = sid if session else "0"
    active_query = session.response.original_query if session else None

    await callback.answer()
    await _safe_edit(
        callback,
        format_filters_panel(filters, active_query=active_query),
        reply_markup=build_filters_keyboard(filters, session_id=active_sid),
    )


@router.callback_query(F.data.startswith("fgo:"))
async def cb_apply_filters_and_search(
    callback: CallbackQuery,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    sid = (callback.data or "").split(":", 1)[-1]
    session = state_store.get_session(sid)
    if not session:
        await callback.answer("Фильтры сохранены! Введите тему для нового поиска.", show_alert=True)
        return

    await callback.answer("Применяю фильтры...")
    await _rerun_session_search(
        callback, sid, session.response.original_query, callback.from_user.id,
        state_store, aggregator, http_session, settings,
    )


@router.callback_query(F.data.startswith("qm:"))
async def cb_quick_mode_toggle(
    callback: CallbackQuery,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer()
        return
    _, sid, mode_val = parts
    session = state_store.get_session(sid)
    if not session:
        await callback.answer("Сессия устарела. Отправьте тему заново.", show_alert=True)
        return

    user_id = callback.from_user.id
    filters = state_store.get_filters(user_id)
    filters.sort_by = SortMode.CURATED if mode_val == "curated" else SortMode.SMART

    label = "🧭 Режим умной подборки" if filters.sort_by == SortMode.CURATED else "🎯 Умный рейтинг"
    await callback.answer(label)
    await _rerun_session_search(
        callback, sid, session.response.original_query, user_id,
        state_store, aggregator, http_session, settings,
    )


@router.callback_query(F.data.startswith("qp:"))
async def cb_quick_pdf_toggle(
    callback: CallbackQuery,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    sid = (callback.data or "").split(":", 1)[-1]
    session = state_store.get_session(sid)
    if not session:
        await callback.answer("Сессия устарела. Отправьте тему заново.", show_alert=True)
        return

    user_id = callback.from_user.id
    filters = state_store.get_filters(user_id)
    filters.only_pdf = not filters.only_pdf
    await callback.answer(
        "Показываю только статьи с открытым PDF" if filters.only_pdf else "Показываю все статьи"
    )
    await _rerun_session_search(
        callback, sid, session.response.original_query, user_id,
        state_store, aggregator, http_session, settings,
    )


@router.callback_query(F.data.startswith("rf:"))
async def cb_refresh(
    callback: CallbackQuery,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
) -> None:
    sid = (callback.data or "").split(":", 1)[-1]
    session = state_store.get_session(sid)
    if not session:
        await callback.answer("Сессия устарела. Отправьте тему заново.", show_alert=True)
        return

    await callback.answer("Обновляю результаты из баз...")
    await _rerun_session_search(
        callback, sid, session.response.original_query, callback.from_user.id,
        state_store, aggregator, http_session, settings,
        force_refresh=True,
    )


async def _rerun_session_search(
    callback: CallbackQuery,
    sid: str,
    query: str,
    user_id: int,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    settings: Settings,
    *,
    force_refresh: bool = False,
) -> None:
    user_filters = state_store.get_filters(user_id)
    await _safe_edit(
        callback,
        f"🔄 <i>Обновляю подборку по теме «{html.escape(query[:80])}» с учётом фильтров...</i>",
    )
    response = await aggregator.search_papers(
        query, user_filters, http_session, force_refresh=force_refresh
    )
    state_store.save_session(user_id, response, session_id=sid)
    await _safe_edit(
        callback,
        format_search_page(response, page=0, page_size=settings.page_size),
        reply_markup=build_search_results_keyboard(
            sid, response, page=0, page_size=settings.page_size
        ),
    )
