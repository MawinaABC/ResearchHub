from __future__ import annotations

import datetime as dt
import html
import math

from bot.models import (
    SORT_LABELS,
    SOURCE_LABELS,
    Paper,
    SearchFilters,
    SearchResponse,
    SourceId,
)


def _esc(text: str | None) -> str:
    return html.escape(text or "", quote=True)


def _safe_link(url: str | None, label: str) -> str:
    escaped_label = _esc(label)
    if url and url.startswith(("http://", "https://")):
        return f'<a href="{_esc(url)}">{escaped_label}</a>'
    return escaped_label


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - 1].rsplit(" ", 1)[0]
    return (cut or text[: max_chars - 1]) + "…"


def format_search_page(
    response: SearchResponse,
    page: int,
    page_size: int = 5,
) -> str:
    current_year = dt.date.today().year
    lines: list[str] = []

    if response.is_similar_mode and response.seed_paper_title:
        seed_short = _truncate(response.seed_paper_title, 110)
        lines.append(f"🔗 <b>Похожие статьи для:</b> <i>{_esc(seed_short)}</i>")
    else:
        q_line = f"🔎 <b>Тема:</b> {_esc(response.original_query)}"
        if response.was_translated and response.effective_query.lower() != response.original_query.lower():
            q_line += f" <i>(→ {_esc(response.effective_query)})</i>"
        lines.append(q_line)

    lines.append(f"⚙️ {_esc(response.filters.summary_tags())}")

    total = len(response.papers)
    if total == 0:
        lines.append("")
        if response.total_candidates > 0:
            lines.append(
                f"⚠️ В базах найдено <b>{response.total_candidates}</b> работ по теме, "
                "но все они были отсеяны текущими фильтрами "
                "(год, минимум цитирований, только PDF или только обзоры)."
            )
            lines.append("\nНажмите <b>«🧹 Сбросить фильтры и показать»</b> или ослабьте условия в настройках.")
        else:
            lines.append("😕 По этому запросу статьи не найдены.")
            lines.append(
                "Попробуйте сформулировать тему чуть шире, использовать ключевые термины "
                "или проверить настройки выбранных баз."
            )
        if response.warnings and not response.source_counts:
            warn_str = "; ".join(_esc(w) for w in response.warnings[:3])
            lines.append(f"\n<i>Статус источников: {warn_str}</i>")
        return "\n".join(lines)

    total_pages = max(1, math.ceil(total / page_size))
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * page_size
    end = min(start + page_size, total)

    src_summary = ", ".join(f"{k}: {v}" for k, v in response.source_counts.items() if v > 0)
    stats_line = f"📚 Подобрано: <b>{total}</b> • Страница <b>{safe_page + 1}/{total_pages}</b>"
    lines.append(stats_line)
    if src_summary and not response.is_similar_mode:
        lines.append(f"🗄 <i>Источники пула: {_esc(src_summary)}</i>")
    lines.append("")

    for idx in range(start, end):
        paper = response.papers[idx]
        lines.append(_format_paper_list_item(idx + 1, paper, current_year))
        lines.append("")

    lines.append("💡 <i>Нажмите номер статьи ниже для полного абстракта, похожих работ и BibTeX.</i>")
    result = "\n".join(lines)
    if len(result) > 4050:
        result = _truncate(result, 4040)
    return result


