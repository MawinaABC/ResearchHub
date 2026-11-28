from __future__ import annotations

import asyncio
from urllib.parse import quote

import aiohttp

from bot.models import Paper, SearchFilters, SourceId
from bot.services.providers.base import (
    BaseProvider,
    ProviderError,
    clean_text,
    detect_is_review,
    normalize_doi,
)


class SemanticScholarProvider(BaseProvider):
    source_id = SourceId.SEMANTIC_SCHOLAR
    source_name = "Semantic Scholar"
    SEARCH_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
    REC_URL = "https://api.semanticscholar.org/recommendations/v1/papers/forpaper"
    FIELDS = (
        "paperId,title,abstract,year,citationCount,authors,venue,"
        "externalIds,openAccessPdf,url,publicationTypes"
    )

    async def search(
        self,
        query: str,
        filters: SearchFilters,
        session: aiohttp.ClientSession,
        limit: int = 20,
    ) -> list[Paper]:
        params: dict[str, str] = {
            "query": query.strip(),
            "limit": str(min(max(limit, 5), 40)),
            "fields": self.FIELDS,
        }

        if filters.year_from and filters.year_to:
            params["year"] = f"{filters.year_from}-{filters.year_to}"
        elif filters.year_from:
            params["year"] = f"{filters.year_from}-"
        elif filters.year_to:
            params["year"] = f"-{filters.year_to}"

        if filters.min_citations > 0:
            params["minCitationCount"] = str(filters.min_citations)

        if filters.only_pdf:
            params["openAccessPdf"] = ""

        if filters.only_reviews:
            params["publicationTypes"] = "Review"

        data = await self._get_with_retry(self.SEARCH_URL, params, session)
        items = data.get("data") or []
        return [
            paper
            for rank, item in enumerate(items)
            if (paper := self._parse_paper(item, rank)) is not None
        ]

    async def recommend_for_paper(
        self,
        identifier: str,
        session: aiohttp.ClientSession,
        limit: int = 12,
    ) -> list[Paper]:
        """
        Fetches recommended similar papers using S2 paperId, 'DOI:...', or 'ARXIV:...'.
        """
        encoded_id = quote(identifier, safe=":")
        url = f"{self.REC_URL}/{encoded_id}"
        params = {
            "fields": self.FIELDS,
            "limit": str(min(limit, 20)),
        }
        try:
            data = await self._get_with_retry(url, params, session)
        except ProviderError:
            return []

        items = data.get("recommendedPapers") or []
        return [
            paper
            for rank, item in enumerate(items)
            if (paper := self._parse_paper(item, rank)) is not None
        ]

    async def _get_with_retry(
        self,
        url: str,
        params: dict[str, str],
        session: aiohttp.ClientSession,
    ) -> dict:
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        for attempt in range(2):
            try:
                async with session.get(
                    url,
                    params=params,
                    headers={"User-Agent": self.user_agent},
                    timeout=timeout,
                ) as resp:
                    if resp.status == 429:
                        if attempt == 0:
                            await asyncio.sleep(1.2)
                            continue
                        raise ProviderError("Semantic Scholar: временный лимит запросов (429)")
                    if resp.status == 404:
                        return {}
                    if resp.status != 200:
                        raise ProviderError(f"Semantic Scholar HTTP {resp.status}")
                    return await resp.json(content_type=None)
            except ProviderError:
                raise
            except Exception as exc:
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                raise ProviderError(f"Semantic Scholar недоступен: {type(exc).__name__}") from exc
        return {}

    def _parse_paper(self, item: dict, rank: int) -> Paper | None:
        title = clean_text(item.get("title"))
        if not title:
            return None

        ext_ids = item.get("externalIds") or {}
        doi = normalize_doi(ext_ids.get("DOI"))
        arxiv_id = ext_ids.get("ArXiv")
        if isinstance(arxiv_id, str):
            arxiv_id = arxiv_id.strip() or None
        else:
            arxiv_id = None

        oa_pdf = item.get("openAccessPdf") or {}
        pdf_url = oa_pdf.get("url") if isinstance(oa_pdf, dict) else None
        if not pdf_url and arxiv_id:
            pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"

        authors = [
            name
            for a in (item.get("authors") or [])[:8]
            if isinstance(a, dict) and (name := clean_text(a.get("name")))
        ]

        pub_types = [pt for pt in (item.get("publicationTypes") or []) if isinstance(pt, str)]
        is_review = detect_is_review(title, pub_types)

        year = item.get("year")
        citations = int(item.get("citationCount") or 0)
        venue = clean_text(item.get("venue"))
        abstract = clean_text(item.get("abstract"))

        return Paper(
            title=title,
            authors=authors,
            year=int(year) if isinstance(year, int) else None,
            citations=max(0, citations),
            venue=venue,
            abstract=abstract,
            doi=doi,
            arxiv_id=arxiv_id,
            s2_id=item.get("paperId"),
            url=item.get("url") or (f"https://doi.org/{doi}" if doi else None),
            pdf_url=pdf_url,
            is_review=is_review,
            sources=[self.source_name],
            provider_rank=rank,
        )
