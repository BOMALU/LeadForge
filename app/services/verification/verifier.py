"""Orchestrates concurrent website verification checks and stores traceable Evidence."""

import asyncio
from datetime import UTC, datetime

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.lead import Evidence, Lead
from app.services.discovery.robots import is_allowed_by_robots
from app.services.verification.availability import (
    AvailabilityResult,
    check_availability,
)
from app.services.verification.domain_finder import select_official_domain
from app.services.verification.quality import QualitySignals, analyze_website_quality


async def verify_single_lead(
    lead: Lead,
    candidate_urls: list[str] | None = None,
    client: httpx.AsyncClient | None = None,
    skip_network_dns_ssl: bool = False,
    respect_robots: bool = True,
) -> tuple[str | None, str | None, float, AvailabilityResult | None, QualitySignals | None]:
    """Run domain selection, availability, and quality checks for a single lead."""
    urls = candidate_urls or ([lead.official_url] if lead.official_url else [])
    domain, official_url, confidence = select_official_domain(lead.business_name, urls)
    if not official_url:
        return None, None, 0.0, None, None

    if respect_robots:
        allowed = await is_allowed_by_robots(official_url, client=client)
        if not allowed:
            avail = AvailabilityResult(
                url=official_url,
                final_url=official_url,
                dns_resolved=True,
                http_status=None,
                redirect_count=0,
                ssl_valid=None,
                response_time_ms=None,
                html="",
                error="Blocked by robots.txt",
            )
            return domain, official_url, confidence, avail, None

    avail = await check_availability(
        official_url,
        domain=domain,
        client=client,
        skip_network_dns_ssl=skip_network_dns_ssl,
    )
    quality = analyze_website_quality(avail.html, avail.final_url, avail.response_time_ms) if avail.html else None
    return domain, avail.final_url or official_url, confidence, avail, quality


async def verify_leads_batch(
    db: Session,
    leads: list[Lead],
    concurrency: int = 5,
    client: httpx.AsyncClient | None = None,
    skip_network_dns_ssl: bool = False,
    respect_robots: bool = True,
) -> dict[int, str]:
    """
    Verify a batch of leads concurrently and persist Evidence rows.
    Returns mapping of lead_id -> fetched HTML (in-memory for immediate enrichment).
    """
    settings = get_settings()
    semaphore = asyncio.Semaphore(concurrency)
    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": settings.user_agent},
    )
    html_by_lead: dict[int, str] = {}

    async def _run(lead: Lead):
        async with semaphore:
            return lead, await verify_single_lead(
                lead,
                client=http,
                skip_network_dns_ssl=skip_network_dns_ssl,
                respect_robots=respect_robots,
            )

    try:
        results = await asyncio.gather(*[_run(l) for l in leads])
    finally:
        if owns_client:
            await http.aclose()

    now = datetime.now(UTC)
    from sqlalchemy import delete

    for lead, (domain, official_url, confidence, avail, quality) in results:
        if domain:
            lead.official_domain = domain
        if official_url:
            lead.official_url = official_url
        lead.domain_confidence = confidence
        lead.status = "verified"

        # Replace prior evidence for idempotent reruns
        db.execute(delete(Evidence).where(Evidence.lead_id == lead.id))

        if official_url:
            db.add(
                Evidence(
                    lead_id=lead.id,
                    check_type="domain",
                    url=official_url,
                    signals={"domain": domain, "confidence": confidence},
                    observed_at=now,
                )
            )
        if avail is not None:
            db.add(
                Evidence(
                    lead_id=lead.id,
                    check_type="availability",
                    url=avail.final_url,
                    http_status=avail.http_status,
                    ssl_valid=avail.ssl_valid,
                    response_time_ms=avail.response_time_ms,
                    dns_resolved=avail.dns_resolved,
                    snippet=avail.error,
                    signals={"redirect_count": avail.redirect_count},
                    observed_at=now,
                )
            )
            if avail.html:
                html_by_lead[lead.id] = avail.html
        if quality is not None:
            db.add(
                Evidence(
                    lead_id=lead.id,
                    check_type="quality",
                    url=official_url or "",
                    snippet=quality.snippet,
                    signals=quality.to_dict(),
                    observed_at=now,
                )
            )

    db.commit()
    return html_by_lead
