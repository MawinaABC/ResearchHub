from __future__ import annotations

import datetime as dt
import math

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.models import Paper, SearchFilters, SearchResponse, SortMode, SourceId

DEMO_TOPICS: dict[str, str] = {
    "rag": "Retrieval-Augmented Generation for Large Language Models",
    "crispr": "CRISPR gene editing therapy",
    "sleep": "влияние сна на консолидацию памяти",
    "econ": "инфляция и денежно-кредитная политика центральных банков",
}


def build_welcome_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="🤖 LLM & RAG", callback_data="demo:rag"),
            InlineKeyboardButton(text="🧬 CRISPR-терапия", callback_data="demo:crispr"),
        ],
        [
            InlineKeyboardButton(text="🧠 Сон и память", callback_data="demo:sleep"),
            InlineKeyboardButton(text="📈 Инфляция и ЦБ", callback_data="demo:econ"),
        ],
        [
            InlineKeyboardButton(text="⚙️ Гибридные фильтры", callback_data="flt:0"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_search_results_keyboard(
    session_id: str,
    response: SearchResponse,
    page: int,
    page_size: int = 5,
) -> InlineKeyboardMarkup:
    total = len(response.papers)
    rows: list[list[InlineKeyboardButton]] = []

    if total == 0:
        if response.total_candidates > 0:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="🧹 Сбросить фильтры и показать",
                        callback_data=f"fa:{session_id}:rst_go:1",
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text="⚙️ Изменить фильтры",
                    callback_data=f"flt:{session_id}",
                )
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    total_pages = max(1, math.ceil(total / page_size))
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * page_size
    end = min(start + page_size, total)

    # Row 1: Numbered buttons to open paper details
    num_buttons = [
        InlineKeyboardButton(
            text=f"📄 {idx + 1}",
            callback_data=f"dt:{session_id}:{idx}:{safe_page}",
        )
        for idx in range(start, end)
    ]
    if num_buttons:
        rows.append(num_buttons)

    # Row 2: Pagination controls
    if total_pages > 1:
        prev_btn = (
            InlineKeyboardButton(
                text="⬅️",
                callback_data=f"pg:{session_id}:{safe_page - 1}",
            )
            if safe_page > 0
            else InlineKeyboardButton(text="·", callback_data="noop")
        )
        page_btn = InlineKeyboardButton(
            text=f"{safe_page + 1} / {total_pages}",
            callback_data="noop",
        )
        next_btn = (
            InlineKeyboardButton(
                text="➡️",
                callback_data=f"pg:{session_id}:{safe_page + 1}",
            )
            if safe_page < total_pages - 1
            else InlineKeyboardButton(text="·", callback_data="noop")
        )
        rows.append([prev_btn, page_btn, next_btn])

    # Row 3: Quick actions (Filters + Quick Toggle Curated/Smart + Only PDF toggle)
    active_cnt = response.filters.active_count()
    flt_label = f"⚙️ Фильтры ({active_cnt})" if active_cnt else "⚙️ Фильтры"
    mode_btn = (
        InlineKeyboardButton(
            text="🎯 Обычный рейтинг",
            callback_data=f"qm:{session_id}:smart",
        )
        if response.filters.sort_by == SortMode.CURATED
        else InlineKeyboardButton(
            text="🧭 Режим подборки",
            callback_data=f"qm:{session_id}:curated",
        )
    )
    rows.append(
        [
            InlineKeyboardButton(text=flt_label, callback_data=f"flt:{session_id}"),
            mode_btn,
        ]
    )

    pdf_quick_label = "🔓 Только PDF: ✅" if response.filters.only_pdf else "🔓 Только PDF: Выкл"
    rows.append(
        [
            InlineKeyboardButton(
                text=pdf_quick_label,
                callback_data=f"qp:{session_id}",
            ),
            InlineKeyboardButton(
                text="🔄 Обновить",
                callback_data=f"rf:{session_id}",
            ),
        ]
    )

    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_paper_detail_keyboard(
    session_id: str,
    paper: Paper,
    idx: int,
    back_page: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    link_row: list[InlineKeyboardButton] = []
    if paper.best_url and paper.best_url.startswith(("http://", "https://")):
        link_row.append(InlineKeyboardButton(text="🌐 Открыть статью", url=paper.best_url))
    if paper.pdf_url and paper.pdf_url.startswith(("http://", "https://")):
        link_row.append(InlineKeyboardButton(text="📥 Открыть PDF", url=paper.pdf_url))
    if link_row:
        rows.append(link_row)

    rows.append(
        [
            InlineKeyboardButton(
                text="🔗 Подобрать похожие",
                callback_data=f"sim:{session_id}:{idx}",
            ),
            InlineKeyboardButton(
                text="📋 BibTeX",
                callback_data=f"bib:{session_id}:{idx}",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="⬅️ Назад к списку",
                callback_data=f"pg:{session_id}:{back_page}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_filters_keyboard(filters: SearchFilters, session_id: str = "0") -> InlineKeyboardMarkup:
    now_year = dt.date.today().year
    y_recent_2 = now_year - 1
    y_recent_5 = now_year - 4

    def _mark(cond: bool, label: str) -> str:
        return f"✅ {label}" if cond else label

    # Row 1 & 2: Sort / Curation modes
    sort_row_1 = [
        InlineKeyboardButton(
            text=_mark(filters.sort_by == SortMode.SMART, "🎯 Умный"),
            callback_data=f"fa:{session_id}:srt:smart",
        ),
        InlineKeyboardButton(
            text=_mark(filters.sort_by == SortMode.CURATED, "🧭 Подборка"),
            callback_data=f"fa:{session_id}:srt:curated",
        ),
    ]
    sort_row_2 = [
        InlineKeyboardButton(
            text=_mark(filters.sort_by == SortMode.CITATIONS, "🔥 Цитаты"),
            callback_data=f"fa:{session_id}:srt:citations",
        ),
        InlineKeyboardButton(
            text=_mark(filters.sort_by == SortMode.TRENDING, "📈 Тренд"),
            callback_data=f"fa:{session_id}:srt:trending",
        ),
        InlineKeyboardButton(
            text=_mark(filters.sort_by == SortMode.NEWEST, "🆕 Новые"),
            callback_data=f"fa:{session_id}:srt:newest",
        ),
    ]

    # Row 3: Year presets + custom year input
    is_any_yr = filters.year_from is None and filters.year_to is None
    is_y2 = filters.year_from == y_recent_2 and filters.year_to is None
    is_y5 = filters.year_from == y_recent_5 and filters.year_to is None
    is_2020 = filters.year_from == 2020 and filters.year_to is None
    is_custom_yr = not (is_any_yr or is_y2 or is_y5 or is_2020)

    year_row = [
        InlineKeyboardButton(
            text=_mark(is_any_yr, "Все годы"),
            callback_data=f"fa:{session_id}:yr:all",
        ),
        InlineKeyboardButton(
            text=_mark(is_y2, f"{y_recent_2}+"),
            callback_data=f"fa:{session_id}:yr:{y_recent_2}",
        ),
        InlineKeyboardButton(
            text=_mark(is_y5, f"{y_recent_5}+"),
            callback_data=f"fa:{session_id}:yr:{y_recent_5}",
        ),
        InlineKeyboardButton(
            text=_mark(is_2020, "2020+"),
            callback_data=f"fa:{session_id}:yr:2020",
        ),
        InlineKeyboardButton(
            text=_mark(is_custom_yr, "✏️ Год"),
            callback_data=f"fa:{session_id}:yr:custom",
        ),
    ]

    # Row 4: Minimum citations
    cite_presets = [0, 10, 50, 100, 500]
    cite_row = [
        InlineKeyboardButton(
            text=_mark(filters.min_citations == val, f"≥{val}" if val > 0 else "0+ цит"),
            callback_data=f"fa:{session_id}:cit:{val}",
        )
        for val in cite_presets
    ]

    # Row 5: Open PDF only & Reviews only toggles
    toggles_row = [
        InlineKeyboardButton(
            text="🔓 Только PDF: ✅" if filters.only_pdf else "🔓 Только PDF: ❌",
            callback_data=f"fa:{session_id}:pdf:1",
        ),
        InlineKeyboardButton(
            text="📚 Обзоры: ✅" if filters.only_reviews else "📚 Обзоры: ❌",
            callback_data=f"fa:{session_id}:rev:1",
        ),
    ]

    # Row 6: Auto-translate RU -> EN
    tr_row = [
        InlineKeyboardButton(
            text=(
                "🌐 Автоперевод запросов RU→EN: ✅"
                if filters.auto_translate
                else "🌐 Автоперевод запросов RU→EN: ❌"
            ),
            callback_data=f"fa:{session_id}:tr:1",
        )
    ]

    # Row 7 & 8: Source databases
    src_row_1 = [
        InlineKeyboardButton(
            text=_mark(SourceId.OPENALEX in filters.sources, "OpenAlex"),
            callback_data=f"fa:{session_id}:src:openalex",
        ),
        InlineKeyboardButton(
            text=_mark(SourceId.SEMANTIC_SCHOLAR in filters.sources, "S.Scholar"),
            callback_data=f"fa:{session_id}:src:s2",
        ),
        InlineKeyboardButton(
            text=_mark(SourceId.CROSSREF in filters.sources, "Crossref"),
            callback_data=f"fa:{session_id}:src:crossref",
        ),
    ]
    src_row_2 = [
        InlineKeyboardButton(
            text=_mark(SourceId.ARXIV in filters.sources, "arXiv"),
            callback_data=f"fa:{session_id}:src:arxiv",
        ),
        InlineKeyboardButton(
            text=_mark(SourceId.EUROPEPMC in filters.sources, "Europe PMC"),
            callback_data=f"fa:{session_id}:src:epmc",
        ),
        InlineKeyboardButton(
            text="🌐 Все базы",
            callback_data=f"fa:{session_id}:src:all",
        ),
    ]

    # Row 9: Bottom controls
    if session_id != "0":
        bottom_row = [
            InlineKeyboardButton(
                text="🔎 Применить к поиску",
                callback_data=f"fgo:{session_id}",
            ),
            InlineKeyboardButton(
                text="🧹 Сброс",
                callback_data=f"fa:{session_id}:rst:1",
            ),
            InlineKeyboardButton(
                text="⬅️ Назад",
                callback_data=f"pg:{session_id}:0",
            ),
        ]
    else:
        bottom_row = [
            InlineKeyboardButton(
                text="🧹 Сбросить всё",
                callback_data="fa:0:rst:1",
            ),
            InlineKeyboardButton(
                text="✅ Готово",
                callback_data="fcl:0",
            ),
        ]

    return InlineKeyboardMarkup(
        inline_keyboard=[
            sort_row_1,
            sort_row_2,
            year_row,
            cite_row,
            toggles_row,
            tr_row,
            src_row_1,
            src_row_2,
            bottom_row,
        ]
    )
