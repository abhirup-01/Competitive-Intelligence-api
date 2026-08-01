# Sanju changes 2026-06-22 — added as part of US 2.2 (us22_backend) integration.
# US 2.1 + US 2.2 run as one backend on one port (8000).
"""
US 2.2 — Competitor Claims Inventory: Pydantic schemas
All five Data Categories, inventory items, ingestion cycle records,
ad summaries, and API request/response shapes.
"""

from __future__ import annotations
from enum import Enum
from typing import Optional, Any
from datetime import datetime
from pydantic import BaseModel, Field, field_validator


# ─────────────────────────────────────────────────────────────────────────────
# Controlled vocabularies
# ─────────────────────────────────────────────────────────────────────────────

class DataCategory(str, Enum):
    APPROVAL_RECORD     = "APPROVAL_RECORD"
    COMPETITOR_CLAIM    = "COMPETITOR_CLAIM"
    COMPETITOR_NARRATIVE = "COMPETITOR_NARRATIVE"
    TRIAL_RECORD        = "TRIAL_RECORD"
    AD_ACTIVITY_RECORD  = "AD_ACTIVITY_RECORD"


class ReliabilityLevel(str, Enum):
    VERIFIED  = "Verified"   # structured source — factual record
    EXTRACTED = "Extracted"  # AI-read from unstructured text — needs confidence score


class IngestionStatus(str, Enum):
    NEW_THIS_CYCLE     = "New this cycle"
    UNCHANGED          = "Unchanged"
    SOURCE_UNAVAILABLE = "Source unavailable this cycle"
    PENDING_REVIEW     = "Pending review"        # could not be labelled
    QUARANTINED        = "Quarantined"           # adverse event language detected


class CycleStatus(str, Enum):
    RUNNING   = "running"
    COMPLETED = "completed"
    PARTIAL   = "partial"     # completed with connector failures
    FAILED    = "failed"


class AdChannel(str, Enum):
    HCP_DIGITAL      = "HCP Digital"
    PATIENT_DIGITAL  = "Patient Digital"
    PRINT            = "Print"
    TV               = "TV"
    MEDICAL_CONGRESS = "Medical Congress"
    SOCIAL_MEDIA     = "Social Media"
    SEARCH           = "Search"


class TrendDirection(str, Enum):
    INCREASING = "Increasing"
    DECREASING = "Decreasing"
    STABLE     = "Stable"
    UNKNOWN    = "Unknown"


# ─────────────────────────────────────────────────────────────────────────────
# Core inventory item (fields common to all five Data Categories)
# ─────────────────────────────────────────────────────────────────────────────

class BaseInventoryItem(BaseModel):
    item_id:          str
    data_category:    DataCategory
    competitor_name:  str
    product_name:     Optional[str] = None
    indication:       Optional[str] = None
    geography:        Optional[str] = None
    source_name:      str
    source_url:       Optional[str] = None
    source_doc_ref:   Optional[str] = None         # for structured docs (e.g. EMA EPAR ref)
    detected_date:    datetime
    ingestion_cycle_id: str
    reliability:      ReliabilityLevel
    ingestion_status: IngestionStatus = IngestionStatus.NEW_THIS_CYCLE
    layer4_routed:    bool = False                 # True if also sent to Layer 4 (own-brand)
    raw_source_text:  Optional[str] = None         # always stored for Extracted items


# ─────────────────────────────────────────────────────────────────────────────
# Data Category — APPROVAL_RECORD
# ─────────────────────────────────────────────────────────────────────────────

class ApprovalRecord(BaseInventoryItem):
    data_category: DataCategory = DataCategory.APPROVAL_RECORD
    approval_type:   str                           # "New Approval" | "New Indication" | "Label Change"
    authority:       str                           # "FDA" | "EMA" | "Other"
    approval_date:   Optional[datetime] = None
    application_num: Optional[str] = None
    # Sanju changes 2026-06-24 — the data category is an AI interpretation, so the
    # record carries the agent's confidence (0–100) in the assigned label.
    confidence_score: Optional[int] = Field(default=None, ge=0, le=100)
    low_confidence_flag: bool = False


