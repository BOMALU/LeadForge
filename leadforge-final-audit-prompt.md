You are a principal Python engineer and security/compliance reviewer. The repository in the current directory is "LeadForge AI", a local-first lead generation and outreach system. Your job: AUDIT the existing code against the blueprint below, then FIX and COMPLETE it until it is production-ready on a low-resource machine. Do not rewrite from scratch unless a module is unsalvageable (justify it first). Work on the real files, run the code, and prove everything with test output.

## 0. ENVIRONMENT CONSTRAINTS (non-negotiable)
- Target machine: 4 GB RAM, no Docker. Native Python 3.11+ in a venv, SQLite, Ollama installed natively.
- LLM models under 3 GB only (MODEL_MAIN default `qwen2.5:1.5b`, optional `qwen2.5:3b`; MODEL_FAST `qwen2.5:1.5b`). Assume weak JSON and short context.
- Peak RAM target: under 2.5 GB including Ollama. LLM concurrency = 1, HTTP checks max 5 concurrent, no headless browser or screenshots by default.
- Search is a pluggable provider (SEARCH_PROVIDER in .env): `ddgs` (default), `brave`, `searxng` (optional).
- Email: Hostinger SMTP (465 SSL / 587 STARTTLS) and IMAP (993).
- Dry-run mode must default to ON.

## 1. BLUEPRINT (the source of truth)
Launch LeadForge AI → Campaign Wizard → Save Campaign Configuration → Lead Discovery Engine (Search provider | Public Business Sources | Seed CSV / Manual Leads) → Raw Lead Collector → Normalize & Deduplicate → Raw Leads CSV + SQLite → Website Verification (Find Official Domain | Check Availability | Check Website Quality | Store Evidence) → Business Enrichment (Company Details | Public Contact Details | Business & Service Context) → Local Ollama Research → Opportunity Detection → Lead Scoring & Qualification → Qualified Leads CSV + SQLite → AI Proposal & Email Drafts → Human Review / Approval (Approved → Outreach Scheduler; Rejected / Edit → back to AI Proposal & Email Drafts) → Outreach Scheduler → Daily Email Limit Controller → Hostinger SMTP Sender → Email Status Tracker → Reply / Opt-out Monitor → 3-Day Follow-up Scheduler (back through the Daily Email Limit Controller) → Dashboard & Reports → CSV / Excel Export.

Key rules of the blueprint:
- Nothing is sent without explicit human approval (follow-ups too, unless AUTO_APPROVE_FOLLOWUPS=true).
- The Daily Email Limit Controller is the single gate for first emails AND follow-ups.
- Opt-out and reply stop all future contact immediately.
- Every opportunity and email claim must trace to stored evidence.

## 2. PHASE 1: AUDIT (read-only, change no code yet)
Inspect the whole repo and run what can be run. Produce `AUDIT_REPORT.md` containing:

1. **Blueprint coverage matrix**: every node in section 1 → status (Complete / Partial / Stub / Missing / Broken), file path, and notes.
2. **Findings list**, each with ID, severity (Critical / High / Medium / Low), file:line, what is wrong, why it matters, and the proposed fix. Check at least:
   - **Flow integrity**: is every arrow in the blueprint actually wired? Does Rejected/Edit loop back? Do follow-ups pass through the limiter? Can any code path send without approval?
   - **Compliance**: suppression list checked before EVERY send; permanent opt-outs; List-Unsubscribe header plus visible opt-out line; sender identity and physical address in every email; no deceptive subjects; no guessed or brute-forced emails; source URL stored for every contact; robots.txt respected; polite User-Agent.
   - **Security**: secrets in .env only, none hardcoded or logged; SQL injection (raw SQL), header injection in emails, SSRF in the website checker (block private/localhost IPs), unsafe file paths in CSV import, XSS in the UI, dependency vulnerabilities (`pip-audit`).
   - **Data integrity**: DB schema vs models vs Alembic migrations, missing foreign keys and indexes, unique constraints (lead domain, email per campaign), transaction handling, idempotency (rerunning a phase must not duplicate leads or emails), timezone-aware datetimes.
   - **LLM reliability**: JSON validation with pydantic, retry then template fallback, prompt size limits, hallucination guards (drafts may cite only evidence IDs that exist), temperature settings, timeouts.
   - **Sending safety**: daily cap and warm-up math, race conditions, double-send prevention (idempotency keys, status locks), crash recovery (restart must not resend), bounce handling, retry/backoff, random delay, send windows and time zones.
   - **Reply monitor**: IMAP reconnect, message-ID/In-Reply-To matching, bounce and out-of-office classification, opt-out keywords in multiple phrasings, no reprocessing of the same message.
   - **Performance and RAM**: memory profile of a 200-lead run, unbounded lists, loading whole pages or CSVs into memory, concurrency limits, model keep-alive.
   - **Error handling and observability**: no bare excepts, structured logs, no credentials or full email bodies at INFO, `job_runs` and `audit_log` actually populated, a health-check command.
   - **Tests**: what exists, what passes, coverage of critical modules.
3. **Risk summary** and a prioritized fix plan.

