You are a senior Python engineer. Build "LeadForge AI", a production-grade, local-first lead generation and outreach system, exactly following the architecture below. Do not skip, merge, or rename any module. Deliver complete, runnable code, not pseudocode.

## 1. TECH STACK
- Python 3.11+, SQLite (SQLAlchemy + Alembic migrations), pandas/openpyxl for CSV/Excel
- Backend: FastAPI. UI: Streamlit (or React if I ask later)
- Scheduling: APScheduler with job persistence in SQLite
- Local LLM: Ollama (default model configurable, e.g. llama3.1 / qwen2.5) via HTTP API
- Search: self-hosted SearXNG (JSON API)
- Email: Hostinger SMTP (smtp.hostinger.com, SSL 465 or STARTTLS 587) and IMAP (imap.hostinger.com:993) for reply monitoring
- Config via .env + pydantic-settings; structured logging; pytest tests; Dockerfile + docker-compose (app + SearXNG)

## 2. PIPELINE (implement each as its own module/service with clear input/output contracts)

### A. Campaign Setup
1. Launch LeadForge AI: app entrypoint and CLI (`leadforge run`, `leadforge ui`).
2. Campaign Wizard: step-by-step UI collecting: campaign name, target niche/industry, location(s), service offered, ideal customer profile, sender name/email/signature, daily email limit, follow-up delay (default 3 days), tone, and scoring thresholds.
3. Save Campaign Configuration: persist to the `campaigns` table (and export a JSON copy). Validate everything.

### B. Lead Discovery Engine
Run three sources in parallel, each returning a standard RawLead schema:
- SearXNG Search: query templates built from the campaign (niche + location + keywords), pagination, rate limiting, retries.
- Public Business Sources: public directories/APIs only (e.g. OpenStreetMap/Overpass, public registries). Respect robots.txt and ToS. No scraping of login-walled or prohibited sites.
- Seed CSV / Manual Leads: CSV upload and manual-entry form with column mapping.

Then:
- Raw Lead Collector: merges all source outputs, tags each lead with its source and timestamp.
- Normalize & Deduplicate: normalize names, domains, phones, and addresses; dedupe by domain, then fuzzy name+city match (rapidfuzz); keep a merge log.
- Raw Leads CSV + SQLite: write to the `raw_leads` table and `data/raw_leads_<campaign>.csv`.

### C. Website Verification (run the 4 checks per lead, concurrently)
- Find Official Domain: pick the most likely official site from the candidates, with a confidence score.
- Check Availability: HTTP status, redirects, SSL validity, response time, DNS.
- Check Website Quality: mobile-friendliness, page speed signals, SEO basics, contact page, CTA, outdated tech or design signals.
- Store Evidence: save the URL, status, timestamps, a text snippet, and an optional screenshot path in `evidence`, so every claim is traceable.

### D. Business Enrichment (merge all verification outputs)
- Company Details: legal/trading name, size signals, founding year, location.
- Public Contact Details: only publicly listed business emails/phones/contact forms. Record the source URL for each. Never guess or brute-force emails.
- Business & Service Context: services offered, audience, tech stack, and social presence.

### E. AI Analysis
- Local Ollama Research: run summarization and analysis with strict JSON-schema outputs and validation/retry. No data leaves the machine.
- Opportunity Detection: identify concrete, evidence-backed problems/opportunities that match the campaign's service (e.g. slow site, no booking, weak SEO). Each opportunity must cite evidence IDs.
- Lead Scoring & Qualification: transparent 0-100 score (fit, opportunity strength, contactability, data confidence) with a per-factor breakdown and a configurable threshold.
- Qualified Leads CSV + SQLite: write to the `qualified_leads` table and CSV.

### F. Proposal and Human Review (loop)
- AI Proposal & Email Drafts: generate a personalized proposal summary and an email draft, referencing only verified evidence. No fake claims, no fabricated familiarity.
- Human Review / Approval: UI queue showing the lead, the evidence, and the draft. Actions: Approved, Rejected / Edit.
  - Approved → goes to the Outreach Scheduler.
  - Rejected / Edit → returns to AI Proposal & Email Drafts for regeneration or manual edit, then back to review.
  - NOTHING is ever sent without explicit approval.

