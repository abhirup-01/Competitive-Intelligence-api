# Sanju changes 2026-06-22 — added as part of US 2.2 (us22_backend) integration.
# US 2.1 + US 2.2 run as one backend on one port (8000).
"""
US 2.2 — API Routers
====================
All routes for the Competitor Claims Inventory system.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, BackgroundTasks
from fastapi.responses import Response

from models.schemas import (
    DataCategory, ReliabilityLevel, IngestionStatus,
    TriggerIngestionRequest, InventoryResponse,
    CompetitorQuestionRequest, CompetitorAnswerResponse,
)
from services.ingestion import run_ingestion_cycle
from services import ai_agent, ingestion_log
from core import store

# ─────────────────────────────────────────────────────────────────────────────
# Ingestion router
# ─────────────────────────────────────────────────────────────────────────────
ingestion_router = APIRouter(prefix="/api/ingestion", tags=["Ingestion"])


@ingestion_router.post("/trigger")
async def trigger_ingestion(body: TriggerIngestionRequest, background_tasks: BackgroundTasks):
    """
    Trigger an ingestion cycle manually.
    Runs in background so the API returns immediately with the cycle_id.
    Daily scheduler calls this automatically.
    """
    # Start cycle synchronously to get cycle_id, then hand off
    cycle = await run_ingestion_cycle(
        triggered_by=body.triggered_by,
        sources=body.sources,
        connector_ids=body.connector_ids,
    )
    return {
        "message":  "Ingestion cycle completed",
        "cycle_id": cycle["cycle_id"],
        "status":   cycle["status"],
        "total_items_ingested": cycle["total_items"],
        "pending_count":        cycle["pending_count"],
        "quarantined_count":    cycle["quarantined_count"],
        "connector_failures":   len(cycle["connector_failures"]),
        "item_counts":          cycle["item_counts"],
    }


@ingestion_router.post("/reset")
async def reset_store():
    """
    Clear ALL ingested data from the in-memory store. After this the inventory
    is empty until the next ingestion cycle runs — use it to confirm the data
    is dynamic (reset → trigger → live data reappears), not a fixture.
    """
    cleared = store.reset()
    return {"message": "Store cleared", "cleared": cleared}


@ingestion_router.get("/cycles")
async def list_cycles(
    limit: int = Query(20, ge=1, le=100),
    status: Optional[str] = None,
):
    """List all ingestion cycle records, most recent first."""
    cycles = sorted(store.cycles, key=lambda c: c["started_at"], reverse=True)
    if status:
        cycles = [c for c in cycles if c["status"] == status]
    return {"total": len(cycles), "cycles": cycles[:limit]}


@ingestion_router.get("/cycles/{cycle_id}")
async def get_cycle(cycle_id: str):
    """Get a single ingestion cycle with full summary."""
    cycle = store.get_cycle(cycle_id)
    if not cycle:
        raise HTTPException(404, f"Cycle '{cycle_id}' not found.")

    items       = store.get_items_by_cycle(cycle_id)
    pending     = [p for p in store.pending_queue if p["cycle_id"] == cycle_id]
    quarantined = [q for q in store.quarantine_log if q["cycle_id"] == cycle_id]
    ad_sums     = [s for s in store.ad_summaries if s["cycle_id"] == cycle_id]

    return {
        "cycle":            cycle,
        "items_sample":     items[:20],
        "ad_summaries":     ad_sums,
        "pending_items":    pending,
        "quarantine_records": quarantined,
    }


@ingestion_router.get("/cycles/latest/summary")
async def latest_cycle_summary():
    """Get the most recent ingestion cycle summary."""
    cycle = store.get_latest_cycle()
    if not cycle:
        raise HTTPException(404, "No ingestion cycles have run yet.")
    cycle_id    = cycle["cycle_id"]
    ad_sums     = [s for s in store.ad_summaries if s["cycle_id"] == cycle_id]
    pending     = [p for p in store.pending_queue if p["cycle_id"] == cycle_id]
    quarantined = [q for q in store.quarantine_log if q["cycle_id"] == cycle_id]
    return {
        "cycle":              cycle,
        "ad_summaries":       ad_sums,
        "pending_count":      len(pending),
        "quarantine_count":   len(quarantined),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Ingestion run log — Sanju changes 2026-06-29.
# Every run (successful, partial, or failed) is logged with: cycle ID, item
# counts per Data Category, totals, and each connector failure's reason +
# timestamp. These endpoints expose that log for viewing and for download.
# ─────────────────────────────────────────────────────────────────────────────
@ingestion_router.get("/logs")
async def list_run_logs(limit: int = Query(50, ge=1, le=500)):
    """
    Structured ingestion run log (most recent first) for the UI to render.
    Each entry is the full cycle record incl. item_counts and connector_failures.
    """
    cycles = sorted(store.cycles, key=lambda c: c.get("started_at", ""), reverse=True)
    return {"total": len(store.cycles), "logs": cycles[:limit]}


@ingestion_router.get("/logs/download")
async def download_run_logs(format: str = Query("pdf", pattern="^(pdf|txt|json)$")):
    """
    Download the full ingestion run log as an attachment.
      • format=pdf  → formatted PDF document (default)
      • format=txt  → human-readable text report
      • format=json → raw cycle records
    Covers successful AND failed runs, with clean per-connector failure reasons.
    """
    cycles = list(store.cycles)
    stamp  = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    if format == "json":
        import json
        body = json.dumps(
            {"generated_at": datetime.now(timezone.utc).isoformat(),
             "total_runs": len(cycles), "runs": cycles},
            indent=2, default=str,
        )
        media, ext = "application/json", "json"
    elif format == "txt":
        body = ingestion_log.build_log_text(cycles)
        media, ext = "text/plain", "log"
    else:
        body = ingestion_log.build_log_pdf(cycles)   # bytes
        media, ext = "application/pdf", "pdf"

    filename = f"ingestion_run_log_{stamp}.{ext}"
    return Response(
        content=body,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@ingestion_router.get("/cycles/{cycle_id}/log/download")
async def download_single_run_log(cycle_id: str):
    """Download the run log for a single cycle as a PDF attachment."""
    cycle = store.get_cycle(cycle_id)
    if not cycle:
        raise HTTPException(404, f"Cycle '{cycle_id}' not found.")
    body = ingestion_log.build_log_pdf([cycle])
    return Response(
        content=body,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="ingestion_run_{cycle_id}.pdf"'},
    )


# ─────────────────────────────────────────────────────────────────────────────
# Inventory router
# ─────────────────────────────────────────────────────────────────────────────
inventory_router = APIRouter(prefix="/api/inventory", tags=["Inventory"])


@inventory_router.get("")
async def query_inventory(
    competitor_name:  Optional[str] = None,
    data_category:    Optional[DataCategory] = None,
    product_name:     Optional[str] = None,
    indication:       Optional[str] = None,
    geography:        Optional[str] = None,
    reliability:      Optional[ReliabilityLevel] = None,
    new_this_cycle:   Optional[bool] = None,
    cycle_id:         Optional[str] = None,
    low_confidence:   Optional[bool] = None,
    page:             int = Query(1, ge=1),
    page_size:        int = Query(50, ge=1, le=200),
) -> InventoryResponse:
    """
    Query the Competitor Claims Inventory with filters.
    Supports all five Data Categories.
    """
    items = list(store.inventory)

    if competitor_name:
        items = [i for i in items if competitor_name.lower() in i.get("competitor_name", "").lower()]
    if data_category:
        items = [i for i in items if i.get("data_category") == data_category]
    if product_name:
        items = [i for i in items if product_name.lower() in (i.get("product_name") or "").lower()]
    if indication:
        items = [i for i in items if indication.lower() in (i.get("indication") or "").lower()]
    if geography:
        items = [i for i in items if geography.lower() in (i.get("geography") or "").lower()]
    if reliability:
        items = [i for i in items if i.get("reliability") == reliability]
    if new_this_cycle is not None:
        target_status = IngestionStatus.NEW_THIS_CYCLE if new_this_cycle else None
        if new_this_cycle:
            items = [i for i in items if i.get("ingestion_status") == IngestionStatus.NEW_THIS_CYCLE]
        else:
            items = [i for i in items if i.get("ingestion_status") != IngestionStatus.NEW_THIS_CYCLE]
    if cycle_id:
        items = [i for i in items if i.get("ingestion_cycle_id") == cycle_id]
    if low_confidence is not None:
        items = [i for i in items if i.get("low_confidence_flag") == low_confidence]

    # Sort: new this cycle first, then by detected_date desc
    items.sort(key=lambda x: (
        x.get("ingestion_status") != IngestionStatus.NEW_THIS_CYCLE,
        x.get("detected_date", ""),
    ), reverse=False)
    items.sort(key=lambda x: x.get("detected_date", ""), reverse=True)

    total     = len(items)
    start     = (page - 1) * page_size
    paginated = items[start: start + page_size]

    return InventoryResponse(total=total, page=page, page_size=page_size, items=paginated)


@inventory_router.get("/stats")
async def inventory_stats():
    """Aggregate counts by Data Category, reliability, and status."""
    items = store.inventory
    by_category   = {}
    by_reliability = {}
    by_status      = {}
    by_competitor  = {}

    for item in items:
        cat  = item.get("data_category", "Unknown")
        rel  = item.get("reliability", "Unknown")
        stat = item.get("ingestion_status", "Unknown")
        comp = item.get("competitor_name", "Unknown")

        by_category[cat]    = by_category.get(cat, 0) + 1
        by_reliability[rel] = by_reliability.get(rel, 0) + 1
        by_status[stat]     = by_status.get(stat, 0) + 1
        by_competitor[comp] = by_competitor.get(comp, 0) + 1

    return {
        "total_items":      len(items),
        "by_category":      by_category,
        "by_reliability":   by_reliability,
        "by_status":        by_status,
        "by_competitor":    by_competitor,
        "pending_count":    len(store.pending_queue),
        "quarantine_count": len(store.quarantine_log),
    }


@inventory_router.get("/{item_id}")
async def get_inventory_item(item_id: str):
    """Get a single inventory item by ID."""
    item = next((i for i in store.inventory if i.get("item_id") == item_id), None)
    if not item:
        raise HTTPException(404, f"Item '{item_id}' not found.")
    return item


# ─────────────────────────────────────────────────────────────────────────────
# Pending queue router
# ─────────────────────────────────────────────────────────────────────────────
pending_router = APIRouter(prefix="/api/pending", tags=["Pending Queue"])


@pending_router.get("")
async def list_pending(cycle_id: Optional[str] = None):
    """List items in the Pending queue awaiting CTS Admin review."""
    items = store.pending_queue
    if cycle_id:
        items = [p for p in items if p["cycle_id"] == cycle_id]
    return {"total": len(items), "items": items}


@pending_router.post("/{pending_id}/resolve")
async def resolve_pending(
    pending_id: str,
    data_category: DataCategory,
    resolved_by: str = "CTS Admin",
):
    """
    CTS Admin resolves a pending item by assigning a Data Category.
    The item is then moved to the main inventory.
    """
    item = next((p for p in store.pending_queue if p["pending_id"] == pending_id), None)
    if not item:
        raise HTTPException(404, f"Pending item '{pending_id}' not found.")

    # Move to inventory with assigned category
    inventory_item = {
        **item,
        "item_id":       f"MAN-{pending_id}",
        "data_category": data_category,
        "reliability":   ReliabilityLevel.EXTRACTED,
        "ingestion_status": IngestionStatus.NEW_THIS_CYCLE,
        "resolved_by":   resolved_by,
        "resolved_at":   datetime.now(timezone.utc).isoformat(),
    }
    store.inventory.append(inventory_item)
    store.pending_queue.remove(item)
    return {"message": "Resolved and moved to inventory", "item_id": inventory_item["item_id"]}


# ─────────────────────────────────────────────────────────────────────────────
# Quarantine router
# ─────────────────────────────────────────────────────────────────────────────
quarantine_router = APIRouter(prefix="/api/quarantine", tags=["Quarantine"])


@quarantine_router.get("")
async def list_quarantine(cycle_id: Optional[str] = None, reviewed: Optional[bool] = None):
    """List quarantined items (adverse event language detected)."""
    items = store.quarantine_log
    if cycle_id:
        items = [q for q in items if q["cycle_id"] == cycle_id]
    if reviewed is not None:
        items = [q for q in items if q["reviewed"] == reviewed]
    return {"total": len(items), "items": items}


@quarantine_router.post("/{quarantine_id}/review")
async def mark_reviewed(quarantine_id: str, reviewed_by: str = "Medical Affairs"):
    """Mark a quarantine record as reviewed by Medical/Regulatory Affairs."""
    item = next((q for q in store.quarantine_log if q["quarantine_id"] == quarantine_id), None)
    if not item:
        raise HTTPException(404, f"Quarantine record '{quarantine_id}' not found.")
    item["reviewed"]    = True
    item["reviewed_by"] = reviewed_by
    item["reviewed_at"] = datetime.now(timezone.utc).isoformat()
    return {"message": "Marked as reviewed", "quarantine_id": quarantine_id}


# ─────────────────────────────────────────────────────────────────────────────
# Ad Summaries router
# ─────────────────────────────────────────────────────────────────────────────
ad_router = APIRouter(prefix="/api/ad-summaries", tags=["Ad Activity Summaries"])


@ad_router.get("")
async def list_ad_summaries(
    competitor_name: Optional[str] = None,
    cycle_id:        Optional[str] = None,
):
    """
    List pre-aggregated Ad Activity Summaries.
    These summaries (NOT raw ad records) are passed to the AI.
    No spend or budget data is included.
    """
    items = store.ad_summaries
    if competitor_name:
        items = [s for s in items if competitor_name.lower() in s["competitor_name"].lower()]
    if cycle_id:
        items = [s for s in items if s["cycle_id"] == cycle_id]
    return {"total": len(items), "summaries": items}


# ─────────────────────────────────────────────────────────────────────────────
# Insights router — the AI agent answers questions about a tracked competitor
# using ONLY the classified inventory. Enforces the ad-spend guardrail:
# the AI may describe channels / messaging / duration / frequency trends, but
# must never state or imply ad spend or budget.
# ─────────────────────────────────────────────────────────────────────────────
insights_router = APIRouter(prefix="/api/competitor", tags=["AI Insights"])


@insights_router.post("/ask", response_model=CompetitorAnswerResponse)
async def ask_about_competitor(body: CompetitorQuestionRequest):
    """
    Ask the agent about a competitor. Grounded only on classified inventory.
    Spend/budget questions are refused with the standard message; any answer
    that would leak a spend figure is replaced with that refusal.
    """
    name = body.competitor_name.strip()
    name_l = name.lower()

    def _match(rec):
        return name_l in (rec.get("competitor_name") or "").lower()

    inv = [i for i in store.inventory if _match(i)]
    facts = {
        "approvals":  [i for i in inv if i.get("data_category") == DataCategory.APPROVAL_RECORD],
        "claims":     [i for i in inv if i.get("data_category") == DataCategory.COMPETITOR_CLAIM],
        "trials":     [i for i in inv if i.get("data_category") == DataCategory.TRIAL_RECORD],
        "narratives": [i for i in inv if i.get("data_category") == DataCategory.COMPETITOR_NARRATIVE],
        "ad_summaries": [s for s in store.ad_summaries if name_l in s["competitor_name"].lower()],
    }
    grounded = {k: len(v) for k, v in facts.items()}

    result = await asyncio.to_thread(
        ai_agent.answer_competitor_question, name, body.question, facts
    )
    return CompetitorAnswerResponse(
        competitor_name=name,
        question=body.question,
        answer=result["answer"],
        refused=result["refused"],
        grounded_on=grounded,
        generated_by=result["generated_by"],
    )
