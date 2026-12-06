"""Rules-first opportunity detection + small-model Ollama summarization."""

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.analysis import Opportunity
from app.db.models.campaign import Campaign
from app.db.models.lead import Enrichment, Evidence, Lead
from app.services.ai.ollama_client import OllamaClient


class DetectedOpportunitySchema(BaseModel):
    category: str
    title: str
    description: str
    severity: str = Field(default="medium")
    evidence_ids: list[int] = Field(..., min_length=1)


class LeadSummaryOutput(BaseModel):
    ai_summary: str
    services_offered: list[str] = Field(default_factory=list)
    target_audience: str = ""


def detect_opportunities_rules_first(evidences: list[Evidence]) -> list[DetectedOpportunitySchema]:
    """Deterministic, evidence-cited opportunity detection (rules-first for small-model reliability)."""
    opps: list[DetectedOpportunitySchema] = []
    for ev in evidences:
        if ev.check_type == "availability":
            if ev.ssl_valid is False:
                opps.append(
                    DetectedOpportunitySchema(
                        category="security",
                        title="Missing or invalid HTTPS/SSL",
                        description=f"Site {ev.url} does not present a valid HTTPS certificate.",
                        severity="high",
                        evidence_ids=[ev.id],
                    )
                )
            if ev.response_time_ms and ev.response_time_ms > 2500:
                opps.append(
                    DetectedOpportunitySchema(
                        category="performance",
                        title="Slow page response time",
                        description=f"Measured response time was {ev.response_time_ms} ms.",
                        severity="medium",
                        evidence_ids=[ev.id],
                    )
                )
        elif ev.check_type == "quality":
            sig = ev.signals or {}
            if not sig.get("has_viewport_meta", True):
                opps.append(
                    DetectedOpportunitySchema(
                        category="mobile",
                        title="Missing mobile viewport meta tag",
                        description="Page lacks a responsive viewport meta tag for mobile visitors.",
                        severity="high",
                        evidence_ids=[ev.id],
                    )
                )
            if not sig.get("has_meta_description", True):
                opps.append(
                    DetectedOpportunitySchema(
                        category="seo",
                        title="Missing meta description",
                        description="Homepage is missing an SEO meta description tag.",
                        severity="medium",
                        evidence_ids=[ev.id],
                    )
                )
            if not sig.get("has_cta", True):
                opps.append(
                    DetectedOpportunitySchema(
                        category="conversion",
                        title="Weak or missing call-to-action",
                        description="No clear booking, quote, or consultation CTA detected on homepage.",
                        severity="medium",
                        evidence_ids=[ev.id],
                    )
                )
    return opps


async def analyze_lead_with_ai(
    db: Session,
    campaign: Campaign,
    lead: Lead,
    ollama: OllamaClient | None = None,
    allow_fallback: bool = True,
) -> tuple[Enrichment | None, list[Opportunity]]:
    """Run rules-first opportunity detection and optional local Ollama summarization (temp 0.25)."""
    evidences = list(db.scalars(select(Evidence).where(Evidence.lead_id == lead.id)).all())
    valid_ev_ids = {e.id for e in evidences}
    enrichment = db.scalar(select(Enrichment).where(Enrichment.lead_id == lead.id))

    rule_opps = detect_opportunities_rules_first(evidences)

    summary_text = (
        f"{lead.business_name} ({lead.official_domain or 'no domain'}) "
        f"located in {lead.city or 'unknown city'}. "
        f"Detected {len(rule_opps)} evidence-backed website/outreach opportunities."
    )
    services_offered = enrichment.services_offered if enrichment else []
    target_audience = (enrichment.target_audience or "Local customers") if enrichment else "Local customers"

    if ollama is not None and valid_ev_ids:
        snippets = [
            f"[{e.check_type}] {e.url}: {(e.snippet or '')[:200]}"
            for e in evidences
            if e.snippet
        ][:3]
        system_prompt = (
            "Summarize this local business in 1-2 sentences and list its services and target audience. "
            "Use ONLY the provided facts."
        )
        user_prompt = (
            f"Business: {lead.business_name} ({lead.official_url})\n"
            f"City: {lead.city or 'N/A'}\n"
            f"Snippets: {snippets}"
        )
        try:
            ai_res = await ollama.generate_structured(
                system_prompt, user_prompt, LeadSummaryOutput, temperature=0.25
            )
            summary_text = ai_res.ai_summary
            if ai_res.services_offered:
                services_offered = ai_res.services_offered
            if ai_res.target_audience:
                target_audience = ai_res.target_audience
        except Exception:
            if not allow_fallback:
                raise

    if enrichment:
        enrichment.ai_summary = summary_text
        enrichment.services_offered = services_offered
        enrichment.target_audience = target_audience

    # Replace previous opportunities for idempotency
    for old_opp in db.scalars(select(Opportunity).where(Opportunity.lead_id == lead.id)).all():
        db.delete(old_opp)

    created_opps: list[Opportunity] = []
    for opp in rule_opps:
        cited = [eid for eid in opp.evidence_ids if eid in valid_ev_ids]
        if not cited:
            continue
        row = Opportunity(
            lead_id=lead.id,
            category=opp.category,
            title=opp.title[:255],
            description=opp.description,
            severity=opp.severity,
            evidence_ids=cited,
        )
        db.add(row)
        created_opps.append(row)

    lead.status = "analyzed"
    db.commit()
    return enrichment, created_opps
