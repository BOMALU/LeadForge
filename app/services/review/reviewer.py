"""Human review & approval workflow. Nothing is queued or sent without explicit approval."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.campaign import Campaign
from app.db.models.lead import Evidence, Lead
from app.db.models.ops import AuditLog
from app.db.models.outreach import Approval, Draft
from app.services.drafting.drafter import ensure_compliance_footer, sanitize_subject


def list_pending_reviews(db: Session, campaign_id: int | None = None) -> list[tuple[Draft, Lead, list[Evidence]]]:
    """Return drafts awaiting human approval along with lead and cited evidence."""
    stmt = select(Draft, Lead).join(Lead, Lead.id == Draft.lead_id).where(Draft.status == "pending_review")
    if campaign_id is not None:
        stmt = stmt.where(Draft.campaign_id == campaign_id)
    stmt = stmt.order_by(Draft.id.asc())

    items: list[tuple[Draft, Lead, list[Evidence]]] = []
    for draft, lead in db.execute(stmt).all():
        evidences = list(db.scalars(select(Evidence).where(Evidence.lead_id == lead.id)).all())
        items.append((draft, lead, evidences))
    return items


def approve_draft(
    db: Session,
    draft_id: int,
    reviewer: str = "human",
    notes: str | None = None,
) -> Approval:
    """Explicitly approve a draft so it can be scheduled for outreach."""
    draft = db.get(Draft, draft_id)
    if not draft:
        raise ValueError(f"Draft {draft_id} not found.")
    lead = db.get(Lead, draft.lead_id)
    if not lead:
        raise ValueError(f"Lead {draft.lead_id} not found.")

    draft.status = "approved"
    lead.status = "approved"

    approval = Approval(
        draft_id=draft.id,
        lead_id=lead.id,
        decision="approved",
        reviewer=reviewer,
        notes=notes,
        decided_at=datetime.now(UTC),
    )
    db.add(approval)
    db.add(
        AuditLog(
            actor=reviewer,
            action="draft_approved",
            entity_type="draft",
            entity_id=str(draft.id),
            meta={"lead_id": lead.id, "campaign_id": draft.campaign_id},
        )
    )
    db.commit()
    db.refresh(approval)
    return approval


def reject_or_edit_draft(
    db: Session,
    draft_id: int,
    decision: str,
    reviewer: str = "human",
    notes: str | None = None,
    edited_subject: str | None = None,
    edited_body: str | None = None,
) -> Approval:
    """
    Reject a draft (for AI regeneration) or apply manual edits (still requiring approval before send).
    """
    if decision not in {"rejected", "edited"}:
        raise ValueError("decision must be 'rejected' or 'edited'")
    draft = db.get(Draft, draft_id)
    if not draft:
        raise ValueError(f"Draft {draft_id} not found.")

    if decision == "edited":
        campaign = db.get(Campaign, draft.campaign_id)
        if edited_subject is not None:
            draft.subject = sanitize_subject(edited_subject)
        if edited_body is not None:
            body_cleaned = edited_body.strip()
            if campaign:
                body_cleaned = ensure_compliance_footer(body_cleaned, campaign)
            draft.body_text = body_cleaned
        draft.status = "pending_review"
    else:
        draft.status = "rejected"

    approval = Approval(
        draft_id=draft.id,
        lead_id=draft.lead_id,
        decision=decision,
        reviewer=reviewer,
        notes=notes,
        decided_at=datetime.now(UTC),
    )
    db.add(approval)
    db.add(
        AuditLog(
            actor=reviewer,
            action=f"draft_{decision}",
            entity_type="draft",
            entity_id=str(draft.id),
            meta={"lead_id": draft.lead_id, "notes": notes},
        )
    )
    db.commit()
    db.refresh(approval)
    return approval
