# Sanju changes 2026-07-08 — US 2.3 (rebuilt) Comparative Claims Analysis routes.
"""
US 2.3 — Comparative Claims Analysis & Gap Assessment API
=========================================================
Single endpoint. The UI sends the competitor text; the backend fetches the
Veeva-approved claims itself, runs the AI agent, and returns the comparison
table + qualitative gap assessment.

    POST /api/comparison/analyze
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from models.comparison_schemas import CompareRequest, CompareResponse
from services import comparison_agent, veeva_client

comparison_router = APIRouter(prefix="/api/comparison", tags=["US 2.3 — Comparative Claims Analysis"])


def _run(competitor_content: str, competitor_name: str) -> dict:
    """Fetch ALL Veeva claims server-side, then run the comparison (blocking work)."""
    veeva_claims = veeva_client.fetch_veeva_claims()
    veeva_text = "\n".join(f"- {c}" for c in veeva_claims)
    result = comparison_agent.compare_claims(veeva_text, competitor_content, competitor_name)
    result["veeva_claims_count"] = len(veeva_claims)
    return result


@comparison_router.post("/analyze", response_model=CompareResponse)
async def analyze(body: CompareRequest):
    """
    Compare Veeva-approved claims vs competitor claims (Safety / Efficacy /
    Performance) and return the tabular comparison + gap assessment.

    The Veeva claims are fetched server-side from the Content API (all of them —
    no therapeutic-area filter); the UI only sends the competitor content.

    ```json
    {
      "competitor_content": "CompetitorX demonstrated superior progression-free survival...",
      "competitor_name": "CompetitorX"
    }
    ```
    """
    # The AI/HTTP work is blocking, so run it in a thread to keep the event loop free.
    result = await asyncio.to_thread(_run, body.competitor_content, body.competitor_name or "")
    return CompareResponse(
        competitor_name=body.competitor_name,
        veeva_claims_count=result["veeva_claims_count"],
        comparison_table=result["comparison_table"],
        gap_assessment=result["gap_assessment"],
        generated_by=result["generated_by"],
    )
