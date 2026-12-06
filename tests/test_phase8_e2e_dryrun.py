"""Phase 8 end-to-end dry-run test: seed CSV -> dedupe -> verify -> enrich -> AI -> score -> draft -> approve -> send -> reply -> followup -> dashboard & Excel export."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import openpyxl
import pytest

from app.services.ai.research import analyze_lead_with_ai
from app.services.campaign import CampaignCreate, create_campaign
from app.services.discovery.collector import (
    collect_from_sources,
    persist_and_dedupe_raw_leads,
)
from app.services.drafting.drafter import generate_draft
from app.services.enrichment.enricher import enrich_lead
from app.services.export.exporter import export_campaign_reports
from app.services.followup.scheduler import schedule_due_followups
from app.services.inbox.monitor import process_inbound_message
from app.services.reports.dashboard import get_campaign_dashboard
from app.services.review.reviewer import approve_draft
from app.services.scheduler.outreach_scheduler import enqueue_approved_draft
from app.services.scoring.scorer import export_qualified_leads_csv, score_lead
from app.services.smtp.sender import process_outreach_queue
from app.services.verification.verifier import verify_leads_batch

SITE_HTML = """
<html>
<head><title>Lone Star Dental</title></head>
<body>
  <h1>Lone Star Dental</h1>
  <p>Serving Austin since 2015. Email: care@lonestardental.example</p>
  <a href="/contact">Contact Us</a>
</body>
</html>
"""


@pytest.mark.asyncio
async def test_end_to_end_dry_run_pipeline(db_session, tmp_path: Path):
    # 1. Campaign setup
    campaign, json_path = create_campaign(
        db_session,
        CampaignCreate(
            name="E2E Dry Run Campaign",
            niche="Dental Clinics",
            locations=["Austin, TX"],
            service_offered="Mobile optimization & local SEO",
            ideal_customer_profile="Independent dental clinics in Austin",
            sender_name="Alex Rivera",
            sender_email="alex@example.com",
            sender_signature="Best,\nAlex Rivera",
            daily_email_limit=20,
            followup_delay_days=3,
            max_followups=1,
            scoring_threshold=50,
            send_window_start="00:00",
            send_window_end="23:59",
        ),
        export_dir=tmp_path,
    )
    assert json_path.exists()

    # 2. Seed CSV discovery + dedupe
    seed_csv = tmp_path / "seed_leads.csv"
    seed_csv.write_text(
        "business_name,website_url,email,phone,city\n"
        "Lone Star Dental,https://lonestardental.example,,512-555-0100,Austin\n"
        "Lone Star Dental LLC,https://www.lonestardental.example,,512-555-0100,Austin\n"
        "Hill Country Dental,https://hillcountrydental.example,hello@hillcountrydental.example,512-555-0102,Austin\n",
        encoding="utf-8",
    )
    raw_inputs = await collect_from_sources(
        campaign, use_searxng=False, use_osm=False, seed_csv_path=seed_csv
    )
    assert len(raw_inputs) == 3
    raw_rows, leads, raw_csv = persist_and_dedupe_raw_leads(db_session, campaign, raw_inputs, csv_output_dir=tmp_path)
    assert len(raw_rows) == 3
    assert len(leads) == 2
    assert raw_csv.exists()

    # 3. Verification + Enrichment
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, text=SITE_HTML, headers={"content-type": "text/html"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        html_map = await verify_leads_batch(
            db_session, leads, client=client, skip_network_dns_ssl=True, respect_robots=False
        )
    for lead in leads:
        enrich_lead(db_session, lead, html=html_map.get(lead.id, ""))

    # 4. AI Analysis + Scoring + Qualified CSV
    for lead in leads:
        await analyze_lead_with_ai(db_session, campaign, lead)
        sc = score_lead(db_session, campaign, lead)
        assert sc.qualified is True

    qual_csv = export_qualified_leads_csv(db_session, campaign, output_dir=tmp_path)
    assert qual_csv.exists()

    # 5. Drafting + Human Approval + Queue + Dry-Run Send
    sent_records = []
    for lead in leads:
        draft = await generate_draft(db_session, campaign, lead)
        approve_draft(db_session, draft.id, reviewer="alex")
        enqueue_approved_draft(db_session, campaign, draft, lead, scheduled_for=datetime.now(UTC))

    sent_records = process_outreach_queue(db_session, dry_run=True)
    assert len(sent_records) == 2
    assert all(r.dry_run is True for r in sent_records)

    # Backdate sends by 4 days to test reply vs 3-day follow-up
    for r in sent_records:
        r.sent_at = datetime.now(UTC) - timedelta(days=4)
    db_session.commit()

    # 6. Simulate one opt-out reply on lead 0; lead 1 gets a follow-up
    await process_inbound_message(
        db_session,
        sender_email=sent_records[0].recipient_email,
        subject="Re: Outreach",
        body_text="Please unsubscribe me.",
        in_reply_to=sent_records[0].message_id,
    )
    followups = await schedule_due_followups(db_session, campaign)
    assert len(followups) == 1
    assert followups[0].lead_id == sent_records[1].lead_id

    # 7. Dashboard & Multi-sheet Excel Export
    dash = get_campaign_dashboard(db_session, campaign.id)
    assert dash["funnel"]["discovered"] == 2
    assert dash["funnel"]["qualified"] == 2
    assert dash["funnel"]["sent"] == 2
    assert dash["funnel"]["replied"] == 1
    assert dash["funnel"]["opted_out"] == 1

    export_paths = export_campaign_reports(db_session, campaign, output_dir=tmp_path / "exports")
    assert export_paths["excel"].exists()
    wb = openpyxl.load_workbook(export_paths["excel"])
    assert set(wb.sheetnames) == {"Summary", "RawLeads", "QualifiedLeads", "EmailsSent", "Replies", "SuppressionList"}
