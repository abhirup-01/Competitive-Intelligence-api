# Sanju changes 2026-07-08 — US 2.5 Competitive Alert engine + store.
from __future__ import annotations

import os
import uuid
import logging
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from core import store
from services import alert_agent, dashboard
from models.alert_schemas import AlertEventType

logger = logging.getLogger("cts.alert")

alerts: list[dict[str, Any]] = []
processed_ids: set[str] = set()
audit_log: list[dict[str, Any]] = []
notifications: list[dict[str, Any]] = []

_NOTIFY_ROLES = ["Brand Manager", "Campaign Strategist"]
_NOTIFY_SLA_HOURS = 4
_OWN_INDICATION = os.getenv("OWN_INDICATION", "").strip().lower()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso() -> str:
    return _now().isoformat()


def _next_version() -> int:
    return (max((a.get("version_number", 0) for a in alerts), default=0)) + 1


def _is_approval(item: dict) -> bool:
    return str(item.get("data_category", "")).upper().endswith("APPROVAL_RECORD")


def _classify(text: str) -> Optional[str]:
    t = (text or "").lower()
    if any(k in t for k in ["withdraw", "recall"]):
        return AlertEventType.WITHDRAWAL.value
    if any(k in t for k in ["new indication", "added indication", "additional indication", "expanded indication"]):
        return AlertEventType.NEW_INDICATION.value
    if any(k in t for k in ["label change", "label update", "updated label", "contraindication", "safety update", "efficacy update", "boxed warning"]):
        return AlertEventType.LABEL_CHANGE.value
    if any(k in t for k in ["approval", "approved", "authoris", "authoriz"]):
        return AlertEventType.NEW_APPROVAL.value
    return None


def _text(item: dict) -> str:
    # Include approval_type so a record explicitly tagged "New Indication" /
    # "Label Change" is classified correctly even when the free text is sparse.
    return " ".join(str(item.get(k, "")) for k in
                    ("title", "approval_type", "claim_text", "raw_source_text", "text") if item.get(k))


def _markets(item: dict) -> list[str]:
    g = item.get("geography") or item.get("markets") or item.get("market")
    if isinstance(g, list):
        return [str(x) for x in g]
    return [str(g)] if g else []


def _notify(alert: dict) -> None:
    due_by = (_now() + timedelta(hours=_NOTIFY_SLA_HOURS)).isoformat()
    for role in _NOTIFY_ROLES:
        for channel in ("in-platform", "email"):
            rec = {"notification_id": f"NTF-{uuid.uuid4().hex[:8].upper()}", "alert_id": alert["alert_id"],
                   "recipient_role": role, "channel": channel, "created_at": _iso(),
                   "due_by": due_by, "sla_hours": _NOTIFY_SLA_HOURS}
            notifications.append(rec)
            alert["notifications"].append(rec)
    logger.info(f"Alert {alert['alert_id']} notifications queued (BM + Campaign Strategist, in-platform + email, <=4h).")


def audit(user: str, action: str, alert_id: str, detail: Optional[str] = None) -> None:
    audit_log.append({"audit_id": f"AUD-{uuid.uuid4().hex[:8].upper()}", "user": user, "action": action,
                      "item_ref": alert_id, "detail": detail, "timestamp": _iso()})


def detect_events(triggered_by: str = "scheduler") -> dict:
    created = []
    for item in store.inventory:
        if not _is_approval(item):
            continue
        item_id = item.get("item_id")
        if item_id in processed_ids:
            continue
        text = _text(item)
        # Every APPROVAL_RECORD is itself a new-entrant / regulatory event, so it
        # must surface as an alert. Use the text to refine the event type, but if
        # the wording is sparse fall back to NEW_APPROVAL rather than dropping the
        # item — otherwise real approval records never generate alerts.
        event_type = _classify(text) or AlertEventType.NEW_APPROVAL.value
        indication = item.get("indication")
        if _OWN_INDICATION and indication and _OWN_INDICATION not in str(indication).lower():
            continue
        processed_ids.add(item_id)
        event = {
            "event_type": event_type,
            "competitor_name": item.get("competitor_name", "Unknown competitor"),
            "product_name": item.get("product_name") or item.get("title") or "Unknown product",
            "authority": item.get("source_name") or item.get("authority"),
            "published_date": item.get("detected_date"),
            "indication": indication,
            "markets": _markets(item),
            "text": text,
        }
        created.append(_create_alert(event, triggered_by))
    logger.info(f"Alert detection ({triggered_by}): {len(created)} new alert(s).")
    return {"detected": len(created), "alerts": created}


