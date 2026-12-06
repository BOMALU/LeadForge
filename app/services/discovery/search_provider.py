"""Pluggable Search Provider interface with ddgs (default), brave, and searxng implementations."""

import asyncio
from abc import ABC, abstractmethod
from urllib.parse import urlparse

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.discovery.schemas import RawLeadInput
from app.services.discovery.searxng import build_query_templates, search_searxng

logger = get_logger(__name__)


class SearchProvider(ABC):
    """Abstract search provider returning standardized RawLeadInput items."""

    @abstractmethod
    async def search(
        self,
        niche: str,
        locations: list[str],
        keywords: list[str] | None = None,
        pages: int = 1,
        rate_limit_seconds: float = 1.0,
    ) -> list[RawLeadInput]:
        """Run search queries and return normalized RawLeadInput records."""


class SearxngSearchProvider(SearchProvider):
    """Self-hosted SearXNG JSON API provider."""

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client

    async def search(
        self,
        niche: str,
        locations: list[str],
        keywords: list[str] | None = None,
        pages: int = 1,
        rate_limit_seconds: float = 1.0,
    ) -> list[RawLeadInput]:
        return await search_searxng(
            niche=niche,
            locations=locations,
            keywords=keywords,
            pages=pages,
            rate_limit_seconds=rate_limit_seconds,
            client=self.client,
        )


class BraveSearchProvider(SearchProvider):
    """Brave Search REST API provider."""

    BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"

    def __init__(self, api_key: str | None = None, client: httpx.AsyncClient | None = None) -> None:
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.brave_api_key
        self.client = client

    async def search(
        self,
        niche: str,
        locations: list[str],
        keywords: list[str] | None = None,
        pages: int = 1,
        rate_limit_seconds: float = 1.0,
    ) -> list[RawLeadInput]:
        if not self.api_key:
            logger.warning("BRAVE_API_KEY not configured; skipping Brave search")
            return []

        settings = get_settings()
        queries = build_query_templates(niche, locations, keywords)
        results: list[RawLeadInput] = []
        seen_urls: set[str] = set()
        owns_client = self.client is None
        http = self.client or httpx.AsyncClient(timeout=20.0, headers={"User-Agent": settings.user_agent})
        try:
            for idx, query in enumerate(queries):
                if idx > 0 and rate_limit_seconds > 0:
                    await asyncio.sleep(rate_limit_seconds)
                try:
                    resp = await http.get(
                        self.BRAVE_URL,
                        params={"q": query, "count": 20},
                        headers={"Accept": "application/json", "X-Subscription-Token": self.api_key},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                except Exception as exc:
                    logger.warning("Brave search query failed", extra={"extra_fields": {"query": query, "error": str(exc)}})
                    continue
                for item in data.get("web", {}).get("results", []):
                    url = item.get("url")
                    title = (item.get("title") or "").strip()
                    if not url or url in seen_urls or not title:
                        continue
                    seen_urls.add(url)
                    parsed = urlparse(url)
                    results.append(
                        RawLeadInput(
                            source="searxng",
                            source_url=url,
                            business_name=title.split("|")[0].split(" - ")[0].strip()[:255],
                            website_url=f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else url,
                            city=locations[0] if len(locations) == 1 else None,
                            raw_payload={"provider": "brave", "query": query, "snippet": item.get("description", "")},
                        )
                    )
        finally:
            if owns_client:
                await http.aclose()
        return results


class DdgsSearchProvider(SearchProvider):
    """DuckDuckGo Search provider (default, no Docker or API key required)."""

    async def search(
        self,
        niche: str,
        locations: list[str],
        keywords: list[str] | None = None,
        pages: int = 1,
        rate_limit_seconds: float = 1.0,
    ) -> list[RawLeadInput]:
        try:
            from ddgs import DDGS  # type: ignore[import-not-found]
        except ImportError:
            logger.warning("ddgs package not installed; skipping DDGS search")
            return []

        queries = build_query_templates(niche, locations, keywords)
        results: list[RawLeadInput] = []
        seen_urls: set[str] = set()

        def _sync_query(q: str) -> list[dict]:
            with DDGS() as ddgs:
                return list(ddgs.text(q, max_results=15))

        for idx, query in enumerate(queries):
            if idx > 0 and rate_limit_seconds > 0:
                await asyncio.sleep(rate_limit_seconds)
            try:
                rows = await asyncio.to_thread(_sync_query, query)
            except Exception as exc:
                logger.warning("DDGS query failed", extra={"extra_fields": {"query": query, "error": str(exc)}})
                continue
            for item in rows:
                url = item.get("href") or item.get("url")
                title = (item.get("title") or "").strip()
                if not url or url in seen_urls or not title:
                    continue
                seen_urls.add(url)
                parsed = urlparse(url)
                results.append(
                    RawLeadInput(
                        source="searxng",
                        source_url=url,
                        business_name=title.split("|")[0].split(" - ")[0].strip()[:255],
                        website_url=f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else url,
                        city=locations[0] if len(locations) == 1 else None,
                        raw_payload={"provider": "ddgs", "query": query, "snippet": item.get("body", "")},
                    )
                )
        return results


def get_search_provider(provider_name: str | None = None) -> SearchProvider:
    """Factory returning the configured SearchProvider ('ddgs', 'brave', or 'searxng')."""
    name = (provider_name or get_settings().search_provider).strip().lower()
    if name == "brave":
        return BraveSearchProvider()
    if name == "searxng":
        return SearxngSearchProvider()
    return DdgsSearchProvider()