### G. Sending Engine
- Outreach Scheduler: schedules approved emails inside configurable send windows and time zones.
- Daily Email Limit Controller: enforces the per-day cap, with per-domain throttling and warm-up ramp. It is the single gate for BOTH first emails and follow-ups.
- Hostinger SMTP Sender: send with a random delay between emails, an unsubscribe header (List-Unsubscribe) plus a visible opt-out line, retry with backoff, and bounce handling.
- Email Status Tracker: statuses queued/sent/delivered/bounced/failed/replied/opted_out, with timestamps.

### H. Monitoring and Follow-up
- Reply / Opt-out Monitor: poll the IMAP inbox, match replies to leads, classify the reply (interested / not interested / unsubscribe / out-of-office / bounce) using Ollama plus keyword rules.
  - Opt-out → add to the global suppression list immediately and stop all future contact.
  - Reply → stop follow-ups and flag in the dashboard.
- 3-Day Follow-up Scheduler: if there is no reply and no opt-out after 3 days (configurable), queue ONE follow-up (max follow-ups configurable, default 1-2), passing through the Daily Email Limit Controller. Follow-ups also need to be approved, or governed by an explicit "auto-approve follow-ups" setting.
- Dashboard & Reports: funnel (discovered → verified → qualified → approved → sent → replied → opted out), per-campaign stats, daily send volume vs the limit, bounce/reply rates, and lead score distribution. It receives data from the Email Status Tracker, the Reply/Opt-out Monitor, and the Follow-up Scheduler.
- CSV / Excel Export: export raw, qualified, sent, replied, and suppressed lists, plus an Excel report with multiple sheets.

## 3. COMPLIANCE AND SAFETY (mandatory)
- Public, business-contact data only; store the source URL for every contact.
- Global suppression list checked before EVERY send; opt-outs are permanent and processed instantly.
- Every email includes sender identity, a physical address field (from config), and an easy opt-out (CAN-SPAM / GDPR / CASL aware). Add a region toggle for stricter rules.
- No deceptive subjects, no fake "Re:" tricks, no spoofing.
- Respect robots.txt, and use rate limits and a polite User-Agent.
- Secrets only in .env; never log credentials or full email bodies at INFO level.
- Dry-run mode (default ON) that does everything except actually send.

## 4. DATABASE TABLES (minimum)
campaigns, raw_leads, leads, evidence, enrichment, opportunities, scores, drafts, approvals, outreach_queue, emails_sent, replies, followups, suppression_list, job_runs, audit_log.

## 5. PROJECT STRUCTURE
```
leadforge/
  app/
    api/
    ui/
    core/config
    db/models
    services/
      discovery/ verification/ enrichment/ ai/ scoring/ drafting/
      review/ scheduler/ limiter/ smtp/ tracker/ inbox/ followup/
      reports/ export/
  tests/
  docker/
  data/
  .env.example
  README.md
```

## 6. DELIVERABLES
1. Full source code for every module above.
2. .env.example, docker-compose.yml (including SearXNG with JSON output enabled).
3. Setup guide (Ollama pull, SearXNG, Hostinger SMTP/IMAP, SPF/DKIM/DMARC tips).
4. Unit tests for dedupe, scoring, the daily limiter, suppression, and follow-up logic, plus an end-to-end dry-run test using sample seed CSV data.
5. A run order and sample commands.

## 7. WORKING METHOD
Build in this order, and run/test after each phase before moving on:

1. Phase 1: DB + config + wizard
2. Phase 2: discovery + dedupe
3. Phase 3: verification + enrichment
4. Phase 4: Ollama research / opportunity / scoring
5. Phase 5: drafts + human approval UI
6. Phase 6: limiter + SMTP + tracker
7. Phase 7: inbox monitor + follow-ups
8. Phase 8: dashboard + export + Docker

At the end of each phase, summarize what was built and what to verify. Ask me only if something is truly blocking; otherwise make a sensible default and note it.
