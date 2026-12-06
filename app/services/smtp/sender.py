"""Hostinger SMTP sender with dry-run mode, List-Unsubscribe header, random delay, and retry/backoff."""

import random
import smtplib
import time
import uuid
from datetime import UTC, datetime
from email.message import EmailMessage

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models.campaign import Campaign
from app.db.models.outreach import Draft, EmailSent, OutreachQueue
from app.services.drafting.drafter import ensure_compliance_footer, sanitize_subject
from app.services.limiter.controller import check_send_gate
from app.services.scheduler.outreach_scheduler import is_within_send_window
from app.services.tracker.status_tracker import mark_bounced, mark_failed, mark_sent

logger = get_logger(__name__)


def build_email_message(campaign: Campaign, recipient_email: str, subject: str, body_text: str, message_id: str) -> EmailMessage:
    """Construct RFC-compliant EmailMessage with List-Unsubscribe header and injection protection."""
    safe_name = campaign.sender_name.replace("\r", " ").replace("\n", " ").strip()
    safe_sender = campaign.sender_email.replace("\r", "").replace("\n", "").strip()
    safe_recipient = recipient_email.replace("\r", "").replace("\n", "").strip()
    safe_subject = sanitize_subject(subject)
    safe_body = ensure_compliance_footer(body_text, campaign)

    msg = EmailMessage()
    msg["From"] = f"{safe_name} <{safe_sender}>"
    msg["To"] = safe_recipient
    msg["Subject"] = safe_subject
    msg["Message-ID"] = message_id.replace("\r", "").replace("\n", "")
    msg["List-Unsubscribe"] = f"<mailto:{safe_sender}?subject=unsubscribe>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(safe_body)
    return msg


def _smtp_deliver(msg: EmailMessage, max_retries: int = 2) -> None:
    """Send via Hostinger SMTP (SSL 465 or STARTTLS 587) with exponential backoff."""
    settings = get_settings()
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            if settings.smtp_use_ssl:
                with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20) as server:
                    if settings.smtp_username:
                        server.login(settings.smtp_username, settings.smtp_password)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
                    server.starttls()
                    if settings.smtp_username:
                        server.login(settings.smtp_username, settings.smtp_password)
                    server.send_message(msg)
            return
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"SMTP delivery failed after retries: {last_exc}")


def process_outreach_queue(
    db: Session,
    dry_run: bool | None = None,
    apply_delay: bool = False,
    now: datetime | None = None,
) -> list[EmailSent]:
    """Process due queued outreach items through the Daily Email Limit Controller and SMTP sender."""
    settings = get_settings()
    is_dry_run = settings.dry_run if dry_run is None else dry_run
    current = now or datetime.now(UTC)

    due_items = list(
        db.scalars(
            select(OutreachQueue)
            .where(OutreachQueue.status == "queued", OutreachQueue.scheduled_for <= current)
            .order_by(OutreachQueue.scheduled_for.asc())
        ).all()
    )

    sent_records: list[EmailSent] = []
    for idx, item in enumerate(due_items):
        # Idempotency check: never send the same (lead_id, draft_id) twice
        already_sent = db.scalar(
            select(EmailSent.id).where(
                EmailSent.lead_id == item.lead_id,
                EmailSent.draft_id == item.draft_id,
            )
        )
        if already_sent is not None:
            item.status = "sent"
            db.commit()
            continue

        campaign = db.get(Campaign, item.campaign_id)
        draft = db.get(Draft, item.draft_id)
        if not campaign or not draft or draft.status != "approved":
            mark_failed(db, item, "Missing campaign/draft or draft not approved")
            continue

        if not is_within_send_window(campaign, current):
            logger.info(
                "Skipping item outside campaign send window",
                extra={"extra_fields": {"queue_id": item.id, "campaign_id": campaign.id}},
            )
            continue

        gate = check_send_gate(db, campaign, item.recipient_email, now=current)
        if not gate.allowed:
            logger.info(
                "Send blocked by Daily Email Limit Controller",
                extra={"extra_fields": {"queue_id": item.id, "reason": gate.reason}},
            )
            if gate.reason == "recipient_suppressed":
                mark_failed(db, item, "Suppressed recipient")
            continue

        # Atomic lock: queued -> sending
        claim = db.execute(
            update(OutreachQueue)
            .where(OutreachQueue.id == item.id, OutreachQueue.status == "queued")
            .values(status="sending", attempts=item.attempts + 1)
        )
        db.commit()
        if getattr(claim, "rowcount", 0) != 1:
            continue
        db.refresh(item)

        if apply_delay and idx > 0 and settings.max_send_delay_seconds > 0:
            time.sleep(random.uniform(settings.min_send_delay_seconds, settings.max_send_delay_seconds))

        domain_part = campaign.sender_email.split("@")[-1]
        msg_id = f"<{uuid.uuid4()}@{domain_part}>"
        msg = build_email_message(campaign, item.recipient_email, draft.subject, draft.body_text, msg_id)

        if is_dry_run:
            record = mark_sent(db, item, campaign, draft.subject, msg_id, dry_run=True)
            sent_records.append(record)
            logger.info(
                "Dry-run email recorded",
                extra={"extra_fields": {"lead_id": item.lead_id, "message_id": msg_id}},
            )
            continue

        try:
            _smtp_deliver(msg)
            record = mark_sent(db, item, campaign, draft.subject, msg_id, dry_run=False)
            sent_records.append(record)
        except smtplib.SMTPRecipientsRefused as exc:
            record = mark_sent(db, item, campaign, draft.subject, msg_id, dry_run=False)
            mark_bounced(db, record, reason=str(exc))
        except Exception as exc:
            mark_failed(db, item, str(exc))

    return sent_records
