"""Export all ORM models so Alembic and SQLAlchemy metadata discover them."""

from app.db.models.analysis import Opportunity, Score
from app.db.models.campaign import Campaign
from app.db.models.lead import Enrichment, Evidence, Lead, RawLead
from app.db.models.ops import AuditLog, JobRun
from app.db.models.outreach import (
    Approval,
    Draft,
    EmailSent,
    Followup,
    OutreachQueue,
    Reply,
    SuppressionEntry,
)

__all__ = [
    "Approval",
    "AuditLog",
    "Campaign",
    "Draft",
    "EmailSent",
    "Enrichment",
    "Evidence",
    "Followup",
    "JobRun",
    "Lead",
    "Opportunity",
    "OutreachQueue",
    "RawLead",
    "Reply",
    "Score",
    "SuppressionEntry",
]
