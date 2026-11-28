from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
import xml.etree.ElementTree as ET

import aiohttp

from bot.models import Paper, SearchFilters, SortMode, SourceId
from bot.services.providers.base import (
    BaseProvider,
    ProviderError,
    clean_text,
    detect_is_review,
    normalize_doi,
)

ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}

STOPWORDS = {
    "a", "an", "the", "of", "in", "on", "for", "to", "and", "or", "with",
    "by", "from", "at", "as", "into", "about", "using", "based", "via",
    "и", "в", "на", "по", "для", "с", "из", "от", "о", "об", "при",
}

TOKEN_RE = re.compile(r"[A-Za-z0-9А-Яа-яЁё]{2,}")


class ArxivProvider(BaseProvider):
    source_id = SourceId.ARXIV
    source_name = "arXiv"
    BASE_URL = "https://export.arxiv.org/api/query"

    # Respect arXiv Terms of Use: max 1 request per 3 seconds globally
    _rate_lock = asyncio.Lock()
    _last_request_ts: float = 0.0
    MIN_INTERVAL = 3.0

    async def search(
        self,
        query: str,
        filters: SearchFilters,
        session: aiohttp.ClientSession,
        limit: int = 20,
    ) -> list[Paper]:
        search_expr = self._build_query(query, filters)
        if not search_expr:
            return []

        sort_by = "submittedDate" if filters.sort_by == SortMode.NEWEST else "relevance"
        params = {
            "search_query": search_expr,
            "start": "0",
            "max_results": str(min(max(limit, 5), 30)),
            "sortBy": sort_by,
            "sortOrder": "descending",
        }

        xml_text = await self._throttled_get(params, session)
        return self._parse_feed(xml_text)

    def _build_query(self, raw_query: str, filters: SearchFilters) -> str:
        tokens = [
            tok.lower()
            for tok in TOKEN_RE.findall(raw_query)
            if tok.lower() not in STOPWORDS
        ]
        if not tokens:
            tokens = [tok.lower() for tok in TOKEN_RE.findall(raw_query)]
        if not tokens:
            return ""

        # Keep up to 6 distinct keywords joined by AND for accurate arXiv matching
        seen: list[str] = []
        for tok in tokens:
            if tok not in seen:
                seen.append(tok)
            if len(seen) >= 6:
                break

        core = " AND ".join(f"all:{tok}" for tok in seen)
        parts = [f"({core})"]

        if filters.only_reviews:
            parts.append("(ti:survey OR ti:review OR ti:overview)")

        if filters.year_from is not None or filters.year_to is not None:
            y_from = filters.year_from or 1991
            y_to = filters.year_to or dt.date.today().year
            parts.append(f"submittedDate:[{y_from}01010000 TO {y_to}12312359]")

        return " AND ".join(parts)

    async def _throttled_get(
        self,
        params: dict[str, str],
        session: aiohttp.ClientSession,
    ) -> str:
        async with self._rate_lock:
            elapsed = time.monotonic() - ArxivProvider._last_request_ts
            if elapsed < self.MIN_INTERVAL:
                await asyncio.sleep(self.MIN_INTERVAL - elapsed)

            timeout = aiohttp.ClientTimeout(total=max(self.timeout, 12.0))
            try:
                async with session.get(
                    self.BASE_URL,
                    params=params,
                    headers={"User-Agent": self.user_agent},
                    timeout=timeout,
                ) as resp:
                    ArxivProvider._last_request_ts = time.monotonic()
                    if resp.status != 200:
                        raise ProviderError(f"arXiv HTTP {resp.status}")
                    return await resp.text()
            except ProviderError:
                raise
            except Exception as exc:
                ArxivProvider._last_request_ts = time.monotonic()
                raise ProviderError(f"arXiv недоступен: {type(exc).__name__}") from exc

    def _parse_feed(self, xml_text: str) -> list[Paper]:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise ProviderError("Ошибка чтения XML ответа arXiv") from exc

        papers: list[Paper] = []
        for rank, entry in enumerate(root.findall("atom:entry", ATOM_NS)):
            title = clean_text(entry.findtext("atom:title", default="", namespaces=ATOM_NS))
            if not title or title.lower() == "error":
                continue

            raw_id = (entry.findtext("atom:id", default="", namespaces=ATOM_NS) or "").strip()
            id_match = re.search(r"arxiv\.org/abs/([^?#]+?)(?:v\d+)?/?$", raw_id)
            arxiv_id = id_match.group(1) if id_match else None

            published = (entry.findtext("atom:published", default="", namespaces=ATOM_NS) or "").strip()
            year: int | None = None
            if len(published) >= 4 and published[:4].isdigit():
                year = int(published[:4])

            authors: list[str] = []
            for author_el in entry.findall("atom:author", ATOM_NS)[:8]:
                name = clean_text(author_el.findtext("atom:name", default="", namespaces=ATOM_NS))
                if name:
                    authors.append(name)

            summary = clean_text(entry.findtext("atom:summary", default="", namespaces=ATOM_NS))
            doi = normalize_doi(entry.findtext("arxiv:doi", default="", namespaces=ATOM_NS))
            journal_ref = clean_text(
                entry.findtext("arxiv:journal_ref", default="", namespaces=ATOM_NS)
            )
            prim_cat_el = entry.find("arxiv:primary_category", ATOM_NS)
            cat = prim_cat_el.attrib.get("term") if prim_cat_el is not None else None
            venue = journal_ref or (f"arXiv ({cat})" if cat else "arXiv")

            pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None
            abs_url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else (raw_id or None)

            papers.append(
                Paper(
                    title=title,
                    authors=authors,
                    year=year,
                    citations=0,
                    venue=venue,
                    abstract=summary,
                    doi=doi,
                    arxiv_id=arxiv_id,
                    url=abs_url,
                    pdf_url=pdf_url,
                    is_review=detect_is_review(title),
                    sources=[self.source_name],
                    provider_rank=rank,
                )
            )
        return papers
