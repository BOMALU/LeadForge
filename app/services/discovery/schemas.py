"""Standard RawLead schema returned by all discovery sources."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class RawLeadInput(BaseModel):
    """Standardized raw lead contract across SearXNG, public sources, and CSV/manual."""

    source: Literal["searxng", "osm_overpass", "csv", "manual"]
    source_url: str | None = None
    business_name: str
    website_url: str | None = None
    email: str | None = None
    phone: str | None = None
    address: str | None = None
    city: str | None = None
    country: str | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    collected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
