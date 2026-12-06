"""Phase 3 tests: website verification, evidence storage, and business enrichment."""

from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.db.models.lead import Evidence
from app.services.campaign import CampaignCreate, create_campaign
from app.services.discovery.collector import persist_and_dedupe_raw_leads
from app.services.discovery.csv_manual import create_manual_lead
from app.services.enrichment.enricher import enrich_lead
from app.services.verification.domain_finder import select_official_domain
from app.services.verification.verifier import verify_leads_batch

SAMPLE_HTML = """
<!doctype html>
<html>
<head>
  <title>Bright Smile Dental Austin</title>
  <meta name="description" content="Family dentistry in Austin">
  <script src="/wp-content/themes/dental/app.js"></script>
</head>
<body>
  <h1>Welcome to Bright Smile Dental</h1>
  <p>Established 2012. Call us at (512) 555-0188 or email <a href="mailto:hello@brightsmile.example">hello@brightsmile.example</a>.</p>
  <a href="/contact">Contact Us</a>
  <a href="https://www.linkedin.com/company/brightsmile">LinkedIn</a>
  <footer>Copyright 2020 Bright Smile Dental</footer>
</body>
</html>
"""


def test_select_official_domain_prefers_brand_over_directory():
    domain, url, conf = select_official_domain(
        "Bright Smile Dental",
        [
            "https://www.yelp.com/biz/bright-smile-dental",
            "https://www.brightsmile.example",
        ],
    )
    assert domain == "brightsmile.example"
    assert conf > 0.7


@pytest.mark.asyncio
async def test_verify_and_enrich_lead_pipeline(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Austin Verify Test",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="Website modernization & SEO",
            ideal_customer_profile="Independent dental clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
        ),
        export_dir=tmp_path,
    )
    _, leads, _ = persist_and_dedupe_raw_leads(
        db_session,
        campaign,
        [create_manual_lead("Bright Smile Dental", website_url="https://brightsmile.example", city="Austin")],
        csv_output_dir=tmp_path,
    )
    lead = leads[0]

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, text=SAMPLE_HTML, headers={"content-type": "text/html"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        html_map = await verify_leads_batch(
            db_session,
            leads,
            client=client,
            skip_network_dns_ssl=True,
            respect_robots=False,
        )

    assert lead.id in html_map
    evidences = list(db_session.scalars(select(Evidence).where(Evidence.lead_id == lead.id)).all())
    check_types = {e.check_type for e in evidences}
    assert {"domain", "availability", "quality"}.issubset(check_types)

    quality_ev = next(e for e in evidences if e.check_type == "quality")
    assert "missing_mobile_viewport" in quality_ev.signals["outdated_signals"]
    assert "stale_copyright_2020" in quality_ev.signals["outdated_signals"]

    enrichment = enrich_lead(db_session, lead, html=html_map[lead.id])
    assert enrichment.founding_year == 2012
    assert "WordPress" in enrichment.tech_stack
    assert enrichment.public_emails[0]["email"] == "hello@brightsmile.example"
    assert enrichment.public_emails[0]["source_url"] == "https://brightsmile.example"
    assert "linkedin" in enrichment.social_links
    assert lead.primary_email == "hello@brightsmile.example"