# ─────────────────────────────────────────────────────────────────────────────
# Data Category — COMPETITOR_CLAIM
# ─────────────────────────────────────────────────────────────────────────────

class CompetitorClaim(BaseInventoryItem):
    data_category:   DataCategory = DataCategory.COMPETITOR_CLAIM
    claim_text:      str                           # extracted claim
    source_text:     str                           # exact original text — for audit
    confidence_score: int = Field(ge=0, le=100)    # 0–100
    low_confidence_flag: bool = False              # auto-set if score < 50
    claim_type:      Optional[str] = None          # "Efficacy" | "Safety" | "Mechanism" | "Other"
    # Sanju changes 2026-06-25 — provenance when the claim was mined by the
    # Competitor Signal Agent from an item whose primary category was something
    # else (e.g. a trial record, an approval, an ad, or a scraped website).
    extracted_by:    Optional[str] = None          # "competitor-signal-agent" when auto-mined
    signal_source:   Optional[str] = None          # source type the claim was mined from

    @field_validator("low_confidence_flag", mode="before")
    @classmethod
    def set_low_confidence(cls, v, info):
        score = info.data.get("confidence_score", 100)
        return score < 50


# ─────────────────────────────────────────────────────────────────────────────
# Data Category — COMPETITOR_NARRATIVE
# ─────────────────────────────────────────────────────────────────────────────

class CompetitorNarrative(BaseInventoryItem):
    data_category:   DataCategory = DataCategory.COMPETITOR_NARRATIVE
    narrative_theme: str                           # identified repeating theme
    evidence_item_ids: list[str] = Field(min_length=5)  # must reference ≥5 source items
    confidence_score: int = Field(ge=0, le=100)
    # Sanju changes 2026-06-25 — how many of the competitor's content pieces the
    # AI read to name this theme (always ≥5 per the narrative definition).
    evidence_count:  Optional[int] = None


# ─────────────────────────────────────────────────────────────────────────────
# Data Category — TRIAL_RECORD
# ─────────────────────────────────────────────────────────────────────────────

class TrialRecord(BaseInventoryItem):
    data_category:   DataCategory = DataCategory.TRIAL_RECORD
    trial_id:        str                           # NCT number or EudraCT
    trial_phase:     Optional[str] = None          # "Phase I" | "Phase II" | "Phase III" | "Phase IV"
    trial_status:    Optional[str] = None          # "Recruiting" | "Completed" | "Terminated" etc.
    change_type:     Optional[str] = None          # "New Registration" | "Status Change" | "Results Posted"
    primary_endpoint: Optional[str] = None
    # Sanju changes 2026-06-24 — agent's confidence (0–100) in the assigned label.
    confidence_score: Optional[int] = Field(default=None, ge=0, le=100)
    low_confidence_flag: bool = False


# ─────────────────────────────────────────────────────────────────────────────
# Data Category — AD_ACTIVITY_RECORD
# NOTE: No spend or budget fields — ever.
# ─────────────────────────────────────────────────────────────────────────────

class AdActivityRecord(BaseInventoryItem):
    data_category:   DataCategory = DataCategory.AD_ACTIVITY_RECORD
    ad_creative_text: str                          # exact creative text as observed
    channels:        list[AdChannel]               # controlled values only
    observation_count: int                         # impressions / frequency count from source
    observation_count_prior_30d: Optional[int] = None
    trend_direction: TrendDirection = TrendDirection.UNKNOWN
    trend_pct_change: Optional[float] = None       # percentage vs prior 30 days
    # Ad records are an AI reading of unstructured ad copy → reliability is
    # "Extracted", so per the reliability rule they must carry a confidence
    # score and store the original source text (ad_creative_text above).
    confidence_score: int = Field(ge=0, le=100, default=70)
    low_confidence_flag: bool = False
    observed_messaging: Optional[str] = None       # AI paraphrase of the ad's message (no spend)
    # No spend_amount, no budget_estimate fields — by design


# ─────────────────────────────────────────────────────────────────────────────
# Pre-aggregated Ad Activity Summary (per competitor, per cycle)
# This is what gets passed to the AI — not raw records
# ─────────────────────────────────────────────────────────────────────────────