Stop after writing `AUDIT_REPORT.md` and show me a short summary of the Critical and High findings. Then continue to Phase 2 without waiting, unless a finding requires a decision from me.

## 3. PHASE 2: FIX AND COMPLETE
Work in this order, committing after each step with a clear message, and re-running tests each time:

1. **Critical safety first**: suppression gate, approval gate, limiter single-gate, double-send prevention, SSRF, secrets handling.
2. **Complete every Stub / Missing / Broken module** from the coverage matrix until the full flow works end to end.
3. **Database**: finalize models and Alembic migrations (tables: campaigns, raw_leads, leads, evidence, enrichment, opportunities, scores, drafts, approvals, outreach_queue, emails_sent, replies, followups, suppression_list, job_runs, audit_log), add indexes and constraints, and make every pipeline step idempotent.
4. **Small-model mode**: rules-first logic for opportunity detection, scoring, and opt-out detection; the LLM only summarizes and drafts. Short prompts (about 1,500 tokens max), one task per call, `format: json` plus pydantic validation, 2 retries, then template fallback filled with verified facts. Temperature 0.2-0.3 for analysis, 0.5-0.6 for drafts.
5. **Search provider interface** with ddgs, brave, and searxng implementations, rate limiting, retries, and graceful degradation.
6. **Human Review UI**: queue, evidence panel, edit box, Approve / Reject-Edit actions, and the regeneration loop. Dashboard with the full funnel, daily volume vs limit, bounce/reply rates, and score distribution.
7. **Reply / Opt-out and Follow-up**: finish IMAP monitoring, classification, immediate suppression, and the 3-day follow-up logic (max follow-ups configurable).
8. **Exports**: raw, qualified, sent, replied, and suppressed CSVs, plus a multi-sheet Excel report.
9. **Operations**: `run.bat` and `run.sh`, `requirements.txt` with pinned versions, `.env.example` with every setting documented, a `leadforge doctor` command (checks Python, Ollama reachable and model pulled, search provider, SMTP/IMAP login test in dry mode, DB migrations, disk space, RAM), automatic SQLite backup before each run, and log rotation.
10. **Docs**: README with install, Ollama setup, Hostinger SMTP/IMAP setup, SPF/DKIM/DMARC steps, warm-up schedule, and a troubleshooting section.

## 4. TESTING REQUIREMENTS
- Unit tests: normalization and dedupe, scoring, daily limiter and warm-up, suppression, follow-up timing, JSON validation and fallback, SSRF blocklist, opt-out phrase detection.
- Integration tests: SMTP and IMAP against local mock servers; Ollama mocked; the search provider mocked.
- End-to-end dry-run test from a sample seed CSV through every blueprint node to the export, asserting that zero real emails are sent.
- Failure-injection tests: Ollama down, SMTP failure mid-batch, process killed mid-send and restarted (no duplicate send), malformed LLM output, a lead that opts out between approval and send.
- Run `pytest --cov`, `ruff`, `mypy` (or pyright), `bandit`, and `pip-audit`. All must pass or have documented, justified exceptions.
- Run a 200-lead dry run while measuring peak RAM; report the result against the 2.5 GB target.

## 5. COMPLIANCE GUARDRAILS (never weaken these)
- Public business-contact data only, with a source URL per contact. No guessing, pattern-generating, or brute-forcing addresses.
- Global suppression list checked before every send; opt-outs are permanent and instant.
- Every email: real sender identity, physical address from config, visible opt-out, List-Unsubscribe header, truthful subject, no fake "Re:" or "Fwd:".
- Region toggle for stricter rules (GDPR / CASL), and a documented lawful-basis note per campaign.
- Never send from a domain without SPF, DKIM, and DMARC configured; `leadforge doctor` must warn if these are missing.

## 6. DEFINITION OF DONE
All of the following must be true, with evidence:
1. Every blueprint node is Complete in the coverage matrix.
2. Zero open Critical or High findings.
3. The end-to-end dry run passes on a clean install using only `run.bat`/`run.sh`.
4. No code path can send an email without approval and a passing suppression and limiter check (proved by tests).
5. Tests, lint, type check, security scans pass; coverage on the limiter, suppression, scoring, and follow-up modules is at least 85%.
6. Peak RAM for the 200-lead run is under 2.5 GB.
7. README lets a new user go from zero to a first dry run in under 30 minutes.

## 7. OUTPUT FORMAT
- Update `AUDIT_REPORT.md` with the final status of every finding (Fixed / Won't fix + reason).
- Write `PRODUCTION_CHECKLIST.md`: a go-live checklist (DNS records, SMTP warm-up plan, first-week send limits, monitoring routine, backup and restore steps).
- Finish with a concise summary: what changed, test results, RAM measurement, remaining risks, and the exact commands to start the system.

## 8. WORKING RULES
- Make sensible defaults and note them; ask me only if something truly blocks progress.
- Never fabricate test results. Show real command output.
- Do not add new heavy dependencies (no browsers, no large ML libraries); keep installs small.
- Keep dry-run ON until I explicitly turn it off in `.env`.