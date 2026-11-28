from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import re
import time
from collections import OrderedDict
from dataclasses import dataclass

import aiohttp

from bot.config import Settings
from bot.models import Paper, SearchFilters, SearchResponse, SortMode, SourceId
from bot.services.providers.arxiv import STOPWORDS, ArxivProvider
from bot.services.providers.base import BaseProvider, ProviderError, title_fingerprint
from bot.services.providers.crossref import CrossrefProvider
from bot.services.providers.europepmc import EuropePMCProvider
from bot.services.providers.openalex import OpenAlexProvider
from bot.services.providers.semantic_scholar import SemanticScholarProvider
from bot.services.translator import QueryTranslator

logger = logging.getLogger(__name__)

WORD_RE = re.compile(r"[a-z0-9а-яё]{2,}")

# Optional inline query modifiers, e.g.:
#   "retrieval augmented generation year:2023-2026 cites:50 +pdf +review"
INLINE_YEAR_RE = re.compile(
    r"\b(?:year|год):(\d{4})(?:\s*-\s*(\d{4})|\+)?\b", re.IGNORECASE
)
INLINE_CITES_RE = re.compile(
    r"\b(?:cites|citations|min|цит):(\d+)\+?\b", re.IGNORECASE
)
INLINE_PDF_RE = re.compile(r"(?:^|\s)\+(?:pdf|oa)(?=\s|$)", re.IGNORECASE)
INLINE_REVIEW_RE = re.compile(r"(?:^|\s)\+(?:review|survey|обзор)(?=\s|$)", re.IGNORECASE)


def parse_inline_modifiers(raw_text: str, base_filters: SearchFilters) -> tuple[str, SearchFilters]:
    """
    Extracts explicit power-user inline modifiers (if any) without altering normal topic text.
    """
    filters = base_filters.clone()
    text = raw_text.strip()

    year_match = INLINE_YEAR_RE.search(text)
    if year_match:
        y1 = int(year_match.group(1))
        y2 = year_match.group(2)
        matched_str = year_match.group(0)
        filters.year_from = y1
        if y2:
            filters.year_to = int(y2)
        elif matched_str.endswith("+"):
            filters.year_to = None
        else:
            filters.year_to = y1
        text = text[: year_match.start()] + " " + text[year_match.end() :]

    cites_match = INLINE_CITES_RE.search(text)
    if cites_match:
        filters.min_citations = int(cites_match.group(1))
        text = text[: cites_match.start()] + " " + text[cites_match.end() :]

    if INLINE_PDF_RE.search(text):
        filters.only_pdf = True
        text = INLINE_PDF_RE.sub(" ", text)

    if INLINE_REVIEW_RE.search(text):
        filters.only_reviews = True
        text = INLINE_REVIEW_RE.sub(" ", text)

    clean_query = " ".join(text.split())
    return clean_query, filters


@dataclass(slots=True)
class _CacheEntry:
    papers: list[Paper]
    source_counts: dict[str, int]
    warnings: list[str]
    created_at: float


