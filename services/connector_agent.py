# Sanju changes 2026-06-23 — US 2.2 Ingestion Agent.
# Replaces the MOCK_RAW_ITEMS stub with live connector ingestion.
"""
US 2.2 — Connector Ingestion Agent
==================================
This is the data-acquisition half of the ingestion agent. It replaces the old
``MOCK_RAW_ITEMS`` stub with REAL fetches from the connectors registered in
``main.REGISTRY`` (the US 2.1 connector proxy).

Responsibilities
----------------
1. Resolve which connectors to run:
     • explicit ``connector_ids``  (e.g. the connector the user selected in the UI)
     • else all enabled connectors in the given ``sources`` (source types)
     • else all enabled connectors across the four source types (daily run)
2. Call the live ``fetch_from_source`` for each connector (real external HTTP).
3. Map each connector's heterogeneous ``raw_payload`` into a flat list of
   normalised "raw items" the classification pipeline understands.
4. Surface connector errors / disabled connectors as ConnectorFailure records.

The actual external URLs, auth, and ``normalise`` live in ``main.py`` — this
module imports them lazily (inside the call) to avoid a circular import, since
``main`` → ``routers`` → ``services.ingestion`` → this module.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from models.schemas import ConnectorFailure
# Sanju changes 2026-06-29 — clean, human-readable connector failure reasons
# (no raw HTML / JSON dumps) for the UI and the downloadable run log.
from services.error_utils import humanize_connector_error

logger = logging.getLogger("cts.ingestion.connectors")

# Max raw items to take from any single connector payload per cycle.
MAX_ITEMS_PER_CONNECTOR = 25

# The four configured source types (used by the daily run).
ALL_SOURCE_TYPES = ["regulatory", "congress", "social", "adIntel"]


# ─────────────────────────────────────────────────────────────────────────────
# Lazy bridge to the US 2.1 connector proxy in main.py (avoids circular import)
# ─────────────────────────────────────────────────────────────────────────────
def _registry() -> dict[str, dict]:
    from main import REGISTRY
    return REGISTRY


async def _fetch(connector_id: str, extra_params: dict | None = None):
    from main import fetch_from_source
    return await fetch_from_source(connector_id, extra_params)


# ─────────────────────────────────────────────────────────────────────────────
# Connector resolution
# ─────────────────────────────────────────────────────────────────────────────
def resolve_connectors(
    sources: Optional[list[str]] = None,
    connector_ids: Optional[list[str]] = None,
) -> list[str]:
    """
    Decide which connector_ids to run.
      • connector_ids given → exactly those (even if disabled, so the UI gets
        explicit feedback when it asks for a disabled source).
      • else sources given  → all ENABLED connectors of those source types.
      • else                → all ENABLED connectors (the daily four-source run).
    """
    registry = _registry()

    if connector_ids:
        return [cid for cid in connector_ids if cid in registry]

    wanted_sources = sources or ALL_SOURCE_TYPES
    return [
        cid for cid, cfg in registry.items()
        if cfg.get("source") in wanted_sources and not cfg.get("disabled")
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Payload adapters — one per `parse` key used in main.normalise()
# Each returns a list of raw-item dicts the build_* functions understand.
# ─────────────────────────────────────────────────────────────────────────────
def _first(d: dict, *keys, default=None):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", []):
            return v
    return default


def _join(value, sep=", ") -> str:
    if isinstance(value, list):
        return sep.join(str(v) for v in value if v not in (None, ""))
    return str(value) if value not in (None, "") else ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _adapt_openfda(records: list[dict], source_type: str, source_name: str, authority: str) -> list[dict]:
    items = []
    for r in records:
        products = r.get("products") or [{}]
        p0 = products[0] if products else {}
        openfda = r.get("openfda") or {}
        brand = _first(p0, "brand_name") or _join(openfda.get("brand_name"))
        sponsor = _first(r, "sponsor_name") or _join(openfda.get("manufacturer_name")) or "Unknown"
        app_num = _first(r, "application_number")
        status  = _first(p0, "marketing_status")
        items.append({
            "source_type":     source_type,
            "source_name":     source_name,
            "competitor_name": sponsor,
            "applicant":       sponsor,
            "brand_name":      brand or None,
            "product_name":    brand or None,
            "authority":       authority,
            "approval_type":   "New Approval",
            "application_num": app_num,
            "geography":       "US",
            "url":             f"https://api.fda.gov/drug/drugsfda.json#{app_num}" if app_num else None,
            "date":            _now_iso(),
            "text":            f"{authority} record {app_num}: {brand or 'product'} by {sponsor}"
                               f"{f' — {status}' if status else ''}".strip(),
        })
    return items


def _adapt_openfda_labels(records: list[dict], source_type: str, source_name: str) -> list[dict]:
    items = []
    for r in records:
        openfda = r.get("openfda") or {}
        brand = _join(openfda.get("brand_name")) or "Unknown"
        manuf = _join(openfda.get("manufacturer_name")) or "Unknown"
        indications = _join(r.get("indications_and_usage"))[:500]
        items.append({
            "source_type":     source_type,
            "source_name":     source_name,
            "competitor_name": manuf,
            "brand_name":      brand,
            "product_name":    brand,
            "authority":       "FDA",
            "approval_type":   "Label Change",
            "indication":      indications or None,
            "geography":       "US",
            "url":             f"https://api.fda.gov/drug/label.json#{r.get('id', '')}",
            "date":            str(r.get("effective_time") or _now_iso()),
            "text":            f"Label for {brand} ({manuf}). {indications}".strip(),
        })
    return items


def _adapt_dailymed(records: list[dict], source_type: str, source_name: str) -> list[dict]:
    items = []
    for r in records:
        title = _first(r, "title", default="DailyMed label")
        items.append({
            "source_type":  source_type,
            "source_name":  source_name,
            "competitor_name": "Unknown",
            "product_name": title,
            "approval_type": "Label Change",
            "authority":    "FDA",
            "url":          f"https://dailymed.nlm.nih.gov/dailymed/#{r.get('setid', '')}",
            "date":         str(_first(r, "published_date", default=_now_iso())),
            "text":         f"DailyMed SPL: {title}",
        })
    return items


def _adapt_clinicaltrials(records: list[dict], source_type: str, source_name: str) -> list[dict]:
    items = []
    for r in records:
        ps   = r.get("protocolSection", {})
        idm  = ps.get("identificationModule", {})
        stm  = ps.get("statusModule", {})
        cond = ps.get("conditionsModule", {})
        des  = ps.get("designModule", {})
        sponsor = (idm.get("organization") or {}).get("fullName", "Unknown")
        nct  = idm.get("nctId", "NCT-UNKNOWN")
        title = idm.get("briefTitle", "Clinical trial")
        items.append({
            "source_type":     source_type,
            "source_name":     source_name,
            "competitor_name": sponsor,
            "sponsor":         sponsor,
            "nct_id":          nct,
            "trial_id":        nct,
            "phase":           _join(des.get("phases")),
            "overall_status":  stm.get("overallStatus"),
            "condition":       _join(cond.get("conditions")),
            "change_type":     "New Registration",
            "url":             f"https://clinicaltrials.gov/study/{nct}",
            "date":            str((stm.get("lastUpdatePostDateStruct") or {}).get("date") or _now_iso()),
            "text":            f"{title} ({nct}) — {stm.get('overallStatus', '')}".strip(),
        })
    return items


def _adapt_pubmed(idlist: list[str], source_type: str, source_name: str) -> list[dict]:
    items = []
    for pmid in idlist:
        items.append({
            "source_type":  source_type,
            "source_name":  source_name,
            "competitor_name": "Unknown",
            "url":          f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "date":         _now_iso(),
            "text":         f"PubMed article {pmid} (pharmaceutical competitor literature)",
        })
    return items


def _adapt_europepmc(records: list[dict], source_type: str, source_name: str) -> list[dict]:
    items = []
    for r in records:
        title = _first(r, "title", default="Publication")
        items.append({
            "source_type":  source_type,
            "source_name":  source_name,
            "competitor_name": _first(r, "authorString", default="Unknown"),
            "url":          f"https://europepmc.org/article/MED/{r.get('pmid', r.get('id', ''))}",
            "date":         str(_first(r, "firstPublicationDate", "pubYear", default=_now_iso())),
            "text":         title,
        })
    return items


def _adapt_brandwatch(records: list[dict], source_type: str, source_name: str) -> list[dict]:
    items = []
    for r in records:
        title = _first(r, "title", "fullText", "snippet", default="Mention")
        items.append({
            "source_type":  source_type,
            "source_name":  source_name,
            "competitor_name": _first(r, "author", "domain", default="Unknown"),
            "url":          _first(r, "url"),
            "date":         str(_first(r, "date", default=_now_iso())),
            "text":         title,
            "body":         title,
        })
    return items


def _adapt_pathmatics(records: list[dict], source_type: str, source_name: str) -> list[dict]:
    items = []
    for r in records:
        creative = _first(r, "creative_text", "creative", default="")
        advertiser = _first(r, "advertiser", default="Unknown")
        channel = _first(r, "channel", "channels")
        items.append({
            "source_type":     source_type,
            "source_name":     source_name,
            "competitor_name": advertiser,
            "advertiser":      advertiser,
            "product_name":    _first(r, "brand", "product_name"),
            "creative_text":   creative,
            "channels":        channel if isinstance(channel, list) else ([channel] if channel else []),
            "observation_count": int(_first(r, "impressions", "observation_count", default=0) or 0),
            "observation_count_prior_30d": _first(r, "impressions_prior_30d", "observation_count_prior_30d"),
            "url":             _first(r, "url", "landing_page"),
            "date":            str(_first(r, "last_seen", "first_seen", default=_now_iso())),
            "text":            creative,
        })
    return items


def _adapt_html(payload: dict, source_type: str, source_name: str, url: str | None) -> list[dict]:
    preview = ""
    if isinstance(payload, dict):
        preview = payload.get("preview", "")
    if not preview:
        return []
    return [{
        "source_type":  source_type,
        "source_name":  source_name,
        "competitor_name": "Unknown",
        "url":          url,
        "date":         _now_iso(),
        "text":         preview,
        "body":         preview,
    }]


def _adapt_generic(payload: Any, source_type: str, source_name: str) -> list[dict]:
    """Last-resort adapter for unmapped parsers — pull any obvious record list."""
    records = None
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        for key in ("results", "studies", "data", "ads", "items"):
            if isinstance(payload.get(key), list) and payload[key]:
                records = payload[key]
                break
    if not records:
        return []
    items = []
    for r in records:
        text = r.get("title") or r.get("text") or str(r)[:300] if isinstance(r, dict) else str(r)
        items.append({
            "source_type":  source_type,
            "source_name":  source_name,
            "competitor_name": "Unknown",
            "url":          (r.get("url") if isinstance(r, dict) else None),
            "date":         _now_iso(),
            "text":         text,
        })
    return items


# Map each connector's `parse` key → adapter. Mirrors main.normalise().
def _map_payload(parse_key: str, payload: Any, source_type: str, source_name: str, url: str | None) -> list[dict]:
    if payload is None:
        return []
    try:
        if parse_key in ("openfda_approvals",):
            return _adapt_openfda(payload.get("results", []), source_type, source_name, "FDA")
        if parse_key in ("fda_orangebook",):
            return _adapt_openfda(payload.get("results", []), source_type, source_name, "FDA Orange Book")
        if parse_key == "openfda_labels":
            return _adapt_openfda_labels(payload.get("results", []), source_type, source_name)
        if parse_key == "dailymed":
            return _adapt_dailymed(payload.get("data", []), source_type, source_name)
        if parse_key == "clinicaltrials":
            return _adapt_clinicaltrials(payload.get("studies", []), source_type, source_name)
        if parse_key == "pubmed":
            return _adapt_pubmed(payload.get("esearchresult", {}).get("idlist", []), source_type, source_name)
        if parse_key == "europepmc":
            return _adapt_europepmc((payload.get("resultList") or {}).get("result", []), source_type, source_name)
        if parse_key == "brandwatch":
            return _adapt_brandwatch(payload.get("results", []), source_type, source_name)
        if parse_key == "pathmatics":
            return _adapt_pathmatics(payload.get("ads", []), source_type, source_name)
        if parse_key == "html_scrape":
            return _adapt_html(payload, source_type, source_name, url)
        return _adapt_generic(payload, source_type, source_name)
    except Exception as exc:  # never let one bad payload kill the cycle
        logger.warning(f"Adapter for parse='{parse_key}' failed: {exc}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# Public entrypoint — fetch + adapt all selected connectors
# ─────────────────────────────────────────────────────────────────────────────
async def fetch_raw_items(
    sources: Optional[list[str]] = None,
    connector_ids: Optional[list[str]] = None,
) -> tuple[list[dict], list[ConnectorFailure]]:
    """
    Live replacement for the old mock fetcher.
    Returns (raw_items, connector_failures).
    """
    registry = _registry()
    selected = resolve_connectors(sources, connector_ids)
    logger.info(f"Ingestion agent fetching from {len(selected)} connector(s): {selected}")

    raw_items: list[dict] = []
    failures: list[ConnectorFailure] = []

    for cid in selected:
        cfg = registry.get(cid, {})
        source_type = cfg.get("source", "unknown")
        source_name = cfg.get("label", cid)
        parse_key   = cfg.get("parse", "")
        try:
            resp = await _fetch(cid)
        except Exception as exc:
            logger.error(f"Connector '{cid}' raised: {exc}")
            failures.append(ConnectorFailure(
                connector_name=source_name, error_type="fetch_exception",
                error_detail=humanize_connector_error(str(exc)),
                timestamp=datetime.now(timezone.utc),
            ))
            continue

        status = getattr(resp, "status", "error")
        if status == "disabled":
            failures.append(ConnectorFailure(
                connector_name=source_name, error_type="disabled",
                error_detail="Connector disabled — enable via CTS Platform Admin.",
                timestamp=datetime.now(timezone.utc),
            ))
            continue
        if status == "error":
            failures.append(ConnectorFailure(
                connector_name=source_name, error_type="source_error",
                error_detail=humanize_connector_error(resp.error),
                timestamp=datetime.now(timezone.utc),
            ))
            continue

        mapped = _map_payload(parse_key, resp.raw_payload, source_type, source_name, cfg.get("url"))
        mapped = mapped[:MAX_ITEMS_PER_CONNECTOR]
        logger.info(f"Connector '{cid}' → {len(mapped)} raw item(s)")
        raw_items.extend(mapped)

    return raw_items, failures