def _format_paper_list_item(num: int, paper: Paper, current_year: int) -> str:
    badge = ""
    if paper.curated_role:
        badge = f"<b>[{_esc(paper.curated_role)}]</b> "
    elif paper.is_review:
        badge = "<b>[📚 Обзор]</b> "

    title_clean = _truncate(paper.title, 160)
    title_html = _safe_link(paper.best_url, title_clean)
    header = f"<b>{num}.</b> {badge}<b>{title_html}</b>"

    if paper.authors:
        shown_authors = ", ".join(paper.authors[:3])
        if len(paper.authors) > 3:
            shown_authors += " et al."
    else:
        shown_authors = "Авторы не указаны"

    year_str = str(paper.year) if paper.year else "н/д"
    vel = paper.citations_per_year(current_year)
    if paper.citations > 0 and vel >= 1.0:
        cite_str = f"🔥 <b>{paper.citations}</b> цит. ({vel:.0f}/год)"
    else:
        cite_str = f"📊 <b>{paper.citations}</b> цит."

    meta_1 = f"👥 {_esc(_truncate(shown_authors, 75))} • 📅 <b>{year_str}</b> • {cite_str}"

    meta_parts: list[str] = []
    if paper.venue:
        meta_parts.append(f"🏛 <i>{_esc(_truncate(paper.venue, 48))}</i>")
    if paper.pdf_url and paper.pdf_url.startswith(("http://", "https://")):
        meta_parts.append(f'🔓 <a href="{_esc(paper.pdf_url)}">Открытый PDF</a>')
    if paper.sources:
        meta_parts.append(f"🗄 {_esc(', '.join(paper.sources[:2]))}")
    meta_2 = " • ".join(meta_parts)

    block = [header, meta_1]
    if meta_2:
        block.append(meta_2)

    if paper.abstract:
        snippet = _truncate(paper.abstract, 175)
        block.append(f"💬 {_esc(snippet)}")

    return "\n".join(block)


def format_paper_detail(paper: Paper, index_1based: int, total: int) -> str:
    current_year = dt.date.today().year
    lines: list[str] = []

    role = paper.curated_role or ("📚 Обзорная работа" if paper.is_review else "📄 Научная статья")
    lines.append(f"{_esc(role)} • <b>#{index_1based} из {total}</b>\n")
    lines.append(f"<b>{_esc(paper.title)}</b>\n")

    if paper.authors:
        authors_str = ", ".join(paper.authors[:8])
        if len(paper.authors) > 8:
            authors_str += f" (+{len(paper.authors) - 8})"
        lines.append(f"👥 <b>Авторы:</b> {_esc(authors_str)}")

    year_str = str(paper.year) if paper.year else "Не указан"
    vel = paper.citations_per_year(current_year)
    lines.append(
        f"📅 <b>Год:</b> {year_str} • 🔥 <b>Цитирований:</b> {paper.citations} "
        f"<i>({vel:.1f} цит./год)</i>"
    )

    if paper.venue:
        lines.append(f"🏛 <b>Издание / архив:</b> {_esc(paper.venue)}")
    if paper.doi:
        lines.append(f"🔖 <b>DOI:</b> <code>{_esc(paper.doi)}</code>")
    if paper.arxiv_id:
        lines.append(f"📦 <b>arXiv:</b> <code>{_esc(paper.arxiv_id)}</code>")
    if paper.sources:
        lines.append(f"🗄 <b>Найдено в:</b> {_esc(', '.join(paper.sources))}")

    pdf_status = "✅ Доступен прямой открытый PDF" if paper.pdf_url else "🔒 Открытый PDF не указан (доступ по ссылке издателя)"
    lines.append(f"📄 <b>Полный текст:</b> {pdf_status}\n")

    if paper.abstract:
        abs_trimmed = _truncate(paper.abstract, 2400)
        lines.append(f"📝 <b>Аннотация (Abstract):</b>\n{_esc(abs_trimmed)}")
    else:
        lines.append("📝 <i>Аннотация отсутствует в метаданных источника.</i>")

    text = "\n".join(lines)
    if len(text) > 4050:
        text = _truncate(text, 4040)
    return text


