"""SearXNG JSON API discovery source with query templates, pagination, rate limiting, and retries."""

import asyncio
from urllib.parse import urlparse

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.discovery.schemas import RawLeadInput

logger = get_logger(__name__)


def build_query_templates(niche: str, locations: list[str], keywords: list[str] | None = None) -> list[str]:
    """Generate search queries from campaign niche, locations, and optional keywords."""
    extra = keywords or ["contact", "services"]
    queries: list[str] = []
    for loc in locations:
        queries.append(f"{niche} {loc}")
        for kw in extra:
            queries.append(f"{niche} {loc} {kw}")
    return queries


async def search_searxng(
    niche: str,
    locations: list[str],
    keywords: list[str] | None = None,
    pages: int = 1,
    rate_limit_seconds: float = 1.0,
    max_retries: int = 2,
    client: httpx.AsyncClient | None = None,
) -> list[RawLeadInput]:
    """Query self-hosted SearXNG JSON API and return RawLeadInput items."""
    settings = get_settings()
    queries = build_query_templates(niche, locations, keywords)
    results: list[RawLeadInput] = []
    seen_urls: set[str] = set()

    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=settings.searxng_timeout_seconds,
        headers={"User-Agent": settings.user_agent},
    )
    try:
        for q_idx, query in enumerate(queries):
            for page in range(1, pages + 1):
                if q_idx > 0 or page > 1:
                    await asyncio.sleep(rate_limit_seconds)
                payload = None
                for attempt in range(max_retries + 1):
                    try:
                        resp = await http.get(
                            f"{settings.searxng_base_url.rstrip('/')}/search",
                            params={"q": query, "format": "json", "pageno": page},
                        )
                        resp.raise_for_status()
                        payload = resp.json()
                        break
                    except Exception as exc:
                        if attempt == max_retries:
                            logger.warning(
                                "SearXNG query failed",
                                extra={"extra_fields": {"query": query, "page": page, "error": str(exc)}},
                            )
                        else:
                            await asyncio.sleep(0.5 * (attempt + 1))
                if not payload:
                    continue
                for item in payload.get("results", []):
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
                            raw_payload={"query": query, "snippet": item.get("content", ""), "url": url},
                        )
                    )
    finally:
        if owns_client:
            await http.aclose()
    return results
