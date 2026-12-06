"""LeadForge AI Streamlit UI."""

from pathlib import Path
import sys

_ROOT = str(Path(__file__).resolve().parents[2])
_UI_DIR = str(Path(__file__).resolve().parent)
if _UI_DIR in sys.path:
    sys.path.remove(_UI_DIR)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import streamlit as st

import app.db.models  # noqa: F401
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.services.campaign import CampaignCreate, create_campaign, list_campaigns
from app.services.discovery.collector import persist_and_dedupe_raw_leads
from app.services.discovery.csv_manual import create_manual_lead, load_seed_csv
from app.services.drafting.drafter import generate_draft
from app.services.export.exporter import export_campaign_reports
from app.services.reports.dashboard import get_campaign_dashboard
from app.services.review.reviewer import (
    approve_draft,
    list_pending_reviews,
    reject_or_edit_draft,
)
from app.services.scheduler.outreach_scheduler import enqueue_approved_draft
from app.services.smtp.sender import process_outreach_queue

settings = get_settings()
Base.metadata.create_all(bind=engine)

st.set_page_config(page_title="LeadForge AI", page_icon="LF", layout="wide")
st.title("LeadForge AI")
st.caption(
    f"Mode: {'DRY-RUN (safe)' if settings.dry_run else 'LIVE SEND'} | "
    f"Compliance Region: {settings.compliance_region}"
)


def render_campaign_wizard() -> None:
    """Step-by-step Campaign Setup Wizard."""
    st.header("Campaign Setup Wizard")

    if "wizard_step" not in st.session_state:
        st.session_state.wizard_step = 1
    if "wizard_data" not in st.session_state:
        st.session_state.wizard_data = {}

    step = st.session_state.wizard_step
    st.progress(step / 3, text=f"Step {step} of 3")

    if step == 1:
        st.subheader("1. Target & Offer")
        name = st.text_input("Campaign Name", value=st.session_state.wizard_data.get("name", ""))
        niche = st.text_input(
            "Target Niche / Industry",
            value=st.session_state.wizard_data.get("niche", ""),
            placeholder="e.g. Dental Clinics, Roofing Contractors",
        )
        locations_raw = st.text_area(
            "Target Locations (comma or newline separated)",
            value=st.session_state.wizard_data.get("locations_raw", ""),
            placeholder="Austin, TX\nRound Rock, TX",
        )
        service_offered = st.text_area(
            "Service Offered",
            value=st.session_state.wizard_data.get("service_offered", ""),
            placeholder="Local SEO & website conversion optimization",
        )
        icp = st.text_area(
            "Ideal Customer Profile (ICP)",
            value=st.session_state.wizard_data.get("ideal_customer_profile", ""),
            placeholder="Independent practices with 5-25 staff and outdated websites",
        )
        lawful_basis = st.text_input(
            "Lawful Basis (Required for EU/CA)",
            value=st.session_state.wizard_data.get("lawful_basis", "B2B legitimate interest"),
        )
        if st.button("Next: Sender Identity"):
            locations = [loc.strip() for loc in locations_raw.replace("\n", ",").split(",") if loc.strip()]
            if not name.strip() or not niche.strip() or not locations or not service_offered.strip() or not icp.strip():
                st.error("Please fill in all required fields.")
            else:
                st.session_state.wizard_data.update(
                    {
                        "name": name.strip(),
                        "niche": niche.strip(),
                        "locations": locations,
                        "locations_raw": locations_raw,
                        "service_offered": service_offered.strip(),
                        "ideal_customer_profile": icp.strip(),
                        "lawful_basis": lawful_basis.strip(),
                    }
                )
                st.session_state.wizard_step = 2
                st.rerun()

    elif step == 2:
        st.subheader("2. Sender Identity & Outreach Rules")
        sender_name = st.text_input("Sender Name", value=st.session_state.wizard_data.get("sender_name", ""))
        sender_email = st.text_input("Sender Email", value=st.session_state.wizard_data.get("sender_email", ""))
        sender_signature = st.text_area(
            "Sender Signature",
            value=st.session_state.wizard_data.get("sender_signature", "Best regards,\n"),
        )
        col1, col2 = st.columns(2)
        with col1:
            daily_limit = st.number_input(
                "Daily Email Limit",
                min_value=1,
                max_value=500,
                value=int(st.session_state.wizard_data.get("daily_email_limit", 20)),
            )
            followup_delay = st.number_input(
                "Follow-up Delay (days)",
                min_value=1,
                max_value=30,
                value=int(st.session_state.wizard_data.get("followup_delay_days", 3)),
            )
            max_followups = st.number_input(
                "Max Follow-ups",
                min_value=0,
                max_value=5,
                value=int(st.session_state.wizard_data.get("max_followups", 1)),
            )
        with col2:
            tone = st.selectbox(
                "Outreach Tone",
                ["professional", "friendly", "direct", "consultative"],
                index=0,
            )
            scoring_threshold = st.slider(
                "Scoring Qualification Threshold",
                min_value=0,
                max_value=100,
                value=int(st.session_state.wizard_data.get("scoring_threshold", 60)),
            )
            auto_approve_followups = st.checkbox(
                "Auto-approve Follow-ups",
                value=bool(st.session_state.wizard_data.get("auto_approve_followups", False)),
            )

        c1, c2 = st.columns(2)
        if c1.button("Back"):
            st.session_state.wizard_step = 1
            st.rerun()
        if c2.button("Next: Review & Save"):
            st.session_state.wizard_data.update(
                {
                    "sender_name": sender_name.strip(),
                    "sender_email": sender_email.strip(),
                    "sender_signature": sender_signature.strip(),
                    "daily_email_limit": int(daily_limit),
                    "followup_delay_days": int(followup_delay),
                    "max_followups": int(max_followups),
                    "tone": tone,
                    "scoring_threshold": int(scoring_threshold),
                    "auto_approve_followups": auto_approve_followups,
                }
            )
            st.session_state.wizard_step = 3
            st.rerun()

    elif step == 3:
        st.subheader("3. Review & Save Campaign")
        data = st.session_state.wizard_data
        st.json({k: v for k, v in data.items() if k != "locations_raw"})
        c1, c2 = st.columns(2)
        if c1.button("Back"):
            st.session_state.wizard_step = 2
            st.rerun()
        if c2.button("Save Campaign", type="primary"):
            try:
                payload = CampaignCreate(**{k: v for k, v in data.items() if k != "locations_raw"})
                with SessionLocal() as db:
                    campaign, json_path = create_campaign(db, payload)
                st.success(f"Campaign '{campaign.name}' saved (ID {campaign.id}) and exported to {json_path}")
                st.session_state.wizard_step = 1
                st.session_state.wizard_data = {}
            except Exception as exc:
                st.error(f"Validation or save error: {exc}")

    st.divider()
    st.subheader("Existing Campaigns")
    with SessionLocal() as db:
        campaigns = list_campaigns(db)
    if not campaigns:
        st.info("No campaigns created yet.")
    else:
        for c in campaigns:
            st.write(f"**#{c.id} {c.name}** — {c.niche} | Threshold: {c.scoring_threshold} | Daily Limit: {c.daily_email_limit}")


