"""Tests for Phase 2 audit fixes (test-first)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from app.db.models.lead import Lead
from app.db.models.outreach import Draft, EmailSent
from app.services.campaign import CampaignCreate, create_campaign
from app.services.review.reviewer import approve_draft
from app.services.scheduler.outreach_scheduler import enqueue_approved_draft
from app.services.smtp.sender import process_outreach_queue


def _make_approved_queue(db_session, tmp_path: Path, name: str = "Lock Test", email: str = "a@lock.example"):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name=name,
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="SEO optimization",
            ideal_customer_profile="Local clinics",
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
        business_name="Lock Clinic",
        normalized_name="lock clinic",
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
        subject="Idea for Lock Clinic",
        body_text="Hello\n\nAlex\n123 Business Ave, Suite 100, Austin, TX 78701\n\nReply unsubscribe to opt out.",
        cited_evidence_ids=[],
        status="pending_review",
    )
    db_session.add(draft)
    db_session.commit()
    approve_draft(db_session, draft.id)
    q = enqueue_approved_draft(db_session, campaign, draft, lead, scheduled_for=datetime.now(UTC) - timedelta(minutes=1))
    return campaign, lead, draft, q


def test_aud_002_double_send_lock_and_idempotency(db_session, tmp_path: Path):
    campaign, lead, draft, q = _make_approved_queue(db_session, tmp_path)

    # Simulate an existing EmailSent for (lead_id, draft_id) (e.g. crash right after SMTP before queue update)
    db_session.add(
        EmailSent(
            queue_id=q.id,
            campaign_id=campaign.id,
            lead_id=lead.id,
            draft_id=draft.id,
            recipient_email=lead.primary_email,
            subject=draft.subject,
            message_id="<already@example.com>",
            dry_run=True,
            status="sent",
        )
    )
    db_session.commit()

    # Duplicate EmailSent for same (lead_id, draft_id) must be rejected by DB constraint
    with pytest.raises(IntegrityError):
        db_session.add(
            EmailSent(
                queue_id=q.id,
                campaign_id=campaign.id,
                lead_id=lead.id,
                draft_id=draft.id,
                recipient_email=lead.primary_email,
                subject=draft.subject,
                message_id="<dup@example.com>",
                dry_run=True,
                status="sent",
            )
        )
        db_session.commit()
    db_session.rollback()

    # Running process_outreach_queue must NOT send a second time
    sent = process_outreach_queue(db_session, dry_run=True)
    assert sent == []
    db_session.refresh(q)
    assert q.status == "sent"


def test_aud_001_respects_scheduled_for_and_send_window(db_session, tmp_path: Path):
    campaign, lead, draft, q = _make_approved_queue(
        db_session, tmp_path, name="Schedule Window Test", email="win@test.example"
    )
    # Schedule 2 hours in the future
    future_time = datetime.now(UTC) + timedelta(hours=2)
    q.scheduled_for = future_time
    db_session.commit()

    sent = process_outreach_queue(db_session, dry_run=True)
    assert sent == []

    # Even if scheduled_for is in the past, if outside campaign send window, do not send
    now_utc = datetime.now(UTC)
    # Pick a 1-minute window 12 hours away from now
    off_hour = (now_utc + timedelta(hours=12)).strftime("%H:%M")
    off_end = (now_utc + timedelta(hours=12, minutes=1)).strftime("%H:%M")
    campaign.send_window_start = off_hour
    campaign.send_window_end = off_end
    campaign.timezone = "UTC"
    q.scheduled_for = now_utc - timedelta(minutes=5)
    db_session.commit()

    sent_outside = process_outreach_queue(db_session, dry_run=True, now=now_utc)
    assert sent_outside == []


@pytest.mark.asyncio
async def test_aud_003_ssrf_blocks_private_and_redirect():
    import httpx

    from app.services.verification.availability import check_availability

    called = {"count": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        called["count"] += 1
        if str(req.url).startswith("https://public.example"):
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/secret"})
        return httpx.Response(200, text="should not reach")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for bad_url in [
            "http://127.0.0.1:8000/health",
            "http://localhost:11434/api/tags",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.5/",
        ]:
            res = await check_availability(bad_url, client=client, skip_network_dns_ssl=True)
            assert res.http_status is None
            assert res.error and "ssrf" in res.error.lower()

        assert called["count"] == 0

        # Redirect to loopback must also be blocked
        redir_res = await check_availability("https://public.example/", client=client, skip_network_dns_ssl=True)
        assert redir_res.http_status is None
        assert redir_res.error and "ssrf" in redir_res.error.lower()
        assert called["count"] == 1


def test_aud_008_edit_resanitizes_subject_and_footer(db_session, tmp_path: Path):
    from app.services.review.reviewer import reject_or_edit_draft
    from app.services.smtp.sender import build_email_message

    campaign, lead, draft, _ = _make_approved_queue(
        db_session, tmp_path, name="Edit Sanitize Test", email="edit@test.example"
    )
    draft.status = "pending_review"
    db_session.commit()

    # Human edit tries to inject "Re:" and strip physical address / opt-out
    reject_or_edit_draft(
        db_session,
        draft.id,
        decision="edited",
        edited_subject="Re: Fwd: Quick question\r\nBcc: evil@attacker.example",
        edited_body="Just a short body without footer.",
    )
    db_session.refresh(draft)
    assert not draft.subject.lower().startswith("re:")
    assert "\r" not in draft.subject and "\n" not in draft.subject
    assert "unsubscribe" in draft.body_text.lower()
    from app.core.config import get_settings
    assert get_settings().sender_physical_address in draft.body_text

    # build_email_message must also reject/strip header injection newlines
    msg = build_email_message(campaign, "edit@test.example", "Hi\r\nBcc: bad@x.com", draft.body_text, "<id@ex.com>")
    assert "\r" not in msg["Subject"] and "\n" not in msg["Subject"]


@pytest.mark.asyncio
async def test_aud_004_small_model_defaults_and_options():
    import json

    import httpx
    from pydantic import BaseModel

    from app.core.config import Settings
    from app.services.ai.ollama_client import OllamaClient

    s = Settings(_env_file=None)
    assert s.model_main == "qwen2.5:1.5b"
    assert s.model_fast == "qwen2.5:1.5b"
    assert s.ollama_model == "qwen2.5:1.5b"

    captured = {}

    class Out(BaseModel):
        summary: str

    def handler(req: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(req.content.decode())
        return httpx.Response(200, json={"message": {"content": '{"summary": "ok"}'}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        client = OllamaClient(http_client=hc)
        res = await client.generate_structured("sys", "x" * 10000, Out, temperature=0.2)
    assert res.summary == "ok"
    assert captured["payload"]["model"] == "qwen2.5:1.5b"
    assert captured["payload"]["options"]["temperature"] == 0.2
    assert "keep_alive" in captured["payload"]
    assert len(captured["payload"]["messages"][1]["content"]) <= 6000


@pytest.mark.asyncio
async def test_aud_009_streams_and_caps_large_response():
    import httpx

    from app.services.verification.availability import check_availability

    big_html = "<html><body>" + ("A" * (1024 * 1024)) + "</body></html>"

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=big_html, headers={"content-type": "text/html"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await check_availability("https://bigsite.example", client=client, skip_network_dns_ssl=True, max_html_bytes=4096)
    assert res.http_status == 200
    assert len(res.html.encode("utf-8")) <= 4096


@pytest.mark.asyncio
async def test_aud_007_imap_uses_uid_and_expanded_optout(db_session, monkeypatch):
    import imaplib
    from email.message import EmailMessage

    from app.services.inbox import monitor

    for phrase in [
        "Please do not contact us again",
        "No more emails please",
        "Remove my email from your list",
        "Don't email me",
    ]:
        assert monitor.classify_reply_rules("Hello", phrase) == "unsubscribe"

    raw_msg = EmailMessage()
    raw_msg["From"] = "Lead <lead@uidtest.example>"
    raw_msg["Subject"] = "Out of office"
    raw_msg.set_content("I am out of office until Monday.")
    raw_bytes = raw_msg.as_bytes()

    calls = {"uid_search": 0, "uid_fetch": 0, "connects": 0}

    class FakeIMAP:
        def __init__(self, host, port):
            calls["connects"] += 1
            if calls["connects"] == 1:
                raise OSError("transient network drop")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, u, p):
            return ("OK", [b"Logged in"])

        def select(self, box):
            return ("OK", [b"1"])

        def uid(self, cmd, *args):
            if cmd == "search":
                calls["uid_search"] += 1
                return ("OK", [b"42"])
            if cmd == "fetch":
                calls["uid_fetch"] += 1
                return ("OK", [(b"42 (RFC822 {100})", raw_bytes)])
            return ("NO", [])

    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setenv("IMAP_USERNAME", "u@example.com")
    monkeypatch.setenv("IMAP_PASSWORD", "pw")
    from app.core.config import get_settings
    get_settings.cache_clear()

    try:
        replies = await monitor.poll_imap_inbox(db_session, max_retries=1)
        assert calls["connects"] == 2
        assert calls["uid_search"] == 1
        assert calls["uid_fetch"] == 1
        assert len(replies) == 1
        assert replies[0].imap_uid == "42"
        assert replies[0].classification == "out_of_office"
    finally:
        get_settings.cache_clear()


def test_aud_006_scheduler_wired_in_fastapi_lifespan():
    from app.api.main import build_and_configure_scheduler

    sched = build_and_configure_scheduler()
    job_ids = {j.id for j in sched.get_jobs()}
    assert {"outreach_queue_job", "imap_poll_job", "followup_scheduler_job"}.issubset(job_ids)
    sched.start()
    sched.shutdown(wait=False)


@pytest.mark.asyncio
async def test_aud_005_pluggable_search_provider():
    import httpx

    from app.core.config import Settings
    from app.services.discovery.search_provider import (
        BraveSearchProvider,
        DdgsSearchProvider,
        SearxngSearchProvider,
        get_search_provider,
    )

    assert Settings(_env_file=None).search_provider == "ddgs"
    assert isinstance(get_search_provider("ddgs"), DdgsSearchProvider)
    assert isinstance(get_search_provider("brave"), BraveSearchProvider)
    assert isinstance(get_search_provider("searxng"), SearxngSearchProvider)

    brave_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {"title": "Austin Dental Care", "url": "https://austindentalcare.example", "description": "Clinic"}
                    ]
                }
            },
        )
    )
    async with httpx.AsyncClient(transport=brave_transport) as client:
        brave = BraveSearchProvider(api_key="test-key", client=client)
        results = await brave.search("Dentists", ["Austin, TX"], rate_limit_seconds=0)
    assert len(results) == 1
    assert results[0].business_name == "Austin Dental Care"


def test_aud_010_lawful_basis_and_gdpr_casl_enforcement(db_session, tmp_path: Path, monkeypatch):
    from pydantic import ValidationError

    from app.core.config import get_settings
    from app.services.drafting.drafter import ensure_compliance_footer

    monkeypatch.setenv("COMPLIANCE_REGION", "EU")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            CampaignCreate(
                name="EU Empty Basis",
                niche="Dental",
                locations=["Berlin"],
                service_offered="SEO optimization",
                ideal_customer_profile="Clinics",
                sender_name="Alex",
                sender_email="alex@example.com",
                sender_signature="Alex",
                lawful_basis="",
            )

        camp, _ = create_campaign(
            db_session,
            CampaignCreate(
                name="EU Valid Basis",
                niche="Dental",
                locations=["Berlin"],
                service_offered="SEO optimization",
                ideal_customer_profile="Clinics",
                sender_name="Alex",
                sender_email="alex@example.com",
                sender_signature="Alex",
                lawful_basis="GDPR Art. 6(1)(f) B2B legitimate interest",
            ),
            export_dir=tmp_path,
        )
        assert camp.lawful_basis == "GDPR Art. 6(1)(f) B2B legitimate interest"
        footer = ensure_compliance_footer("Hello", camp)
        assert "unsubscribe" in footer.lower()
        assert "data" in footer.lower() or "erasure" in footer.lower()
    finally:
        get_settings.cache_clear()


def test_aud_011_doctor_backup_and_log_rotation(tmp_path: Path):
    import logging
    from logging.handlers import RotatingFileHandler

    from app.core.logging import setup_logging
    from app.core.ops import backup_sqlite_db, run_doctor

    log_path = tmp_path / "leadforge.log"
    setup_logging("INFO", log_file=log_path)
    assert any(isinstance(h, RotatingFileHandler) for h in logging.getLogger().handlers)

    db_file = tmp_path / "test.db"
    import sqlite3
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.close()
    backup_path = backup_sqlite_db(f"sqlite:///{db_file}", backup_dir=tmp_path / "backups")
    assert backup_path is not None and backup_path.exists()

    report = run_doctor(check_network=False)
    check_names = {c["name"] for c in report["checks"]}
    assert {"python", "ram", "disk", "database", "ollama", "search_provider", "email_config", "dns_auth"}.issubset(check_names)
