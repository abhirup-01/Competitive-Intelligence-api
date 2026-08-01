# Sanju changes 2026-06-22 — added as part of US 2.2 (us22_backend) integration.
# US 2.1 + US 2.2 run as one backend on one port (8000).
"""
US 2.2 — Ingestion Engine
=========================
Orchestrates the full ingestion pipeline:
  1. Fetch raw items from each connector
  2. Screen for adverse event language → quarantine if found
  3. Classify into one of five Data Categories (or send to Pending queue)
  4. Enrich fields per category (confidence score, channels, routing, etc.)
  5. Detect new vs unchanged items
  6. Generate pre-aggregated Ad Activity Summary per competitor
  7. Log the full cycle

All external HTTP calls use httpx (same as US 2.1 connector API).
Replace stub AI calls with real LLM calls (e.g. Anthropic API) in production.
"""

from __future__ import annotations

import uuid
import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from models.schemas import (
    DataCategory, ReliabilityLevel, IngestionStatus, CycleStatus,
    AdChannel, TrendDirection, ConnectorFailure,
)
from core import store
# Sanju changes 2026-06-23 — the ingestion agent (live connectors + AI labelling)
from services import ai_agent, connector_agent
# Sanju changes 2026-06-25 — Competitor Signal Agent (claims + narratives from
# every connector/website, alongside the primary per-item classification).
from services import competitor_signal_agent
# Sanju changes 2026-06-29 — durable, downloadable ingestion run log.
from services import ingestion_log

logger = logging.getLogger("cts.ingestion")

# ─────────────────────────────────────────────────────────────────────────────
# Adverse event keyword list (simplified — extend per medical affairs guidance)
# ─────────────────────────────────────────────────────────────────────────────
AE_KEYWORDS: list[str] = [
    "adverse event", "side effect", "adverse reaction", "serious adverse",
    "death", "fatal", "hospitalization", "anaphylaxis", "hepatotoxicity",
    "cardiotoxicity", "rhabdomyolysis", "agranulocytosis", "Stevens-Johnson",
]

# ─────────────────────────────────────────────────────────────────────────────
# Channel mapping — free-text → controlled AdChannel value
# ─────────────────────────────────────────────────────────────────────────────
CHANNEL_MAP: dict[str, AdChannel] = {
    "hcp digital": AdChannel.HCP_DIGITAL,
    "hcp online": AdChannel.HCP_DIGITAL,
    "hcp web": AdChannel.HCP_DIGITAL,
    "patient digital": AdChannel.PATIENT_DIGITAL,
    "patient online": AdChannel.PATIENT_DIGITAL,
    "patient social": AdChannel.SOCIAL_MEDIA,
    "print": AdChannel.PRINT,
    "magazine": AdChannel.PRINT,
    "journal": AdChannel.PRINT,
    "tv": AdChannel.TV,
    "television": AdChannel.TV,
    "broadcast": AdChannel.TV,
    "congress": AdChannel.MEDICAL_CONGRESS,
    "conference": AdChannel.MEDICAL_CONGRESS,
    "medical congress": AdChannel.MEDICAL_CONGRESS,
    "social": AdChannel.SOCIAL_MEDIA,
    "social media": AdChannel.SOCIAL_MEDIA,
    "twitter": AdChannel.SOCIAL_MEDIA,
    "linkedin": AdChannel.SOCIAL_MEDIA,
    "search": AdChannel.SEARCH,
    "google": AdChannel.SEARCH,
    "paid search": AdChannel.SEARCH,
}


def map_channel(raw_channel: str) -> AdChannel | None:
    """Map a free-text channel string to a controlled AdChannel. Returns None if unmappable."""
    return CHANNEL_MAP.get(raw_channel.lower().strip())


# ─────────────────────────────────────────────────────────────────────────────
# Adverse event screener
# ─────────────────────────────────────────────────────────────────────────────
def screen_for_ae(text: str) -> list[str]:
    """Return list of AE keywords found in text. Empty list = clean."""
    text_lower = text.lower()
    return [kw for kw in AE_KEYWORDS if kw in text_lower]


# ─────────────────────────────────────────────────────────────────────────────
# Labelling + extraction — delegated to the AI agent (services/ai_agent.py).
# The agent uses Azure OpenAI when configured and a deterministic heuristic
# fallback otherwise. Anything it cannot label returns None → Pending queue.
# ─────────────────────────────────────────────────────────────────────────────
def classify_item(raw_item: dict[str, Any]) -> DataCategory | None:
    """Label an item into one of the Data Categories, or None (→ Pending)."""
    return ai_agent.classify_item(raw_item)