class ResearchAggregator:
    """
    Keyless multi-source scholarly search & curation engine.
    Queries OpenAlex, Semantic Scholar, Crossref, arXiv, and Europe PMC in parallel,
    merges duplicates across databases, enforces hybrid filters, and scores/curates results.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.translator = QueryTranslator(user_agent=settings.user_agent)

        self.openalex = OpenAlexProvider(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout,
            api_key=settings.openalex_api_key,
        )
        self.s2 = SemanticScholarProvider(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout,
        )
        self.crossref = CrossrefProvider(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout,
        )
        self.arxiv = ArxivProvider(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout,
        )
        self.europepmc = EuropePMCProvider(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout,
        )

        self._providers: dict[SourceId, BaseProvider] = {
            SourceId.OPENALEX: self.openalex,
            SourceId.SEMANTIC_SCHOLAR: self.s2,
            SourceId.CROSSREF: self.crossref,
            SourceId.ARXIV: self.arxiv,
            SourceId.EUROPEPMC: self.europepmc,
        }
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._max_cache = 128

    async def search_papers(
        self,
        raw_query: str,
        user_filters: SearchFilters,
        session: aiohttp.ClientSession,
        *,
        force_refresh: bool = False,
    ) -> SearchResponse:
        clean_query, effective_filters = parse_inline_modifiers(raw_query, user_filters)
        if not clean_query:
            clean_query = raw_query.strip()

        if effective_filters.auto_translate:
            effective_query, was_translated = await self.translator.translate_to_english(
                clean_query, session
            )
        else:
            effective_query, was_translated = clean_query, False

        active_sources = effective_filters.sources or set(SourceId)
        cache_key = effective_filters.api_cache_key(effective_query)

        cached = None if force_refresh else self._get_cached(cache_key)
        if cached is not None:
            merged_pool = [self._clone_paper(p) for p in cached.papers]
            source_counts = dict(cached.source_counts)
            warnings = list(cached.warnings)
        else:
            raw_batches, source_counts, warnings = await self._fetch_all_sources(
                effective_query, effective_filters, active_sources, session
            )
            merged_pool = self.deduplicate_and_merge(raw_batches)
            self._put_cached(cache_key, merged_pool, source_counts, warnings)
            merged_pool = [self._clone_paper(p) for p in merged_pool]

        total_candidates = len(merged_pool)
        filtered = self.apply_hybrid_filters(merged_pool, effective_filters)
        ranked = self.rank_and_curate(filtered, effective_query, effective_filters)

        return SearchResponse(
            original_query=clean_query,
            effective_query=effective_query,
            was_translated=was_translated,
            papers=ranked[:50],
            total_candidates=total_candidates,
            source_counts=source_counts,
            warnings=warnings,
            filters=effective_filters,
        )

    async def find_similar_papers(
        self,
        seed: Paper,
        user_filters: SearchFilters,
        session: aiohttp.ClientSession,
    ) -> SearchResponse:
        tasks: list[asyncio.Task[list[Paper]]] = []

        # 1. Semantic Scholar Recommendations API (supports paperId, DOI:..., ARXIV:...)
        s2_identifier: str | None = None
        if seed.s2_id:
            s2_identifier = seed.s2_id
        elif seed.doi:
            s2_identifier = f"DOI:{seed.doi}"
        elif seed.arxiv_id:
            s2_identifier = f"ARXIV:{seed.arxiv_id}"

        if s2_identifier:
            tasks.append(
                asyncio.create_task(
                    self.s2.recommend_for_paper(s2_identifier, session, limit=15)
                )
            )

        # 2. OpenAlex related_works graph
        if seed.openalex_id:
            tasks.append(
                asyncio.create_task(
                    self.openalex.fetch_related(seed.openalex_id, session, limit=15)
                )
            )

        batches: list[list[Paper]] = []
        if tasks:
            done = await asyncio.gather(*tasks, return_exceptions=True)
            for res in done:
                if isinstance(res, list) and res:
                    batches.append(res)

        merged = self.deduplicate_and_merge(batches)

        # Fallback: if graph recommendations returned nothing, search key terms from seed title
        if not merged:
            fallback_filters = SearchFilters(
                only_pdf=user_filters.only_pdf,
                min_citations=user_filters.min_citations,
                year_from=user_filters.year_from,
                year_to=user_filters.year_to,
                sort_by=SortMode.SMART,
            )
            fallback_resp = await self.search_papers(seed.title, fallback_filters, session)
            merged = fallback_resp.papers

        # Exclude the seed paper itself
        seed_fp = title_fingerprint(seed.title)
        seed_doi = seed.doi
        cleaned: list[Paper] = []
        for p in merged:
            if seed_doi and p.doi and p.doi == seed_doi:
                continue
            if title_fingerprint(p.title) == seed_fp:
                continue
            cleaned.append(p)

        # Apply PDF / citation / year filters if active
        sim_filters = user_filters.clone()
        sim_filters.only_reviews = False  # Similar papers shouldn't silently drop non-reviews unless desired
        filtered = self.apply_hybrid_filters(cleaned, sim_filters)
        if not filtered and cleaned:
            # If user's strict year/citation filter wiped out all graph neighbors, fall back to unfiltered neighbors
            sim_filters = SearchFilters(sort_by=SortMode.SMART)
            filtered = cleaned

        ranked = self.rank_and_curate(filtered, seed.title, sim_filters)
        source_counts: dict[str, int] = {}
        for p in ranked:
            for s in p.sources:
                source_counts[s] = source_counts.get(s, 0) + 1

        return SearchResponse(
            original_query=seed.title,
            effective_query=seed.title,
            was_translated=False,
            papers=ranked[:30],
            total_candidates=len(cleaned),
            source_counts=source_counts,
            warnings=[],
            filters=sim_filters,
            is_similar_mode=True,
            seed_paper_title=seed.title,
        )

    async def _fetch_all_sources(
        self,
        query: str,
        filters: SearchFilters,
        sources: set[SourceId],
        session: aiohttp.ClientSession,
    ) -> tuple[list[list[Paper]], dict[str, int], list[str]]:
        ordered_sources = [s for s in SourceId if s in sources]

        async def _run_one(src_id: SourceId) -> tuple[SourceId, list[Paper], str | None]:
            provider = self._providers[src_id]
            try:
                papers = await provider.search(
                    query=query,
                    filters=filters,
                    session=session,
                    limit=self.settings.results_per_source,
                )
                return src_id, papers, None
            except ProviderError as exc:
                logger.info("Provider %s warning: %s", provider.source_name, exc)
                return src_id, [], str(exc)
            except Exception as exc:
                logger.warning("Unexpected error in %s: %s", provider.source_name, exc)
                return src_id, [], f"{provider.source_name}: ошибка соединения"

        results = await asyncio.gather(*(_run_one(s) for s in ordered_sources))

        batches: list[list[Paper]] = []
        source_counts: dict[str, int] = {}
        warnings: list[str] = []
        for src_id, papers, err in results:
            name = self._providers[src_id].source_name
            if err:
                warnings.append(err)
            else:
                source_counts[name] = len(papers)
                if papers:
                    batches.append(papers)

        return batches, source_counts, warnings

    @staticmethod
    def deduplicate_and_merge(batches: list[list[Paper]]) -> list[Paper]:
        merged_list: list[Paper] = []
        by_doi: dict[str, Paper] = {}
        by_arxiv: dict[str, Paper] = {}
        by_title: dict[str, Paper] = {}

        for batch in batches:
            for item in batch:
                fp = title_fingerprint(item.title)
                if not fp:
                    continue

                existing: Paper | None = None
                if item.doi and item.doi in by_doi:
                    existing = by_doi[item.doi]
                elif item.arxiv_id and item.arxiv_id in by_arxiv:
                    existing = by_arxiv[item.arxiv_id]
                elif fp in by_title:
                    existing = by_title[fp]

                if existing is None:
                    merged_list.append(item)
                    if item.doi:
                        by_doi[item.doi] = item
                    if item.arxiv_id:
                        by_arxiv[item.arxiv_id] = item
                    by_title[fp] = item
                else:
                    ResearchAggregator._merge_into(existing, item)
                    if existing.doi:
                        by_doi[existing.doi] = existing
                    if existing.arxiv_id:
                        by_arxiv[existing.arxiv_id] = existing

        return merged_list

    @staticmethod
    def _merge_into(target: Paper, incoming: Paper) -> None:
        target.citations = max(target.citations, incoming.citations)
        target.provider_rank = min(target.provider_rank, incoming.provider_rank)
        target.is_review = target.is_review or incoming.is_review

        if not target.year and incoming.year:
            target.year = incoming.year
        if not target.doi and incoming.doi:
            target.doi = incoming.doi
        if not target.arxiv_id and incoming.arxiv_id:
            target.arxiv_id = incoming.arxiv_id
        if not target.s2_id and incoming.s2_id:
            target.s2_id = incoming.s2_id
        if not target.openalex_id and incoming.openalex_id:
            target.openalex_id = incoming.openalex_id
        if not target.pmcid and incoming.pmcid:
            target.pmcid = incoming.pmcid
        if not target.pdf_url and incoming.pdf_url:
            target.pdf_url = incoming.pdf_url
        if not target.url and incoming.url:
            target.url = incoming.url
        if (not target.venue or target.venue.startswith("arXiv")) and incoming.venue and not incoming.venue.startswith("arXiv"):
            target.venue = incoming.venue
        if len(incoming.authors) > len(target.authors):
            target.authors = incoming.authors
        if incoming.abstract and (not target.abstract or len(incoming.abstract) > len(target.abstract)):
            target.abstract = incoming.abstract

        for src in incoming.sources:
            if src not in target.sources:
                target.sources.append(src)

    @staticmethod
    def apply_hybrid_filters(papers: list[Paper], filters: SearchFilters) -> list[Paper]:
        out: list[Paper] = []
        for p in papers:
            if filters.year_from is not None:
                if p.year is None or p.year < filters.year_from:
                    continue
            if filters.year_to is not None:
                if p.year is None or p.year > filters.year_to:
                    continue
            if filters.min_citations > 0 and p.citations < filters.min_citations:
                continue
            if filters.only_pdf and not p.pdf_url:
                continue
            if filters.only_reviews and not p.is_review:
                continue
            out.append(p)
        return out

    def rank_and_curate(
        self,
        papers: list[Paper],
        query: str,
        filters: SearchFilters,
    ) -> list[Paper]:
        current_year = dt.date.today().year
        query_tokens = [
            tok for tok in WORD_RE.findall(query.lower()) if tok not in STOPWORDS
        ]
        if not query_tokens:
            query_tokens = WORD_RE.findall(query.lower())
        norm_phrase = " ".join(query_tokens)

        for p in papers:
            p.curated_role = None
            p.score = self._compute_smart_score(p, query_tokens, norm_phrase, current_year)

        if filters.sort_by == SortMode.CITATIONS:
            return sorted(papers, key=lambda p: (p.citations, p.score), reverse=True)

        if filters.sort_by == SortMode.NEWEST:
            return sorted(
                papers,
                key=lambda p: (p.year or 0, p.score, p.citations),
                reverse=True,
            )

        if filters.sort_by == SortMode.TRENDING:
            return sorted(
                papers,
                key=lambda p: (p.citations_per_year(current_year), p.score),
                reverse=True,
            )

        if filters.sort_by == SortMode.CURATED:
            return self._build_curated_pack(papers, current_year)

        return sorted(papers, key=lambda p: p.score, reverse=True)

    @staticmethod
    def _compute_smart_score(
        paper: Paper,
        query_tokens: list[str],
        norm_phrase: str,
        current_year: int,
    ) -> float:
        title_low = paper.title.lower()
        abs_low = (paper.abstract or "").lower()

        # 1. Lexical & engine rank relevance (0.0 .. ~1.1)
        relevance = 0.0
        if query_tokens:
            title_hits = sum(1 for tok in query_tokens if tok in title_low)
            abs_hits = sum(1 for tok in query_tokens if tok in abs_low)
            relevance += 0.50 * (title_hits / len(query_tokens))
            relevance += 0.20 * (abs_hits / len(query_tokens))
            if len(query_tokens) >= 2 and norm_phrase in " ".join(WORD_RE.findall(title_low)):
                relevance += 0.25
        else:
            relevance = 0.5

        # Provider native search rank bonus
        relevance += 0.30 / (1.0 + 0.25 * paper.provider_rank)
        # Cross-source agreement bonus
        relevance += 0.08 * max(0, len(paper.sources) - 1)

        # 2. Citation impact & velocity, gated by relevance so off-topic giants don't dominate
        cite_log = math.log10(paper.citations + 1) * 0.18
        vel_log = math.log10(paper.citations_per_year(current_year) + 1.0) * 0.14
        impact = (cite_log + vel_log) * (0.30 + 0.70 * min(relevance, 1.0))

        # 3. Completeness & freshness tie-breakers
        extras = 0.0
        if paper.pdf_url:
            extras += 0.07
        if paper.abstract and len(paper.abstract) >= 120:
            extras += 0.05
        if paper.year and paper.year >= current_year - 3:
            extras += 0.05

        return relevance + impact + extras

    @staticmethod
    def _build_curated_pack(papers: list[Paper], current_year: int) -> list[Paper]:
        """
        Selects a structured reading pack for entering any topic:
        - Up to 2 Survey / Review papers (to grasp the big picture)
        - Up to 2 Foundational Classics (highest citation landmarks)
        - Up to 2 Recent Trending works (last 3 years, highest citation velocity / score)
        Followed by the remaining papers sorted by smart score.
        """
        if not papers:
            return []

        by_smart = sorted(papers, key=lambda p: p.score, reverse=True)
        picked: list[Paper] = []
        picked_ids: set[int] = set()

        # 1. Surveys / Reviews
        reviews = [p for p in by_smart if p.is_review]
        for p in reviews[:2]:
            p.curated_role = "📚 Обзор"
            picked.append(p)
            picked_ids.add(id(p))

        # 2. Foundational high-citation classics (established works older than recent_cutoff)
        recent_cutoff = current_year - 2
        top_relevant_pool = by_smart[: max(10, len(by_smart) // 2)]
        classics = sorted(
            (
                p
                for p in top_relevant_pool
                if id(p) not in picked_ids
                and p.citations >= 10
                and (p.year is None or p.year < recent_cutoff)
            ),
            key=lambda p: p.citations,
            reverse=True,
        )
        for p in classics[:2]:
            p.curated_role = "🏛 База / Классика"
            picked.append(p)
            picked_ids.add(id(p))

        # 3. Recent trending breakthroughs (last 3 years)
        trending = sorted(
            (
                p
                for p in by_smart
                if id(p) not in picked_ids and (p.year or 0) >= recent_cutoff
            ),
            key=lambda p: (p.citations_per_year(current_year) * 0.6 + p.score),
            reverse=True,
        )
        for p in trending[:2]:
            p.curated_role = "🚀 Свежий тренд"
            picked.append(p)
            picked_ids.add(id(p))

        # Append the rest by smart score
        for p in by_smart:
            if id(p) not in picked_ids:
                picked.append(p)

        return picked

    def _get_cached(self, key: str) -> _CacheEntry | None:
        entry = self._cache.get(key)
        if entry is None:
            return None
        if time.monotonic() - entry.created_at > self.settings.cache_ttl_seconds:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return entry

    def _put_cached(
        self,
        key: str,
        papers: list[Paper],
        source_counts: dict[str, int],
        warnings: list[str],
    ) -> None:
        self._cache[key] = _CacheEntry(
            papers=[self._clone_paper(p) for p in papers],
            source_counts=dict(source_counts),
            warnings=list(warnings),
            created_at=time.monotonic(),
        )
        self._cache.move_to_end(key)
        while len(self._cache) > self._max_cache:
            self._cache.popitem(last=False)

    @staticmethod
    def _clone_paper(p: Paper) -> Paper:
        return Paper(
            title=p.title,
            authors=list(p.authors),
            year=p.year,
            citations=p.citations,
            venue=p.venue,
            abstract=p.abstract,
            doi=p.doi,
            arxiv_id=p.arxiv_id,
            s2_id=p.s2_id,
            openalex_id=p.openalex_id,
            pmcid=p.pmcid,
            url=p.url,
            pdf_url=p.pdf_url,
            is_review=p.is_review,
            sources=list(p.sources),
            curated_role=p.curated_role,
            score=p.score,
            provider_rank=p.provider_rank,
        )
