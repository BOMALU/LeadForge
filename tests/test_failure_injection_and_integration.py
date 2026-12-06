"""Failure-injection and mock SMTP/IMAP integration tests."""

import smtplib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.db.models.lead import Lead
from app.db.models.outreach import Draft
from app.services.ai.ollama_client import OllamaClient
from app.services.ai.research import analyze_lead_with_ai
from app.services.campaign import CampaignCreate, create_campaign
from app.services.discovery.collector import persist_and_dedupe_raw_leads
from app.services.discovery.csv_manual import create_manual_lead
from app.services.drafting.drafter import generate_draft
from app.services.enrichment.enricher import enrich_lead
from app.services.inbox.monitor import process_inbound_message
from app.services.review.reviewer import approve_draft
from app.services.scheduler.outreach_scheduler import enqueue_approved_draft
from app.services.smtp import sender as smtp_sender
from app.services.verification.verifier import verify_leads_batch


def _setup_lead(db_session, tmp_path: Path, name: str, email: str):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name=f"Camp {name}",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
            send_window_start="00:00",
            send_window_end="23:59",
        ),
        export_dir=tmp_path,
    )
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
        body_text="Hello\n\nAlex\n123 Business Ave, Suite 100, Austin, TX 78701\n\nReply unsubscribe to opt out.",
        cited_evidence_ids=[],
        status="pending_review",
    )
    db_session.add(draft)
    db_session.commit()
    approve_draft(db_session, draft.id)
    q = enqueue_approved_draft(
        db_session, campaign, draft, lead, scheduled_for=datetime.now(UTC) - timedelta(minutes=1)
    )
    return campaign, lead, draft, q


def test_failure_injection_kill_mid_send_no_duplicate(db_session, tmp_path: Path, monkeypatch):
    campaign, lead, draft, q = _setup_lead(db_session, tmp_path, "CrashCo", "crash@crashco.example")

    deliveries = {"count": 0}

    def fake_deliver(msg):
        deliveries["count"] += 1
        # Simulate process killed right after SMTP accepted message, leaving queue item in 'sending'
        raise RuntimeError("Simulated mid-send crash after SMTP")

    monkeypatch.setattr(smtp_sender, "_smtp_deliver", fake_deliver)
    sent_first = smtp_sender.process_outreach_queue(db_session, dry_run=False)
    assert sent_first == []
    assert deliveries["count"] == 1
    db_session.refresh(q)
    assert q.status == "failed"

    # Restarting queue processor must NOT resend the failed/locked item
    sent_restart = smtp_sender.process_outreach_queue(db_session, dry_run=False)
    assert sent_restart == []
    assert deliveries["count"] == 1


@pytest.mark.asyncio
async def test_failure_injection_opt_out_between_approval_and_send(db_session, tmp_path: Path):
    campaign, lead, draft, q = _setup_lead(db_session, tmp_path, "OptBetween", "opt@between.example")

    # Lead opts out after approval & enqueue, before send runs
    await process_inbound_message(
        db_session,
        sender_email="opt@between.example",
        subject="Stop",
        body_text="Please remove me from your mailing list.",
    )

    sent = smtp_sender.process_outreach_queue(db_session, dry_run=True)
    assert sent == []
    db_session.refresh(q)
    assert q.status in {"cancelled", "failed"}


@pytest.mark.asyncio
async def test_failure_injection_ollama_down_and_malformed_output(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="Ollama Down Test",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
        ),
        export_dir=tmp_path,
    )
    _, leads, _ = persist_and_dedupe_raw_leads(
        db_session,
        campaign,
        [create_manual_lead("Fallback Clinic", website_url="https://fallback.example", city="Austin")],
        csv_output_dir=tmp_path,
    )
    lead = leads[0]

    site_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, text="<html><body><h1>Fallback</h1></body></html>", headers={"content-type": "text/html"})
    )
    async with httpx.AsyncClient(transport=site_transport) as hc:
        html_map = await verify_leads_batch(db_session, leads, client=hc, skip_network_dns_ssl=True, respect_robots=False)
    enrich_lead(db_session, lead, html=html_map[lead.id])

    # 1. Ollama down (503) -> graceful fallback
    down_transport = httpx.MockTransport(lambda req: httpx.Response(503, text="Service Unavailable"))
    async with httpx.AsyncClient(transport=down_transport) as oc:
        ollama_down = OllamaClient(http_client=oc)
        enr, opps = await analyze_lead_with_ai(db_session, campaign, lead, ollama=ollama_down, allow_fallback=True)
        draft = await generate_draft(db_session, campaign, lead, ollama=ollama_down, allow_fallback=True)
    assert enr is not None and enr.ai_summary
    assert len(opps) >= 1
    assert draft.proposal_summary and draft.body_text

    # 2. Malformed LLM JSON -> retries then graceful fallback
    bad_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"message": {"content": "{bad json"}}))
    async with httpx.AsyncClient(transport=bad_transport) as bc:
        ollama_bad = OllamaClient(http_client=bc)
        draft2 = await generate_draft(db_session, campaign, lead, ollama=ollama_bad, allow_fallback=True)
    assert draft2.version == 2
    assert "unsubscribe" in draft2.body_text.lower()


def test_mock_smtp_ssl_integration(db_session, tmp_path: Path, monkeypatch):
    campaign, lead, draft, q = _setup_lead(db_session, tmp_path, "MockSMTP", "ok@mocksmtp.example")

    sent_messages = []

    class FakeSMTPSSL:
        def __init__(self, host, port, timeout=20):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, u, p):
            pass

        def send_message(self, msg):
            sent_messages.append(msg)

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    sent = smtp_sender.process_outreach_queue(db_session, dry_run=False)
    assert len(sent) == 1
    assert len(sent_messages) == 1
    assert "List-Unsubscribe" in sent_messages[0]
