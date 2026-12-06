"""Raw Lead Collector: runs discovery sources in parallel, dedupes, persists to SQLite & CSV."""

import asyncio
from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.campaign import Campaign
from app.db.models.lead import Lead, RawLead
from app.services.discovery.csv_manual import load_seed_csv
from app.services.discovery.dedupe import deduplicate_raw_leads, normalize_domain
from app.services.discovery.public_sources import fetch_osm_overpass
from app.services.discovery.schemas import RawLeadInput
from app.services.discovery.search_provider import get_search_provider


async def collect_from_sources(
    campaign: Campaign,
    use_searxng: bool = True,
    use_search: bool | None = None,
    use_osm: bool = True,
    seed_csv_path: Path | None = None,
    column_map: dict[str, str] | None = None,
    manual_leads: list[RawLeadInput] | None = None,
) -> list[RawLeadInput]:
    """Run enabled discovery sources in parallel and return combined RawLeadInput list."""
    run_search = use_searxng if use_search is None else use_search
    tasks = []
    if run_search:
        provider = get_search_provider()
        tasks.append(provider.search(campaign.niche, campaign.locations))
    if use_osm:
        tasks.append(fetch_osm_overpass(campaign.niche, campaign.locations))

    async def _csv_task() -> list[RawLeadInput]:
        if seed_csv_path and seed_csv_path.exists():
            return load_seed_csv(seed_csv_path, column_map=column_map)
        return []

    tasks.append(_csv_task())

    batches = await asyncio.gather(*tasks, return_exceptions=True)
    combined: list[RawLeadInput] = []
    for batch in batches:
        if isinstance(batch, list):
            combined.extend(batch)
    if manual_leads:
        combined.extend(manual_leads)
    return combined


def persist_and_dedupe_raw_leads(
    db: Session,
    campaign: Campaign,
    raw_inputs: list[RawLeadInput],
    csv_output_dir: Path | None = None,
) -> tuple[list[RawLead], list[Lead], Path]:
    """Persist RawLead rows, deduplicate into Lead rows, and export raw_leads CSV."""
    settings = get_settings()
    raw_rows: list[RawLead] = []
    for item in raw_inputs:
        existing_raw = db.scalar(
            select(RawLead).where(
                RawLead.campaign_id == campaign.id,
                RawLead.source == item.source,
                RawLead.source_url == item.source_url,
                RawLead.business_name == item.business_name,
            )
        )
        if existing_raw:
            raw_rows.append(existing_raw)
            continue
        row = RawLead(
            campaign_id=campaign.id,
            source=item.source,
            source_url=item.source_url,
            business_name=item.business_name,
            website_url=item.website_url,
            domain=normalize_domain(item.website_url),
            email=item.email.lower() if item.email else None,
            phone=item.phone,
            address=item.address,
            city=item.city,
            country=item.country,
            raw_payload=item.raw_payload,
            collected_at=item.collected_at,
        )
        db.add(row)
        raw_rows.append(row)
    db.flush()

    existing_leads = list(db.scalars(select(Lead).where(Lead.campaign_id == campaign.id)).all())
    candidates, matched_existing = deduplicate_raw_leads(raw_rows, existing_leads=existing_leads)

    raw_by_id = {r.id: r for r in raw_rows}
    for raw_id, lead_id in matched_existing.items():
        raw_by_id[raw_id].merged_into_lead_id = lead_id

    created_leads: list[Lead] = []
    for cand in candidates:
        lead = Lead(
            campaign_id=campaign.id,
            business_name=cand.business_name,
            normalized_name=cand.normalized_name,
            official_domain=cand.official_domain,
            official_url=cand.official_url,
            primary_email=cand.primary_email,
            primary_phone=cand.primary_phone,
            address=cand.address,
            city=cand.city,
            country=cand.country,
            sources=cand.sources,
            merge_log=cand.merge_log,
            status="discovered",
        )
        db.add(lead)
        db.flush()
        for rid in cand.raw_lead_ids:
            raw_by_id[rid].merged_into_lead_id = lead.id
        created_leads.append(lead)

    db.commit()

    out_dir = csv_output_dir or settings.data_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"raw_leads_{campaign.slug}.csv"
    df = pd.DataFrame(
        [
            {
                "id": r.id,
                "campaign_id": r.campaign_id,
                "source": r.source,
                "source_url": r.source_url,
                "business_name": r.business_name,
                "website_url": r.website_url,
                "domain": r.domain,
                "email": r.email,
                "phone": r.phone,
                "address": r.address,
                "city": r.city,
                "country": r.country,
                "collected_at": r.collected_at.isoformat(),
                "merged_into_lead_id": r.merged_into_lead_id,
            }
            for r in raw_rows
        ]
    )
    df.to_csv(csv_path, index=False)
    return raw_rows, created_leads, csv_path
