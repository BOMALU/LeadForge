"""Transparent 0-100 lead scoring, qualification, and qualified_leads CSV export."""

from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.analysis import Opportunity, Score
from app.db.models.campaign import Campaign
from app.db.models.lead import Enrichment, Evidence, Lead


def score_lead(db: Session, campaign: Campaign, lead: Lead) -> Score:
    """
    Compute a transparent 0-100 score across 4 factors:
    - fit_score (0..30): location & website presence match
    - opportunity_score (0..30): evidence-backed opportunities count & severity
    - contactability_score (0..25): public email, phone, contact form availability
    - confidence_score (0..15): domain confidence & HTTP availability
    """
    enrichment = db.scalar(select(Enrichment).where(Enrichment.lead_id == lead.id))
    opportunities = list(db.scalars(select(Opportunity).where(Opportunity.lead_id == lead.id)).all())
    evidences = list(db.scalars(select(Evidence).where(Evidence.lead_id == lead.id)).all())

    # 1. Fit (0..30)
    fit = 10.0
    if lead.city and any(lead.city.lower() in loc.lower() for loc in campaign.locations):
        fit += 10.0
    if lead.official_domain:
        fit += 10.0
    fit = min(30.0, fit)

    # 2. Opportunity strength (0..30)
    opp_points = 0.0
    for opp in opportunities:
        opp_points += 12.0 if opp.severity == "high" else 8.0
    opportunity_score = min(30.0, opp_points)

    # 3. Contactability (0..25)
    contact = 0.0
    if lead.primary_email or (enrichment and enrichment.public_emails):
        contact += 15.0
    if lead.primary_phone or (enrichment and enrichment.public_phones):
        contact += 5.0
    if enrichment and enrichment.contact_form_urls:
        contact += 5.0
    contactability_score = min(25.0, contact)

    # 4. Data confidence (0..15)
    avail_ok = any(e.check_type == "availability" and e.http_status and 200 <= e.http_status < 400 for e in evidences)
    conf = (lead.domain_confidence * 10.0) + (5.0 if avail_ok else 0.0)
    confidence_score = min(15.0, round(conf, 2))

    total = round(fit + opportunity_score + contactability_score + confidence_score, 2)
    qualified = total >= campaign.scoring_threshold

    breakdown = {
        "fit": {"score": fit, "max": 30, "city": lead.city, "has_domain": bool(lead.official_domain)},
        "opportunity": {"score": opportunity_score, "max": 30, "count": len(opportunities)},
        "contactability": {"score": contactability_score, "max": 25, "has_email": bool(lead.primary_email)},
        "confidence": {"score": confidence_score, "max": 15, "domain_confidence": lead.domain_confidence},
        "threshold": campaign.scoring_threshold,
    }

    existing = db.scalar(select(Score).where(Score.lead_id == lead.id))
    if existing:
        existing.total_score = total
        existing.fit_score = fit
        existing.opportunity_score = opportunity_score
        existing.contactability_score = contactability_score
        existing.confidence_score = confidence_score
        existing.breakdown = breakdown
        existing.qualified = qualified
        score_row = existing
    else:
        score_row = Score(
            lead_id=lead.id,
            campaign_id=campaign.id,
            total_score=total,
            fit_score=fit,
            opportunity_score=opportunity_score,
            contactability_score=contactability_score,
            confidence_score=confidence_score,
            breakdown=breakdown,
            qualified=qualified,
        )
        db.add(score_row)

    lead.status = "qualified" if qualified else "disqualified"
    db.commit()
    db.refresh(score_row)
    return score_row


def export_qualified_leads_csv(
    db: Session,
    campaign: Campaign,
    output_dir: Path | None = None,
) -> Path:
    """Export all qualified leads for a campaign to CSV."""
    settings = get_settings()
    out_dir = output_dir or settings.data_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"qualified_leads_{campaign.slug}.csv"

    rows = db.execute(
        select(Lead, Score)
        .join(Score, Score.lead_id == Lead.id)
        .where(Score.campaign_id == campaign.id, Score.qualified.is_(True))
        .order_by(Score.total_score.desc())
    ).all()

    data = [
        {
            "lead_id": lead.id,
            "business_name": lead.business_name,
            "official_domain": lead.official_domain,
            "official_url": lead.official_url,
            "primary_email": lead.primary_email,
            "primary_phone": lead.primary_phone,
            "city": lead.city,
            "total_score": score.total_score,
            "fit_score": score.fit_score,
            "opportunity_score": score.opportunity_score,
            "contactability_score": score.contactability_score,
            "confidence_score": score.confidence_score,
        }
        for lead, score in rows
    ]
    pd.DataFrame(data).to_csv(csv_path, index=False)
    return csv_path
