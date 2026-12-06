"""Phase 7 tests: reply/opt-out monitor, suppression, and 3-day follow-up scheduler."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db.models.lead import Lead
from app.db.models.outreach import Draft
from app.services.campaign import CampaignCreate, create_campaign
from app.services.followup.scheduler import schedule_due_followups
from app.services.inbox.monitor import process_inbound_message
from app.services.limiter.controller import is_suppressed
from app.services.review.reviewer import approve_draft
from app.services.scheduler.outreach_scheduler import enqueue_approved_draft
from app.services.smtp.sender import process_outreach_queue


def _setup_sent_lead(db_session, campaign, name: str, email: str, sent_days_ago: int = 4):
    lead = Lead(
        campaign_id=campaign.id,
        business_name=name,
        normalized_name=name.lower(),
        official_domain=email.split("@")[-1],
        primary_email=email,
        status="qualified",
    )
    db_session.add(lead)
    db_session.flush()
    draft = Draft(
        lead_id=lead.id,
        campaign_id=campaign.id,
        proposal_summary="Proposal",
        subject=f"Idea for {name}",
        body_text="Hello from LeadForge.",
        cited_evidence_ids=[],
        status="pending_review",
    )
    db_session.add(draft)
    db_session.commit()
    campaign.send_window_start = "00:00"
    campaign.send_window_end = "23:59"
    db_session.commit()
    approve_draft(db_session, draft.id)
    enqueue_approved_draft(db_session, campaign, draft, lead, scheduled_for=datetime.now(UTC) - timedelta(minutes=1))
    sent = process_outreach_queue(db_session, dry_run=True)[0]
    sent.sent_at = datetime.now(UTC) - timedelta(days=sent_days_ago)
    db_session.commit()
    return lead, sent


@pytest.mark.asyncio
async def test_unsubscribe_adds_to_suppression_and_stops_followups(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Optout Test",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
            followup_delay_days=3,
            max_followups=1,
            auto_approve_followups=True,
        ),
        export_dir=tmp_path,
    )
    lead, sent = _setup_sent_lead(db_session, campaign, "OptOut Clinic", "stop@optoutclinic.example", sent_days_ago=4)

    rep = await process_inbound_message(
        db_session,
        sender_email="stop@optoutclinic.example",
        subject="Re: Idea for OptOut Clinic",
        body_text="Please unsubscribe me from your list.",
        in_reply_to=sent.message_id,
    )
    assert rep.classification == "unsubscribe"
    assert is_suppressed(db_session, "stop@optoutclinic.example") is True
    db_session.refresh(lead)
    assert lead.status == "opted_out"

    followups = await schedule_due_followups(db_session, campaign)
    assert followups == []


@pytest.mark.asyncio
async def test_interested_reply_stops_followups(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Reply Test",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
        ),
        export_dir=tmp_path,
    )
    lead, sent = _setup_sent_lead(db_session, campaign, "Happy Clinic", "owner@happyclinic.example", sent_days_ago=5)

    rep = await process_inbound_message(
        db_session,
        sender_email="owner@happyclinic.example",
        subject="Re: Idea",
        body_text="Sounds good, let's talk next Tuesday!",
        in_reply_to=sent.message_id,
    )
    assert rep.classification == "interested"
    db_session.refresh(lead)
    assert lead.status == "replied"

    followups = await schedule_due_followups(db_session, campaign)
    assert followups == []


@pytest.mark.asyncio
async def test_3_day_followup_scheduler_respects_delay_and_approval_policy(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Followup Policy Test",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
            followup_delay_days=3,
            max_followups=1,
            auto_approve_followups=False,
        ),
        export_dir=tmp_path,
    )
    _setup_sent_lead(db_session, campaign, "Too Early Clinic", "early@clinic.example", sent_days_ago=1)
    _setup_sent_lead(db_session, campaign, "Due Clinic", "due@clinic.example", sent_days_ago=4)

    followups = await schedule_due_followups(db_session, campaign)
    assert len(followups) == 1
    assert followups[0].status == "pending"  # Requires human approval because auto_approve_followups=False

    # Running again should not exceed max_followups=1
    followups_again = await schedule_due_followups(db_session, campaign)
    assert followups_again == []


@pytest.mark.asyncio
async def test_auto_approve_followup_queues_through_limiter(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="AutoApprove Followup",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
            followup_delay_days=3,
            max_followups=1,
            auto_approve_followups=True,
        ),
        export_dir=tmp_path,
    )
    _setup_sent_lead(db_session, campaign, "Auto Clinic", "auto@clinic.example", sent_days_ago=4)
    fus = await schedule_due_followups(db_session, campaign)
    assert len(fus) == 1
    assert fus[0].status == "queued"
