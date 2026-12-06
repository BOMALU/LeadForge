"""Phase 4 tests: Ollama structured research, opportunity detection, scoring, and qualified CSV."""

import json
from pathlib import Path

import httpx
import pytest

from app.services.ai.ollama_client import OllamaClient
from app.services.ai.research import analyze_lead_with_ai
from app.services.campaign import CampaignCreate, create_campaign
from app.services.discovery.collector import persist_and_dedupe_raw_leads
from app.services.discovery.csv_manual import create_manual_lead
from app.services.enrichment.enricher import enrich_lead
from app.services.scoring.scorer import export_qualified_leads_csv, score_lead
from app.services.verification.verifier import verify_leads_batch

SAMPLE_HTML = """
<html><head><title>Austin Dental</title></head>
<body>
  <h1>Austin Dental</h1>
  <p>Email us: contact@austindental.example</p>
  <a href="/contact">Contact</a>
</body></html>
"""


@pytest.mark.asyncio
async def test_ollama_client_retries_and_validates_schema(db_session, tmp_path: Path):
    campaign, _ = create_campaign(
        db_session,
        CampaignCreate(
            name="AI Scoring Test",
            niche="Dental",
            locations=["Austin, TX"],
            service_offered="Mobile & SEO optimization",
            ideal_customer_profile="Local clinics",
            sender_name="Alex",
            sender_email="alex@example.com",
            sender_signature="Alex",
            scoring_threshold=55,
        ),
        export_dir=tmp_path,
    )
    _, leads, _ = persist_and_dedupe_raw_leads(
        db_session,
        campaign,
        [create_manual_lead("Austin Dental", website_url="https://austindental.example", city="Austin")],
        csv_output_dir=tmp_path,
    )
    lead = leads[0]

    site_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, text=SAMPLE_HTML, headers={"content-type": "text/html"})
    )
    async with httpx.AsyncClient(transport=site_transport) as client:
        html_map = await verify_leads_batch(
            db_session, leads, client=client, skip_network_dns_ssl=True, respect_robots=False
        )
    enrich_lead(db_session, lead, html=html_map[lead.id])

    attempts = {"count": 0}

    def ollama_handler(req: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(200, json={"message": {"content": "not-json"}})
        payload = {
            "ai_summary": "Local dental clinic in Austin with missing mobile viewport.",
            "services_offered": ["General Dentistry"],
            "target_audience": "Austin families",
            "opportunities": [
                {
                    "category": "mobile",
                    "title": "Missing mobile viewport",
                    "description": "Homepage lacks responsive viewport tag.",
                    "severity": "high",
                    "evidence_ids": [1, 2, 3, 9999],
                }
            ],
        }
        return httpx.Response(200, json={"message": {"content": json.dumps(payload)}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(ollama_handler)) as o_client:
        ollama = OllamaClient(http_client=o_client)
        enrichment, opps = await analyze_lead_with_ai(db_session, campaign, lead, ollama=ollama, allow_fallback=False)

    assert attempts["count"] == 2
    assert enrichment is not None
    assert "Austin" in (enrichment.ai_summary or "")
    assert len(opps) == 3
    assert all(len(o.evidence_ids) >= 1 and 9999 not in o.evidence_ids for o in opps)

    score_row = score_lead(db_session, campaign, lead)
    assert 0 <= score_row.total_score <= 100
    assert score_row.qualified is True
    assert score_row.breakdown["contactability"]["has_email"] is True

    csv_path = export_qualified_leads_csv(db_session, campaign, output_dir=tmp_path)
    assert csv_path.exists()
    assert "Austin Dental" in csv_path.read_text(encoding="utf-8")
