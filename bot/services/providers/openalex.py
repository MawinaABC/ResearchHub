from __future__ import annotations

import re

import aiohttp

from bot.models import Paper, SearchFilters, SortMode, SourceId
from bot.services.providers.base import (
    BaseProvider,
    ProviderError,
    clean_text,
    detect_is_review,
    normalize_doi,
    reconstruct_openalex_abstract,
)


class OpenAlexProvider(BaseProvider):
    source_id = SourceId.OPENALEX
    source_name = "OpenAlex"
    BASE_URL = "https://api.openalex.org/works"

    def __init__(
        self,
        user_agent: str,
        timeout: float = 10.0,
        api_key: str | None = None,
    ) -> None:
        super().__init__(user_agent=user_agent, timeout=timeout)
        self.api_key = api_key

    async def search(
        self,
        query: str,
        filters: SearchFilters,
        session: aiohttp.ClientSession,
        limit: int = 20,
    ) -> list[Paper]:
        search_q = query.strip()
        if filters.only_reviews:
            search_q = f"{search_q} (survey OR review)"

        filter_parts: list[str] = []
        if filters.year_from is not None:
            filter_parts.append(f"from_publication_date:{filters.year_from}-01-01")
        if filters.year_to is not None:
            filter_parts.append(f"to_publication_date:{filters.year_to}-12-31")
        if filters.min_citations > 0:
            filter_parts.append(f"cited_by_count:>{filters.min_citations - 1}")
        if filters.only_pdf:
            filter_parts.append("is_oa:true")

        params: dict[str, str] = {
            "search": search_q,
            "per-page": str(min(max(limit, 5), 50)),
            "select": (
                "id,doi,display_name,publication_year,cited_by_count,type,"
                "open_access,best_oa_location,primary_location,authorships,"
                "abstract_inverted_index"
            ),
        }
        if filter_parts:
            params["filter"] = ",".join(filter_parts)

        if filters.sort_by == SortMode.CITATIONS:
            params["sort"] = "cited_by_count:desc"
        elif filters.sort_by == SortMode.NEWEST:
            params["sort"] = "publication_date:desc"

        if self.api_key:
            params["api_key"] = self.api_key

        data = await self._request_json(params, session)
        results = data.get("results") or []
        return [
            paper
            for rank, item in enumerate(results)
            if (paper := self._parse_work(item, rank)) is not None
        ]

    async def fetch_related(
        self,
        openalex_id: str,
        session: aiohttp.ClientSession,
        limit: int = 12,
    ) -> list[Paper]:
        short_id = openalex_id.rstrip("/").split("/")[-1]
        if not short_id.startswith("W"):
            return []

        # Step 1: Singleton GET is free in OpenAlex and returns related_works IDs
        work_url = f"{self.BASE_URL}/{short_id}"
        params: dict[str, str] = {"select": "id,related_works"}
        if self.api_key:
            params["api_key"] = self.api_key

        try:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            async with session.get(
                work_url,
                params=params,
                headers={"User-Agent": self.user_agent},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    return []
                work_data = await resp.json(content_type=None)
        except Exception:
            return []

        related_urls = (work_data.get("related_works") or [])[:limit]
        related_ids = [u.rstrip("/").split("/")[-1] for u in related_urls if isinstance(u, str)]
        related_ids = [rid for rid in related_ids if rid.startswith("W")]
        if not related_ids:
            return []

        batch_params: dict[str, str] = {
            "filter": f"openalex:{'|'.join(related_ids)}",
            "per-page": str(len(related_ids)),
            "select": (
                "id,doi,display_name,publication_year,cited_by_count,type,"
                "open_access,best_oa_location,primary_location,authorships,"
                "abstract_inverted_index"
            ),
        }
        if self.api_key:
            batch_params["api_key"] = self.api_key

        try:
            data = await self._request_json(batch_params, session)
        except ProviderError:
            return []

        results = data.get("results") or []
        return [
            paper
            for rank, item in enumerate(results)
            if (paper := self._parse_work(item, rank)) is not None
        ]

    async def _request_json(
        self,
        params: dict[str, str],
        session: aiohttp.ClientSession,
    ) -> dict:
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with session.get(
                self.BASE_URL,
                params=params,
                headers={"User-Agent": self.user_agent},
                timeout=timeout,
            ) as resp:
                if resp.status == 429:
                    raise ProviderError("OpenAlex: превышен дневной лимит бесплатных запросов")
                if resp.status != 200:
                    raise ProviderError(f"OpenAlex HTTP {resp.status}")
                return await resp.json(content_type=None)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"OpenAlex недоступен: {type(exc).__name__}") from exc

    def _parse_work(self, item: dict, rank: int) -> Paper | None:
        title = clean_text(item.get("display_name"))
        if not title:
            return None

        doi = normalize_doi(item.get("doi"))
        oa_id_raw = item.get("id") or ""
        openalex_id = oa_id_raw.rstrip("/").split("/")[-1] or None

        authors: list[str] = []
        for authorship in (item.get("authorships") or [])[:8]:
            author_obj = authorship.get("author") or {}
            name = clean_text(author_obj.get("display_name"))
            if name:
                authors.append(name)

        best_oa = item.get("best_oa_location") or {}
        primary_loc = item.get("primary_location") or {}
        oa_info = item.get("open_access") or {}

        pdf_url = best_oa.get("pdf_url") or primary_loc.get("pdf_url")
        if not pdf_url:
            oa_url = oa_info.get("oa_url") or ""
            if isinstance(oa_url, str) and (
                oa_url.lower().endswith(".pdf") or "arxiv.org/pdf/" in oa_url.lower()
            ):
                pdf_url = oa_url

        source_info = primary_loc.get("source") or best_oa.get("source") or {}
        venue = clean_text(source_info.get("display_name"))

        landing_url = (
            primary_loc.get("landing_page_url")
            or best_oa.get("landing_page_url")
            or (f"https://doi.org/{doi}" if doi else None)
            or oa_id_raw
            or None
        )

        arxiv_id: str | None = None
        for candidate_url in (landing_url, pdf_url, oa_info.get("oa_url")):
            if isinstance(candidate_url, str) and "arxiv.org/" in candidate_url:
                m = re.search(
                    r"arxiv\.org/(?:abs|pdf)/([^?#]+?)(?:v\d+)?(?:\.pdf)?/?$",
                    candidate_url,
                )
                if m:
                    arxiv_id = m.group(1)
                    if not pdf_url:
                        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
                    break

        work_type = item.get("type") or ""
        is_review = detect_is_review(title, [work_type] if work_type else None)
        abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index"))

        year = item.get("publication_year")
        citations = int(item.get("cited_by_count") or 0)

        return Paper(
            title=title,
            authors=authors,
            year=int(year) if isinstance(year, int) else None,
            citations=max(0, citations),
            venue=venue,
            abstract=abstract,
            doi=doi,
            arxiv_id=arxiv_id,
            openalex_id=openalex_id,
            url=landing_url,
            pdf_url=pdf_url,
            is_review=is_review,
            sources=[self.source_name],
            provider_rank=rank,
        )