# Sanju changes 2026-06-24 — the agent now returns its confidence in the label so
# every record (including Verified approvals/trials) can carry a confidence score.
def classify_item_with_confidence(raw_item: dict[str, Any]) -> tuple[DataCategory | None, int | None]:
    """Label an item AND return the agent's confidence (0–100) in that label."""
    return ai_agent.classify_item_with_confidence(raw_item)


def extract_claim(raw_item: dict[str, Any]) -> tuple[str, int, str]:
    """Extract (claim_text, confidence_score 0–100, claim_type) for a claim item."""
    return ai_agent.extract_claim(raw_item)


def identify_narrative(items: list[dict[str, Any]]) -> tuple[str, int] | None:
    """
    Identify a repeating narrative across ≥5 items for the same competitor.
    Per the use case, COMPETITOR_NARRATIVE is the AI reading ≥5 pieces of a
    competitor's content and naming the recurring theme — never a single item.
    Returns (narrative_theme, confidence_score) or None when <5 items.
    """
    if len(items) < 5:
        return None
    competitor = items[0].get("competitor_name", "the competitor")
    texts = [
        (i.get("claim_text") or i.get("source_text") or i.get("raw_source_text") or "")
        for i in items
    ]
    # AI reads the items and names the theme; fall back to a generic summary.
    ai = ai_agent.synthesize_narrative(competitor, texts)
    if ai is not None:
        return ai
    return f"Consistent messaging theme repeated across {len(items)} content items", 70


# ─────────────────────────────────────────────────────────────────────────────
# Item deduplication
# ─────────────────────────────────────────────────────────────────────────────
def is_new_item(item_fingerprint: str) -> bool:
    """
    Check if an item fingerprint (e.g. source_url + date) already exists.
    Returns True if new, False if unchanged.
    """
    existing = {
        i.get("fingerprint")
        for i in store.inventory
    }
    return item_fingerprint not in existing


def make_fingerprint(raw_item: dict[str, Any]) -> str:
    url  = raw_item.get("url", raw_item.get("source_url", ""))
    date = str(raw_item.get("date", raw_item.get("detected_date", "")))
    return f"{url}::{date}"


# ─────────────────────────────────────────────────────────────────────────────
# Per-category item builders
# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-06-24 — coerce the agent's confidence onto a record. The
# score always arrives from the agent in the live pipeline; the None branch is a
# defensive guard for direct callers, flagged low so it is reviewed, not trusted.
def _resolve_confidence(confidence: int | None) -> int:
    if confidence is None:
        return 40   # last-resort: unscored → treat as low confidence (flag set)
    return max(0, min(100, int(confidence)))


def build_approval_record(raw: dict, cycle_id: str, source_name: str,
                          confidence: int | None = None) -> dict:
    text = raw.get("text", "")
    # Sanju changes 2026-06-24 — carry the agent's labelling confidence so the UI
    # can display a score on every item (the label itself is an AI interpretation).
    conf = _resolve_confidence(confidence)
    return {
        "item_id":          f"APR-{uuid.uuid4().hex[:8].upper()}",
        "data_category":    DataCategory.APPROVAL_RECORD,
        "competitor_name":  raw.get("competitor_name", raw.get("applicant", "Unknown")),
        "product_name":     raw.get("brand_name", raw.get("product_name")),
        "indication":       raw.get("indication"),
        "geography":        raw.get("geography", raw.get("authority", "Global")),
        "source_name":      source_name,
        "source_url":       raw.get("url"),
        "source_doc_ref":   raw.get("doc_ref"),
        "detected_date":    datetime.now(timezone.utc).isoformat(),
        "ingestion_cycle_id": cycle_id,
        "reliability":      ReliabilityLevel.VERIFIED,
        "ingestion_status": IngestionStatus.NEW_THIS_CYCLE,
        "raw_source_text":  text,
        "approval_type":    raw.get("approval_type", "New Approval"),
        "authority":        raw.get("authority", "FDA"),
        "approval_date":    raw.get("approval_date"),
        "application_num":  raw.get("application_num"),
        "layer4_routed":    raw.get("is_own_brand", False),
        "confidence_score": conf,
        "low_confidence_flag": conf < 50,
        "fingerprint":      make_fingerprint(raw),
    }


