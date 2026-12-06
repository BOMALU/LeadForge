"""Email Status Tracker: manages queued/sent/delivered/bounced/failed/replied/opted_out states."""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.db.models.campaign import Campaign
from app.db.models.lead import Lead
from app.db.models.outreach import EmailSent, OutreachQueue


def mark_sent(
    db: Session,
    queue_item: OutreachQueue,
    campaign: Campaign,
    subject: str,
    message_id: str,
    dry_run: bool = True,
) -> EmailSent:
    now = datetime.now(UTC)
    queue_item.status = "sent"
    record = EmailSent(
        queue_id=queue_item.id,
        campaign_id=campaign.id,
        lead_id=queue_item.lead_id,
        draft_id=queue_item.draft_id,
        recipient_email=queue_item.recipient_email,
        subject=subject,
        message_id=message_id,
        is_followup=queue_item.is_followup,
        dry_run=dry_run,
        status="sent",
        sent_at=now,
    )
    db.add(record)
    lead = db.get(Lead, queue_item.lead_id)
    if lead:
        lead.status = "sent"
    db.commit()
    db.refresh(record)
    return record


def mark_delivered(db: Session, email_sent: EmailSent) -> None:
    email_sent.status = "delivered"
    email_sent.delivered_at = datetime.now(UTC)
    db.commit()


def mark_bounced(db: Session, email_sent: EmailSent, reason: str = "") -> None:
    email_sent.status = "bounced"
    email_sent.bounced_at = datetime.now(UTC)
    if email_sent.queue_id:
        q = db.get(OutreachQueue, email_sent.queue_id)
        if q:
            q.status = "bounced"
            q.last_error = reason[:500]
    db.commit()


def mark_failed(db: Session, queue_item: OutreachQueue, error: str) -> None:
    queue_item.status = "failed"
    queue_item.last_error = error[:500]
    db.commit()
