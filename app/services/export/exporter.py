"""CSV and multi-sheet Excel exporter for raw, qualified, sent, replied, and suppressed lists."""

from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.analysis import Score
from app.db.models.campaign import Campaign
from app.db.models.lead import Lead, RawLead
from app.db.models.outreach import EmailSent, Reply, SuppressionEntry
from app.services.reports.dashboard import get_campaign_dashboard


def _build_export_frames(db: Session, campaign: Campaign) -> dict[str, pd.DataFrame]:
    raw_rows = list(db.scalars(select(RawLead).where(RawLead.campaign_id == campaign.id)).all())
    qual_rows = db.execute(
        select(Lead, Score)
        .join(Score, Score.lead_id == Lead.id)
        .where(Score.campaign_id == campaign.id, Score.qualified.is_(True))
    ).all()
    sent_rows = list(db.scalars(select(EmailSent).where(EmailSent.campaign_id == campaign.id)).all())
    reply_rows = list(db.scalars(select(Reply).where(Reply.campaign_id == campaign.id)).all())
    suppressed_rows = list(db.scalars(select(SuppressionEntry)).all())

    dash = get_campaign_dashboard(db, campaign.id)
    summary_df = pd.DataFrame(
        [
            {"metric": "campaign_name", "value": campaign.name},
            {"metric": "discovered", "value": dash["funnel"]["discovered"]},
            {"metric": "verified", "value": dash["funnel"]["verified"]},
            {"metric": "qualified", "value": dash["funnel"]["qualified"]},
            {"metric": "approved", "value": dash["funnel"]["approved"]},
            {"metric": "sent", "value": dash["funnel"]["sent"]},
            {"metric": "replied", "value": dash["funnel"]["replied"]},
            {"metric": "opted_out", "value": dash["funnel"]["opted_out"]},
            {"metric": "bounce_rate_pct", "value": dash["rates"]["bounce_rate"]},
            {"metric": "reply_rate_pct", "value": dash["rates"]["reply_rate"]},
        ]
    )

    raw_df = pd.DataFrame(
        [
            {
                "id": r.id,
                "source": r.source,
                "business_name": r.business_name,
                "website_url": r.website_url,
                "email": r.email,
                "phone": r.phone,
                "city": r.city,
                "collected_at": r.collected_at.isoformat(),
            }
            for r in raw_rows
        ]
    )

    qual_df = pd.DataFrame(
        [
            {
                "lead_id": l.id,
                "business_name": l.business_name,
                "official_domain": l.official_domain,
                "primary_email": l.primary_email,
                "city": l.city,
                "total_score": s.total_score,
                "status": l.status,
            }
            for l, s in qual_rows
        ]
    )

    sent_df = pd.DataFrame(
        [
            {
                "id": e.id,
                "lead_id": e.lead_id,
                "recipient_email": e.recipient_email,
                "subject": e.subject,
                "status": e.status,
                "dry_run": e.dry_run,
                "is_followup": e.is_followup,
                "sent_at": e.sent_at.isoformat(),
            }
            for e in sent_rows
        ]
    )

    replied_df = pd.DataFrame(
        [
            {
                "id": r.id,
                "lead_id": r.lead_id,
                "sender_email": r.sender_email,
                "subject": r.subject,
                "classification": r.classification,
                "received_at": r.received_at.isoformat(),
            }
            for r in reply_rows
        ]
    )

    suppressed_df = pd.DataFrame(
        [
            {
                "email": s.email,
                "domain": s.domain,
                "reason": s.reason,
                "source": s.source,
                "suppressed_at": s.suppressed_at.isoformat(),
            }
            for s in suppressed_rows
        ]
    )

    return {
        "Summary": summary_df,
        "RawLeads": raw_df,
        "QualifiedLeads": qual_df,
        "EmailsSent": sent_df,
        "Replies": replied_df,
        "SuppressionList": suppressed_df,
    }


def export_campaign_reports(
    db: Session,
    campaign: Campaign,
    output_dir: Path | None = None,
) -> dict[str, Path]:
    """Export individual CSVs (raw, qualified, sent, replied, suppressed) and a multi-sheet Excel workbook."""
    settings = get_settings()
    out_dir = output_dir or (settings.data_dir / "exports" / campaign.slug)
    out_dir.mkdir(parents=True, exist_ok=True)

    frames = _build_export_frames(db, campaign)
    paths: dict[str, Path] = {}

    csv_names = {
        "RawLeads": "raw_leads.csv",
        "QualifiedLeads": "qualified_leads.csv",
        "EmailsSent": "sent_emails.csv",
        "Replies": "replied_leads.csv",
        "SuppressionList": "suppressed_list.csv",
    }
    for sheet, filename in csv_names.items():
        p = out_dir / filename
        frames[sheet].to_csv(p, index=False)
        paths[sheet] = p

    xlsx_path = out_dir / f"{campaign.slug}_report.xlsx"
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        for sheet_name, df in frames.items():
            df.to_excel(writer, sheet_name=sheet_name, index=False)
    paths["excel"] = xlsx_path
    return paths
