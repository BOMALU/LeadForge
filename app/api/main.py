"""FastAPI application entrypoint, APScheduler lifespan, and pipeline/operations endpoints."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.db.base import Base
from app.db.models.lead import Lead
from app.db.models.ops import JobRun
from app.db.models.outreach import Draft
from app.db.session import SessionLocal, engine, get_db
from app.services.ai.ollama_client import OllamaClient
from app.services.ai.research import analyze_lead_with_ai
from app.services.campaign import (
    CampaignCreate,
    CampaignRead,
    create_campaign,
    get_campaign,
    list_campaigns,
)
from app.services.discovery.collector import (
    collect_from_sources,
    persist_and_dedupe_raw_leads,
)
from app.services.drafting.drafter import generate_draft
from app.services.enrichment.enricher import enrich_lead
from app.services.export.exporter import export_campaign_reports
from app.services.followup.scheduler import schedule_due_followups
from app.services.inbox.monitor import poll_imap_inbox
from app.services.reports.dashboard import get_campaign_dashboard
from app.services.review.reviewer import (
    approve_draft,
    list_pending_reviews,
    reject_or_edit_draft,
)
from app.services.scheduler.outreach_scheduler import (
    create_persistent_scheduler,
    enqueue_approved_draft,
)
from app.services.scoring.scorer import export_qualified_leads_csv, score_lead
from app.services.smtp.sender import process_outreach_queue
from app.services.verification.verifier import verify_leads_batch

settings = get_settings()
setup_logging(settings.log_level)
logger = get_logger(__name__)


def _run_outreach_job() -> None:
    with SessionLocal() as db:
        job = JobRun(job_name="outreach_queue_job", status="running")
        db.add(job)
        db.commit()
        try:
            sent = process_outreach_queue(db)
            job.status = "completed"
            job.details = {"sent_count": len(sent)}
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
        finally:
            job.finished_at = datetime.now(UTC)
            db.commit()


def _run_imap_job() -> None:
    with SessionLocal() as db:
        job = JobRun(job_name="imap_poll_job", status="running")
        db.add(job)
        db.commit()
        try:
            replies = asyncio.run(poll_imap_inbox(db))
            job.status = "completed"
            job.details = {"replies_count": len(replies)}
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
        finally:
            job.finished_at = datetime.now(UTC)
            db.commit()


def _run_followup_job() -> None:
    with SessionLocal() as db:
        job = JobRun(job_name="followup_scheduler_job", status="running")
        db.add(job)
        db.commit()
        try:
            total = 0
            for camp in list_campaigns(db):
                if camp.status == "active":
                    fus = asyncio.run(schedule_due_followups(db, camp))
                    total += len(fus)
            job.status = "completed"
            job.details = {"followups_created": total}
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
        finally:
            job.finished_at = datetime.now(UTC)
            db.commit()


def build_and_configure_scheduler() -> BackgroundScheduler:
    """Create persistent APScheduler and register outreach, IMAP, and follow-up jobs."""
    sched = create_persistent_scheduler()
    sched.add_job(
        _run_outreach_job,
        "interval",
        minutes=5,
        id="outreach_queue_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    sched.add_job(
        _run_imap_job,
        "interval",
        minutes=10,
        id="imap_poll_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    sched.add_job(
        _run_followup_job,
        "interval",
        minutes=60,
        id="followup_scheduler_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    return sched


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_data_dirs()
    Base.metadata.create_all(bind=engine)
    sched = build_and_configure_scheduler()
    sched.start()
    logger.info("APScheduler started")
    try:
        yield
    finally:
        sched.shutdown(wait=False)
        logger.info("APScheduler stopped")


app = FastAPI(title="LeadForge AI API", version="0.1.0", lifespan=lifespan)


class ApprovalAction(BaseModel):
    decision: str  # approved | rejected | edited
    reviewer: str = "human"
    notes: str | None = None
    edited_subject: str | None = None
    edited_body: str | None = None


@app.get("/health")
def health_check() -> dict:
    """Health and safety mode check."""
    return {
        "status": "ok",
        "app": settings.app_name,
        "dry_run": settings.dry_run,
        "compliance_region": settings.compliance_region,
    }


@app.get("/campaigns", response_model=list[CampaignRead])
def api_list_campaigns(db: Session = Depends(get_db)) -> list[CampaignRead]:
    return [CampaignRead.model_validate(c) for c in list_campaigns(db)]


@app.post("/campaigns", response_model=dict)
def api_create_campaign(payload: CampaignCreate, db: Session = Depends(get_db)) -> dict:
    try:
        campaign, json_path = create_campaign(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "campaign": CampaignRead.model_validate(campaign).model_dump(),
        "json_export_path": str(json_path),
    }


@app.get("/campaigns/{campaign_id}", response_model=CampaignRead)
def api_get_campaign(campaign_id: int, db: Session = Depends(get_db)) -> CampaignRead:
    campaign = get_campaign(db, campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return CampaignRead.model_validate(campaign)


@app.post("/campaigns/{campaign_id}/discover")
async def api_run_discovery(campaign_id: int, db: Session = Depends(get_db)) -> dict:
    campaign = get_campaign(db, campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    job = JobRun(job_name="discovery", campaign_id=campaign_id, status="running")
    db.add(job)
    db.commit()
    try:
        raw_inputs = await collect_from_sources(campaign)
        raw_rows, leads, csv_path = persist_and_dedupe_raw_leads(db, campaign, raw_inputs)
        job.status = "completed"
        job.details = {"raw_count": len(raw_rows), "deduped_leads": len(leads)}
        return {"raw_count": len(raw_rows), "deduped_leads": len(leads), "csv_path": str(csv_path)}
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
        raise
    finally:
        job.finished_at = datetime.now(UTC)
        db.commit()


@app.post("/campaigns/{campaign_id}/analyze")
async def api_verify_enrich_score(campaign_id: int, db: Session = Depends(get_db)) -> dict:
    campaign = get_campaign(db, campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    job = JobRun(job_name="verify_enrich_score", campaign_id=campaign_id, status="running")
    db.add(job)
    db.commit()
    try:
        leads = list(db.query(Lead).filter(Lead.campaign_id == campaign_id).all())
        html_map = await verify_leads_batch(db, leads)
        ollama = OllamaClient()
        qualified_count = 0
        for lead in leads:
            enrich_lead(db, lead, html=html_map.get(lead.id, ""))
            await analyze_lead_with_ai(db, campaign, lead, ollama=ollama, allow_fallback=True)
            sc = score_lead(db, campaign, lead)
            if sc.qualified:
                qualified_count += 1
                await generate_draft(db, campaign, lead, ollama=ollama, allow_fallback=True)
        csv_path = export_qualified_leads_csv(db, campaign)
        job.status = "completed"
        job.details = {"processed": len(leads), "qualified": qualified_count}
        return {"processed": len(leads), "qualified": qualified_count, "qualified_csv": str(csv_path)}
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
        raise
    finally:
        job.finished_at = datetime.now(UTC)
        db.commit()


@app.get("/reviews/pending")
def api_pending_reviews(campaign_id: int | None = None, db: Session = Depends(get_db)) -> list[dict]:
    items = list_pending_reviews(db, campaign_id=campaign_id)
    return [
        {
            "draft_id": d.id,
            "lead_id": l.id,
            "business_name": l.business_name,
            "subject": d.subject,
            "proposal_summary": d.proposal_summary,
            "cited_evidence_ids": d.cited_evidence_ids,
        }
        for d, l, _ in items
    ]


@app.post("/reviews/{draft_id}")
def api_decide_review(draft_id: int, body: ApprovalAction, db: Session = Depends(get_db)) -> dict:
    draft = db.get(Draft, draft_id)
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    if body.decision == "approved":
        approval = approve_draft(db, draft_id, reviewer=body.reviewer, notes=body.notes)
        campaign = get_campaign(db, draft.campaign_id)
        lead = db.get(Lead, draft.lead_id)
        if campaign and lead and lead.primary_email:
            enqueue_approved_draft(db, campaign, draft, lead)
    else:
        approval = reject_or_edit_draft(
            db,
            draft_id,
            decision=body.decision,
            reviewer=body.reviewer,
            notes=body.notes,
            edited_subject=body.edited_subject,
            edited_body=body.edited_body,
        )
    return {"approval_id": approval.id, "decision": approval.decision}


@app.post("/outreach/process")
def api_process_outreach(db: Session = Depends(get_db)) -> dict:
    sent = process_outreach_queue(db)
    return {"sent_count": len(sent), "dry_run": settings.dry_run}


@app.get("/campaigns/{campaign_id}/dashboard")
def api_dashboard(campaign_id: int, db: Session = Depends(get_db)) -> dict:
    try:
        return get_campaign_dashboard(db, campaign_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/campaigns/{campaign_id}/export")
def api_export(campaign_id: int, db: Session = Depends(get_db)) -> dict:
    campaign = get_campaign(db, campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    paths = export_campaign_reports(db, campaign)
    return {k: str(v) for k, v in paths.items()}
