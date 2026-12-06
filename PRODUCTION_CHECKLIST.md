# LeadForge AI — Production Go-Live Checklist

## 1. Pre-Flight & Environment
- [ ] Run `python -m app.cli doctor` and confirm zero `FAIL` items.
- [ ] Verify Ollama is running natively and `qwen2.5:1.5b` is pulled (`ollama pull qwen2.5:1.5b`).
- [ ] Confirm `.env` has `DRY_RUN=true` for initial validation; only switch to `DRY_RUN=false` after completing this checklist.
- [ ] Confirm `SENDER_PHYSICAL_ADDRESS` and `COMPLIANCE_REGION` (`US`, `EU`, or `CA`) are accurately set in `.env`.

## 2. DNS Authentication (SPF, DKIM, DMARC)
- [ ] **SPF**: Publish TXT record on sending domain: `v=spf1 include:_spf.mail.hostinger.com ~all`.
- [ ] **DKIM**: Enable DKIM in Hostinger hPanel → Emails → DNS/DKIM and verify the public key TXT records propagate.
- [ ] **DMARC**: Publish `_dmarc` TXT record: `v=DMARC1; p=none; rua=mailto:dmarc@yourdomain.com` (move to `p=quarantine` after 2 weeks of clean reports).
- [ ] Re-run `python -m app.cli doctor` and verify `dns_auth` reports `[OK]`.

## 3. SMTP Warm-Up Plan & First-Week Send Limits
- [ ] Keep `WARMUP_ENABLED=true`, `WARMUP_START_LIMIT=5`, `WARMUP_DAILY_INCREMENT=5`, `GLOBAL_DAILY_EMAIL_CAP=50`.
- [ ] **Day 1**: Max 5 emails/day (dry-run or internal test addresses first).
- [ ] **Day 2–3**: 10–15 emails/day; monitor bounce rate (< 2%) and reply/opt-out handling.
- [ ] **Day 4–7**: Ramp up to 20–35 emails/day only if bounce rate stays < 2% and zero spam complaints occur.
- [ ] Keep `MIN_SEND_DELAY_SECONDS=45` and `MAX_SEND_DELAY_SECONDS=120`.

## 4. Daily Monitoring Routine
- [ ] Review **Human Review Queue** in Streamlit UI (`http://127.0.0.1:8501`) — approve or edit/reject drafts; verify every cited evidence ID.
- [ ] Check **Dashboard & Reports** for daily send volume vs. effective limit, bounce rate, and replies.
- [ ] Verify `imap_poll_job` is processing unsubscribes and replies in `data/logs/leadforge.log`.
- [ ] Export weekly CSV / multi-sheet Excel reports for auditability.

## 5. Backup & Restore
- [ ] **Automatic Backup**: `python -m app.cli run` automatically creates a hot SQLite backup in `data/backups/leadforge_<timestamp>.db` before starting.
- [ ] **Manual Backup**: Run `python -c "from app.core.ops import backup_sqlite_db; print(backup_sqlite_db())"`.
- [ ] **Restore**: Stop the API and UI, copy the chosen backup file over `data/leadforge.db`, and run `alembic upgrade head`.
