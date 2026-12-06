"""Public business directory source using OpenStreetMap Overpass API."""

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.discovery.schemas import RawLeadInput

logger = get_logger(__name__)

OVERPASS_URL = "https://overpass-api.de/api/interpreter"


CITY_ALIASES = {
    "delhi ncr": "Delhi",
    "ncr": "Delhi",
    "bangalore": "Bengaluru",
}


def _build_overpass_query(niche: str, location: str, limit: int = 50) -> str:
    """Build an Overpass QL query for named businesses in a city/area."""
    raw_city = location.split(",")[0].strip().replace('"', "")
    city = CITY_ALIASES.get(raw_city.lower(), raw_city)
    niche_lower = niche.lower()
    if any(k in niche_lower for k in ("real estate", "property", "builder", "developer")):
        return f"""
[out:json][timeout:25];
area["name"="{city}"]->.searchArea;
(
  node["name"]["office"="estate_agent"](area.searchArea);
  node["name"]["office"="property_management"](area.searchArea);
  node["name"]["office"="construction_company"](area.searchArea);
  node["name"]["shop"="estate_agent"](area.searchArea);
  way["name"]["office"="estate_agent"](area.searchArea);
);
out center {limit};
"""
    return f"""
[out:json][timeout:25];
area["name"="{city}"]->.searchArea;
(
  node["name"]["amenity"](area.searchArea);
  node["name"]["shop"](area.searchArea);
  node["name"]["office"](area.searchArea);
  node["name"]["craft"](area.searchArea);
);
out body {limit};
"""


async def fetch_osm_overpass(
    niche: str,
    locations: list[str],
    limit_per_location: int = 50,
    client: httpx.AsyncClient | None = None,
) -> list[RawLeadInput]:
    """Query OpenStreetMap Overpass API for public business listings."""
    settings = get_settings()
    leads: list[RawLeadInput] = []
    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=30.0,
        headers={"User-Agent": settings.user_agent},
    )
    try:
        for loc in locations:
            query = _build_overpass_query(niche, loc, limit=limit_per_location)
            try:
                resp = await http.post(OVERPASS_URL, data={"data": query})
                resp.raise_for_status()
                data = resp.json()
            except Exception as exc:
                logger.warning(
                    "Overpass API query failed",
                    extra={"extra_fields": {"location": loc, "error": str(exc)}},
                )
                continue

            for elem in data.get("elements", []):
                tags = elem.get("tags", {})
                name = (tags.get("name") or "").strip()
                if not name:
                    continue
                website = tags.get("website") or tags.get("contact:website")
                email = tags.get("email") or tags.get("contact:email")
                phone = tags.get("phone") or tags.get("contact:phone")
                street = tags.get("addr:street", "")
                housenumber = tags.get("addr:housenumber", "")
                address = f"{housenumber} {street}".strip() or None
                city = tags.get("addr:city") or loc.split(",")[0].strip()
                leads.append(
                    RawLeadInput(
                        source="osm_overpass",
                        source_url=f"https://www.openstreetmap.org/{elem.get('type', 'node')}/{elem.get('id')}",
                        business_name=name[:255],
                        website_url=website,
                        email=email,
                        phone=phone,
                        address=address,
                        city=city,
                        country=tags.get("addr:country"),
                        raw_payload={"osm_id": elem.get("id"), "tags": tags},
                    )
                )
    finally:
        if owns_client:
            await http.aclose()
    return leads
