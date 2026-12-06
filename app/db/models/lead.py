"""Lead discovery, verification, and enrichment ORM models."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, utcnow


class RawLead(Base, TimestampMixin):
    """Raw lead record collected from SearXNG, public directories, or CSV/manual."""

    __tablename__ = "raw_leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)  # searxng | osm_overpass | csv | manual
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    business_name: Mapped[str] = mapped_column(String(255), nullable=False)
    website_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    country: Mapped[str | None] = mapped_column(String(128), nullable=True)
    raw_payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    merged_into_lead_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class Lead(Base, TimestampMixin):
    """Normalized and deduplicated lead."""

    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    business_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    official_domain: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    official_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    domain_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    primary_email: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    primary_phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    country: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    merge_log: Mapped[list[dict]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="discovered", index=True)


class Evidence(Base, TimestampMixin):
    """Traceable verification evidence for a lead."""

    __tablename__ = "evidence"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    check_type: Mapped[str] = mapped_column(String(64), nullable=False)  # domain | availability | quality | contact
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ssl_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    response_time_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    dns_resolved: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    signals: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    screenshot_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Enrichment(Base, TimestampMixin):
    """Merged company, public contact, and business context for a lead."""

    __tablename__ = "enrichment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), unique=True, index=True)
    legal_or_trading_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    company_size_signal: Mapped[str | None] = mapped_column(String(100), nullable=True)
    founding_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    public_emails: Mapped[list[dict]] = mapped_column(JSON, nullable=False, default=list)  # [{email, source_url}]
    public_phones: Mapped[list[dict]] = mapped_column(JSON, nullable=False, default=list)  # [{phone, source_url}]
    contact_form_urls: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    services_offered: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    target_audience: Mapped[str | None] = mapped_column(Text, nullable=True)
    tech_stack: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    social_links: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
