"""Campaign configuration validation, persistence, and JSON export."""

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.campaign import Campaign
from app.db.models.ops import AuditLog

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def slugify(value: str) -> str:
    """Create a filesystem-safe slug from campaign name."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "campaign"


class CampaignCreate(BaseModel):
    """Validated campaign setup payload."""

    name: str = Field(..., min_length=2, max_length=200)
    niche: str = Field(..., min_length=2, max_length=200)
    locations: list[str] = Field(..., min_length=1)
    service_offered: str = Field(..., min_length=5, max_length=2000)
    ideal_customer_profile: str = Field(..., min_length=5, max_length=2000)

    sender_name: str = Field(..., min_length=2, max_length=150)
    sender_email: str = Field(..., max_length=255)
    sender_signature: str = Field(..., min_length=2, max_length=2000)

    daily_email_limit: int = Field(default=20, ge=1, le=500)
    followup_delay_days: int = Field(default=3, ge=1, le=30)
    max_followups: int = Field(default=1, ge=0, le=5)
    auto_approve_followups: bool = False
    tone: Literal["professional", "friendly", "direct", "consultative"] = "professional"
    scoring_threshold: int = Field(default=60, ge=0, le=100)

    send_window_start: str = "09:00"
    send_window_end: str = "17:00"
    timezone: str = "UTC"
    lawful_basis: str = "B2B legitimate interest"

    @field_validator("lawful_basis")
    @classmethod
    def validate_lawful_basis(cls, v: str) -> str:
        val = v.strip()
        region = get_settings().compliance_region
        if region in {"EU", "CA"} and len(val) < 5:
            raise ValueError(f"A documented lawful_basis is required for COMPLIANCE_REGION={region}.")
        return val or "B2B legitimate interest"

    @field_validator("locations")
    @classmethod
    def validate_locations(cls, v: list[str]) -> list[str]:
        cleaned = [item.strip() for item in v if item and item.strip()]
        if not cleaned:
            raise ValueError("At least one non-empty location is required.")
        return cleaned

    @field_validator("sender_email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        val = v.strip().lower()
        if not EMAIL_RE.match(val):
            raise ValueError("Invalid sender_email format.")
        return val

    @field_validator("send_window_start", "send_window_end")
    @classmethod
    def validate_hhmm(cls, v: str) -> str:
        val = v.strip()
        if not TIME_HHMM_RE.match(val):
            raise ValueError("Time must be in HH:MM 24-hour format.")
        return val


class CampaignRead(BaseModel):
    """Serialized campaign response."""

    id: int
    name: str
    slug: str
    niche: str
    locations: list[str]
    service_offered: str
    ideal_customer_profile: str
    sender_name: str
    sender_email: str
    sender_signature: str
    daily_email_limit: int
    followup_delay_days: int
    max_followups: int
    auto_approve_followups: bool
    tone: str
    scoring_threshold: int
    send_window_start: str
    send_window_end: str
    timezone: str
    lawful_basis: str
    status: str

    model_config = {"from_attributes": True}


def export_campaign_json(campaign: Campaign, output_dir: Path | None = None) -> Path:
    """Export campaign configuration as a JSON file."""
    settings = get_settings()
    target_dir = output_dir or (settings.data_dir / "campaigns")
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{campaign.slug}.json"
    data = CampaignRead.model_validate(campaign).model_dump()
    out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return out_path


def create_campaign(db: Session, payload: CampaignCreate, export_dir: Path | None = None) -> tuple[Campaign, Path]:
    """Validate, persist campaign to DB, log audit event, and export JSON copy."""
    slug = slugify(payload.name)
    existing = db.scalar(select(Campaign).where((Campaign.name == payload.name) | (Campaign.slug == slug)))
    if existing:
        raise ValueError(f"Campaign with name '{payload.name}' or slug '{slug}' already exists.")

    campaign = Campaign(
        name=payload.name.strip(),
        slug=slug,
        niche=payload.niche.strip(),
        locations=payload.locations,
        service_offered=payload.service_offered.strip(),
        ideal_customer_profile=payload.ideal_customer_profile.strip(),
        sender_name=payload.sender_name.strip(),
        sender_email=payload.sender_email,
        sender_signature=payload.sender_signature.strip(),
        daily_email_limit=payload.daily_email_limit,
        followup_delay_days=payload.followup_delay_days,
        max_followups=payload.max_followups,
        auto_approve_followups=payload.auto_approve_followups,
        tone=payload.tone,
        scoring_threshold=payload.scoring_threshold,
        send_window_start=payload.send_window_start,
        send_window_end=payload.send_window_end,
        timezone=payload.timezone.strip(),
        lawful_basis=payload.lawful_basis,
        status="active",
    )
    db.add(campaign)
    db.flush()

    db.add(
        AuditLog(
            actor="user",
            action="campaign_created",
            entity_type="campaign",
            entity_id=str(campaign.id),
            meta={"name": campaign.name, "slug": campaign.slug},
        )
    )
    db.commit()
    db.refresh(campaign)

    json_path = export_campaign_json(campaign, output_dir=export_dir)
    return campaign, json_path


def list_campaigns(db: Session) -> list[Campaign]:
    """Return all campaigns ordered by newest first."""
    return list(db.scalars(select(Campaign).order_by(Campaign.id.desc())).all())


def get_campaign(db: Session, campaign_id: int) -> Campaign | None:
    """Return a campaign by ID."""
    return db.get(Campaign, campaign_id)
