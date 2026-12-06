"""Dashboard & Reports: funnel metrics, daily send volume vs limit, bounce/reply rates, score distribution."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models.analysis import Score
from app.db.models.campaign import Campaign
from app.db.models.lead import Lead, RawLead
from app.db.models.outreach import (
    Approval,
    EmailSent,
    Followup,
    Reply,
    SuppressionEntry,
)
from app.services.limiter.controller import compute_warmup_limit


def get_campaign_dashboard(db: Session, campaign_id: int) -> dict:
    """Compute funnel, send volume, bounce/reply rates, and score distribution for a campaign."""
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise ValueError(f"Campaign {campaign_id} not found")

    raw_count = db.scalar(select(func.count(RawLead.id)).where(RawLead.campaign_id == campaign_id)) or 0
    discovered = db.scalar(select(func.count(Lead.id)).where(Lead.campaign_id == campaign_id)) or 0
    verified = (
        db.scalar(
            select(func.count(Lead.id)).where(
                Lead.campaign_id == campaign_id,
                Lead.status.in_(["verified", "enriched", "analyzed", "qualified", "approved", "sent", "replied", "opted_out"]),
            )
        )
        or 0
    )
    qualified = (
        db.scalar(
            select(func.count(Score.id)).where(Score.campaign_id == campaign_id, Score.qualified.is_(True))
        )
        or 0
    )
    approved = (
        db.scalar(
            select(func.count(Approval.id))
            .join(Lead, Lead.id == Approval.lead_id)
            .where(Lead.campaign_id == campaign_id, Approval.decision == "approved")
        )
        or 0
    )
    sent_total = db.scalar(select(func.count(EmailSent.id)).where(EmailSent.campaign_id == campaign_id)) or 0
    bounced = (
        db.scalar(
            select(func.count(EmailSent.id)).where(EmailSent.campaign_id == campaign_id, EmailSent.status == "bounced")
        )
        or 0
    )
    replied = db.scalar(select(func.count(Reply.id)).where(Reply.campaign_id == campaign_id)) or 0
    opted_out = (
        db.scalar(
            select(func.count(Lead.id)).where(Lead.campaign_id == campaign_id, Lead.status == "opted_out")
        )
        or 0
    )
    followups_pending = (
        db.scalar(
            select(func.count(Followup.id)).where(Followup.campaign_id == campaign_id, Followup.status == "pending")
        )
        or 0
    )

    now = datetime.now(UTC)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    sent_today = (
        db.scalar(
            select(func.count(EmailSent.id)).where(
                EmailSent.campaign_id == campaign_id,
                EmailSent.sent_at >= day_start,
                EmailSent.sent_at < day_end,
            )
        )
        or 0
    )
    daily_limit = compute_warmup_limit(campaign, now)

    scores = list(db.scalars(select(Score.total_score).where(Score.campaign_id == campaign_id)).all())
    score_buckets = {"0-39": 0, "40-59": 0, "60-79": 0, "80-100": 0}
    for s in scores:
        if s < 40:
            score_buckets["0-39"] += 1
        elif s < 60:
            score_buckets["40-59"] += 1
        elif s < 80:
            score_buckets["60-79"] += 1
        else:
            score_buckets["80-100"] += 1

    global_suppressed = db.scalar(select(func.count(SuppressionEntry.id))) or 0

    return {
        "campaign_id": campaign.id,
        "campaign_name": campaign.name,
        "raw_discovered": raw_count,
        "funnel": {
            "discovered": discovered,
            "verified": verified,
            "qualified": qualified,
            "approved": approved,
            "sent": sent_total,
            "replied": replied,
            "opted_out": opted_out,
        },
        "daily_volume": {"sent_today": sent_today, "effective_limit": daily_limit},
        "rates": {
            "bounce_rate": round((bounced / sent_total) * 100, 2) if sent_total else 0.0,
            "reply_rate": round((replied / sent_total) * 100, 2) if sent_total else 0.0,
        },
        "followups_pending": followups_pending,
        "score_distribution": score_buckets,
        "global_suppressed_count": global_suppressed,
    }
