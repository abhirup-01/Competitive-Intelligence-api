# Sanju changes 2026-07-08 — US 2.3 (rebuilt) Comparative Claims Analysis schemas.
"""
US 2.3 — Comparative Claims Analysis & Gap Assessment (request/response models)
===============================================================================
Compares claims from Veeva-approved materials against competitor / competitive
intelligence websites. Claims are bucketed into three categories — Safety,
Efficacy, Performance — and returned as a table plus a qualitative gap assessment.

Kept deliberately simple: plain text in, structured table + assessment out.
"""

from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel, Field


class CompareRequest(BaseModel):
    """What the UI sends. Veeva claims are fetched server-side (all of them, no
    therapeutic-area filter); only the competitor content is supplied here."""
    competitor_content: str = Field(..., description="Text extracted from competitor/CI websites.")
    competitor_name: Optional[str] = Field(None, description="Optional competitor label for the report.")


class ComparisonRow(BaseModel):
    """One row of the output table (matches the screenshot columns exactly)."""
    claim_category: str        # Safety | Efficacy | Performance
    veeva_claim: str           # claim found in Veeva content ("" if none)
    competitor_claim: str      # claim found in competitor content ("" if none)
    comparison_summary: str    # comparative assessment of the two claims
    gap_analysis: str          # identified gaps / opportunities for this row
    gap_severity: str = ""     # High Gap | Medium Gap | Low Gap (nothing in common → High Gap)


class GapAssessment(BaseModel):
    """The qualitative gap analysis required by the story."""
    similarities_and_differences: List[str] = []
    competitive_strengths_and_weaknesses: List[str] = []
    missing_or_underrepresented_claims: List[str] = []
    content_enhancement_opportunities: List[str] = []


class CompareResponse(BaseModel):
    competitor_name: Optional[str] = None
    veeva_claims_count: int = 0   # how many Veeva claims were fetched and compared
    comparison_table: List[ComparisonRow]
    gap_assessment: GapAssessment
    generated_by: str          # "ai" | "rule-based"
