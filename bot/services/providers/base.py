from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod

import aiohttp

from bot.models import Paper, SearchFilters, SourceId

TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")
NON_ALNUM_RE = re.compile(r"[^a-z0-9а-яё]+")
REVIEW_PATTERNS = re.compile(
    r"\b(survey|systematic\s+review|literature\s+review|scoping\s+review|"
    r"meta-analysis|meta\s+analysis|comprehensive\s+review|a\s+review\s+of|"
    r"state\s+of\s+the\s+art|state-of-the-art\s+review|overview\s+of|"
    r"обзор|мета-анализ|систематический\s+обзор)\b",
    re.IGNORECASE,
)
REVIEW_SUFFIX_RE = re.compile(r":\s*(a\s+)?(survey|review|overview)\b", re.IGNORECASE)


class ProviderError(Exception):
    """Non-fatal error from a scholarly source."""


def normalize_doi(raw_doi: str | None) -> str | None:
    if not raw_doi:
        return None
    doi = raw_doi.strip()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi:",
        "DOI:",
    ):
        if doi.startswith(prefix):
            doi = doi[len(prefix) :]
    doi = doi.strip().lower()
    return doi if "/" in doi and len(doi) > 5 else None


def clean_text(raw: str | None) -> str | None:
    if not raw:
        return None
    unescaped = html.unescape(raw)
    without_tags = TAG_RE.sub(" ", unescaped)
    compact = WHITESPACE_RE.sub(" ", without_tags).strip()
    # Remove leading "Abstract" prefix often embedded in JATS/Crossref abstracts
    compact = re.sub(r"^(abstract|summary|аннотация)\s*[:.\-—]?\s*", "", compact, flags=re.IGNORECASE)
    return compact or None


def title_fingerprint(title: str) -> str:
    lowered = html.unescape(title).lower()
    return NON_ALNUM_RE.sub("", lowered)


def detect_is_review(title: str, pub_types: list[str] | None = None) -> bool:
    if pub_types:
        for pt in pub_types:
            pt_l = pt.lower()
            if "review" in pt_l or "survey" in pt_l or "meta-analysis" in pt_l:
                return True
    if REVIEW_PATTERNS.search(title) or REVIEW_SUFFIX_RE.search(title):
        return True
    return False


def reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str | None:
    if not inverted_index or not isinstance(inverted_index, dict):
        return None
    positions: dict[int, str] = {}
    max_pos = -1
    for word, pos_list in inverted_index.items():
        if not isinstance(pos_list, list):
            continue
        for pos in pos_list:
            if isinstance(pos, int) and 0 <= pos < 3000:
                positions[pos] = word
                if pos > max_pos:
                    max_pos = pos
    if max_pos < 0:
        return None
    words = [positions[i] for i in range(max_pos + 1) if i in positions]
    return clean_text(" ".join(words))


class BaseProvider(ABC):
    source_id: SourceId
    source_name: str

    def __init__(self, user_agent: str, timeout: float = 10.0) -> None:
        self.user_agent = user_agent
        self.timeout = timeout

    @abstractmethod
    async def search(
        self,
        query: str,
        filters: SearchFilters,
        session: aiohttp.ClientSession,
        limit: int = 20,
    ) -> list[Paper]:
        raise NotImplementedError
