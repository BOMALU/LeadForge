"""Phase 6 tests: daily limiter, suppression gate, scheduler, SMTP dry-run, and status tracker."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.db.models.lead import Lead
from app.db.models.outreach import Draft, SuppressionEntry
from app.services.campaign import CampaignCreate, create_campaign
from app.services.limiter.controller import check_send_gate, is_suppressed
from app.services.review.reviewer import approve_draft
from app.services.scheduler.outreach_scheduler import enqueue_approved_draft
from app.services.smtp.sender import build_email_message, process_outreach_queue
from app.services.tracker.status_tracker import mark_bounced


def _make_lead_and_draft(db_session, campaign, name: str, email: str, approved: bool = True):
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
        proposal_summary="Proposal summary",
        subject=f"Idea for {name}",
        body_text="Hello, we noticed a few things on your site.",
        cited_evidence_ids=[],
        status="pending_review",
    )
    db_session.add(draft)
    db_session.commit()
    if approved:
        approve_draft(db_session, draft.id)
    return lead, draft


def test_unapproved_draft_cannot_be_queued(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Gate Test",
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
    lead, draft = _make_lead_and_draft(db_session, campaign, "No Approve Co", "info@noapprove.example", approved=False)
    with pytest.raises(ValueError, match="explicitly approved"):
        enqueue_approved_draft(db_session, campaign, draft, lead)


def test_suppression_blocks_gate_and_queue(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Suppression Gate",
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
    db_session.add(SuppressionEntry(email="optout@blocked.example", domain="blocked.example", reason="unsubscribe"))
    db_session.commit()

    assert is_suppressed(db_session, "optout@blocked.example") is True
    gate = check_send_gate(db_session, campaign, "other@blocked.example")
    assert gate.allowed is False
    assert gate.reason == "recipient_suppressed"


def test_daily_limiter_warmup_and_dry_run_send(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Warmup & DryRun",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
            daily_email_limit=20,
            send_window_start="00:00",
            send_window_end="23:59",
        ),
        export_dir=tmp_path,
    )
    # Default warmup_start_limit = 5 on day 0
    for i in range(6):
        lead, draft = _make_lead_and_draft(
            db_session, campaign, f"Clinic {i}", f"hello@clinic{i}.example", approved=True
        )
        enqueue_approved_draft(db_session, campaign, draft, lead, scheduled_for=datetime.now(UTC))

    sent = process_outreach_queue(db_session, dry_run=True)
    assert len(sent) == 5
    assert all(s.dry_run is True and s.status == "sent" for s in sent)

    # 6th is blocked by warmup limit (5/day on day 0)
    gate = check_send_gate(db_session, campaign, "hello@clinic5.example")
    assert gate.allowed is False
    assert gate.reason == "campaign_daily_limit_reached"

    # Verify List-Unsubscribe header and bounce tracking
    msg = build_email_message(campaign, "hello@clinic0.example", "Subject", "Body", "<123@example.com>")
    assert "List-Unsubscribe" in msg
    mark_bounced(db_session, sent[0], reason="550 User unknown")
    assert sent[0].status == "bounced"
