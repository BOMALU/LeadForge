"""Outreach Scheduler: schedules approved emails inside send windows & configures APScheduler."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.campaign import Campaign
from app.db.models.lead import Lead
from app.db.models.outreach import Draft, OutreachQueue
from app.services.limiter.controller import is_suppressed


def is_within_send_window(campaign: Campaign, now: datetime | None = None) -> bool:
    """Return True if current time in campaign.timezone is inside [send_window_start, send_window_end]."""
    tz = ZoneInfo(campaign.timezone or "UTC")
    local_t = (now or datetime.now(UTC)).astimezone(tz).time()
    start_h, start_m = map(int, campaign.send_window_start.split(":"))
    end_h, end_m = map(int, campaign.send_window_end.split(":"))
    win_start = time(start_h, start_m)
    win_end = time(end_h, end_m)
    if win_start <= win_end:
        return win_start <= local_t <= win_end
    return local_t >= win_start or local_t <= win_end


def next_send_slot(campaign: Campaign, from_dt: datetime | None = None) -> datetime:
    """Compute the next UTC datetime falling inside the campaign's send window and timezone."""
    tz = ZoneInfo(campaign.timezone or "UTC")
    base = (from_dt or datetime.now(UTC)).astimezone(tz)
    start_h, start_m = map(int, campaign.send_window_start.split(":"))
    end_h, end_m = map(int, campaign.send_window_end.split(":"))
    win_start = time(start_h, start_m)
    win_end = time(end_h, end_m)

    local_t = base.time()
    if win_start <= local_t <= win_end:
        slot_local = base
    elif local_t < win_start:
        slot_local = base.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
    else:
        next_day = base + timedelta(days=1)
        slot_local = next_day.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
    return slot_local.astimezone(UTC)


def enqueue_approved_draft(
    db: Session,
    campaign: Campaign,
    draft: Draft,
    lead: Lead,
    is_followup: bool = False,
    followup_number: int = 0,
    scheduled_for: datetime | None = None,
) -> OutreachQueue:
    """Queue an explicitly approved draft for sending."""
    if draft.status != "approved":
        raise ValueError("Only explicitly approved drafts can be queued for outreach.")
    if not lead.primary_email:
        raise ValueError(f"Lead {lead.id} has no primary_email.")
    if is_suppressed(db, lead.primary_email):
        raise ValueError(f"Recipient {lead.primary_email} is on the global suppression list.")

    existing = db.scalar(
        select(OutreachQueue).where(OutreachQueue.draft_id == draft.id, OutreachQueue.status == "queued")
    )
    if existing:
        return existing

    domain = lead.primary_email.strip().lower().split("@")[-1]
    item = OutreachQueue(
        campaign_id=campaign.id,
        lead_id=lead.id,
        draft_id=draft.id,
        recipient_email=lead.primary_email.strip().lower(),
        recipient_domain=domain,
        is_followup=is_followup,
        followup_number=followup_number,
        scheduled_for=scheduled_for or next_send_slot(campaign),
        status="queued",
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def create_persistent_scheduler() -> BackgroundScheduler:
    """Create APScheduler instance with SQLite job persistence."""
    settings = get_settings()
    jobstores = {"default": SQLAlchemyJobStore(url=settings.database_url)}
    return BackgroundScheduler(jobstores=jobstores, timezone="UTC")
