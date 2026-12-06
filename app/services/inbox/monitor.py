"""Reply / Opt-out Monitor: polls IMAP, matches leads, classifies replies, enforces instant suppression."""

import email
import imaplib
from email.utils import parseaddr
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models.lead import Lead
from app.db.models.ops import AuditLog
from app.db.models.outreach import (
    EmailSent,
    Followup,
    OutreachQueue,
    Reply,
    SuppressionEntry,
)
from app.services.ai.ollama_client import OllamaClient
from app.services.tracker.status_tracker import mark_bounced

logger = get_logger(__name__)

ReplyClass = Literal["interested", "not_interested", "unsubscribe", "out_of_office", "bounce", "unknown"]


class ReplyClassificationOutput(BaseModel):
    classification: ReplyClass


UNSUBSCRIBE_KEYWORDS = (
    "unsubscribe",
    "opt out",
    "opt-out",
    "remove me",
    "remove my email",
    "take me off",
    "stop emailing",
    "stop contacting",
    "do not contact",
    "do not email",
    "don't contact",
    "don't email",
    "no more emails",
    "cease",
)
BOUNCE_KEYWORDS = ("delivery status notification", "undeliverable", "mailer-daemon", "550 ", "address not found")
OOO_KEYWORDS = ("out of office", "auto-reply", "autoreply", "on vacation", "away from my desk")
NOT_INTERESTED_KEYWORDS = ("not interested", "no thanks", "no thank you", "pass for now", "we're good")
INTERESTED_KEYWORDS = ("interested", "let's talk", "schedule a call", "send more info", "sounds good", "available")


def classify_reply_rules(subject: str, body: str) -> ReplyClass:
    """Fast deterministic keyword classifier for inbound replies."""
    combined = f"{subject}\n{body}".lower()
    if any(k in combined for k in UNSUBSCRIBE_KEYWORDS):
        return "unsubscribe"
    if any(k in combined for k in BOUNCE_KEYWORDS):
        return "bounce"
    if any(k in combined for k in OOO_KEYWORDS):
        return "out_of_office"
    if any(k in combined for k in NOT_INTERESTED_KEYWORDS):
        return "not_interested"
    if any(k in combined for k in INTERESTED_KEYWORDS):
        return "interested"
    return "unknown"


async def classify_reply(subject: str, body: str, ollama: OllamaClient | None = None) -> ReplyClass:
    """Classify reply using keyword rules first, then optional local Ollama."""
    rule_cls = classify_reply_rules(subject, body)
    if rule_cls != "unknown" or ollama is None:
        return rule_cls
    try:
        res = await ollama.generate_structured(
            "Classify this email reply into one of: interested, not_interested, unsubscribe, out_of_office, bounce, unknown.",
            f"Subject: {subject}\nBody: {body[:600]}",
            ReplyClassificationOutput,
        )
        return res.classification
    except Exception:
        return "unknown"


def _add_to_suppression(db: Session, email_addr: str, reason: str, source: str) -> None:
    normalized = email_addr.strip().lower()
    existing = db.scalar(select(SuppressionEntry).where(SuppressionEntry.email == normalized))
    if not existing:
        domain = normalized.split("@")[-1] if "@" in normalized else None
        db.add(SuppressionEntry(email=normalized, domain=domain, reason=reason, source=source))
        db.add(
            AuditLog(
                actor="inbox_monitor",
                action="suppression_added",
                entity_type="suppression",
                entity_id=normalized,
                meta={"reason": reason, "source": source},
            )
        )


def _cancel_pending_outreach(db: Session, lead_id: int, followup_status: str) -> None:
    for fu in db.scalars(select(Followup).where(Followup.lead_id == lead_id, Followup.status == "pending")).all():
        fu.status = followup_status
    for q in db.scalars(select(OutreachQueue).where(OutreachQueue.lead_id == lead_id, OutreachQueue.status == "queued")).all():
        q.status = "cancelled"