def build_competitor_claim(raw: dict, cycle_id: str, source_name: str) -> dict:
    claim_text, confidence, claim_type = extract_claim(raw)
    source_text = raw.get("text", raw.get("body", ""))
    return {
        "item_id":          f"CLM-{uuid.uuid4().hex[:8].upper()}",
        "data_category":    DataCategory.COMPETITOR_CLAIM,
        "competitor_name":  raw.get("competitor_name", "Unknown"),
        "product_name":     raw.get("product_name"),
        "indication":       raw.get("indication"),
        "geography":        raw.get("geography"),
        "source_name":      source_name,
        "source_url":       raw.get("url"),
        "detected_date":    datetime.now(timezone.utc).isoformat(),
        "ingestion_cycle_id": cycle_id,
        "reliability":      ReliabilityLevel.EXTRACTED,
        "ingestion_status": IngestionStatus.NEW_THIS_CYCLE,
        "raw_source_text":  source_text,
        "claim_text":       claim_text,
        "source_text":      source_text,
        "confidence_score": confidence,
        "low_confidence_flag": confidence < 50,
        "claim_type":       raw.get("claim_type", claim_type),
        "fingerprint":      make_fingerprint(raw),
    }


def build_trial_record(raw: dict, cycle_id: str, source_name: str,
                       confidence: int | None = None) -> dict:
    # Sanju changes 2026-06-24 — carry the agent's labelling confidence (see
    # build_approval_record) so trial records also surface a score on the UI.
    conf = _resolve_confidence(confidence)
    return {
        "item_id":          f"TRL-{uuid.uuid4().hex[:8].upper()}",
        "data_category":    DataCategory.TRIAL_RECORD,
        "competitor_name":  raw.get("competitor_name", raw.get("sponsor", "Unknown")),
        "product_name":     raw.get("product_name"),
        "indication":       raw.get("condition", raw.get("indication")),
        "geography":        raw.get("geography"),
        "source_name":      source_name,
        "source_url":       raw.get("url"),
        "detected_date":    datetime.now(timezone.utc).isoformat(),
        "ingestion_cycle_id": cycle_id,
        "reliability":      ReliabilityLevel.VERIFIED,
        "ingestion_status": IngestionStatus.NEW_THIS_CYCLE,
        "raw_source_text":  raw.get("text"),
        "trial_id":         raw.get("nct_id", raw.get("trial_id", f"NCT-UNKNOWN")),
        "trial_phase":      raw.get("phase"),
        "trial_status":     raw.get("overall_status", raw.get("status")),
        "change_type":      raw.get("change_type", "New Registration"),
        "primary_endpoint": raw.get("primary_endpoint"),
        "layer4_routed":    raw.get("is_own_brand", False),
        "confidence_score": conf,
        "low_confidence_flag": conf < 50,
        "fingerprint":      make_fingerprint(raw),
    }


