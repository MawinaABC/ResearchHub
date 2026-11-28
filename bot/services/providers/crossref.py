from __future__ import annotations

import aiohttp

from bot.models import Paper, SearchFilters, SortMode, SourceId
from bot.services.providers.base import (
    BaseProvider,
    ProviderError,
    clean_text,
    detect_is_review,
    normalize_doi,
)


class CrossrefProvider(BaseProvider):
    source_id = SourceId.CROSSREF
    source_name = "Crossref"
    BASE_URL = "https://api.crossref.org/works"

    async def search(
        self,
        query: str,
        filters: SearchFilters,
        session: aiohttp.ClientSession,
        limit: int = 20,
    ) -> list[Paper]:
        q = query.strip()
        if filters.only_reviews:
            q = f"{q} review survey"

        params: dict[str, str] = {
            "query.bibliographic": q,
            "rows": str(min(max(limit, 5), 35)),
            "select": (
                "DOI,title,abstract,author,published,published-print,"
                "published-online,issued,is-referenced-by-count,"
                "container-title,URL,link,type"
            ),
        }

        filter_parts: list[str] = []
        if filters.year_from is not None:
            filter_parts.append(f"from-pub-date:{filters.year_from}")
        if filters.year_to is not None:
            filter_parts.append(f"until-pub-date:{filters.year_to}")
        if filter_parts:
            params["filter"] = ",".join(filter_parts)

        if filters.sort_by == SortMode.CITATIONS:
            params["sort"] = "is-referenced-by-count"
            params["order"] = "desc"
        elif filters.sort_by == SortMode.NEWEST:
            params["sort"] = "published"
            params["order"] = "desc"

        timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with session.get(
                self.BASE_URL,
                params=params,
                headers={"User-Agent": self.user_agent},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    raise ProviderError(f"Crossref HTTP {resp.status}")
                payload = await resp.json(content_type=None)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"Crossref недоступен: {type(exc).__name__}") from exc

        items = (payload.get("message") or {}).get("items") or []
        return [
            paper
            for rank, item in enumerate(items)
            if (paper := self._parse_item(item, rank)) is not None
        ]

    def _parse_item(self, item: dict, rank: int) -> Paper | None:
        item_type = (item.get("type") or "").lower()
        if item_type in {"component", "dataset", "grant", "journal-issue", "journal"}:
            return None

        titles = item.get("title") or []
        title = clean_text(titles[0]) if titles else None
        if not title:
            return None

        doi = normalize_doi(item.get("DOI"))
        year = self._extract_year(item)
        citations = int(item.get("is-referenced-by-count") or 0)

        authors: list[str] = []
        for author in (item.get("author") or [])[:8]:
            if not isinstance(author, dict):
                continue
            given = (author.get("given") or "").strip()
            family = (author.get("family") or author.get("name") or "").strip()
            full = f"{given} {family}".strip()
            if full:
                authors.append(full)

        containers = item.get("container-title") or []
        venue = clean_text(containers[0]) if containers else None
        abstract = clean_text(item.get("abstract"))

        pdf_url = self._extract_open_pdf(item.get("link") or [])
        url = (f"https://doi.org/{doi}" if doi else None) or item.get("URL")
        is_review = detect_is_review(title, [item_type] if item_type else None)

        return Paper(
            title=title,
            authors=authors,
            year=year,
            citations=max(0, citations),
            venue=venue,
            abstract=abstract,
            doi=doi,
            url=url,
            pdf_url=pdf_url,
            is_review=is_review,
            sources=[self.source_name],
            provider_rank=rank,
        )

    @staticmethod
    def _extract_year(item: dict) -> int | None:
        for key in ("published-print", "published-online", "published", "issued"):
            date_obj = item.get(key)
            if not isinstance(date_obj, dict):
                continue
            parts = date_obj.get("date-parts")
            if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
                yr = parts[0][0]
                if isinstance(yr, int) and 1600 <= yr <= 2100:
                    return yr
        return None

    @staticmethod
    def _extract_open_pdf(links: list[dict]) -> str | None:
        open_hosts = (
            "arxiv.org",
            "europepmc.org",
            "ncbi.nlm.nih.gov/pmc",
            "biorxiv.org",
            "medrxiv.org",
            "zenodo.org",
            "hal.science",
            "mdpi.com",
            "frontiersin.org",
            "plos.org",
            "bmc",
            "aclanthology.org",
            "openreview.net",
            "jmlr.org",
            "proceedings.mlr.press",
        )
        for link in links:
            if not isinstance(link, dict):
                continue
            app = (link.get("intended-application") or "").lower()
            # Skip gated iThenticate/similarity-checking links
            if app == "similarity-checking":
                continue
            ctype = (link.get("content-type") or "").lower()
            link_url = link.get("URL") or ""
            if not isinstance(link_url, str) or not link_url.startswith("http"):
                continue
            low_url = link_url.lower()
            if ctype == "application/pdf" and any(h in low_url for h in open_hosts):
                return link_url
        return None
