# Sanju changes 2026-07-08 — US 2.5 Competitive Alert schemas.
from __future__ import annotations

from enum import Enum
from typing import Any, List, Optional
from pydantic import BaseModel


class AlertEventType(str, Enum):
    NEW_APPROVAL = "New Approval"
    NEW_INDICATION = "New Indication"
    LABEL_CHANGE = "Label Change"
    WITHDRAWAL = "Withdrawal/Recall"


class DetectRequest(BaseModel):
    triggered_by: str = "scheduler"


class AcknowledgeRequest(BaseModel):
    user: str = "Brand Manager"


class ConvertUrgentRequest(BaseModel):
    user: str = "Brand Manager"


class EscalateRequest(BaseModel):
    user: str = "Brand Manager"


class CompetitiveAlert(BaseModel):
    alert_id: str
    version_number: int
    event_type: str
    what_happened: str
    competitor_name: str
    product_name: str
    authority: Optional[str] = None
    published_date: Optional[str] = None
    indication: Optional[str] = None
    markets: List[str] = []
    ai_assessment: str
    ai_assessment_label: str = "AI assessment, not confirmed"
    predicted_gap_types: List[str] = []
    predicted_gap_label: str = "Predicted, pending gap analysis re-run"
    suggested_actions: List[str] = []
    gap_rerun_status: str = "pending"
    gap_rerun_version: Optional[int] = None
    detected_date: str
    status: str = "new"
    notifications: List[dict[str, Any]] = []
