"""AI proposal & email drafting grounded strictly in verified evidence."""

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.analysis import Opportunity
from app.db.models.campaign import Campaign
from app.db.models.lead import Evidence, Lead
from app.db.models.outreach import Draft
from app.services.ai.ollama_client import OllamaClient


class DraftOutputSchema(BaseModel):
    proposal_summary: str = Field(..., min_length=10)
    subject: str = Field(..., min_length=3, max_length=200)
    body_text: str = Field(..., min_length=20)
    cited_evidence_ids: list[int] = Field(default_factory=list)


def ensure_compliance_footer(body_text: str, campaign: Campaign) -> str:
    """Ensure sender signature, physical address, and visible opt-out line are present."""
    settings = get_settings()
    text = body_text.rstrip()
    has_addr = settings.sender_physical_address in text
    has_optout = "unsubscribe" in text.lower() or "opt out" in text.lower() or "opt-out" in text.lower()
    if has_addr and has_optout:
        return text
    if settings.compliance_region == "EU":
        opt_out = (
            "If you prefer not to hear from us or wish to request data erasure under GDPR, "
            "reply with 'unsubscribe' and we will remove you immediately."
        )
    elif settings.compliance_region == "CA":
        opt_out = (
            "To withdraw consent and unsubscribe immediately under CASL, reply with 'unsubscribe'."
        )
    else:
        opt_out = "If you prefer not to hear from us again, simply reply with 'unsubscribe' and we will remove you immediately."
    parts = [text]
    if campaign.sender_signature and campaign.sender_signature not in text:
        parts.append(campaign.sender_signature)
    if not has_addr:
        parts.append(settings.sender_physical_address)
    if not has_optout:
        parts.append(opt_out)
    return "\n\n".join(parts)


def sanitize_subject(subject: str) -> str:
    """Prevent header injection (CR/LF) and deceptive Re:/Fwd: prefixes."""
    cleaned = subject.replace("\r", " ").replace("\n", " ").strip()
    while cleaned.lower().startswith(("re:", "fwd:", "fw:")):
        cleaned = cleaned.split(":", 1)[1].strip()
    return cleaned[:255] or "Quick idea for your website"


# Backward-compatible aliases
_append_compliance_footer = ensure_compliance_footer
_sanitize_subject = sanitize_subject


def _deterministic_draft_fallback(
    campaign: Campaign,
    lead: Lead,
    opportunities: list[Opportunity],
    feedback_notes: str | None = None,
) -> DraftOutputSchema:
    top_opps = opportunities[:2]
    evidence_ids = sorted({eid for opp in top_opps for eid in opp.evidence_ids})
    findings = "; ".join(f"{o.title} ({o.description})" for o in top_opps) or (
        f"your current website at {lead.official_url or lead.business_name}"
    )

    proposal_summary = (
        f"Proposal for {lead.business_name}: Address {len(top_opps)} verified findings "
        f"({findings}) via {campaign.service_offered}."
    )
    subject = f"{lead.business_name} - {campaign.service_offered[:50]}"
    note_line = f"\nNote addressed: {feedback_notes}\n" if feedback_notes else ""
    body_text = (
        f"Hi {lead.business_name} team,\n\n"
        f"I reviewed {lead.official_url or lead.business_name} and noticed: {findings}.\n"
        f"We help {campaign.niche} businesses with {campaign.service_offered}.{note_line}\n"
        f"Would you be open to a brief 10-minute call this week to walk through these findings?"
    )
    return DraftOutputSchema(
        proposal_summary=proposal_summary,
        subject=subject,
        body_text=body_text,
        cited_evidence_ids=evidence_ids,
    )


async def generate_draft(
    db: Session,
    campaign: Campaign,
    lead: Lead,
    draft_type: str = "initial",
    feedback_notes: str | None = None,
    ollama: OllamaClient | None = None,
    allow_fallback: bool = True,
) -> Draft:
    """Generate a personalized proposal summary & email draft citing verified evidence only."""
    opportunities = list(db.scalars(select(Opportunity).where(Opportunity.lead_id == lead.id)).all())
    evidences = list(db.scalars(select(Evidence).where(Evidence.lead_id == lead.id)).all())
    valid_ev_ids = {e.id for e in evidences}

    max_ver = db.scalar(
        select(func.max(Draft.version)).where(Draft.lead_id == lead.id, Draft.draft_type == draft_type)
    )
    next_version = (max_ver or 0) + 1

    output: DraftOutputSchema | None = None
    if ollama is not None and valid_ev_ids:
        system_prompt = (
            f"Write a {campaign.tone} B2B outreach email and proposal summary. "
            "Use ONLY verified evidence provided. Never fabricate familiarity, never use 'Re:' in subject, "
            "and cite evidence IDs."
        )
        opp_text = [
            {"title": o.title, "description": o.description, "evidence_ids": o.evidence_ids}
            for o in opportunities
        ]
        user_prompt = (
            f"Business: {lead.business_name} ({lead.official_url})\n"
            f"Service: {campaign.service_offered}\n"
            f"Sender: {campaign.sender_name}\n"
            f"Opportunities: {opp_text}\n"
            f"Reviewer feedback to incorporate: {feedback_notes or 'None'}"
        )
        try:
            output = await ollama.generate_structured(
                system_prompt, user_prompt, DraftOutputSchema, temperature=0.55
            )
        except Exception:
            if not allow_fallback:
                raise

    if output is None:
        output = _deterministic_draft_fallback(campaign, lead, opportunities, feedback_notes=feedback_notes)

    cited = [eid for eid in output.cited_evidence_ids if eid in valid_ev_ids]
    if not cited and opportunities:
        cited = sorted({eid for o in opportunities for eid in o.evidence_ids if eid in valid_ev_ids})

    draft = Draft(
        lead_id=lead.id,
        campaign_id=campaign.id,
        draft_type=draft_type,
        version=next_version,
        proposal_summary=output.proposal_summary,
        subject=_sanitize_subject(output.subject),
        body_text=_append_compliance_footer(output.body_text, campaign),
        cited_evidence_ids=cited,
        status="pending_review",
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft
