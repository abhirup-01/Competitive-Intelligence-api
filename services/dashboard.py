# Sanju changes 2026-07-08 — US 2.4 Competitive Intelligence Dashboard engine + store.
from __future__ import annotations

import os
import uuid
import logging
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from core import store
from services import dashboard_agent, veeva_client
from models.dashboard_schemas import GapType, RiskRating, NextAction

logger = logging.getLogger("cts.dashboard")

runs: list[dict[str, Any]] = []
gap_items: dict[str, dict] = {}
watch_list: list[dict[str, Any]] = []
dismissed: list[dict[str, Any]] = []
audit_log: list[dict[str, Any]] = []
last_seen: dict[str, str] = {}

_DISMISS_RETENTION_DAYS = 90
_SOURCE_TYPES = ["regulatory", "congress", "social", "adIntel"]
_WEIGHTS = {"Relevance": 0.4, "Competitor Strength": 0.3, "Own Exposure": 0.2, "Recency": 0.1}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso() -> str:
    return _now().isoformat()


def _parse(v: Any) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _next_version() -> int:
    return (max((r.get("version_number", 0) for r in runs), default=0)) + 1


def _rating(dims: list[dict]) -> str:
    if not dims:
        return RiskRating.LOW.value
    total = sum(d.get("score", 0) * _WEIGHTS.get(d.get("dimension", ""), 1 / len(dims)) for d in dims)
    if total >= 70:
        return RiskRating.HIGH.value
    if total >= 40:
        return RiskRating.MEDIUM.value
    return RiskRating.LOW.value


def _action(rating: str) -> str:
    return NextAction.RESPOND.value if rating == RiskRating.HIGH.value else NextAction.MONITOR.value


def _signature(g: dict) -> str:
    comps = ",".join(sorted(c.lower() for c in g.get("competitor_names", [])))
    return f"{g.get('gap_type')}|{comps}|{(g.get('description') or '')[:100].lower()}"


def audit(user: str, action: str, item_ref: str, detail: Optional[str] = None) -> None:
    audit_log.append({
        "audit_id": f"AUD-{uuid.uuid4().hex[:8].upper()}",
        "user": user, "action": action, "item_ref": item_ref,
        "detail": detail, "timestamp": _iso(),
    })


def _purge_dismissals() -> None:
    dismissed[:] = [d for d in dismissed if (_parse(d.get("dismissed_at")) or _now()) > _now() - timedelta(days=_DISMISS_RETENTION_DAYS)]


def _competitor_content_from_inventory() -> tuple[str, str]:
    items = [i for i in store.inventory if str(i.get("data_category", "")).upper().endswith("COMPETITOR_CLAIM")]
    content = "\n".join(i.get("claim_text") or i.get("raw_source_text") or "" for i in items)
    name = next((i.get("competitor_name") for i in items if i.get("competitor_name")), "")
    return content, name