def build_ad_activity_record(raw: dict, cycle_id: str, source_name: str) -> dict | None:
    """
    Build an Ad Activity Record. Returns None if channels cannot be mapped.
    Unmappable channel → item held for CTS Admin review (pending queue).
    """
    raw_channels = raw.get("channels", [])
    if isinstance(raw_channels, str):
        raw_channels = [raw_channels]

    mapped_channels = []
    for ch in raw_channels:
        mapped = map_channel(ch)
        if mapped is None:
            logger.warning(f"Unmappable channel '{ch}' — item held for CTS Admin review")
            return None   # caller adds to pending
        mapped_channels.append(mapped)

    if not mapped_channels:
        return None

    # Extracted reliability ⇒ must carry a confidence score + stored source text.
    # Confidence reflects how complete/clean the observed ad record is.
    creative_text = raw.get("creative_text", raw.get("text", "")) or ""
    confidence = 60
    if creative_text.strip():
        confidence += 20
    if raw.get("observation_count_prior_30d") is not None:
        confidence += 10
    if len(mapped_channels) >= 1:
        confidence += 10
    confidence = min(confidence, 100)
    observed_messaging = ai_agent.summarize_ad_messaging(creative_text)

    obs_current = raw.get("observation_count", raw.get("impressions", 0))
    obs_prior   = raw.get("observation_count_prior_30d", raw.get("impressions_prior_30d"))

    trend = TrendDirection.UNKNOWN
    pct_change = None
    if obs_prior is not None and obs_prior > 0:
        pct_change = round(((obs_current - obs_prior) / obs_prior) * 100, 1)
        if pct_change > 5:
            trend = TrendDirection.INCREASING
        elif pct_change < -5:
            trend = TrendDirection.DECREASING
        else:
            trend = TrendDirection.STABLE

    return {
        "item_id":           f"ADI-{uuid.uuid4().hex[:8].upper()}",
        "data_category":     DataCategory.AD_ACTIVITY_RECORD,
        "competitor_name":   raw.get("competitor_name", raw.get("advertiser", "Unknown")),
        "product_name":      raw.get("product_name"),
        "indication":        raw.get("indication"),
        "geography":         raw.get("geography"),
        "source_name":       source_name,
        "source_url":        raw.get("url"),
        "detected_date":     datetime.now(timezone.utc).isoformat(),
        "ingestion_cycle_id": cycle_id,
        "reliability":       ReliabilityLevel.EXTRACTED,
        "ingestion_status":  IngestionStatus.NEW_THIS_CYCLE,
        "raw_source_text":   raw.get("creative_text", raw.get("text")),
        "ad_creative_text":  creative_text,
        "channels":          [ch.value for ch in mapped_channels],
        "observation_count": obs_current,
        "observation_count_prior_30d": obs_prior,
        "trend_direction":   trend.value,
        "trend_pct_change":  pct_change,
        "confidence_score":  confidence,
        "low_confidence_flag": confidence < 50,
        "observed_messaging": observed_messaging,
        # NO spend/budget fields by design
        "fingerprint":       make_fingerprint(raw),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Ad Activity Summary generator
# ─────────────────────────────────────────────────────────────────────────────
def generate_ad_summaries(cycle_id: str) -> list[dict]:
    """
    After a cycle completes, aggregate Ad Activity Records per competitor.
    This summary (not raw records) is what the AI uses.
    """
    ad_items = [
        i for i in store.inventory
        if i.get("data_category") == DataCategory.AD_ACTIVITY_RECORD
        and i.get("ingestion_cycle_id") == cycle_id
    ]

    # Group by competitor
    by_competitor: dict[str, list[dict]] = {}
    for item in ad_items:
        comp = item["competitor_name"]
        by_competitor.setdefault(comp, []).append(item)

    summaries = []
    for comp, items in by_competitor.items():
        all_channels = list({ch for i in items for ch in i.get("channels", [])})
        total_current = sum(i.get("observation_count", 0) for i in items)
        total_prior   = sum(i.get("observation_count_prior_30d") or 0 for i in items)

        pct_change = None
        trend = TrendDirection.UNKNOWN
        if total_prior > 0:
            pct_change = round(((total_current - total_prior) / total_prior) * 100, 1)
            trend = (TrendDirection.INCREASING if pct_change > 5
                     else TrendDirection.DECREASING if pct_change < -5
                     else TrendDirection.STABLE)

        summary = {
            "summary_id":             f"ADS-{uuid.uuid4().hex[:8].upper()}",
            "competitor_name":        comp,
            "cycle_id":               cycle_id,
            "generated_at":           datetime.now(timezone.utc).isoformat(),
            "active_channels":        all_channels,
            "obs_count_current_30d":  total_current,
            "obs_count_prior_30d":    total_prior,
            "pct_change":             pct_change,
            "trend_direction":        trend.value,
        }
        summaries.append(summary)
        store.ad_summaries.append(summary)
        logger.info(f"Ad summary generated: competitor={comp} channels={all_channels}")

    return summaries


# ─────────────────────────────────────────────────────────────────────────────
# Narrative detector (runs after all claims are ingested)
# ─────────────────────────────────────────────────────────────────────────────
def detect_narratives(cycle_id: str):
    """
    Group Competitor Claims by competitor and check for repeating themes.
    Minimum 5 items required per AC §2 (COMPETITOR_NARRATIVE definition).
    """
    claims = [
        i for i in store.inventory
        if i.get("data_category") == DataCategory.COMPETITOR_CLAIM
    ]
    by_competitor: dict[str, list[dict]] = {}
    for c in claims:
        comp = c["competitor_name"]
        by_competitor.setdefault(comp, []).append(c)

    for comp, comp_claims in by_competitor.items():
        result = identify_narrative(comp_claims)
        if result is None:
            continue
        theme, confidence = result
        narrative = {
            "item_id":          f"NAR-{uuid.uuid4().hex[:8].upper()}",
            "data_category":    DataCategory.COMPETITOR_NARRATIVE,
            "competitor_name":  comp,
            "product_name":     None,
            "source_name":      "AI synthesis",
            "detected_date":    datetime.now(timezone.utc).isoformat(),
            "ingestion_cycle_id": cycle_id,
            "reliability":      ReliabilityLevel.EXTRACTED,
            "ingestion_status": IngestionStatus.NEW_THIS_CYCLE,
            "narrative_theme":  theme,
            "evidence_item_ids": [c["item_id"] for c in comp_claims[:max(5, len(comp_claims))]],
            # Sanju changes 2026-06-25 — how many content pieces the AI read to
            # name this theme (always ≥5 per the COMPETITOR_NARRATIVE definition).
            "evidence_count":   len(comp_claims),
            "confidence_score": confidence,
            "fingerprint":      f"narrative::{comp}::{cycle_id}",
        }
        store.inventory.append(narrative)
        logger.info(f"Narrative identified: competitor={comp} theme={theme[:60]}")


# ─────────────────────────────────────────────────────────────────────────────
# Raw item fetcher — LIVE ONLY.
# Delegates to the connector ingestion agent, which calls the real external
# sources registered in main.REGISTRY and adapts each payload. There is no mock
# data path: every item in the inventory comes from a live connector fetch.
# ─────────────────────────────────────────────────────────────────────────────
async def fetch_raw_items(
    sources: list[str] | None = None,
    connector_ids: list[str] | None = None,
) -> tuple[list[dict], list[ConnectorFailure]]:
    """Fetch raw items for this cycle from the live connectors."""
    return await connector_agent.fetch_raw_items(sources=sources, connector_ids=connector_ids)


# ─────────────────────────────────────────────────────────────────────────────
# Main ingestion orchestrator
# ─────────────────────────────────────────────────────────────────────────────
async def run_ingestion_cycle(
    triggered_by: str = "scheduler",
    sources: list[str] | None = None,
    connector_ids: list[str] | None = None,
) -> dict:
    """
    Full ingestion pipeline for US 2.2.

    sources       — optional list of source TYPES (regulatory/congress/social/adIntel)
    connector_ids — optional list of specific connector IDs (e.g. the connector
                    the user selected in the UI). Takes precedence over sources.

    Returns the completed cycle record.
    """
    cycle_id   = f"CYC-{uuid.uuid4().hex[:8].upper()}"
    started_at = datetime.now(timezone.utc)
    logger.info(
        f"Ingestion cycle started: {cycle_id} triggered_by={triggered_by} "
        f"sources={sources} connector_ids={connector_ids}"
    )

    # Mark all existing inventory items as "Unchanged" for this cycle
    for item in store.inventory:
        item["ingestion_status"] = IngestionStatus.UNCHANGED

    # Accumulators declared up-front so a fatal failure mid-run can still be
    # logged with whatever was processed before it. Sanju changes 2026-06-29.
    item_counts: dict[str, int] = {cat.value: 0 for cat in DataCategory}
    pending_count    = 0
    quarantine_count = 0
    new_items        = 0
    # Sanju changes 2026-06-25 — items whose PRIMARY category is not a claim are
    # also fed to the Competitor Signal Agent so a COMPETITOR_CLAIM can be mined
    # from any connector/website that actually asserts efficacy/safety/mechanism.
    signal_candidates: list[dict[str, Any]] = []
    connector_failures: list = []
    failure_records: list[dict] = []

    # Sanju changes 2026-06-29 — the whole pipeline runs under one guard so that
    # EVERY run (successful, partial, or failed) finalises into a logged cycle
    # record. A fatal exception is captured as status=FAILED with the reason.
    try:
        # ── Step 1: Fetch raw items from the selected connectors (live)
        raw_items, connector_failures = await fetch_raw_items(sources, connector_ids)
        logger.info(f"Fetched {len(raw_items)} raw items from sources")

        # ── Step 2: Process each raw item
        for raw in raw_items:
            # Sanju changes 2026-06-30 — attribute each item to the CONNECTOR it
            # came from (the label the adapter set on `source_name`, e.g.
            # "DailyMed API (NLM)"), not the broad source TYPE ("regulatory").
            # Without this, every regulatory connector (OpenFDA, DailyMed, Orange
            # Book) collapsed into one "regulatory" bucket, so per-connector views
            # showed DailyMed as having ingested nothing even though it had.
            source_name = raw.get("source_name") or raw.get("source_type", "unknown")
            text        = raw.get("text", "")

            # Step 2a: Adverse event screen (sentiment items only — social source)
            if raw.get("source_type") == "social":
                ae_hits = screen_for_ae(text)
                if ae_hits:
                    quarantine_record = {
                        "quarantine_id":  f"QRN-{uuid.uuid4().hex[:8].upper()}",
                        "original_text":  text,
                        "source_name":    source_name,
                        "competitor_name": raw.get("competitor_name", "Unknown"),
                        "detected_date":  datetime.now(timezone.utc).isoformat(),
                        "cycle_id":       cycle_id,
                        "ae_keywords":    ae_hits,
                        "routed_to":      "Medical/Regulatory Affairs",
                        "reviewed":       False,
                    }
                    store.quarantine_log.append(quarantine_record)
                    quarantine_count += 1
                    logger.warning(f"Item quarantined (AE language): {ae_hits} | text[:80]={text[:80]}")
                    continue  # do not process further

            # Step 2b: Classify into Data Category (AI agent; offloaded so the
            # network call does not block the event loop). The system MUST NOT
            # process an item it cannot label — unlabelled items go to Pending.
            # Sanju changes 2026-06-24 — capture the agent's confidence in the label
            # so every built record carries a score (the label is an AI interpretation).
            category, label_confidence = await asyncio.to_thread(classify_item_with_confidence, raw)
            if category is None:
                pending_record = {
                    "pending_id":     f"PND-{uuid.uuid4().hex[:8].upper()}",
                    "raw_text":       text,
                    "source_name":    source_name,
                    "source_url":     raw.get("url"),
                    "competitor_name": raw.get("competitor_name"),
                    "detected_date":  datetime.now(timezone.utc).isoformat(),
                    "cycle_id":       cycle_id,
                    "reason":         "Classifier could not determine Data Category",
                }
                store.pending_queue.append(pending_record)
                pending_count += 1
                logger.warning(f"Item added to Pending queue: {text[:60]}")
                continue

            # Step 2c: Deduplication
            fingerprint = make_fingerprint(raw)
            if not is_new_item(fingerprint):
                logger.debug(f"Item unchanged, skipping: {fingerprint}")
                continue

            # Step 2d: Build typed inventory item
            item: dict | None = None

            if category == DataCategory.APPROVAL_RECORD:
                item = build_approval_record(raw, cycle_id, source_name, label_confidence)

            elif category == DataCategory.COMPETITOR_CLAIM:
                item = await asyncio.to_thread(build_competitor_claim, raw, cycle_id, source_name)
                # Allow test override of confidence
                if "_force_confidence" in raw:
                    item["confidence_score"] = raw["_force_confidence"]
                    item["low_confidence_flag"] = raw["_force_confidence"] < 50

            elif category == DataCategory.TRIAL_RECORD:
                item = build_trial_record(raw, cycle_id, source_name, label_confidence)

            elif category == DataCategory.AD_ACTIVITY_RECORD:
                item = build_ad_activity_record(raw, cycle_id, source_name)
                if item is None:
                    # Channel unmappable — send to Pending
                    pending_record = {
                        "pending_id":     f"PND-{uuid.uuid4().hex[:8].upper()}",
                        "raw_text":       text,
                        "source_name":    source_name,
                        "source_url":     raw.get("url"),
                        "competitor_name": raw.get("competitor_name"),
                        "detected_date":  datetime.now(timezone.utc).isoformat(),
                        "cycle_id":       cycle_id,
                        "reason":         f"Channel '{raw.get('channels')}' could not be mapped to a controlled value",
                    }
                    store.pending_queue.append(pending_record)
                    pending_count += 1
                    continue

            if item:
                store.inventory.append(item)
                item_counts[category.value] = item_counts.get(category.value, 0) + 1
                new_items += 1
                # Mine a claim from non-claim items too (claims are already built by
                # build_competitor_claim, so skip them here to avoid duplicates).
                if category != DataCategory.COMPETITOR_CLAIM:
                    signal_candidates.append({"raw": raw, "source_name": source_name})

        # ── Step 2e: Competitor Signal Agent — extract a COMPETITOR_CLAIM from every
        # non-claim connector/website item that actually asserts efficacy/safety/
        # mechanism. Offloaded to a thread (LLM calls) so the event loop is free.
        # Sanju changes 2026-06-25.
        if signal_candidates:
            mined_claims = await asyncio.to_thread(
                competitor_signal_agent.extract_claim_signals, signal_candidates, cycle_id
            )
            for claim_item in mined_claims:
                if is_new_item(claim_item["fingerprint"]):
                    store.inventory.append(claim_item)
                    item_counts[DataCategory.COMPETITOR_CLAIM.value] = (
                        item_counts.get(DataCategory.COMPETITOR_CLAIM.value, 0) + 1
                    )
                    new_items += 1

        # ── Step 3: Detect Competitor Narratives from accumulated claims
        detect_narratives(cycle_id)
        narrative_count = len([i for i in store.inventory if i.get("data_category") == DataCategory.COMPETITOR_NARRATIVE and i.get("ingestion_cycle_id") == cycle_id])
        item_counts[DataCategory.COMPETITOR_NARRATIVE.value] = item_counts.get(DataCategory.COMPETITOR_NARRATIVE.value, 0) + narrative_count

        # ── Step 4: Generate pre-aggregated Ad Activity Summaries
        generate_ad_summaries(cycle_id)

        # ── Step 5: Store connector failures (reason + timestamp per connector)
        for f in connector_failures:
            rec = {
                "connector_name": f.connector_name,
                "error_type":     f.error_type,
                "error_detail":   f.error_detail,
                "timestamp":      f.timestamp.isoformat(),
                "cycle_id":       cycle_id,
            }
            store.connector_failures.append(rec)
            failure_records.append(rec)
            # Mark affected items
            for item in store.inventory:
                if item.get("source_name") == f.connector_name and item.get("ingestion_cycle_id") == cycle_id:
                    item["ingestion_status"] = IngestionStatus.SOURCE_UNAVAILABLE

        # ── Step 6: Finalise cycle log (completed / partial)
        completed_at = datetime.now(timezone.utc)
        status = (
            CycleStatus.PARTIAL   if connector_failures
            else CycleStatus.COMPLETED
        )
        cycle_record = {
            "cycle_id":           cycle_id,
            "started_at":         started_at.isoformat(),
            "completed_at":       completed_at.isoformat(),
            "status":             status.value,
            "triggered_by":       triggered_by,
            "item_counts":        item_counts,
            "pending_count":      pending_count,
            "quarantined_count":  quarantine_count,
            "connector_failures": failure_records,
            "total_items":        new_items,
        }

    except Exception as exc:
        # Sanju changes 2026-06-29 — a fatal error still produces a logged run so
        # that "all ingestion runs, successful and failed, are logged" holds.
        logger.error(f"Ingestion cycle {cycle_id} FAILED: {exc}", exc_info=True)
        completed_at = datetime.now(timezone.utc)
        cycle_record = {
            "cycle_id":           cycle_id,
            "started_at":         started_at.isoformat(),
            "completed_at":       completed_at.isoformat(),
            "status":             CycleStatus.FAILED.value,
            "triggered_by":       triggered_by,
            "item_counts":        item_counts,
            "pending_count":      pending_count,
            "quarantined_count":  quarantine_count,
            "connector_failures": failure_records,
            "total_items":        new_items,
            "failure_reason":     str(exc),
        }

    # ── Persist + store the run record (completed, partial, OR failed) and
    # append it to the durable, downloadable backend log. Sanju changes 2026-06-29.
    store.cycles.append(cycle_record)
    ingestion_log.write_cycle_log(cycle_record)

    duration = (completed_at - started_at).total_seconds()
    logger.info(
        f"Ingestion cycle finished: {cycle_id} | status={cycle_record['status']} "
        f"new={new_items} pending={pending_count} quarantined={quarantine_count} "
        f"failures={len(failure_records)} duration={duration:.1f}s"
    )

    # Sanju changes 2026-07-08 — removed the old US 2.3 (AI Gap Analysis)
    # auto-trigger that used to run here. US 2.3 has been rebuilt as a simpler,
    # on-demand "Comparative Claims Analysis" feature (see services/comparison_agent.py
    # and routers/comparison_routes.py). It is no longer coupled to the ingestion cycle.

    return cycle_record
