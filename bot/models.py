from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from enum import Enum


class SortMode(str, Enum):
    SMART = "smart"          # Гибридный скоринг: релевантность + цитируемость + свежесть + PDF
    CURATED = "curated"      # Умная подборка: обзоры + классика + свежие тренды
    CITATIONS = "citations"  # По общему числу цитирований
    TRENDING = "trending"    # По скорости набора цитирований в год
    NEWEST = "newest"        # Сначала самые свежие


SORT_LABELS: dict[SortMode, str] = {
    SortMode.SMART: "🎯 Умный рейтинг",
    SortMode.CURATED: "🧭 Подборка (Обзор+База+Тренд)",
    SortMode.CITATIONS: "🔥 По цитированиям",
    SortMode.TRENDING: "📈 В тренде (цит./год)",
    SortMode.NEWEST: "🆕 По новизне",
}


class SourceId(str, Enum):
    OPENALEX = "openalex"
    SEMANTIC_SCHOLAR = "s2"
    CROSSREF = "crossref"
    ARXIV = "arxiv"
    EUROPEPMC = "epmc"


SOURCE_LABELS: dict[SourceId, str] = {
    SourceId.OPENALEX: "OpenAlex",
    SourceId.SEMANTIC_SCHOLAR: "Semantic Scholar",
    SourceId.CROSSREF: "Crossref",
    SourceId.ARXIV: "arXiv",
    SourceId.EUROPEPMC: "Europe PMC",
}


@dataclass(slots=True)
class SearchFilters:
    year_from: int | None = None
    year_to: int | None = None
    min_citations: int = 0
    sort_by: SortMode = SortMode.SMART
    only_pdf: bool = False
    only_reviews: bool = False
    auto_translate: bool = True
    sources: set[SourceId] = field(default_factory=lambda: set(SourceId))

    def clone(self) -> SearchFilters:
        return SearchFilters(
            year_from=self.year_from,
            year_to=self.year_to,
            min_citations=self.min_citations,
            sort_by=self.sort_by,
            only_pdf=self.only_pdf,
            only_reviews=self.only_reviews,
            auto_translate=self.auto_translate,
            sources=set(self.sources),
        )

    def reset(self) -> None:
        self.year_from = None
        self.year_to = None
        self.min_citations = 0
        self.sort_by = SortMode.SMART
        self.only_pdf = False
        self.only_reviews = False
        self.auto_translate = True
        self.sources = set(SourceId)

    def active_count(self) -> int:
        count = 0
        if self.year_from is not None or self.year_to is not None:
            count += 1
        if self.min_citations > 0:
            count += 1
        if self.only_pdf:
            count += 1
        if self.only_reviews:
            count += 1
        if self.sort_by != SortMode.SMART:
            count += 1
        if len(self.sources) != len(SourceId):
            count += 1
        if not self.auto_translate:
            count += 1
        return count

    def year_label(self) -> str:
        if self.year_from and self.year_to:
            if self.year_from == self.year_to:
                return f"{self.year_from}"
            return f"{self.year_from}–{self.year_to}"
        if self.year_from:
            return f"с {self.year_from}"
        if self.year_to:
            return f"до {self.year_to}"
        return "Любой год"

    def summary_tags(self) -> str:
        parts: list[str] = [SORT_LABELS[self.sort_by]]
        if self.year_from or self.year_to:
            parts.append(f"📅 {self.year_label()}")
        if self.min_citations > 0:
            parts.append(f"📊 ≥{self.min_citations} цит.")
        if self.only_pdf:
            parts.append("🔓 Только PDF")
        if self.only_reviews:
            parts.append("📚 Обзоры")
        if len(self.sources) < len(SourceId):
            names = ", ".join(SOURCE_LABELS[s] for s in SourceId if s in self.sources)
            parts.append(f"🗄 {names}")
        return " • ".join(parts)

    def api_cache_key(self, effective_query: str) -> str:
        src = ",".join(sorted(s.value for s in self.sources))
        # Upstream query depends on query, year range, min citations, pdf/review hints, and sort hint
        api_sort = (
            self.sort_by.value
            if self.sort_by in (SortMode.CITATIONS, SortMode.NEWEST)
            else "relevance"
        )
        return (
            f"q={effective_query.lower().strip()}|yf={self.year_from}|yt={self.year_to}"
            f"|mc={self.min_citations}|pdf={int(self.only_pdf)}|rev={int(self.only_reviews)}"
            f"|s={api_sort}|src={src}"
        )


@dataclass(slots=True)
class Paper:
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    citations: int = 0
    venue: str | None = None
    abstract: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    s2_id: str | None = None
    openalex_id: str | None = None
    pmcid: str | None = None
    url: str | None = None
    pdf_url: str | None = None
    is_review: bool = False
    sources: list[str] = field(default_factory=list)
    curated_role: str | None = None
    score: float = 0.0
    provider_rank: int = 99

    def citations_per_year(self, current_year: int | None = None) -> float:
        now_year = current_year or dt.date.today().year
        if not self.year:
            return float(self.citations) * 0.2
        age = max(1, now_year - self.year + 1)
        return self.citations / age

    @property
    def best_url(self) -> str | None:
        if self.url:
            return self.url
        if self.doi:
            return f"https://doi.org/{self.doi}"
        if self.arxiv_id:
            return f"https://arxiv.org/abs/{self.arxiv_id}"
        if self.pdf_url:
            return self.pdf_url
        return None

    def to_bibtex(self) -> str:
        first_author = "author"
        if self.authors:
            tokens = re.findall(r"[A-Za-zА-Яа-яЁё]+", self.authors[0])
            if tokens:
                first_author = tokens[-1].lower()
        year_str = str(self.year or "nd")
        title_word = "work"
        t_tokens = re.findall(r"[A-Za-z0-9]+", self.title.lower())
        for tok in t_tokens:
            if len(tok) > 3 and tok not in {"with", "from", "that", "this", "into", "over"}:
                title_word = tok
                break
        cite_key = f"{first_author}{year_str}{title_word}"
        entry_type = "article" if self.venue or not self.arxiv_id else "misc"
        authors_bib = " and ".join(self.authors[:10]) if self.authors else "Unknown"

        fields: list[tuple[str, str]] = [
            ("title", f"{{{self.title}}}"),
            ("author", f"{{{authors_bib}}}"),
        ]
        if self.year:
            fields.append(("year", f"{{{self.year}}}"))
        if self.venue:
            fields.append(("journal", f"{{{self.venue}}}"))
        if self.doi:
            fields.append(("doi", f"{{{self.doi}}}"))
        if self.arxiv_id and not self.venue:
            fields.append(("eprint", f"{{{self.arxiv_id}}}"))
            fields.append(("archivePrefix", "{arXiv}"))
        if self.best_url:
            fields.append(("url", f"{{{self.best_url}}}"))

        body = ",\n".join(f"  {k} = {v}" for k, v in fields)
        return f"@{entry_type}{{{cite_key},\n{body}\n}}"


@dataclass(slots=True)
class SearchResponse:
    original_query: str
    effective_query: str
    was_translated: bool
    papers: list[Paper]
    total_candidates: int
    source_counts: dict[str, int]
    warnings: list[str]
    filters: SearchFilters
    is_similar_mode: bool = False
    seed_paper_title: str | None = None