def _create_alert(event: dict, triggered_by: str) -> dict:
    ai = alert_agent.analyze(event)
    alert = {
        "alert_id": f"ALR-{uuid.uuid4().hex[:8].upper()}",
        "version_number": _next_version(),
        "event_type": event["event_type"],
        "what_happened": ai["what_happened"],
        "competitor_name": event["competitor_name"],
        "product_name": event["product_name"],
        "authority": event.get("authority"),
        "published_date": event.get("published_date"),
        "indication": event.get("indication"),
        "markets": event.get("markets", []),
        "ai_assessment": ai["ai_assessment"],
        "ai_assessment_label": "AI assessment, not confirmed",
        "predicted_gap_types": ai["predicted_gap_types"],
        "predicted_gap_label": "Predicted, pending gap analysis re-run",
        "suggested_actions": ai["suggested_actions"],
        "gap_rerun_status": "pending",
        "gap_rerun_version": None,
        "detected_date": _iso(),
        "status": "new",
        "notifications": [],
        "generated_by": ai.get("generated_by", "rule-based"),
    }
    alerts.append(alert)
    _notify(alert)
    _trigger_gap_rerun(alert)
    return alert


def _trigger_gap_rerun(alert: dict) -> None:
    try:
        run = dashboard.run_dashboard_analysis(
            competitor_name=alert["competitor_name"], indication=alert.get("indication"),
            triggered_by=f"alert:{alert['alert_id']}",
        )
        alert["gap_rerun_status"] = "complete"
        alert["gap_rerun_version"] = run["version_number"]
    except Exception as exc:
        logger.error(f"Gap re-run for alert {alert['alert_id']} failed: {exc}")
        alert["gap_rerun_status"] = "failed"


def get_alert(alert_id: str) -> Optional[dict]:
    return next((a for a in alerts if a["alert_id"] == alert_id), None)


def list_alerts() -> list[dict]:
    return sorted(alerts, key=lambda a: a["detected_date"], reverse=True)


def acknowledge(alert_id: str, user: str) -> Optional[dict]:
    a = get_alert(alert_id)
    if not a:
        return None
    a["status"] = "acknowledged"
    audit(user, "acknowledge_monitor", alert_id)
    return {"message": "Acknowledged and monitoring", "alert_id": alert_id, "user": user, "timestamp": _iso()}


def convert_urgent(alert_id: str, user: str) -> Optional[dict]:
    a = get_alert(alert_id)
    if not a:
        return None
    a["status"] = "converted_urgent"
    audit(user, "convert_urgent", alert_id)
    return {
        "message": "Sent to Content Opportunity Engine (Urgent, queue bypassed)",
        "alert_id": alert_id, "urgent": True, "routed_to": "Content Opportunity Engine",
        "event_type": a["event_type"], "competitor_name": a["competitor_name"],
        "indication": a.get("indication"), "predicted_gap_types": a["predicted_gap_types"],
    }


def escalate(alert_id: str, user: str) -> Optional[dict]:
    a = get_alert(alert_id)
    if not a:
        return None
    a["status"] = "escalated"
    rec = {"notification_id": f"NTF-{uuid.uuid4().hex[:8].upper()}", "alert_id": alert_id,
           "recipient_role": "Medical/Regulatory Affairs", "channel": "in-platform", "created_at": _iso()}
    notifications.append(rec)
    a["notifications"].append(rec)
    linked = {"layer4_record_id": f"L4-{uuid.uuid4().hex[:8].upper()}", "alert_id": alert_id, "created_at": _iso()}
    audit(user, "escalate_medreg", alert_id)
    return {"message": "Escalated to Medical/Regulatory Affairs", "alert_id": alert_id, "linked_record": linked}