def run_dashboard_analysis(competitor_content: Optional[str] = None, competitor_name: Optional[str] = None,
                           indication: Optional[str] = None, triggered_by: str = "Brand Manager") -> dict:
    _purge_dismissals()
    version = _next_version()
    if not competitor_content:
        competitor_content, inv_name = _competitor_content_from_inventory()
        competitor_name = competitor_name or inv_name
    veeva_claims = veeva_client.fetch_veeva_claims()

    raw = dashboard_agent.analyze(veeva_claims, competitor_content or "", competitor_name or "", indication)

    gaps: list[dict] = []
    for g in raw.get("gaps", []):
        dims = [{"dimension": str(d.get("dimension", "")), "score": int(d.get("score", 0)),
                 "rationale": str(d.get("rationale", ""))} for d in g.get("dimension_scores", [])]
        rating = _rating(dims)
        sig = _signature(g)
        prior = next((d for d in dismissed if d.get("signature") == sig), None)
        prev_dismissed = False
        if prior:
            if g.get("description", "") != prior.get("description"):
                dismissed.remove(prior)
                prev_dismissed = True
            else:
                continue
        gid = f"GAP-{uuid.uuid4().hex[:8].upper()}"
        item = {
            "gap_id": gid,
            "gap_type": g.get("gap_type") or GapType.CLAIMS_GAP.value,
            "description": g.get("description", ""),
            "competitor_names": g.get("competitor_names", []),
            "risk_rating": rating,
            "dimension_scores": dims,
            "signal_types": g.get("signal_types", []),
            "sources": g.get("sources", []),
            "indication": g.get("indication") or indication,
            "audience_segment": g.get("audience_segment"),
            "recommended_action": _action(rating),
            "first_detected": _iso(),
            "last_updated": _iso(),
            "status": "active",
            "is_delta": True,
            "previously_dismissed": prev_dismissed,
            "signature": sig,
            "version_number": version,
        }
        gap_items[gid] = item
        gaps.append(item)

    whitespace = sorted([{
        "whitespace_id": f"WSP-{uuid.uuid4().hex[:8].upper()}",
        "topic_or_audience": w.get("topic_or_audience", ""),
        "description": w.get("description", ""),
        "opportunity_strength": int(w.get("opportunity_strength", 0)),
        "recommended_action": NextAction.EXPLOIT.value,
        "first_detected": _iso(),
        "is_delta": True,
    } for w in raw.get("whitespace", [])], key=lambda x: x["opportunity_strength"], reverse=True)

    parity = [{
        "parity_id": f"PAR-{uuid.uuid4().hex[:8].upper()}",
        "area": p.get("area", ""),
        "description": p.get("description", ""),
        "competitor_names": p.get("competitor_names", []),
    } for p in raw.get("parity", [])]

    run = {
        "version_number": version,
        "generated_at": _iso(),
        "triggered_by": triggered_by,
        "gap_ids": [g["gap_id"] for g in gaps],
        "whitespace": whitespace,
        "parity": parity,
        "generated_by": raw.get("generated_by", "rule-based"),
    }
    runs.append(run)
    logger.info(f"Dashboard analysis v{version}: gaps={len(gaps)} whitespace={len(whitespace)} parity={len(parity)}")
    return run


def _latest_run() -> Optional[dict]:
    return sorted(runs, key=lambda r: r.get("version_number", 0), reverse=True)[0] if runs else None


def last_ingestion() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for src in _SOURCE_TYPES:
        ts = None
        for i in store.inventory:
            if i.get("source_type") == src and i.get("detected_date"):
                if ts is None or str(i["detected_date"]) > ts:
                    ts = str(i["detected_date"])
        out[src] = ts
    latest = store.get_latest_cycle()
    if latest and not any(out.values()):
        for src in _SOURCE_TYPES:
            out[src] = latest.get("started_at")
    return out


def next_scheduled_refresh() -> Optional[str]:
    return os.getenv("INGESTION_CRON", "0 2 * * *")