def format_filters_panel(filters: SearchFilters, active_query: str | None = None) -> str:
    sources_str = ", ".join(SOURCE_LABELS[s] for s in SourceId if s in filters.sources)
    lines = [
        "⚙️ <b>Гибридные фильтры поиска и подбора</b>",
    ]
    if active_query:
        lines.append(f"🔎 Текущая тема: <b>{_esc(active_query)}</b>")
    lines.extend(
        [
            "",
            f"• <b>Режим / сортировка:</b> {_esc(SORT_LABELS[filters.sort_by])}",
            f"• <b>Год публикации:</b> {_esc(filters.year_label())}",
            f"• <b>Мин. цитирований:</b> ≥ {filters.min_citations}",
            f"• <b>Только открытый PDF:</b> {'✅ Да' if filters.only_pdf else '❌ Нет (все статьи)'}",
            f"• <b>Только обзоры (Survey/Review):</b> {'✅ Да' if filters.only_reviews else '❌ Нет (все типы)'}",
            f"• <b>Автоперевод RU → EN:</b> {'✅ Включён' if filters.auto_translate else '❌ Выключен'}",
            f"• <b>Научные базы:</b> {_esc(sources_str)}",
            "",
            "👇 <i>Переключайте параметры кнопками ниже:</i>",
        ]
    )
    return "\n".join(lines)


def format_welcome() -> str:
    return (
        "👋 <b>Привет! Я бот для поиска и подбора научных статей (Research Papers) на любую тему.</b>\n\n"
        "Я ищу и агрегирую работы сразу по <b>5 бесплатным мировым научным базам</b> "
        "(без платных ключей и без галлюцинаций ИИ):\n"
        "• <b>OpenAlex</b> — 250M+ работ по всем наукам\n"
        "• <b>Semantic Scholar</b> — ИИ, компьютерные, естественные и соц. науки\n"
        "• <b>Crossref</b> — 150M+ рецензируемых журналов и конференций (DOI)\n"
        "• <b>arXiv</b> — препринты с открытым PDF (CS, физика, математика, экономика)\n"
        "• <b>Europe PMC / PubMed</b> — медицина, биология, нейронауки, психология\n\n"
        "🚀 <b>Как пользоваться:</b>\n"
        "1. Просто отправьте <b>любую тему</b> (на русском или английском языке)\n"
        "2. Настраивайте <b>гибридные фильтры</b> (/filters): год, цитирования, сортировку и «Только с открытым PDF»\n"
        "3. Используйте режим <b>🧭 Подборка</b> (/curate <i>тема</i>), чтобы получить структурированный пакет: "
        "<i>обзоры + классика + свежие тренды</i>!\n\n"
        "👇 <i>Напишите свою тему или выберите один из примеров ниже:</i>"
    )


def format_help() -> str:
    return (
        "📖 <b>Справка по возможностям бота</b>\n\n"
        "<b>Основные команды:</b>\n"
        "• Просто текст — умный поиск статей по введённой теме\n"
        "• <code>/curate &lt;тема&gt;</code> — собрать стартовую подборку по теме "
        "(обзоры + фундаментальная классика + свежие тренды)\n"
        "• <code>/filters</code> — открыть интерактивную панель гибридных фильтров\n"
        "• <code>/reset</code> — сбросить все фильтры к значениям по умолчанию\n\n"
        "<b>Быстрые модификаторы прямо в тексте запроса (опционально):</b>\n"
        "Можно уточнять фильтры прямо в строке поиска:\n"
        "• <code>year:2023+</code> или <code>year:2020-2025</code> — фильтр по годам\n"
        "• <code>cites:50</code> — минимум 50 цитирований\n"
        "• <code>+pdf</code> — только статьи с прямым бесплатным PDF\n"
        "• <code>+review</code> — только обзорные работы (Survey / Review)\n"
        "<i>Пример:</i> <code>граф знаний в медицине year:2022+ cites:20 +pdf</code>\n\n"
        "<b>Карточка статьи и подбор похожих:</b>\n"
        "Нажмите кнопку с номером статьи под выдачей, чтобы прочитать полный абстракт, "
        "скачать открытый PDF, выгрузить цитату в <b>BibTeX</b> или нажать "
        "<b>«🔗 Подобрать похожие»</b> (рекомендации по графу цитирований).\n\n"
        "<i>Примечание об источниках: метаданные предоставляются OpenAlex, Semantic Scholar, "
        "Crossref, arXiv и Europe PMC. Перед повторным использованием полных текстов "
        "проверяйте лицензию конкретной публикации.</i>"
    )
