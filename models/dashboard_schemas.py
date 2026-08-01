# Sanju changes 2026-07-08 — US 2.4 Competitive Intelligence Dashboard schemas.
from __future__ import annotations

from enum import Enum
from typing import Any, List, Optional
from pydantic import BaseModel, Field


class GapType(str, Enum):
    CLAIMS_GAP = "Claims Gap"
    MESSAGING_GAP = "Messaging Gap"
    AUDIENCE_GAP = "Audience Gap"
    CHANNEL_GAP = "Channel Gap"
    WHITESPACE = "Whitespace"


class RiskRating(str, Enum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class NextAction(str, Enum):
    RESPOND = "Respond"
    MONITOR = "Monitor"
    EXPLOIT = "Exploit"


class RunRequest(BaseModel):
    competitor_content: Optional[str] = None
    competitor_name: Optional[str] = None
    indication: Optional[str] = None
    triggered_by: str = "Brand Manager"


class DismissRequest(BaseModel):
    reason: str = Field(..., min_length=1)
    user: str = "Brand Manager"


class DeferRequest(BaseModel):
    user: str = "Brand Manager"


class RequestAnalysisRequest(BaseModel):
    user: str = "Brand Manager"
    note: Optional[str] = None


class ConvertRequest(BaseModel):
    user: str = "Brand Manager"


class RefreshRequest(BaseModel):
    role: str
    triggered_by: str = "manual"


class DimensionScore(BaseModel):
    dimension: str
    score: int
    rationale: str


class GapItem(BaseModel):
    gap_id: str
    gap_type: str
    description: str
    competitor_names: List[str] = []
    risk_rating: str
    dimension_scores: List[DimensionScore] = []
    signal_types: List[str] = []
    sources: List[str] = []
    indication: Optional[str] = None
    audience_segment: Optional[str] = None
    recommended_action: str
    first_detected: str
    last_updated: str
    status: str = "active"
    is_delta: bool = False
    previously_dismissed: bool = False


class WhitespaceItem(BaseModel):
    whitespace_id: str
    topic_or_audience: str
    description: str
    opportunity_strength: int
    recommended_action: str = NextAction.EXPLOIT.value
    first_detected: str
    is_delta: bool = False


class ParityArea(BaseModel):
    parity_id: str
    area: str
    description: str
    competitor_names: List[str] = []


class DashboardResponse(BaseModel):
    version_number: int
    generated_at: str
    gap_matrix: List[GapItem]
    whitespace: List[WhitespaceItem]
    parity: List[ParityArea]
    delta_count: int
    last_ingestion: dict[str, Any]
    next_scheduled_refresh: Optional[str]
    counts: dict[str, int]
    generated_by: str