def build_dashboard(user: Optional[str], filters: dict) -> dict:
    run = _latest_run()
    if not run:
        return {
            "version_number": 0, "generated_at": _iso(), "gap_matrix": [], "whitespace": [],
            "parity": [], "delta_count": 0, "last_ingestion": last_ingestion(),
            "next_scheduled_refresh": next_scheduled_refresh(),
            "counts": {"total_gaps": 0}, "generated_by": "n/a",
        }
    seen_at = _parse(last_seen.get(user or "")) if user else None
    gaps = [gap_items[gid] for gid in run["gap_ids"] if gid in gap_items and gap_items[gid]["status"] == "active"]

    def _keep(g: dict) -> bool:
        f = filters
        if f.get("gap_type") and g["gap_type"] != f["gap_type"]:
            return False
        if f.get("risk_rating") and g["risk_rating"] != f["risk_rating"]:
            return False
        if f.get("indication") and (g.get("indication") or "") != f["indication"]:
            return False
        if f.get("competitor") and f["competitor"] not in g.get("competitor_names", []):
            return False
        if f.get("audience_segment") and (g.get("audience_segment") or "") != f["audience_segment"]:
            return False
        return True

    gaps = [g for g in gaps if _keep(g)]
    for g in gaps:
        g["is_delta"] = bool(seen_at and (_parse(g["last_updated"]) or _now()) > seen_at) or g.get("previously_dismissed", False)
    for w in run["whitespace"]:
        w["is_delta"] = bool(seen_at and (_parse(w["first_detected"]) or _now()) > seen_at)

    delta_count = sum(1 for g in gaps if g["is_delta"]) + sum(1 for w in run["whitespace"] if w["is_delta"])
    counts = {"total_gaps": len(gaps), "High": 0, "Medium": 0, "Low": 0,
              "whitespace": len(run["whitespace"]), "parity": len(run["parity"])}
    for g in gaps:
        counts[g["risk_rating"]] = counts.get(g["risk_rating"], 0) + 1

    if user:
        last_seen[user] = _iso()

    return {
        "version_number": run["version_number"],
        "generated_at": run["generated_at"],
        "gap_matrix": gaps,
        "whitespace": run["whitespace"],
        "parity": run["parity"],
        "delta_count": delta_count,
        "last_ingestion": last_ingestion(),
        "next_scheduled_refresh": next_scheduled_refresh(),
        "counts": counts,
        "generated_by": run["generated_by"],
    }


def get_gap(gap_id: str) -> Optional[dict]:
    return gap_items.get(gap_id)


def convert_to_opportunity(gap_id: str, user: str) -> Optional[dict]:
    g = gap_items.get(gap_id)
    if not g:
        return None
    g["status"] = "converted"
    g["last_updated"] = _iso()
    audit(user, "convert", gap_id)
    return {
        "gap_type": g["gap_type"], "gap_description": g["description"],
        "competitor_evidence": g.get("sources", []), "risk_rating": g["risk_rating"],
        "signal_type_basis": g.get("signal_types", []), "indication": g.get("indication"),
        "audience_segment": g.get("audience_segment"), "routed_to": "Content Opportunity Engine",
    }


def dismiss_gap(gap_id: str, reason: str, user: str) -> Optional[dict]:
    g = gap_items.get(gap_id)
    if not g:
        return None
    g["status"] = "dismissed"
    g["last_updated"] = _iso()
    dismissed[:] = [d for d in dismissed if d.get("signature") != g["signature"]]
    record = {"signature": g["signature"], "gap_id": gap_id, "description": g["description"],
              "reason": reason, "dismissed_by": user, "dismissed_at": _iso()}
    dismissed.append(record)
    audit(user, "dismiss", gap_id, reason)
    return record


def defer_gap(gap_id: str, user: str) -> Optional[dict]:
    g = gap_items.get(gap_id)
    if not g:
        return None
    g["status"] = "watch_list"
    g["last_updated"] = _iso()
    entry = {"gap_id": gap_id, "signature": g["signature"], "deferred_by": user, "deferred_at": _iso()}
    watch_list[:] = [w for w in watch_list if w.get("gap_id") != gap_id] + [entry]
    audit(user, "defer", gap_id)
    return entry


def request_analysis(gap_id: str, user: str, note: Optional[str]) -> Optional[dict]:
    g = gap_items.get(gap_id)
    if not g:
        return None
    g["last_updated"] = _iso()
    record = {"gap_id": gap_id, "requested_by": user, "note": note,
              "flagged_for": "CTS review", "requested_at": _iso()}
    audit(user, "request_analysis", gap_id, note)
    return record


def gap_report() -> dict:
    active = [g for g in gap_items.values() if g["status"] in ("active", "watch_list")]
    return {
        "generated_at": _iso(),
        "total": len(active),
        "gap_items": [{k: v for k, v in g.items() if k != "signature"} for g in active],
        "consumers": ["Theme Synthesis (UC-SIH-06)", "Content Opportunity Engine (UC-SIH-08)"],
    }
