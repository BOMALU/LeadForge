"""Phase 2 tests: lead discovery, normalization, deduplication, and CSV/SQLite persistence."""

from pathlib import Path

import httpx
import pytest

from app.services.campaign import CampaignCreate, create_campaign
from app.services.discovery.collector import (
    persist_and_dedupe_raw_leads,
)
from app.services.discovery.csv_manual import create_manual_lead, load_seed_csv
from app.services.discovery.dedupe import (
    normalize_business_name,
    normalize_domain,
    normalize_phone,
)
from app.services.discovery.public_sources import fetch_osm_overpass
from app.services.discovery.searxng import search_searxng


def test_normalization_helpers():
    assert normalize_domain("https://www.AcmeDental.com/contact?a=1") == "acmedental.com"
    assert normalize_domain("acmedental.com") == "acmedental.com"
    assert normalize_business_name("Acme Dental Care, LLC.") == "acme dental care"
    assert normalize_phone("+1 (512) 555-0199") == "+15125550199"


def test_csv_column_mapping_and_manual(tmp_path: Path):
    csv_file = tmp_path / "seed.csv"
    csv_file.write_text(
        "Company,Site,Mail,Tel,Town\n"
        "Bright Smile Dental,https://brightsmile.example,info@brightsmile.example,512-555-0101,Austin\n",
        encoding="utf-8",
    )
    leads = load_seed_csv(
        csv_file,
        column_map={
            "business_name": "Company",
            "website_url": "Site",
            "email": "Mail",
            "phone": "Tel",
            "city": "Town",
        },
    )
    assert len(leads) == 1
    assert leads[0].business_name == "Bright Smile Dental"
    assert leads[0].source == "csv"

    manual = create_manual_lead("Oak Hill Dental", website_url="https://oakhill.example", city="Austin")
    assert manual.source == "manual"
    assert manual.city == "Austin"


@pytest.mark.asyncio
async def test_searxng_and_osm_mocked_clients():
    searx_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Smile Studio | Home", "url": "https://www.smilestudio.example/about", "content": "Dentist"}
                ]
            },
        )
    )
    async with httpx.AsyncClient(transport=searx_transport) as client:
        s_leads = await search_searxng("Dentists", ["Austin, TX"], keywords=["contact"], rate_limit_seconds=0, client=client)
    assert len(s_leads) == 1
    assert s_leads[0].business_name == "Smile Studio"

    osm_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "elements": [
                    {
                        "type": "node",
                        "id": 101,
                        "tags": {
                            "name": "Smile Studio LLC",
                            "website": "https://smilestudio.example",
                            "addr:city": "Austin",
                            "phone": "512-555-0122",
                        },
                    }
                ]
            },
        )
    )
    async with httpx.AsyncClient(transport=osm_transport) as client:
        o_leads = await fetch_osm_overpass("Dentists", ["Austin, TX"], client=client)
    assert len(o_leads) == 1
    assert o_leads[0].source == "osm_overpass"


def test_dedupe_by_domain_and_fuzzy_name_city(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Austin Dental Dedupe",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="Local SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
        ),
        export_dir=tmp_path,
    )

    raw_inputs = [
        create_manual_lead("Smile Studio Dental", website_url="https://www.smilestudio.example", city="Austin"),
        create_manual_lead("Smile Studio", website_url="https://smilestudio.example/contact", email="hi@smilestudio.example", city="Austin"),
        create_manual_lead("Austin Family Dentistry LLC", city="Austin", phone="512-555-0199"),
        create_manual_lead("Austin Family Dentistry", city="Austin", email="care@austinfamily.example"),
    ]

    raw_rows, leads, csv_path = persist_and_dedupe_raw_leads(db_session, campaign, raw_inputs, csv_output_dir=tmp_path)
    assert len(raw_rows) == 4
    assert len(leads) == 2
    assert csv_path.exists()

    smile = next(l for l in leads if l.official_domain == "smilestudio.example")
    assert smile.primary_email == "hi@smilestudio.example"
    assert len(smile.merge_log) == 2

    family = next(l for l in leads if l.official_domain is None)
    assert family.primary_email == "care@austinfamily.example"
    assert family.primary_phone == "5125550199"
