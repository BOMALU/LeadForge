"""Business enrichment: merges verification outputs with public company, contact, and tech signals."""

import re
from urllib.parse import unquote, urljoin

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.lead import Enrichment, Evidence, Lead

EMAIL_EXTRACT_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_EXTRACT_RE = re.compile(r"(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}")
FOUNDING_YEAR_RE = re.compile(r"(?:since|est\.?|established|founded(?:\s+in)?)\s*(19\d{2}|20[0-2]\d)", re.IGNORECASE)

IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
SOCIAL_HOSTS = {
    "linkedin": "linkedin.com",
    "facebook": "facebook.com",
    "instagram": "instagram.com",
    "twitter": "twitter.com",
    "x": "x.com",
    "youtube": "youtube.com",
}


def detect_tech_stack(html: str) -> list[str]:
    """Identify common CMS/frameworks from HTML markers."""
    lower = html.lower()
    markers = {
        "WordPress": "wp-content",
        "Shopify": "cdn.shopify.com",
        "Wix": "wixstatic.com",
        "Squarespace": "squarespace.com",
        "Webflow": "webflow.com",
        "React": "__react",
        "Next.js": "_next/static",
        "Google Analytics": "googletagmanager.com",
    }
    return [name for name, token in markers.items() if token in lower]


def extract_enrichment_from_html(lead: Lead, html: str, source_url: str) -> dict:
    """Extract only publicly listed contacts and business context from HTML."""
    soup = BeautifulSoup(html, "lxml") if html else None
    text = " ".join(soup.get_text(" ", strip=True).split()) if soup else ""

    # Public emails (never guess or brute-force)
    emails_found: list[dict] = []
    seen_emails: set[str] = set()
    if lead.primary_email:
        seen_emails.add(lead.primary_email.lower())
        emails_found.append({"email": lead.primary_email.lower(), "source_url": source_url or "discovery"})

    if soup:
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            if href.lower().startswith("mailto:"):
                addr = unquote(href[7:].split("?")[0]).strip().lower()
                if addr and "@" in addr and addr not in seen_emails:
                    seen_emails.add(addr)
                    emails_found.append({"email": addr, "source_url": source_url})

    for match in EMAIL_EXTRACT_RE.findall(text):
        addr = match.lower()
        if not addr.endswith(IGNORED_EMAIL_EXTENSIONS) and addr not in seen_emails:
            seen_emails.add(addr)
            emails_found.append({"email": addr, "source_url": source_url})

    # Public phones
    phones_found: list[dict] = []
    seen_phones: set[str] = set()
    if lead.primary_phone:
        seen_phones.add(lead.primary_phone)
        phones_found.append({"phone": lead.primary_phone, "source_url": source_url or "discovery"})
    for match in PHONE_EXTRACT_RE.findall(text):
        cleaned = match.strip()
        if cleaned not in seen_phones:
            seen_phones.add(cleaned)
            phones_found.append({"phone": cleaned, "source_url": source_url})

    # Contact form URLs & social links
    contact_forms: list[str] = []
    social_links: dict[str, str] = {}
    if soup:
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            full_href = urljoin(source_url, href) if source_url else href
            lower_href = full_href.lower()
            if "contact" in lower_href and full_href not in contact_forms:
                contact_forms.append(full_href)
            for platform, host in SOCIAL_HOSTS.items():
                if host in lower_href and platform not in social_links:
                    social_links[platform] = full_href

    founding_year = None
    fy_match = FOUNDING_YEAR_RE.search(text)
    if fy_match:
        founding_year = int(fy_match.group(1))

    size_signal = None
    if any(k in text.lower() for k in ("our team", "locations", "branches", "nationwide")):
        size_signal = "multi_staff_or_multi_location"
    elif text:
        size_signal = "small_local_business"

    return {
        "legal_or_trading_name": lead.business_name,
        "company_size_signal": size_signal,
        "founding_year": founding_year,
        "location": ", ".join(p for p in [lead.city, lead.country] if p) or lead.address,
        "public_emails": emails_found,
        "public_phones": phones_found,
        "contact_form_urls": contact_forms[:5],
        "services_offered": [],
        "target_audience": None,
        "tech_stack": detect_tech_stack(html) if html else [],
        "social_links": social_links,
    }


def enrich_lead(db: Session, lead: Lead, html: str = "") -> Enrichment:
    """Merge verification outputs and extracted public contact/company details into Enrichment table."""
    source_url = lead.official_url or ""
    if not html:
        ev = db.scalar(
            select(Evidence).where(Evidence.lead_id == lead.id, Evidence.check_type == "quality").limit(1)
        )
        if ev and ev.url:
            source_url = ev.url

    data = extract_enrichment_from_html(lead, html, source_url)

    # Update lead primary_email if we discovered a public email on the official site
    if not lead.primary_email and data["public_emails"]:
        lead.primary_email = data["public_emails"][0]["email"]

    existing = db.scalar(select(Enrichment).where(Enrichment.lead_id == lead.id))
    if existing:
        for k, v in data.items():
            setattr(existing, k, v)
        enrichment = existing
    else:
        enrichment = Enrichment(lead_id=lead.id, **data)
        db.add(enrichment)

    lead.status = "enriched"
    db.commit()
    db.refresh(enrichment)
    return enrichment
