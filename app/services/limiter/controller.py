"""Daily Email Limit Controller: single gate for initial emails and follow-ups."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.campaign import Campaign
from app.db.models.outreach import EmailSent, SuppressionEntry


@dataclass
class GateDecision:
    allowed: bool
    reason: str
    effective_daily_limit: int
    sent_today_campaign: int
    sent_today_global: int


def is_suppressed(db: Session, email: str) -> bool:
    """Return True if email or its domain is on the global permanent suppression list."""
    normalized = email.strip().lower()
    domain = normalized.split("@")[-1] if "@" in normalized else None
    entry = db.scalar(
        select(SuppressionEntry).where(
            (SuppressionEntry.email == normalized)
            | ((SuppressionEntry.domain == domain) & (SuppressionEntry.domain.is_not(None)))
        )
    )
    return entry is not None


def compute_warmup_limit(campaign: Campaign, now: datetime | None = None) -> int:
    """Compute effective daily limit with warm-up ramp if enabled."""
    settings = get_settings()
    if not settings.warmup_enabled:
        return campaign.daily_email_limit
    current = now or datetime.now(UTC)
    created = campaign.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    days_active = max(0, (current.date() - created.date()).days)
    ramped = settings.warmup_start_limit + (days_active * settings.warmup_daily_increment)
    return min(campaign.daily_email_limit, ramped, settings.global_daily_email_cap)


def check_send_gate(
    db: Session,
    campaign: Campaign,
    recipient_email: str,
    per_domain_daily_cap: int = 2,
    now: datetime | None = None,
) -> GateDecision:
    """
    Single gate for BOTH initial emails and follow-ups.
    Checks: global suppression list, campaign warm-up/daily cap, global daily cap, and per-domain throttle.
    """
    settings = get_settings()
    current = now or datetime.now(UTC)
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)

    if is_suppressed(db, recipient_email):
        return GateDecision(False, "recipient_suppressed", 0, 0, 0)

    effective_limit = compute_warmup_limit(campaign, current)

    sent_today_campaign = (
        db.scalar(
            select(func.count(EmailSent.id)).where(
                EmailSent.campaign_id == campaign.id,
                EmailSent.sent_at >= day_start,
                EmailSent.sent_at < day_end,
                EmailSent.status != "failed",
            )
        )
        or 0
    )
    if sent_today_campaign >= effective_limit:
        return GateDecision(False, "campaign_daily_limit_reached", effective_limit, sent_today_campaign, 0)

    sent_today_global = (
        db.scalar(
            select(func.count(EmailSent.id)).where(
                EmailSent.sent_at >= day_start,
                EmailSent.sent_at < day_end,
                EmailSent.status != "failed",
            )
        )
        or 0
    )
    if sent_today_global >= settings.global_daily_email_cap:
        return GateDecision(
            False, "global_daily_cap_reached", effective_limit, sent_today_campaign, sent_today_global
        )

    domain = recipient_email.strip().lower().split("@")[-1]
    sent_to_domain_today = (
        db.scalar(
            select(func.count(EmailSent.id)).where(
                EmailSent.sent_at >= day_start,
                EmailSent.sent_at < day_end,
                EmailSent.recipient_email.ilike(f"%@{domain}"),
                EmailSent.status != "failed",
            )
        )
        or 0
    )
    if sent_to_domain_today >= per_domain_daily_cap:
        return GateDecision(
            False, "per_domain_throttle_reached", effective_limit, sent_today_campaign, sent_today_global
        )

    return GateDecision(True, "ok", effective_limit, sent_today_campaign, sent_today_global)
