"""Check website quality: mobile-friendliness, page speed signals, SEO basics, contact/CTA, outdated signals."""

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

COPYRIGHT_YEAR_RE = re.compile(r"(?:©|copyright)\s*(20\d{2})", re.IGNORECASE)


@dataclass
class QualitySignals:
    has_viewport_meta: bool = False
    html_bytes: int = 0
    script_count: int = 0
    title: str | None = None
    has_meta_description: bool = False
    has_h1: bool = False
    has_contact_link: bool = False
    has_cta: bool = False
    outdated_signals: list[str] = field(default_factory=list)
    snippet: str = ""

    def to_dict(self) -> dict:
        return {
            "has_viewport_meta": self.has_viewport_meta,
            "html_bytes": self.html_bytes,
            "script_count": self.script_count,
            "title": self.title,
            "has_meta_description": self.has_meta_description,
            "has_h1": self.has_h1,
            "has_contact_link": self.has_contact_link,
            "has_cta": self.has_cta,
            "outdated_signals": self.outdated_signals,
        }


def analyze_website_quality(html: str, url: str, response_time_ms: float | None = None) -> QualitySignals:
    """Parse HTML and extract mobile, speed, SEO, contact/CTA, and outdated design signals."""
    if not html:
        return QualitySignals(outdated_signals=["empty_or_unreachable_html"])

    soup = BeautifulSoup(html, "lxml")
    viewport = soup.find("meta", attrs={"name": re.compile(r"viewport", re.IGNORECASE)})
    meta_desc = soup.find("meta", attrs={"name": re.compile(r"description", re.IGNORECASE)})
    title_tag = soup.find("title")
    h1_tag = soup.find("h1")
    scripts = soup.find_all("script")
    links = soup.find_all("a", href=True)

    has_contact = any("contact" in (str(a.get("href") or "") + " " + a.get_text()).lower() for a in links)
    cta_keywords = ("book", "schedule", "quote", "get started", "call now", "request", "free consultation")
    body_text = " ".join(soup.get_text(" ", strip=True).split())
    has_cta = any(kw in body_text.lower() for kw in cta_keywords)

    outdated: list[str] = []
    if not url.startswith("https://"):
        outdated.append("no_https")
    if viewport is None:
        outdated.append("missing_mobile_viewport")
    if response_time_ms is not None and response_time_ms > 2500:
        outdated.append("slow_response_over_2500ms")
    if len(scripts) > 25:
        outdated.append("heavy_script_count")
    if soup.find("table") and not soup.find(["main", "section", "article"]):
        outdated.append("legacy_table_layout")
    for match in COPYRIGHT_YEAR_RE.findall(body_text):
        if int(match) <= 2021:
            outdated.append(f"stale_copyright_{match}")
            break

    return QualitySignals(
        has_viewport_meta=viewport is not None,
        html_bytes=len(html.encode("utf-8", errors="ignore")),
        script_count=len(scripts),
        title=title_tag.get_text(strip=True)[:200] if title_tag else None,
        has_meta_description=bool(meta_desc and str(meta_desc.get("content") or "").strip()),
        has_h1=h1_tag is not None,
        has_contact_link=has_contact,
        has_cta=has_cta,
        outdated_signals=outdated,
        snippet=body_text[:600],
    )
