# Sanju changes 2026-06-25 — Competitor Signal Agent.
"""
US 2.2 (extension) — Competitor Signal Agent
============================================
Adds the two competitive-intelligence signals the brand team asked for, pulled
from EVERY connector/website item — in addition to the item's primary Data
Category (approval / trial / ad / claim). Existing classification is untouched.

  • COMPETITOR CLAIM     — a specific statement about a competitor product's
                           EFFICACY, SAFETY, or MECHANISM, extracted from an
                           item's text (website, ad copy, congress abstract,
                           press release). Detected per item, only when present.

  • COMPETITOR NARRATIVE — the overall tone/theme a competitor repeats ACROSS
                           multiple pieces of content. Identified by the AI only
                           after reading ≥5 of that competitor's content items —
                           never from a single item. (Synthesised in
                           ``ingestion.detect_narratives`` over the claim set this
                           agent enriches.)

Why a separate agent?
---------------------
The per-item labelling agent (``ai_agent.classify_item*``) assigns exactly ONE
category to each item, so a ClinicalTrials.gov record becomes a TRIAL_RECORD and
never yields a claim. This agent runs alongside it and mines a claim out of any
item whose text actually asserts efficacy/safety/mechanism, so claims (and the
narratives synthesised from them) surface from every source — not only social.
"""

from __future__ import annotations

import uuid
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from models.schemas import DataCategory, ReliabilityLevel, IngestionStatus
from services import ai_agent

logger = logging.getLogger("cts.ingestion.signals")


def _fingerprint(raw: dict[str, Any]) -> str:
    """Distinct fingerprint so a mined claim never collides with the primary
    record built from the same source item (which uses url::date)."""
    url  = raw.get("url", raw.get("source_url", ""))
    date = str(raw.get("date", raw.get("detected_date", "")))
    return f"{url}::{date}::signal-claim"


def build_claim_signal(
    raw: dict[str, Any],
    cycle_id: str,
    source_name: str,
) -> dict | None:
    """
    Run the discriminating claim detector on a single connector/website item.
    Returns a COMPETITOR_CLAIM inventory dict when the text contains a genuine
    efficacy/safety/mechanism claim, else None.
    """
    detected = ai_agent.detect_competitor_claim(raw)
    if detected is None:
        return None
    claim_text, confidence, claim_type = detected
    source_text = raw.get("text", raw.get("body", "")) or claim_text

    return {
        "item_id":            f"CLM-{uuid.uuid4().hex[:8].upper()}",
        "data_category":      DataCategory.COMPETITOR_CLAIM,
        "competitor_name":    raw.get("competitor_name", "Unknown"),
        "product_name":       raw.get("product_name", raw.get("brand_name")),
        "indication":         raw.get("indication", raw.get("condition")),
        "geography":          raw.get("geography"),
        "source_name":        source_name,
        "source_url":         raw.get("url"),
        "detected_date":      datetime.now(timezone.utc).isoformat(),
        "ingestion_cycle_id": cycle_id,
        "reliability":        ReliabilityLevel.EXTRACTED,
        "ingestion_status":   IngestionStatus.NEW_THIS_CYCLE,
        "raw_source_text":    source_text,
        "claim_text":         claim_text,
        "source_text":        source_text,
        "confidence_score":   confidence,
        "low_confidence_flag": confidence < 50,
        "claim_type":         claim_type,
        # Provenance — this claim was mined by the signal agent from an item whose
        # primary category was something else (trial/approval/ad/website). The UI
        # uses these to show where the claim came from.
        "extracted_by":       "competitor-signal-agent",
        "signal_source":      raw.get("source_type", "unknown"),
        "fingerprint":        _fingerprint(raw),
    }


def extract_claim_signals(
    candidates: list[dict[str, Any]],
    cycle_id: str,
) -> list[dict]:
    """
    Mine a COMPETITOR_CLAIM from each candidate (raw item + source_name) that
    actually contains one. ``candidates`` is a list of dicts shaped
    ``{"raw": <raw item>, "source_name": <str>}`` — typically every non-claim
    item built this cycle. Returns the list of claim inventory dicts.

    Runs synchronously (one LLM/heuristic call per item); the caller offloads it
    to a worker thread so it never blocks the event loop.
    """
    claims: list[dict] = []
    for cand in candidates:
        raw = cand.get("raw") or {}
        source_name = cand.get("source_name", raw.get("source_name", "unknown"))
        try:
            claim = build_claim_signal(raw, cycle_id, source_name)
        except Exception as exc:  # never let one bad item kill the cycle
            logger.warning(f"Claim-signal extraction failed for one item: {exc}")
            continue
        if claim is not None:
            claims.append(claim)
            logger.info(
                f"Competitor claim mined from {claim['signal_source']} source "
                f"({claim['claim_type']}, conf {claim['confidence_score']}): "
                f"{claim['claim_text'][:60]}"
            )
    logger.info(f"Competitor Signal Agent: {len(claims)} claim(s) from {len(candidates)} item(s)")
    return claims
