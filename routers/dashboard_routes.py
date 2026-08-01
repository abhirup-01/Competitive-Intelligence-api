# Sanju changes 2026-07-08 — US 2.4 Competitive Intelligence Dashboard routes.
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from models.dashboard_schemas import (
    RunRequest, DismissRequest, DeferRequest, RequestAnalysisRequest, ConvertRequest, RefreshRequest,
)
from services import dashboard

dashboard_router = APIRouter(prefix="/api/dashboard", tags=["US 2.4 — Competitive Intelligence Dashboard"])

_REFRESH_ROLES = {"Brand Manager", "Campaign Strategist"}


@dashboard_router.post("/run")
async def run(body: RunRequest):
    return await asyncio.to_thread(
        dashboard.run_dashboard_analysis,
        body.competitor_content, body.competitor_name, body.indication, body.triggered_by,
    )


@dashboard_router.get("")
async def view(
    user: Optional[str] = None,
    gap_type: Optional[str] = None,
    risk_rating: Optional[str] = None,
    indication: Optional[str] = None,
    competitor: Optional[str] = None,
    audience_segment: Optional[str] = None,
):
    filters = {"gap_type": gap_type, "risk_rating": risk_rating, "indication": indication,
               "competitor": competitor, "audience_segment": audience_segment}
    return dashboard.build_dashboard(user, filters)


@dashboard_router.get("/whitespace")
async def whitespace():
    run = dashboard._latest_run()
    return {"whitespace": run["whitespace"] if run else []}


@dashboard_router.get("/parity")
async def parity():
    run = dashboard._latest_run()
    return {"parity": run["parity"] if run else []}


@dashboard_router.get("/gaps/{gap_id}")
async def get_gap(gap_id: str):
    g = dashboard.get_gap(gap_id)
    if not g:
        raise HTTPException(404, f"Gap '{gap_id}' not found.")
    return {k: v for k, v in g.items() if k != "signature"}


@dashboard_router.post("/gaps/{gap_id}/convert")
async def convert(gap_id: str, body: ConvertRequest):
    payload = dashboard.convert_to_opportunity(gap_id, body.user)
    if not payload:
        raise HTTPException(404, f"Gap '{gap_id}' not found.")
    return {"message": "Converted to Content Opportunity", "gap_id": gap_id, "payload": payload}


@dashboard_router.post("/gaps/{gap_id}/dismiss")
async def dismiss(gap_id: str, body: DismissRequest):
    rec = dashboard.dismiss_gap(gap_id, body.reason, body.user)
    if not rec:
        raise HTTPException(404, f"Gap '{gap_id}' not found.")
    return {"message": "Gap dismissed (retained 90 days; re-surfaces on material change).", **rec}


@dashboard_router.post("/gaps/{gap_id}/defer")
async def defer(gap_id: str, body: DeferRequest):
    rec = dashboard.defer_gap(gap_id, body.user)
    if not rec:
        raise HTTPException(404, f"Gap '{gap_id}' not found.")
    return {"message": "Deferred to Watch List", **rec}


@dashboard_router.post("/gaps/{gap_id}/request-analysis")
async def request_analysis(gap_id: str, body: RequestAnalysisRequest):
    rec = dashboard.request_analysis(gap_id, body.user, body.note)
    if not rec:
        raise HTTPException(404, f"Gap '{gap_id}' not found.")
    return {"message": "Flagged for CTS review", **rec}


@dashboard_router.post("/refresh")
async def refresh(body: RefreshRequest):
    if body.role not in _REFRESH_ROLES:
        raise HTTPException(403, "Only Brand Manager or Campaign Strategist can trigger a refresh.")
    from services.ingestion import run_ingestion_cycle
    cycle = await run_ingestion_cycle(triggered_by=body.triggered_by)
    run = await asyncio.to_thread(dashboard.run_dashboard_analysis, None, None, None, body.role)
    return {"message": "Refresh complete", "cycle_id": cycle.get("cycle_id"), "version_number": run["version_number"]}


@dashboard_router.get("/report")
async def report():
    return dashboard.gap_report()


@dashboard_router.get("/watch-list")
async def get_watch_list():
    return {"total": len(dashboard.watch_list), "items": dashboard.watch_list}


@dashboard_router.get("/audit")
async def audit():
    return {"total": len(dashboard.audit_log), "entries": sorted(dashboard.audit_log, key=lambda a: a["timestamp"], reverse=True)}
