"""Seed CSV / Excel import with column mapping and manual lead entry."""

from pathlib import Path
from typing import Any

import pandas as pd

from app.services.discovery.schemas import RawLeadInput

DEFAULT_COLUMN_MAP = {
    "business_name": "business_name",
    "website_url": "website_url",
    "email": "email",
    "phone": "phone",
    "address": "address",
    "city": "city",
    "country": "country",
    "source_url": "source_url",
}


ALLOWED_CSV_EXTENSIONS = {".csv", ".xlsx", ".xls"}
MAX_CSV_BYTES = 10 * 1024 * 1024  # 10 MB


def load_seed_csv(file_path: Path, column_map: dict[str, str] | None = None) -> list[RawLeadInput]:
    """Read a validated CSV or Excel file and map columns into RawLeadInput records."""
    if file_path.suffix.lower() not in ALLOWED_CSV_EXTENSIONS:
        raise ValueError(f"Unsupported file extension '{file_path.suffix}'. Allowed: {ALLOWED_CSV_EXTENSIONS}")
    if not file_path.exists() or not file_path.is_file():
        raise FileNotFoundError(f"Seed file not found: {file_path}")
    if file_path.stat().st_size > MAX_CSV_BYTES:
        raise ValueError(f"Seed file exceeds max allowed size ({MAX_CSV_BYTES} bytes).")

    mapping = {**DEFAULT_COLUMN_MAP, **(column_map or {})}
    if file_path.suffix.lower() in {".xlsx", ".xls"}:
        df = pd.read_excel(file_path)
    else:
        df = pd.read_csv(file_path)

    df = df.fillna("")
    leads: list[RawLeadInput] = []
    for _, row in df.iterrows():
        row_dict: dict[str, Any] = row.to_dict()
        bname = str(row_dict.get(mapping["business_name"], "")).strip()
        if not bname:
            continue
        leads.append(
            RawLeadInput(
                source="csv",
                source_url=str(row_dict.get(mapping["source_url"], "")).strip() or f"file://{file_path.name}",
                business_name=bname[:255],
                website_url=str(row_dict.get(mapping["website_url"], "")).strip() or None,
                email=str(row_dict.get(mapping["email"], "")).strip() or None,
                phone=str(row_dict.get(mapping["phone"], "")).strip() or None,
                address=str(row_dict.get(mapping["address"], "")).strip() or None,
                city=str(row_dict.get(mapping["city"], "")).strip() or None,
                country=str(row_dict.get(mapping["country"], "")).strip() or None,
                raw_payload=row_dict,
            )
        )
    return leads


def create_manual_lead(
    business_name: str,
    website_url: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    address: str | None = None,
    city: str | None = None,
    country: str | None = None,
    source_url: str | None = None,
) -> RawLeadInput:
    """Create a standardized RawLeadInput from manual UI/API entry."""
    return RawLeadInput(
        source="manual",
        source_url=source_url or "manual_entry",
        business_name=business_name.strip()[:255],
        website_url=website_url.strip() if website_url else None,
        email=email.strip().lower() if email else None,
        phone=phone.strip() if phone else None,
        address=address.strip() if address else None,
        city=city.strip() if city else None,
        country=country.strip() if country else None,
        raw_payload={"manual": True},
    )
