# LeadForge AI — Final Audit Report

**Audit Date:** 2026-12-06  
**Final Verification:**
- `pytest --cov`: **37 passed** (`limiter/controller.py` 93%, `followup/scheduler.py` 91%, `scoring/scorer.py` 87%, `inbox/monitor.py` 81%, total 86%).
- `mypy app --ignore-missing-imports`: **0 errors** across 62 source files.
- `ruff check`: **All checks passed**.
- `bandit -r app -ll`: **0 medium/high issues**.
- `pip-audit`: **No known vulnerabilities found**.
- **200-lead dry-run RAM benchmark**: `PYTHON_TRACEMALLOC_PEAK_MB=15.47 MB`, `PROCESS_PEAK_RSS_MB=172.24 MB` (well under the 2.5 GB target).

---

## 1. Blueprint Coverage Matrix (Post-Fix)

| Blueprint Node | Status | File Path(s) |
|---|---|---|
| Launch LeadForge AI (`run`, `ui`, `init-db`, `doctor`, `run.bat`/`run.sh`) | **Complete** | `app/cli.py`, `app/core/ops.py`, `run.bat`, `run.sh` |
| Campaign Wizard & Save Configuration | **Complete** | `app/ui/app.py`, `app/services/campaign.py`, `app/db/models/campaign.py` |
| Lead Discovery Engine (`ddgs`/`brave`/`searxng`, OSM Overpass, Seed CSV/Manual) | **Complete** | `app/services/discovery/search_provider.py`, `public_sources.py`, `csv_manual.py`, `collector.py` |
| Normalize, Deduplicate & Raw Leads CSV + SQLite | **Complete** | `app/services/discovery/dedupe.py`, `collector.py` |
| Website Verification & Store Evidence | **Complete** | `app/services/verification/domain_finder.py`, `availability.py`, `quality.py`, `verifier.py` |
| Business Enrichment | **Complete** | `app/services/enrichment/enricher.py` |
| Rules-First Opportunity Detection & Local Ollama Summarization | **Complete** | `app/services/ai/research.py`, `ollama_client.py` |
| Lead Scoring, Qualification & Qualified CSV + SQLite | **Complete** | `app/services/scoring/scorer.py` |
| AI Proposal & Email Drafts | **Complete** | `app/services/drafting/drafter.py` |
| Human Review / Approval (Approved → Scheduler; Rejected/Edit → Drafts) | **Complete** | `app/services/review/reviewer.py`, `app/ui/app.py` |
| Outreach Scheduler (APScheduler + Send Windows) | **Complete** | `app/services/scheduler/outreach_scheduler.py`, `app/api/main.py` |
| Daily Email Limit Controller | **Complete** | `app/services/limiter/controller.py` |
| Hostinger SMTP Sender & Email Status Tracker | **Complete** | `app/services/smtp/sender.py`, `app/services/tracker/status_tracker.py` |
| Reply / Opt-out Monitor | **Complete** | `app/services/inbox/monitor.py` |
| 3-Day Follow-up Scheduler | **Complete** | `app/services/followup/scheduler.py` |
| Dashboard & Reports + CSV / Excel Export | **Complete** | `app/services/reports/dashboard.py`, `app/services/export/exporter.py` |

---

## 2. Findings Status

| ID | Severity | Title | Final Status |
|---|---|---|---|
| AUD-001 | Critical | `scheduled_for` and send window ignored in `process_outreach_queue` | **Fixed** (`sender.py`, `outreach_scheduler.py`) |
| AUD-002 | Critical | No double-send lock or crash-recovery idempotency | **Fixed** (`queued -> sending` lock, `EmailSent.draft_id` + unique constraint) |
| AUD-003 | Critical | SSRF vulnerability in website verification (including redirects) | **Fixed** (`validate_public_http_url` + per-hop redirect check in `availability.py`) |
| AUD-004 | Critical | Default LLM `llama3.1` exceeds 4 GB RAM budget | **Fixed** (`MODEL_MAIN`/`MODEL_FAST=qwen2.5:1.5b`, `Semaphore(1)`, `keep_alive`, `num_ctx`, prompt cap) |
| AUD-005 | High | Pluggable search provider (`ddgs`, `brave`, `searxng`) missing | **Fixed** (`search_provider.py` with `ddgs` default) |
| AUD-006 | High | APScheduler never started or wired to pipeline jobs | **Fixed** (FastAPI `lifespan` in `app/api/main.py`) |
| AUD-007 | High | IMAP monitor uses sequence numbers instead of persistent UIDs | **Fixed** (`mail.uid("search"/"fetch")` + retry/reconnect in `monitor.py`) |
| AUD-008 | High | Manual edit can bypass subject sanitization & compliance footer | **Fixed** (`sanitize_subject` + `ensure_compliance_footer` in `reviewer.py` & `sender.py`) |
| AUD-009 | High | Unbounded HTTP response read in `check_availability` | **Fixed** (`http.stream` capped at 512 KB in `availability.py`) |
| AUD-010 | High | Missing campaign `lawful_basis` & regional GDPR/CASL enforcement | **Fixed** (`Campaign.lawful_basis` + Alembic migration `c08f65a23784` + EU/CA validation) |
| AUD-011 | High | Missing `leadforge doctor`, `run.bat`/`run.sh`, SQLite backup, log rotation | **Fixed** (`app/core/ops.py`, `logging.py`, `cli.py`, `run.bat`, `run.sh`) |
| AUD-012 | Medium | LLM research not following small-model rules-first pattern | **Fixed** (rules-first opportunities + temp 0.25 LLM summary in `research.py`) |
| AUD-013 | Medium | Non-idempotent discovery & verification reruns | **Fixed** (`RawLead` dedupe & `Evidence` replace-on-rerun) |
| AUD-014 | Medium | `job_runs` table never populated | **Fixed** (`JobRun` recorded in `main.py` endpoints & scheduled jobs) |
| AUD-015 | Medium | Unsafe CSV path handling & missing UI uploader | **Fixed** (extension/size validation in `csv_manual.py` + Streamlit uploader) |
| AUD-016 | Medium | Limited opt-out keyword coverage | **Fixed** (expanded `UNSUBSCRIBE_KEYWORDS` in `monitor.py`) |
| AUD-017 | Low | Unpinned dependencies in `requirements.txt` | **Won't fix (Deferred)** — `requirements.txt` uses `>=` for Python 3.11–3.14 compatibility; `pip-audit` passes with 0 vulnerabilities. |
| AUD-018 | Low | Unbounded in-memory `robots.txt` cache | **Fixed** (bounded `OrderedDict` max 500 in `robots.py`) |
| AUD-019 | Low | Silent `except Exception:` blocks | **Fixed** (structured `logger.debug` added in `robots.py`, `availability.py`) |