def render_review_queue() -> None:
    """Human Review / Approval queue for generated proposals & email drafts."""
    st.header("Human Review & Approval Queue")
    with SessionLocal() as db:
        pending = list_pending_reviews(db)
    if not pending:
        st.info("No drafts awaiting human review.")
        return

    for draft, lead, evidences in pending:
        with st.expander(f"Draft #{draft.id} (v{draft.version}) — {lead.business_name} ({lead.primary_email or 'no email'})"):
            st.markdown(f"**Proposal Summary:** {draft.proposal_summary}")
            st.markdown("**Cited Evidence:**")
            for ev in evidences:
                if ev.id in (draft.cited_evidence_ids or []):
                    st.caption(f"Evidence #{ev.id} [{ev.check_type}] {ev.url} — status={ev.http_status}, signals={ev.signals}")

            subj = st.text_input("Subject", value=draft.subject, key=f"subj_{draft.id}")
            body = st.text_area("Email Body", value=draft.body_text, height=220, key=f"body_{draft.id}")
            notes = st.text_input("Reviewer Notes (for edit/regeneration)", key=f"notes_{draft.id}")

            c1, c2, c3 = st.columns(3)
            if c1.button("Approve", key=f"app_{draft.id}", type="primary"):
                with SessionLocal() as db:
                    if subj != draft.subject or body != draft.body_text:
                        reject_or_edit_draft(db, draft.id, "edited", notes=notes, edited_subject=subj, edited_body=body)
                    approve_draft(db, draft.id, notes=notes)
                    from app.db.models.campaign import Campaign
                    from app.db.models.lead import Lead as LeadModel
                    from app.db.models.outreach import Draft as DraftModel
                    camp = db.get(Campaign, draft.campaign_id)
                    ld = db.get(LeadModel, draft.lead_id)
                    dr = db.get(DraftModel, draft.id)
                    if camp and ld and dr and ld.primary_email:
                        enqueue_approved_draft(db, camp, dr, ld)
                st.success(f"Draft #{draft.id} approved and queued.")
                st.rerun()
            if c2.button("Save Edit", key=f"edit_{draft.id}"):
                with SessionLocal() as db:
                    reject_or_edit_draft(db, draft.id, "edited", notes=notes, edited_subject=subj, edited_body=body)
                st.info(f"Draft #{draft.id} updated and kept in review.")
                st.rerun()
            if c3.button("Reject & Regenerate", key=f"rej_{draft.id}"):
                import asyncio
                with SessionLocal() as db:
                    reject_or_edit_draft(db, draft.id, "rejected", notes=notes)
                    from app.db.models.campaign import Campaign
                    camp = db.get(Campaign, draft.campaign_id)
                    if camp:
                        asyncio.run(generate_draft(db, camp, lead, draft_type=draft.draft_type, feedback_notes=notes))
                st.warning(f"Draft #{draft.id} rejected; new version generated.")
                st.rerun()


