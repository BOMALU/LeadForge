"""Find the most likely official domain from candidate URLs with a confidence score."""

from rapidfuzz import fuzz

from app.services.discovery.dedupe import normalize_business_name, normalize_domain

DIRECTORY_DOMAINS = frozenset(
    {
        "facebook.com",
        "instagram.com",
        "linkedin.com",
        "twitter.com",
        "x.com",
        "yelp.com",
        "yellowpages.com",
        "bbb.org",
        "mapquest.com",
        "openstreetmap.org",
        "foursquare.com",
        "magicbricks.com",
        "99acres.com",
        "housing.com",
        "nobroker.in",
        "justdial.com",
        "indiamart.com",
        "sulekha.com",
        "scribd.com",
        "commonfloor.com",
        "makaan.com",
        "squareyards.com",
        "realestateindia.com",
        "realestateindiaonline.com",
        "mumbaipropertyexchange.com",
        "addressofchoice.com",
        "truedirectory.co",
    }
)


def select_official_domain(business_name: str, candidate_urls: list[str]) -> tuple[str | None, str | None, float]:
    """
    Pick the most likely official domain and URL from candidates.
    Returns (domain, url, confidence_0_to_1).
    """
    norm_name = normalize_business_name(business_name).replace(" ", "")
    best_domain: str | None = None
    best_url: str | None = None
    best_score = 0.0

    for url in candidate_urls:
        if not url:
            continue
        domain = normalize_domain(url)
        if not domain:
            continue
        if any(domain == d or domain.endswith(f".{d}") for d in DIRECTORY_DOMAINS):
            score = 0.2
        else:
            host_base = domain.split(".")[0]
            similarity = fuzz.partial_ratio(norm_name, host_base) / 100.0 if norm_name else 0.5
            score = min(0.99, 0.55 + 0.44 * similarity)
        if score > best_score:
            best_score = score
            best_domain = domain
            best_url = url if "://" in url else f"https://{domain}"

    return best_domain, best_url, round(best_score, 3)
