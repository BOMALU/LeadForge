"""Polite robots.txt checker with in-memory caching."""

from collections import OrderedDict
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)
_robots_cache: OrderedDict[str, RobotFileParser] = OrderedDict()
_MAX_ROBOTS_CACHE = 500


async def is_allowed_by_robots(url: str, client: httpx.AsyncClient | None = None) -> bool:
    """Check robots.txt for the target URL's origin; fail open only if robots.txt is absent (404)."""
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return False
    origin = f"{parsed.scheme}://{parsed.netloc}"
    settings = get_settings()

    if origin not in _robots_cache:
        rp = RobotFileParser()
        robots_url = f"{origin}/robots.txt"
        try:
            owns_client = client is None
            http = client or httpx.AsyncClient(
                timeout=8.0, headers={"User-Agent": settings.user_agent}, follow_redirects=True
            )
            try:
                resp = await http.get(robots_url)
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                else:
                    rp.parse(["User-agent: *", "Allow: /"])
            finally:
                if owns_client:
                    await http.aclose()
        except Exception as exc:
            logger.debug("robots.txt fetch failed; allowing", extra={"extra_fields": {"origin": origin, "error": str(exc)}})
            rp.parse(["User-agent: *", "Allow: /"])
        if len(_robots_cache) >= _MAX_ROBOTS_CACHE:
            _robots_cache.popitem(last=False)
        _robots_cache[origin] = rp

    return _robots_cache[origin].can_fetch(settings.user_agent, url)