async def process_inbound_message(
    db: Session,
    sender_email: str,
    subject: str,
    body_text: str,
    imap_uid: str | None = None,
    in_reply_to: str | None = None,
    ollama: OllamaClient | None = None,
) -> Reply:
    """Match an inbound email to a lead, classify it, and apply opt-out/reply actions."""
    clean_sender = parseaddr(sender_email)[1].strip().lower() or sender_email.strip().lower()
    if imap_uid:
        existing = db.scalar(select(Reply).where(Reply.imap_uid == imap_uid))
        if existing:
            return existing

    sent_match: EmailSent | None = None
    if in_reply_to:
        sent_match = db.scalar(select(EmailSent).where(EmailSent.message_id == in_reply_to.strip()))
    if sent_match is None:
        sent_match = db.scalar(
            select(EmailSent).where(EmailSent.recipient_email == clean_sender).order_by(EmailSent.id.desc())
        )

    lead = db.get(Lead, sent_match.lead_id) if sent_match else db.scalar(
        select(Lead).where(Lead.primary_email == clean_sender)
    )
    classification = await classify_reply(subject, body_text, ollama=ollama)

    reply = Reply(
        lead_id=lead.id if lead else None,
        campaign_id=sent_match.campaign_id if sent_match else (lead.campaign_id if lead else None),
        sender_email=clean_sender,
        subject=subject[:255],
        snippet=body_text[:1000],
        imap_uid=imap_uid,
        in_reply_to=in_reply_to,
        classification=classification,
    )
    db.add(reply)

    if classification == "unsubscribe":
        _add_to_suppression(db, clean_sender, reason="unsubscribe", source="imap_reply")
        if lead:
            lead.status = "opted_out"
            _cancel_pending_outreach(db, lead.id, "cancelled_optout")
        if sent_match:
            sent_match.status = "opted_out"
    elif classification == "bounce":
        if sent_match:
            mark_bounced(db, sent_match, reason=body_text[:200])
        if lead:
            _cancel_pending_outreach(db, lead.id, "cancelled_reply")
    else:
        if lead:
            lead.status = "replied"
            _cancel_pending_outreach(db, lead.id, "cancelled_reply")
        if sent_match and classification in {"interested", "not_interested"}:
            sent_match.status = "replied"

    db.commit()
    db.refresh(reply)
    return reply


async def poll_imap_inbox(
    db: Session,
    ollama: OllamaClient | None = None,
    limit: int = 50,
    max_retries: int = 2,
) -> list[Reply]:
    """Poll Hostinger IMAP inbox using persistent UIDs with reconnect/retry."""
    settings = get_settings()
    if not settings.imap_username or not settings.imap_password:
        logger.info("IMAP credentials not configured; skipping poll")
        return []

    replies: list[Reply] = []
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            with imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port) as mail:
                mail.login(settings.imap_username, settings.imap_password)
                mail.select("INBOX")
                status, data = mail.uid("search", "UNSEEN")
                if status != "OK" or not data or not data[0]:
                    return []
                uids = data[0].split()[:limit]
                for uid in uids:
                    res, msg_data = mail.uid("fetch", uid, "(RFC822)")
                    if res != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                        continue
                    msg = email.message_from_bytes(msg_data[0][1])
                    body = ""
                    if msg.is_multipart():
                        for part in msg.walk():
                            if part.get_content_type() == "text/plain":
                                payload = part.get_payload(decode=True)
                                if isinstance(payload, bytes):
                                    body = payload.decode(errors="ignore")
                                break
                    else:
                        payload = msg.get_payload(decode=True)
                        if isinstance(payload, bytes):
                            body = payload.decode(errors="ignore")

                    rep = await process_inbound_message(
                        db,
                        sender_email=msg.get("From", ""),
                        subject=msg.get("Subject", ""),
                        body_text=body,
                        imap_uid=uid.decode(),
                        in_reply_to=msg.get("In-Reply-To"),
                        ollama=ollama,
                    )
                    replies.append(rep)
                return replies
        except (imaplib.IMAP4.error, OSError) as exc:
            last_exc = exc
            logger.warning(
                "IMAP poll attempt failed; retrying",
                extra={"extra_fields": {"attempt": attempt + 1, "error": str(exc)}},
            )
    raise RuntimeError(f"IMAP poll failed after {max_retries + 1} attempts: {last_exc}")