class AdActivitySummary(BaseModel):
    summary_id:       str
    competitor_name:  str
    cycle_id:         str
    generated_at:     datetime
    active_channels:  list[AdChannel]
    obs_count_current_30d: int
    obs_count_prior_30d:   int
    pct_change:       Optional[float] = None
    trend_direction:  TrendDirection


# ─────────────────────────────────────────────────────────────────────────────
# Connector failure log entry
# ─────────────────────────────────────────────────────────────────────────────

class ConnectorFailure(BaseModel):
    connector_name: str
    error_type:     str
    error_detail:   str
    timestamp:      datetime


# ─────────────────────────────────────────────────────────────────────────────
# Ingestion Cycle record
# ─────────────────────────────────────────────────────────────────────────────

class IngestionCycle(BaseModel):
    cycle_id:         str
    started_at:       datetime
    completed_at:     Optional[datetime] = None
    status:           CycleStatus
    triggered_by:     str = "scheduler"            # "scheduler" | "manual"
    item_counts:      dict[str, int] = {}           # { DataCategory: count }
    pending_count:    int = 0
    quarantined_count: int = 0
    connector_failures: list[ConnectorFailure] = []
    total_items:      int = 0


# ─────────────────────────────────────────────────────────────────────────────
# Pending queue item (could not be labelled)
# ─────────────────────────────────────────────────────────────────────────────

class PendingItem(BaseModel):
    pending_id:      str
    raw_text:        str
    source_name:     str
    source_url:      Optional[str] = None
    competitor_name: Optional[str] = None
    detected_date:   datetime
    cycle_id:        str
    reason:          str                           # why labelling failed


# ─────────────────────────────────────────────────────────────────────────────
# Quarantine record (adverse event language detected)
# ─────────────────────────────────────────────────────────────────────────────

class QuarantineRecord(BaseModel):
    quarantine_id:   str
    original_text:   str
    source_name:     str
    competitor_name: str
    detected_date:   datetime
    cycle_id:        str
    ae_keywords:     list[str]                     # which AE terms triggered quarantine
    routed_to:       str = "Medical/Regulatory Affairs"
    reviewed:        bool = False


# ─────────────────────────────────────────────────────────────────────────────
# API Request / Response shapes
# ─────────────────────────────────────────────────────────────────────────────

class TriggerIngestionRequest(BaseModel):
    triggered_by: str = "manual"
    sources: Optional[list[str]] = None           # None = all source types
    # Specific connector IDs to ingest (e.g. the connector selected in the UI).
    # Takes precedence over `sources`. None = resolve from `sources`/all.
    connector_ids: Optional[list[str]] = None


class InventoryQueryParams(BaseModel):
    competitor_name:  Optional[str] = None
    data_category:    Optional[DataCategory] = None
    product_name:     Optional[str] = None
    indication:       Optional[str] = None
    geography:        Optional[str] = None
    reliability:      Optional[ReliabilityLevel] = None
    new_this_cycle:   Optional[bool] = None
    cycle_id:         Optional[str] = None
    low_confidence:   Optional[bool] = None
    page:             int = 1
    page_size:        int = 50


class InventoryResponse(BaseModel):
    total:      int
    page:       int
    page_size:  int
    items:      list[dict[str, Any]]


class CycleSummaryResponse(BaseModel):
    cycle:            IngestionCycle
    ad_summaries:     list[AdActivitySummary] = []
    pending_items:    list[PendingItem] = []
    quarantine_records: list[QuarantineRecord] = []


# ─────────────────────────────────────────────────────────────────────────────
# AI "ask" — the agent answers questions about a tracked competitor using only
# the classified inventory. Enforces the Ad-Activity guardrail: the AI may
# describe channels, messaging, activity duration, and frequency trends, but
# must NEVER state or imply ad spend / budget.
# ─────────────────────────────────────────────────────────────────────────────

class CompetitorQuestionRequest(BaseModel):
    competitor_name: str
    question:        str


class CompetitorAnswerResponse(BaseModel):
    competitor_name: str
    question:        str
    answer:          str
    refused:         bool = False                  # True when a spend question was blocked
    grounded_on:     dict[str, int] = {}           # counts of records used, by category
    generated_by:    str = "ai"                    # "ai" | "rule-based"
