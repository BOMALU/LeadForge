"""3-Day Follow-up Scheduler: queues follow-ups after delay if no reply and no opt-out."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models.campaign import Campaign
from app.db.models.lead import Lead
from app.db.models.outreach import EmailSent, Followup, Reply
from app.services.ai.ollama_client import OllamaClient
from app.services.drafting.drafter import generate_draft
from app.services.limiter.controller import is_suppressed
from app.services.review.reviewer import approve_draft
from app.services.scheduler.outreach_scheduler import enqueue_approved_draft


async def schedule_due_followups(
    db: Session,
    campaign: Campaign,
    now: datetime | None = None,
    ollama: OllamaClient | None = None,
) -> list[Followup]:
    """
    Find leads in this campaign whose initial email was sent >= followup_delay_days ago,
    with no reply, no opt-out, and fewer than max_followups sent/scheduled.
    """
    if campaign.max_followups <= 0:
        return []

    current = now or datetime.now(UTC)
    cutoff = current - timedelta(days=campaign.followup_delay_days)

    initial_sends = list(
        db.scalars(
            select(EmailSent).where(
                EmailSent.campaign_id == campaign.id,
                EmailSent.is_followup.is_(False),
                EmailSent.status.in_(["sent", "delivered"]),
                EmailSent.sent_at <= cutoff,
            )
        ).all()
    )

    created: list[Followup] = []
    for sent in initial_sends:
        lead = db.get(Lead, sent.lead_id)
        if not lead or not lead.primary_email:
            continue
        if lead.status in {"replied", "opted_out"} or is_suppressed(db, lead.primary_email):
            continue

        has_reply = db.scalar(select(Reply.id).where(Reply.lead_id == lead.id).limit(1))
        if has_reply is not None:
            continue

        existing_fu_count = (
            db.scalar(
                select(func.count(Followup.id)).where(
                    Followup.campaign_id == campaign.id,
                    Followup.lead_id == lead.id,
                )
            )
            or 0
        )
        if existing_fu_count >= campaign.max_followups:
            continue

        fu_num = existing_fu_count + 1
        draft = await generate_draft(
            db,
            campaign,
            lead,
            draft_type="followup",
            feedback_notes=f"Follow-up #{fu_num} referencing prior outreach.",
            ollama=ollama,
        )

        status = "pending"
        if campaign.auto_approve_followups:
            approve_draft(db, draft.id, reviewer="auto_followup_policy", notes="auto_approve_followups enabled")
            enqueue_approved_draft(
                db,
                campaign,
                draft,
                lead,
                is_followup=True,
                followup_number=fu_num,
                scheduled_for=current,
            )
            status = "queued"

        fu = Followup(
            campaign_id=campaign.id,
            lead_id=lead.id,
            followup_number=fu_num,
            due_at=current,
            draft_id=draft.id,
            status=status,
        )
        db.add(fu)
        db.commit()
        db.refresh(fu)
        created.append(fu)

    return created
