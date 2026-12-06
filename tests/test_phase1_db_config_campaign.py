"""Phase 1 tests: config, logging redaction, DB tables, and campaign setup."""

import json
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect

from app.core.config import Settings
from app.core.logging import StructuredFormatter
from app.services.campaign import (
    CampaignCreate,
    create_campaign,
    get_campaign,
    list_campaigns,
)


def test_all_16_tables_created(db_session):
    inspector = inspect(db_session.bind)
    tables = set(inspector.get_table_names())
    expected = {
        "campaigns",
        "raw_leads",
        "leads",
        "evidence",
        "enrichment",
        "opportunities",
        "scores",
        "drafts",
        "approvals",
        "outreach_queue",
        "emails_sent",
        "replies",
        "followups",
        "suppression_list",
        "job_runs",
        "audit_log",
    }
    assert expected.issubset(tables)


def test_settings_defaults_safe():
    s = Settings(_env_file=None)
    assert s.dry_run is True
    assert s.smtp_host == "smtp.hostinger.com"
    assert s.imap_host == "imap.hostinger.com"


def test_logging_redacts_secrets_and_body():
    formatter = StructuredFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Sending",
        args=(),
        exc_info=None,
    )
    record.extra_fields = {"smtp_password": "secret-pw", "email_body": "Full secret body", "lead_id": 42}
    formatted = json.loads(formatter.format(record))
    assert formatted["smtp_password"] == "[REDACTED]"
    assert formatted["email_body"] == "[REDACTED]"
    assert formatted["lead_id"] == 42


def test_campaign_create_persist_and_json_export(db_session, tmp_path: Path):
    payload = CampaignCreate(
        name="Austin Dentists Q1",
        niche="Dental Clinics",
        locations=["Austin, TX", "Round Rock, TX"],
        service_offered="Website speed & local SEO optimization",
        ideal_customer_profile="Independent dental practices with 5-20 staff",
        sender_name="Alex Rivera",
        sender_email="alex@example.com",
        sender_signature="Best,\nAlex Rivera",
        daily_email_limit=15,
        followup_delay_days=3,
        tone="professional",
        scoring_threshold=65,
    )
    campaign, json_path = create_campaign(db_session, payload, export_dir=tmp_path)
    assert campaign.id is not None
    assert campaign.slug == "austin-dentists-q1"
    assert json_path.exists()

    exported = json.loads(json_path.read_text(encoding="utf-8"))
    assert exported["name"] == "Austin Dentists Q1"
    assert exported["scoring_threshold"] == 65

    fetched = get_campaign(db_session, campaign.id)
    assert fetched is not None
    assert len(list_campaigns(db_session)) == 1


def test_campaign_validation_rejects_bad_email():
    with pytest.raises(ValidationError):
        CampaignCreate(
            name="Bad Email",
            niche="Plumbers",
            locations=["Dallas, TX"],
            service_offered="Web design",
            ideal_customer_profile="Local plumbers",
            sender_name="Alex",
            sender_email="not-an-email",
            sender_signature="Alex",
        )
