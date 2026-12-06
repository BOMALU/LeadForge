"""Campaign ORM model."""

from sqlalchemy import JSON, Boolean, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class Campaign(Base, TimestampMixin):
    """Outreach campaign configuration."""

    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(200), nullable=False, unique=True, index=True)
    niche: Mapped[str] = mapped_column(String(200), nullable=False)
    locations: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    service_offered: Mapped[str] = mapped_column(Text, nullable=False)
    ideal_customer_profile: Mapped[str] = mapped_column(Text, nullable=False)

    sender_name: Mapped[str] = mapped_column(String(150), nullable=False)
    sender_email: Mapped[str] = mapped_column(String(255), nullable=False)
    sender_signature: Mapped[str] = mapped_column(Text, nullable=False)

    daily_email_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    followup_delay_days: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    max_followups: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    auto_approve_followups: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tone: Mapped[str] = mapped_column(String(50), nullable=False, default="professional")
    scoring_threshold: Mapped[int] = mapped_column(Integer, nullable=False, default=60)

    send_window_start: Mapped[str] = mapped_column(String(10), nullable=False, default="09:00")
    send_window_end: Mapped[str] = mapped_column(String(10), nullable=False, default="17:00")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    lawful_basis: Mapped[str] = mapped_column(String(255), nullable=False, default="B2B legitimate interest")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