def render_seed_and_pipeline() -> None:
    """Seed CSV upload, manual lead entry, and outreach queue runner."""
    st.header("Seed Leads & Outreach Operations")
    with SessionLocal() as db:
        campaigns = list_campaigns(db)
    if not campaigns:
        st.info("Create a campaign in the Campaign Wizard first.")
        return

    selected = st.selectbox("Select Campaign", campaigns, format_func=lambda c: f"#{c.id} {c.name}")

    st.subheader("Manual Lead Entry")
    with st.form("manual_lead_form"):
        bname = st.text_input("Business Name")
        burl = st.text_input("Website URL")
        bemail = st.text_input("Public Business Email")
        bcity = st.text_input("City")
        submitted = st.form_submit_button("Add Manual Lead")
        if submitted and bname.strip():
            with SessionLocal() as db:
                raw_in = create_manual_lead(bname, website_url=burl or None, email=bemail or None, city=bcity or None)
                _, leads, csv_path = persist_and_dedupe_raw_leads(db, selected, [raw_in])
            st.success(f"Added lead ({len(leads)} new after dedupe). Saved to {csv_path}")

    st.subheader("Seed CSV Upload")
    uploaded = st.file_uploader("Upload Seed CSV", type=["csv", "xlsx"])
    if uploaded is not None:
        tmp_upload = settings.data_dir / "raw_leads" / uploaded.name
        tmp_upload.parent.mkdir(parents=True, exist_ok=True)
        tmp_upload.write_bytes(uploaded.getbuffer())
        col_name = st.text_input("Business Name Column", value="business_name")
        col_url = st.text_input("Website Column", value="website_url")
        col_email = st.text_input("Email Column", value="email")
        if st.button("Import Seed CSV"):
            with SessionLocal() as db:
                csv_leads = load_seed_csv(
                    tmp_upload,
                    column_map={"business_name": col_name, "website_url": col_url, "email": col_email},
                )
                _, leads, csv_path = persist_and_dedupe_raw_leads(db, selected, csv_leads)
            st.success(f"Imported {len(csv_leads)} rows ({len(leads)} new leads). Saved to {csv_path}")

    st.subheader("Outreach Queue")
    if st.button("Process Approved Outreach Queue"):
        with SessionLocal() as db:
            sent = process_outreach_queue(db)
        st.success(f"Processed {len(sent)} email(s) (dry_run={settings.dry_run}).")


def render_dashboard_and_exports() -> None:
    """Campaign funnel metrics, daily volume, rates, and CSV/Excel exports."""
    st.header("Dashboard & Reports")
    with SessionLocal() as db:
        campaigns = list_campaigns(db)
    if not campaigns:
        st.info("No campaigns available yet.")
        return

    selected = st.selectbox("Campaign", campaigns, format_func=lambda c: f"#{c.id} {c.name}", key="dash_camp")
    with SessionLocal() as db:
        metrics = get_campaign_dashboard(db, selected.id)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Discovered", metrics["funnel"]["discovered"])
    c2.metric("Qualified", metrics["funnel"]["qualified"])
    c3.metric("Sent", metrics["funnel"]["sent"])
    c4.metric("Replied", metrics["funnel"]["replied"])

    st.write("**Funnel:**", metrics["funnel"])
    st.write("**Daily Volume:**", metrics["daily_volume"])
    st.write("**Rates (%):**", metrics["rates"])
    st.write("**Score Distribution:**", metrics["score_distribution"])

    if st.button("Export CSVs & Multi-Sheet Excel Report"):
        with SessionLocal() as db:
            paths = export_campaign_reports(db, selected)
        st.success(f"Exported reports to: {paths['excel']}")


tab_wizard, tab_pipeline, tab_review, tab_dash = st.tabs(
    ["Campaign Wizard", "Seed & Outreach", "Human Review Queue", "Dashboard & Exports"]
)
with tab_wizard:
    render_campaign_wizard()
with tab_pipeline:
    render_seed_and_pipeline()
with tab_review:
    render_review_queue()
with tab_dash:
    render_dashboard_and_exports()
