"""Normalization and deduplication (domain + rapidfuzz name/city) with merge log."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from rapidfuzz import fuzz

from app.db.models.lead import Lead, RawLead

LEGAL_SUFFIXES_RE = re.compile(r"\b(inc|llc|ltd|corp|co|pllc|pc|gmbh|limited|incorporated)\b\.?", re.IGNORECASE)
NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")


def normalize_domain(url_or_domain: str | None) -> str | None:
    """Extract lowercase registrable-like host without www. prefix."""
    if not url_or_domain:
        return None
    val = url_or_domain.strip().lower()
    if not val:
        return None
    if "://" not in val:
        val = f"https://{val}"
    parsed = urlparse(val)
    host = parsed.netloc.split(":")[0].strip()
    host = host.removeprefix("www.")
    return host or None


def normalize_business_name(name: str) -> str:
    """Normalize business name by stripping legal suffixes and punctuation."""
    cleaned = LEGAL_SUFFIXES_RE.sub("", name.lower())
    cleaned = NON_ALNUM_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def normalize_phone(phone: str | None) -> str | None:
    """Keep digits and leading + for phone comparison."""
    if not phone:
        return None
    digits = re.sub(r"[^\d+]", "", phone.strip())
    return digits if len(digits) >= 7 else None


def normalize_address(address: str | None) -> str | None:
    """Normalize whitespace and casing in street address."""
    if not address:
        return None
    cleaned = " ".join(address.strip().split())
    return cleaned or None


@dataclass
class DedupeCandidate:
    """In-memory representation of a deduplicated lead during batch merge."""

    business_name: str
    normalized_name: str
    official_domain: str | None
    official_url: str | None
    primary_email: str | None
    primary_phone: str | None
    address: str | None
    city: str | None
    country: str | None
    sources: list[str] = field(default_factory=list)
    merge_log: list[dict] = field(default_factory=list)
    raw_lead_ids: list[int] = field(default_factory=list)


def deduplicate_raw_leads(
    raw_leads: list[RawLead],
    existing_leads: list[Lead] | None = None,
    fuzzy_threshold: int = 88,
) -> tuple[list[DedupeCandidate], dict[int, int]]:
    """
    Deduplicate RawLead records by exact domain first, then fuzzy name+city match.
    Returns (new_candidates, raw_id_to_existing_lead_id).
    """
    existing_leads = existing_leads or []
    domain_to_existing: dict[str, Lead] = {
        lead.official_domain: lead for lead in existing_leads if lead.official_domain
    }
    candidates: list[DedupeCandidate] = []
    domain_to_cand: dict[str, DedupeCandidate] = {}
    matched_existing: dict[int, int] = {}

    for raw in raw_leads:
        norm_name = normalize_business_name(raw.business_name)
        domain = normalize_domain(raw.domain or raw.website_url)
        norm_phone = normalize_phone(raw.phone)
        norm_addr = normalize_address(raw.address)
        city_lower = (raw.city or "").strip().lower()

        # 1. Match against existing DB leads by domain
        if domain and domain in domain_to_existing:
            existing = domain_to_existing[domain]
            matched_existing[raw.id] = existing.id
            continue

        # 2. Match against existing DB leads by fuzzy name + city
        existing_match: Lead | None = None
        for ex in existing_leads:
            ex_city = (ex.city or "").strip().lower()
            if city_lower and ex_city and city_lower != ex_city:
                continue
            score = fuzz.token_sort_ratio(norm_name, ex.normalized_name)
            if score >= fuzzy_threshold:
                existing_match = ex
                break
        if existing_match is not None:
            matched_existing[raw.id] = existing_match.id
            continue

        # 3. Match against in-batch candidates by domain
        target_cand: DedupeCandidate | None = domain_to_cand.get(domain) if domain else None
        match_reason = "domain" if target_cand else ""

        # 4. Match against in-batch candidates by fuzzy name + city
        if target_cand is None:
            for cand in candidates:
                cand_city = (cand.city or "").strip().lower()
                if city_lower and cand_city and city_lower != cand_city:
                    continue
                score = fuzz.token_sort_ratio(norm_name, cand.normalized_name)
                if score >= fuzzy_threshold:
                    target_cand = cand
                    match_reason = f"fuzzy_name_city:{score:.1f}"
                    break

        if target_cand is not None:
            if raw.source not in target_cand.sources:
                target_cand.sources.append(raw.source)
            target_cand.primary_email = target_cand.primary_email or (raw.email.lower() if raw.email else None)
            target_cand.primary_phone = target_cand.primary_phone or norm_phone
            target_cand.address = target_cand.address or norm_addr
            target_cand.official_url = target_cand.official_url or raw.website_url
            target_cand.raw_lead_ids.append(raw.id)
            target_cand.merge_log.append(
                {
                    "merged_raw_id": raw.id,
                    "source": raw.source,
                    "reason": match_reason,
                    "business_name": raw.business_name,
                }
            )
        else:
            cand = DedupeCandidate(
                business_name=raw.business_name.strip(),
                normalized_name=norm_name,
                official_domain=domain,
                official_url=raw.website_url,
                primary_email=raw.email.lower() if raw.email else None,
                primary_phone=norm_phone,
                address=norm_addr,
                city=raw.city.strip() if raw.city else None,
                country=raw.country.strip() if raw.country else None,
                sources=[raw.source],
                merge_log=[{"primary_raw_id": raw.id, "source": raw.source}],
                raw_lead_ids=[raw.id],
            )
            candidates.append(cand)
            if domain:
                domain_to_cand[domain] = cand

    return candidates, matched_existing
