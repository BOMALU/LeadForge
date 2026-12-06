"""Phase 5 tests: proposal/email drafting and human review/approval loop."""

from pathlib import Path

import httpx
import pytest

from app.services.ai.research import analyze_lead_with_ai
from app.services.campaign import CampaignCreate, create_campaign
from app.services.discovery.collector import persist_and_dedupe_raw_leads
from app.services.discovery.csv_manual import create_manual_lead
from app.services.drafting.drafter import _sanitize_subject, generate_draft
from app.services.enrichment.enricher import enrich_lead
from app.services.review.reviewer import (
    approve_draft,
    list_pending_reviews,
    reject_or_edit_draft,
)
from app.services.verification.verifier import verify_leads_batch

SAMPLE_HTML = "<html><head><title>Oak Dental</title></head><body><h1>Oak Dental</h1><p>hi@oakdental.example</p></body></html>"


def test_sanitize_subject_strips_deceptive_re():
    assert _sanitize_subject("Re: Quick question") == "Quick question"
    assert _sanitize_subject("Fwd: Re: Hello") == "Hello"


@pytest.mark.asyncio
async def test_draft_reject_regenerate_and_approve_loop(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Review Loop Test",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="Mobile & SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex Rivera",
            sender_email="alex@example.com",
            sender_signature="Best,\nAlex Rivera",
        ),
        export_dir=tmp_path,
    )
    _, leads, _ = persist_and_dedupe_raw_leads(
        db_session,
        campaign,
        [create_manual_lead("Oak Dental", website_url="https://oakdental.example", city="Austin")],
        csv_output_dir=tmp_path,
    )
    lead = leads[0]

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, text=SAMPLE_HTML, headers={"content-type": "text/html"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        html_map = await verify_leads_batch(
            db_session, leads, client=client, skip_network_dns_ssl=True, respect_robots=False
        )
    enrich_lead(db_session, lead, html=html_map[lead.id])
    await analyze_lead_with_ai(db_session, campaign, lead)

    draft_v1 = await generate_draft(db_session, campaign, lead)
    assert draft_v1.version == 1
    assert draft_v1.status == "pending_review"
    assert "unsubscribe" in draft_v1.body_text.lower()
    assert len(draft_v1.cited_evidence_ids) >= 1

    # Reject v1 and regenerate v2
    reject_or_edit_draft(db_session, draft_v1.id, "rejected", notes="Make it shorter")
    draft_v2 = await generate_draft(db_session, campaign, lead, feedback_notes="Make it shorter")
    assert draft_v2.version == 2
    assert "Make it shorter" in draft_v2.body_text

    pending = list_pending_reviews(db_session, campaign_id=campaign.id)
    assert len(pending) == 1
    assert pending[0][0].id == draft_v2.id

    approval = approve_draft(db_session, draft_v2.id, reviewer="alex")
    assert approval.decision == "approved"
    assert lead.status == "approved"
    assert list_pending_reviews(db_session, campaign_id=campaign.id) == []
