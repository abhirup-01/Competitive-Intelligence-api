# Sanju changes 2026-07-08 — US 2.5 Competitive Alert routes.
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from models.alert_schemas import DetectRequest, AcknowledgeRequest, ConvertUrgentRequest, EscalateRequest
from services import alerts

alert_router = APIRouter(prefix="/api/alerts", tags=["US 2.5 — Competitive Alerts"])


@alert_router.post("/detect")
async def detect(body: DetectRequest):
    return await asyncio.to_thread(alerts.detect_events, body.triggered_by)


@alert_router.get("")
async def list_alerts():
    items = alerts.list_alerts()
    return {"total": len(items), "alerts": items}


@alert_router.get("/{alert_id}")
async def get_alert(alert_id: str):
    a = alerts.get_alert(alert_id)
    if not a:
        raise HTTPException(404, f"Alert '{alert_id}' not found.")
    return a


@alert_router.post("/{alert_id}/acknowledge")
async def acknowledge(alert_id: str, body: AcknowledgeRequest):
    rec = alerts.acknowledge(alert_id, body.user)
    if not rec:
        raise HTTPException(404, f"Alert '{alert_id}' not found.")
    return rec


@alert_router.post("/{alert_id}/convert-urgent")
async def convert_urgent(alert_id: str, body: ConvertUrgentRequest):
    rec = alerts.convert_urgent(alert_id, body.user)
    if not rec:
        raise HTTPException(404, f"Alert '{alert_id}' not found.")
    return rec


@alert_router.post("/{alert_id}/escalate")
async def escalate(alert_id: str, body: EscalateRequest):
    rec = alerts.escalate(alert_id, body.user)
    if not rec:
        raise HTTPException(404, f"Alert '{alert_id}' not found.")
    return rec


@alert_router.get("/meta/notifications")
async def notifications():
    return {"total": len(alerts.notifications), "notifications": alerts.notifications}


@alert_router.get("/meta/audit")
async def audit():
    return {"total": len(alerts.audit_log),
            "entries": sorted(alerts.audit_log, key=lambda a: a["timestamp"], reverse=True)}
