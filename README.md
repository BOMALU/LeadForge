# LeadForge AI

Production-grade, local-first lead generation and outreach system built with Python 3.11+, FastAPI, Streamlit, SQLite (SQLAlchemy + Alembic), APScheduler, SearXNG, Ollama, and Hostinger SMTP/IMAP.

## Safety & Compliance Defaults
- **Dry-Run Mode is ON by default** (`DRY_RUN=true` in `.env`). Emails are queued, gated, and logged without connecting to SMTP until you explicitly set `DRY_RUN=false`.
- **Human-in-the-loop**: No initial outreach email is queued or sent without explicit human approval.
- **Global Suppression List**: Checked before every send; opt-outs via reply or `List-Unsubscribe` are permanent and processed immediately.
- **Public Business Data Only**: Every discovered contact records its `source_url`. No email guessing or login-walled scraping.

## Setup Guide

### 1. Local LLM (Ollama)
Install Ollama and pull a local model:
```bash
ollama pull llama3.1
# or: ollama pull qwen2.5
ollama serve
```

### 2. Self-Hosted SearXNG (JSON API enabled)
`docker/searxng/settings.yml` already enables `formats: [html, json]`. Start SearXNG (and optionally the app) via Docker Compose:
```bash
cp .env.example .env
docker compose up -d searxng
```

### 3. Hostinger SMTP & IMAP Configuration
Set these in `.env`:
- **SMTP (SSL 465)**: `SMTP_HOST=smtp.hostinger.com`, `SMTP_PORT=465`, `SMTP_USE_SSL=true`
- **SMTP (STARTTLS 587)**: `SMTP_HOST=smtp.hostinger.com`, `SMTP_PORT=587`, `SMTP_USE_SSL=false`
- **IMAP (SSL 993)**: `IMAP_HOST=imap.hostinger.com`, `IMAP_PORT=993`

#### Deliverability Checklist (SPF / DKIM / DMARC)
1. **SPF**: Add a TXT record on your sending domain including Hostinger's SPF (`v=spf1 include:_spf.mail.hostinger.com ~all`).
2. **DKIM**: Enable DKIM in Hostinger hPanel → Emails → DNS/DKIM and publish the generated TXT records.
3. **DMARC**: Publish `_dmarc` TXT record starting with `v=DMARC1; p=none; rua=mailto:dmarc@yourdomain.com` and tighten to `p=quarantine` once verified.
4. Keep `WARMUP_ENABLED=true` so daily volume ramps gradually from `WARMUP_START_LIMIT`.

## Run Order & Sample Commands

```bash
# 1. Create virtualenv & install dependencies
python -m venv .venv
.venv\Scripts\activate  # (or source .venv/bin/activate on Linux/macOS)
pip install -r requirements.txt

# 2. Initialize database & run migrations
alembic upgrade head
python -m app.cli init-db

# 3. Run FastAPI backend
python -m app.cli run

# 4. Run Streamlit UI (in a second terminal)
python -m app.cli ui

# 5. Run full test suite (including end-to-end dry-run test)
pytest -v
```
