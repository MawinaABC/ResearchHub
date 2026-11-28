from __future__ import annotations

import logging
import re
from collections import OrderedDict

import aiohttp

logger = logging.getLogger(__name__)

CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")


def has_cyrillic(text: str) -> bool:
    return bool(CYRILLIC_RE.search(text))


class QueryTranslator:
    """
    Keyless, LLM-free scientific query translator (RU/any -> EN).
    Uses free public translation & Wikipedia interlanguage endpoints with caching
    and safe fallback to the original query if offline or unavailable.
    """

    def __init__(self, user_agent: str, max_cache: int = 512) -> None:
        self._user_agent = user_agent
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._max_cache = max_cache

    async def translate_to_english(
        self,
        query: str,
        session: aiohttp.ClientSession,
    ) -> tuple[str, bool]:
        cleaned = " ".join(query.strip().split())
        if not cleaned or not has_cyrillic(cleaned):
            return cleaned, False

        cache_key = cleaned.lower()
        if cache_key in self._cache:
            self._cache.move_to_end(cache_key)
            cached = self._cache[cache_key]
            return cached, cached.lower() != cleaned.lower()

        translated = (
            await self._try_wikipedia_langlink(cleaned, session)
            if len(cleaned.split()) <= 3
            else None
        )
        if not translated:
            translated = await self._try_gtx(cleaned, session)
        if not translated:
            translated = await self._try_mymemory(cleaned, session)
        if not translated:
            translated = await self._try_wikipedia_langlink(cleaned, session)

        if translated and not has_cyrillic(translated):
            norm = " ".join(translated.strip().split())
            self._save_cache(cache_key, norm)
            return norm, True

        return cleaned, False

    def _save_cache(self, key: str, value: str) -> None:
        self._cache[key] = value
        self._cache.move_to_end(key)
        while len(self._cache) > self._max_cache:
            self._cache.popitem(last=False)

    async def _try_gtx(self, text: str, session: aiohttp.ClientSession) -> str | None:
        url = "https://translate.googleapis.com/translate_a/single"
        params = {
            "client": "gtx",
            "sl": "auto",
            "tl": "en",
            "dt": "t",
            "q": text,
        }
        try:
            timeout = aiohttp.ClientTimeout(total=3.5)
            async with session.get(
                url,
                params=params,
                headers={"User-Agent": self._user_agent},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                if isinstance(data, list) and data and isinstance(data[0], list):
                    chunks = [seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0]]
                    joined = "".join(chunks).strip()
                    return joined or None
        except Exception as exc:
            logger.debug("GTX translation skipped: %s", exc)
        return None

    async def _try_mymemory(self, text: str, session: aiohttp.ClientSession) -> str | None:
        url = "https://api.mymemory.translated.net/get"
        params = {"q": text[:450], "langpair": "ru|en"}
        try:
            timeout = aiohttp.ClientTimeout(total=4.0)
            async with session.get(
                url,
                params=params,
                headers={"User-Agent": self._user_agent},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                translated = (data.get("responseData") or {}).get("translatedText")
                if isinstance(translated, str) and translated.strip():
                    if "MYMEMORY WARNING" not in translated.upper():
                        return translated.strip()
        except Exception as exc:
            logger.debug("MyMemory translation skipped: %s", exc)
        return None

    async def _try_wikipedia_langlink(self, text: str, session: aiohttp.ClientSession) -> str | None:
        """Resolves exact scientific terms via Russian Wikipedia -> English Wikipedia title."""
        url = "https://ru.wikipedia.org/w/api.php"
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": text,
            "gsrlimit": "1",
            "prop": "langlinks",
            "lllang": "en",
            "format": "json",
        }
        try:
            timeout = aiohttp.ClientTimeout(total=3.5)
            async with session.get(
                url,
                params=params,
                headers={"User-Agent": self._user_agent},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                pages = (data.get("query") or {}).get("pages") or {}
                for page in pages.values():
                    ru_title = (page.get("title") or "").lower()
                    # Only use Wikipedia langlink when the RU article title closely matches the query
                    if text.lower() not in ru_title and ru_title not in text.lower():
                        continue
                    langlinks = page.get("langlinks") or []
                    if langlinks:
                        en_title = langlinks[0].get("*") or langlinks[0].get("title")
                        if en_title:
                            # Remove parenthetical disambiguation, e.g. "Transformer (deep learning)"
                            en_clean = re.sub(r"\s*\([^)]*\)\s*$", "", en_title).strip()
                            return en_clean or None
        except Exception as exc:
            logger.debug("Wikipedia langlink skipped: %s", exc)
        return None
