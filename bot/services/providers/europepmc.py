from __future__ import annotations

import datetime as dt
import re

import aiohttp

from bot.models import Paper, SearchFilters, SortMode, SourceId
from bot.services.providers.base import (
    BaseProvider,
    ProviderError,
    clean_text,
    detect_is_review,
    normalize_doi,
)

SPECIAL_LUCENE_RE = re.compile(r'[:()\[\]{}"\'~*?\\^]+')


class EuropePMCProvider(BaseProvider):
    source_id = SourceId.EUROPEPMC
    source_name = "Europe PMC"
    BASE_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

    async def search(
        self,
        query: str,
        filters: SearchFilters,
        session: aiohttp.ClientSession,
        limit: int = 20,
    ) -> list[Paper]:
        safe_q = SPECIAL_LUCENE_RE.sub(" ", query).strip()
        safe_q = " ".join(safe_q.split())
        if not safe_q:
            return []

        clauses = [f"({safe_q})"]
        if filters.year_from is not None or filters.year_to is not None:
            y_from = filters.year_from or 1900
            y_to = filters.year_to or dt.date.today().year
            clauses.append(f"(PUB_YEAR:[{y_from} TO {y_to}])")
        if filters.only_pdf:
            clauses.append("(OPEN_ACCESS:y AND HAS_PDF:y)")
        if filters.only_reviews:
            clauses.append('(PUB_TYPE:"Review" OR TITLE:survey OR TITLE:review)')

        params: dict[str, str] = {
            "query": " AND ".join(clauses),
            "format": "json",
            "resultType": "core",
            "pageSize": str(min(max(limit, 5), 30)),
        }
        if filters.sort_by == SortMode.CITATIONS:
            params["sort"] = "CITED desc"
        elif filters.sort_by == SortMode.NEWEST:
            params["sort"] = "P_PDATE_D desc"

        timeout = aiohttp.ClientTimeout(total=self.timeout)
        try:
            async with session.get(
                self.BASE_URL,
                params=params,
                headers={"User-Agent": self.user_agent},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    raise ProviderError(f"Europe PMC HTTP {resp.status}")
                payload = await resp.json(content_type=None)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"Europe PMC недоступен: {type(exc).__name__}") from exc

        results = (payload.get("resultList") or {}).get("result") or []
        return [
            paper
            for rank, item in enumerate(results)
            if (paper := self._parse_item(item, rank)) is not None
        ]

    def _parse_item(self, item: dict, rank: int) -> Paper | None:
        title = clean_text(item.get("title"))
        if not title:
            return None
        title = title.rstrip(".")

        doi = normalize_doi(item.get("doi"))
        pmcid = (item.get("pmcid") or "").strip() or None
        pmid = (item.get("pmid") or "").strip() or None

        pub_year_str = str(item.get("pubYear") or "").strip()
        year = int(pub_year_str) if pub_year_str.isdigit() else None
        citations = int(item.get("citedByCount") or 0)

        authors: list[str] = []
        author_list = (item.get("authorList") or {}).get("author") or []
        if author_list:
            for a in author_list[:8]:
                if isinstance(a, dict) and (fn := clean_text(a.get("fullName"))):
                    authors.append(fn)
        elif item.get("authorString"):
            authors = [
                a.strip()
                for a in str(item["authorString"]).rstrip(".").split(",")[:8]
                if a.strip()
            ]

        journal_info = (item.get("journalInfo") or {}).get("journal") or {}
        venue = clean_text(journal_info.get("title") or item.get("journalTitle"))
        abstract = clean_text(item.get("abstractText"))

        pdf_url = self._extract_pdf_url(item, pmcid)
        url = (
            (f"https://doi.org/{doi}" if doi else None)
            or (f"https://europepmc.org/article/PMC/{pmcid}" if pmcid else None)
            or (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None)
        )

        pub_types = (item.get("pubTypeList") or {}).get("pubType") or []
        pub_types_clean = [pt for pt in pub_types if isinstance(pt, str)]
        is_review = detect_is_review(title, pub_types_clean)

        return Paper(
            title=title,
            authors=authors,
            year=year,
            citations=max(0, citations),
            venue=venue,
            abstract=abstract,
            doi=doi,
            pmcid=pmcid,
            url=url,
            pdf_url=pdf_url,
            is_review=is_review,
            sources=[self.source_name],
            provider_rank=rank,
        )

    @staticmethod
    def _extract_pdf_url(item: dict, pmcid: str | None) -> str | None:
        ft_list = (item.get("fullTextUrlList") or {}).get("fullTextUrl") or []
        for entry in ft_list:
            if not isinstance(entry, dict):
                continue
            style = (entry.get("documentStyle") or "").lower()
            avail = (entry.get("availabilityCode") or "").upper()
            url = entry.get("url") or ""
            if style == "pdf" and avail in {"OA", "F"} and url.startswith("http"):
                return url
        if item.get("isOpenAccess") == "Y" and pmcid:
            return f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmcid}&blobtype=pdf"
        return None
