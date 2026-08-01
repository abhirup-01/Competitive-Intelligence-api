"""
CTS Competitive Intelligence — Generic Connector Fetch API
==========================================================
FastAPI backend. Single endpoint:

    POST /api/connector/fetch
    Body: { "connector_id": "openfda-approvals", "extra_params": {} }

The UI only ever sends a connector_id.
All URLs, secrets, auth tokens live here — never in the frontend.

Run locally:
    pip install -r requirements.txt
    cp .env.example .env        # fill in API keys
    uvicorn main:app --reload --port 8000

Swagger UI: http://localhost:8000/docs
"""

import os, time, logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from dotenv import load_dotenv
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

load_dotenv()

# ─────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
)
logger = logging.getLogger("cts-api")

# ─────────────────────────────────────────────────────────
# App
# ─────────────────────────────────────────────────────────
app = FastAPI(
    title="CTS Competitive Intelligence — Connector API",
    description=(
        "Generic proxy that fetches from all 15 external competitive-intelligence "
        "sources. The UI sends only a connector_id; all credentials and endpoints "
        "are resolved server-side."
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("ALLOWED_ORIGINS", "http://localhost:3000").split(","),
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-06-22 — Mount US 2.2 Competitor Claims Inventory routers
# (copied from Downloads/us22_backend). Everything above is the original
# connector-proxy app, unchanged. These lines ADD the US 2.2 endpoints onto the
# same FastAPI app:
#   /api/ingestion/*   /api/inventory/*   /api/pending/*
#   /api/quarantine/*  /api/ad-summaries/*
# ─────────────────────────────────────────────────────────────────────────────
from routers.routes import (
    ingestion_router,
    inventory_router,
    pending_router,
    quarantine_router,
    ad_router,
    insights_router,
)

app.include_router(ingestion_router)
app.include_router(inventory_router)
app.include_router(pending_router)
app.include_router(quarantine_router)
app.include_router(ad_router)
app.include_router(insights_router)
# ─── end Sanju changes 2026-06-22 ───

# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-07-08 — Mount US 2.3 (rebuilt) Comparative Claims Analysis.
# Adds one endpoint: POST /api/comparison/analyze — compares Veeva-approved claims
# vs competitor claims (Safety/Efficacy/Performance) and returns the comparison
# table + gap assessment. Simple, on-demand, stateless.
# ─────────────────────────────────────────────────────────────────────────────
from routers.comparison_routes import comparison_router

app.include_router(comparison_router)
# ─── end Sanju changes 2026-07-08 ───

# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-07-08 — Mount US 2.4 Competitive Intelligence Dashboard.
# ─────────────────────────────────────────────────────────────────────────────
from routers.dashboard_routes import dashboard_router

app.include_router(dashboard_router)
# ─── end Sanju changes 2026-07-08 (US 2.4) ───

# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-07-08 — Mount US 2.5 Competitive Alerts.
# ─────────────────────────────────────────────────────────────────────────────
from routers.alert_routes import alert_router

app.include_router(alert_router)
# ─── end Sanju changes 2026-07-08 (US 2.5) ───

# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-06-23 — Daily ingestion scheduler (US 2.2 AC #1)
# "Ingestion runs daily from all four configured source types."
# APScheduler fires run_ingestion_cycle() on the cron in INGESTION_CRON
# (default 02:00 UTC daily). No sources/connector_ids ⇒ all four source types.
# ─────────────────────────────────────────────────────────────────────────────
_scheduler = AsyncIOScheduler(timezone="UTC")


async def _scheduled_ingestion():
    from services.ingestion import run_ingestion_cycle
    logger.info("Scheduled daily ingestion cycle starting (all four source types).")
    try:
        cycle = await run_ingestion_cycle(triggered_by="scheduler")
        logger.info(f"Scheduled ingestion complete: {cycle['cycle_id']} ({cycle['total_items']} items).")
    except Exception as exc:
        logger.error(f"Scheduled ingestion failed: {exc}")


@app.on_event("startup")
async def _start_scheduler():
    cron = os.getenv("INGESTION_CRON", "0 2 * * *").strip()
    try:
        trigger = CronTrigger.from_crontab(cron, timezone="UTC")
    except Exception as exc:
        logger.warning(f"Invalid INGESTION_CRON '{cron}' ({exc}); defaulting to 02:00 UTC daily.")
        trigger = CronTrigger(hour=2, minute=0, timezone="UTC")
    _scheduler.add_job(
        _scheduled_ingestion, trigger,
        id="daily-ingestion", replace_existing=True, max_instances=1, coalesce=True,
    )
    _scheduler.start()
    logger.info(f"Daily ingestion scheduler started (cron='{cron}', UTC).")


@app.on_event("shutdown")
async def _stop_scheduler():
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("Ingestion scheduler stopped.")

# ─────────────────────────────────────────────────────────
# Connector Registry
# ─────────────────────────────────────────────────────────
REGISTRY: dict[str, dict] = {

    # ══════════════════════════════════════════════════════
    # SOURCE 2 — REGULATORY FILINGS
    # ══════════════════════════════════════════════════════
    "openfda-approvals": {
        "label":   "OpenFDA API — Drug Approvals",
        "source":  "regulatory",
        "method":  "GET",
        "url":     "https://api.fda.gov/drug/drugsfda.json",
        "params":  {
            "search":  "products.dosage_form:INJECTION",
            "limit":   10,
            "api_key": os.getenv("OPENFDA_API_KEY", ""),
        },
        "headers": {},
        "parse":   "openfda_approvals",
    },

    "openfda-labels": {
        "label":   "OpenFDA API — Drug Labels",
        "source":  "regulatory",
        "method":  "GET",
        "url":     "https://api.fda.gov/drug/label.json",
        "params":  {
            # Field is `effective_time` (YYYYMMDD); range uses literal spaces
            # around TO — httpx encodes them correctly. Using "+TO+" would be
            # double-encoded to "%2BTO%2B" and rejected as a parse_exception.
            "search":  "effective_time:[20260101 TO 20261231]",
            "limit":   20,
            "api_key": os.getenv("OPENFDA_API_KEY", ""),
        },
        "headers": {},
        "parse":   "openfda_labels",
    },

    # ── EMA connector commented out by Sanju Kumari on 2026-06-18 ──
    # "ema-epar": {
    #     "label":   "EMA EPAR (European Medicines Agency)",
    #     "source":  "regulatory",
    #     "method":  "GET",
    #     "url":     "https://www.ema.europa.eu/en/medicines/download-medicine-data",
    #     "params":  {"category": "human", "format": "json"},
    #     "headers": {"Authorization": f"Bearer {os.getenv('EMA_API_TOKEN', '')}"},
    #     "parse":   "ema_epar",
    # },

    "dailymed": {
        "label":   "DailyMed API (NLM)",
        "source":  "regulatory",
        "method":  "GET",
        "url":     "https://dailymed.nlm.nih.gov/dailymed/services/v2/spls.json",
        "params":  {"pagesize": 10, "page": 1},
        "headers": {},
        "parse":   "dailymed",
    },

    "fda-orangebook": {
        "label":   "FDA Orange Book",
        "source":  "regulatory",
        "method":  "GET",
        "url":     "https://api.fda.gov/drug/drugsfda.json",
        "params":  {
            "search":  "products.marketing_status:Prescription",
            "limit":   10,
            "api_key": os.getenv("OPENFDA_API_KEY", ""),
        },
        "headers": {},
        "parse":   "fda_orangebook",
    },

    # ══════════════════════════════════════════════════════
    # SOURCE 3 — CONGRESS PUBLICATIONS
    # ══════════════════════════════════════════════════════
    "clinicaltrials": {
        "label":   "ClinicalTrials.gov API v2",
        "source":  "congress",
        "method":  "GET",
        "url":     "https://clinicaltrials.gov/api/v2/studies",
        "params":  {
            "query.cond":           "cancer OR diabetes OR cardiology",
            "query.intr":           "drug",
            "filter.overallStatus": "RECRUITING,COMPLETED",
            "pageSize":             10,
            "format":               "json",
        },
        "headers": {},
        "parse":   "clinicaltrials",
    },

    "pubmed": {
        "label":   "PubMed API (NCBI E-utilities)",
        "source":  "congress",
        "method":  "GET",
        "url":     "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        "params":  {
            "db":      "pubmed",
            "term":    "pharmaceutical competitor drug approval",
            "retmax":  10,
            "retmode": "json",
            "sort":    "date",
            "api_key": os.getenv("NCBI_API_KEY", ""),
        },
        "headers": {},
        "parse":   "pubmed",
    },

    "europepmc": {
        "label":   "Europe PMC API",
        "source":  "congress",
        "method":  "GET",
        "url":     "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        "params":  {
            "query":      "drug approval clinical trial competitor",
            "format":     "json",
            "pageSize":   10,
            "resultType": "core",
            "sort":       "P_PDATE_D desc",
        },
        "headers": {},
        "parse":   "europepmc",
    },

    "asco": {
        "label":    "ASCO Abstracts (Oncology)",
        "source":   "congress",
        "method":   "GET",
        "url":      "https://meetings.asco.org/abstracts-presentations/abstract-library",
        "params":   {},
        "headers":  {"User-Agent": "Mozilla/5.0 (compatible; CTS-Bot/1.0)"},
        "parse":    "html_scrape",
    },

    "ada": {
        "label":   "ADA Abstracts (Diabetes)",
        "source":  "congress",
        "method":  "GET",
        "url":     "https://diabetesjournals.org/diabetes/issue/supplement",
        "params":  {},
        "headers": {"User-Agent": "Mozilla/5.0 (compatible; CTS-Bot/1.0)"},
        "parse":   "html_scrape",
    },

    "esc": {
        "label":    "ESC Abstracts (Cardiology)",
        "source":   "congress",
        "method":   "GET",
        "url":      "https://www.escardio.org/Congresses-&-Events/ESC-Congress/Scientific-sessions/Abstracts",
        "params":   {},
        "headers":  {"User-Agent": "Mozilla/5.0 (compatible; CTS-Bot/1.0)"},
        "parse":    "html_scrape",
        "disabled": True,
    },

    "ash": {
        "label":    "ASH Abstracts (Haematology)",
        "source":   "congress",
        "method":   "GET",
        "url":      "https://ash.confex.com/ash/2024/webprogram/start.html",
        "params":   {},
        "headers":  {"User-Agent": "Mozilla/5.0 (compatible; CTS-Bot/1.0)"},
        "parse":    "html_scrape",
        "disabled": True,
    },

    # ══════════════════════════════════════════════════════
    # SOURCE 1 — SOCIAL & WEB LISTENING
    # ══════════════════════════════════════════════════════
    "brandwatch": {
        "label":        "Brandwatch API",
        "source":       "social",
        "method":       "GET",
        "url":          "https://api.brandwatch.com/v2/projects/{project_id}/data/mentions",
        "params":       {"startDate": "7daysAgo", "endDate": "today", "pageSize": 10},
        "headers":      {"Authorization": f"Bearer {os.getenv('BRANDWATCH_TOKEN', '')}"},
        "path_params":  {"project_id": os.getenv("BRANDWATCH_PROJECT_ID", "YOUR_PROJECT_ID")},
        "parse":        "brandwatch",
    },

    "sprinklr": {
        "label":    "Sprinklr API (alternative)",
        "source":   "social",
        "method":   "GET",
        "url":      "https://api2.sprinklr.com/api/v2/stream",
        "params":   {"limit": 10},
        "headers":  {"Authorization": f"Bearer {os.getenv('SPRINKLR_TOKEN', '')}"},
        "parse":    "sprinklr",
        "disabled": True,
    },

    "crawl": {
        "label":   "Competitor Brand Websites (direct crawl)",
        "source":  "social",
        "method":  "GET",
        "url":     os.getenv("COMPETITOR_CRAWL_URL", "https://example-competitor.com"),
        "params":  {},
        "headers": {"User-Agent": "Mozilla/5.0 (compatible; CTS-Bot/1.0)"},
        "parse":   "html_scrape",
    },

    # ══════════════════════════════════════════════════════
    # SOURCE 4 — AD INTELLIGENCE
    # ══════════════════════════════════════════════════════
    "pathmatics": {
        "label":       "Pathmatics API (Sensor Tower)",
        "source":      "adIntel",
        "method":      "GET",
        "url":         "https://api.pathmatics.com/v1/advertiser/{advertiser_id}/ads",
        "params":      {"limit": 10, "channel": "digital,tv,print"},
        "headers":     {"X-API-Key": os.getenv("PATHMATICS_API_KEY", "")},
        "path_params": {"advertiser_id": os.getenv("PATHMATICS_ADVERTISER_ID", "YOUR_ID")},
        "parse":       "pathmatics",
    },

    "sensortower": {
        "label":    "Sensor Tower API (alternative)",
        "source":   "adIntel",
        "method":   "GET",
        "url":      "https://api.sensortower.com/v1/unified/advertising/creatives",
        "params":   {"limit": 10},
        "headers":  {"Authorization": f"Bearer {os.getenv('SENSORTOWER_TOKEN', '')}"},
        "parse":    "sensortower",
        "disabled": True,
    },
}


# ─────────────────────────────────────────────────────────
# Pydantic models
# ─────────────────────────────────────────────────────────
class FetchRequest(BaseModel):
    connector_id: str
    extra_params: Optional[dict[str, Any]] = None


class ConnectorResponse(BaseModel):
    connector_id:     str
    label:            str
    source_type:      str
    status:           str           # "success" | "error" | "disabled"
    fetched_at:       str           # ISO-8601 UTC
    response_time_ms: int
    records:          int
    latest_record:    str
    raw_payload:      Any
    error:            Optional[str] = None


# ─────────────────────────────────────────────────────────
# Normalisation
# Converts each source's unique response shape → common dict
# ─────────────────────────────────────────────────────────
def normalise(parse_key: str, data: Any) -> tuple[int, str, Any]:
    """Returns (record_count, latest_record_summary, raw_payload)."""
    try:
        if parse_key == "openfda_approvals":
            total  = data.get("meta", {}).get("results", {}).get("total", 0)
            res    = data.get("results", [{}])[0]
            brand  = res.get("products", [{}])[0].get("brand_name", "Unknown")
            return total, f"{brand} — latest NDA/BLA record", data

        if parse_key == "openfda_labels":
            total  = data.get("meta", {}).get("results", {}).get("total", 0)
            res    = data.get("results", [{}])[0]
            brand  = res.get("openfda", {}).get("brand_name", ["Unknown"])[0]
            return total, f"{brand} — label record", data

        # ── EMA connector commented out by Sanju Kumari on 2026-06-18 ──
        # if parse_key == "ema_epar":
        #     records = data if isinstance(data, list) else data.get("results", [])
        #     total   = len(records)
        #     latest  = records[0].get("ProductName", "Unknown") if records else "No records"
        #     return total, latest, data

        if parse_key == "dailymed":
            records = data.get("data", [])
            total   = len(records)
            latest  = records[0].get("title", "Unknown label") if records else "No records"
            return total, latest, data

        if parse_key == "fda_orangebook":
            total  = data.get("meta", {}).get("results", {}).get("total", 0)
            res    = data.get("results", [{}])[0]
            brand  = res.get("products", [{}])[0].get("brand_name", "Unknown")
            return total, f"{brand} — Orange Book entry", data

        if parse_key == "clinicaltrials":
            total   = data.get("totalCount", 0)
            studies = data.get("studies", [])
            if studies:
                mod    = studies[0].get("protocolSection", {})
                title  = mod.get("identificationModule", {}).get("briefTitle", "Unknown")
                status = mod.get("statusModule", {}).get("overallStatus", "")
                latest = f"{title} — {status}"
            else:
                latest = "No studies returned"
            return total, latest, data

        if parse_key == "pubmed":
            result = data.get("esearchresult", {})
            total  = int(result.get("count", 0))
            ids    = result.get("idlist", [])
            latest = f"IDs: {', '.join(ids[:3])}{'…' if len(ids) > 3 else ''}"
            return total, latest, data

        if parse_key == "europepmc":
            total   = data.get("hitCount", 0)
            results = data.get("resultList", {}).get("result", [])
            latest  = results[0].get("title", "Unknown") if results else "No results"
            return total, latest, data

        if parse_key == "html_scrape":
            content = str(data)
            total   = content.count("<p") + content.count("<article")
            return total, "HTML fetched — parse for abstracts", {
                "html_length": len(content),
                "preview":     content[:600],
            }

        if parse_key == "brandwatch":
            results = data.get("results", [])
            total   = data.get("totalResults", len(results))
            latest  = results[0].get("title", "Unknown mention") if results else "No mentions"
            return total, latest, data

        if parse_key == "pathmatics":
            ads    = data.get("ads", [])
            total  = len(ads)
            latest = ads[0].get("creative_text", "No creative text")[:120] if ads else "No ads"
            return total, latest, data

        # Fallback
        return 0, "No normaliser defined", data

    except Exception as exc:
        logger.warning(f"normalise({parse_key}) failed: {exc}")
        return 0, "Normalisation error", data


# ─────────────────────────────────────────────────────────
# Core fetch
# ─────────────────────────────────────────────────────────
async def fetch_from_source(connector_id: str, extra_params: dict | None) -> ConnectorResponse:
    cfg        = REGISTRY.get(connector_id)
    fetched_at = datetime.now(timezone.utc).isoformat()

    if not cfg:
        raise HTTPException(404, f"Connector '{connector_id}' not in registry.")

    # Disabled — return immediately, no HTTP call
    if cfg.get("disabled"):
        return ConnectorResponse(
            connector_id=connector_id, label=cfg["label"], source_type=cfg["source"],
            status="disabled", fetched_at=fetched_at, response_time_ms=0,
            records=0, latest_record="Connector disabled. Enable via CTS Platform Admin.",
            raw_payload=None,
        )

    # Build URL — substitute path params
    url = cfg["url"]
    for k, v in cfg.get("path_params", {}).items():
        url = url.replace(f"{{{k}}}", str(v))

    # Build query params — strip empty values, then apply UI overrides
    params = {k: v for k, v in cfg.get("params", {}).items() if v not in ("", None)}
    if extra_params:
        params.update(extra_params)

    # Build headers — strip empty auth values (unset .env keys). A header like
    # f"Bearer {token}" with an unset token becomes "Bearer " (a scheme with no
    # credential): truthy, so a plain `if v` check keeps it, and httpx then
    # rejects it ("Illegal header value b'Bearer '"). Drop those too.
    headers = {
        k: v for k, v in cfg.get("headers", {}).items()
        if v and v.strip() not in ("Bearer", "Basic", "Token")
    }

    logger.info(f"FETCH  connector={connector_id}  url={url}")
    t0 = time.monotonic()

    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            r = await client.request(
                method=cfg["method"], url=url,
                params=params if cfg["method"] == "GET" else None,
                headers=headers,
            )
        elapsed = int((time.monotonic() - t0) * 1000)
        r.raise_for_status()

        ct   = r.headers.get("content-type", "")
        data = r.json() if "json" in ct else r.text

        records, latest, raw = normalise(cfg["parse"], data)

        logger.info(f"OK  connector={connector_id}  {elapsed}ms  records={records}")
        return ConnectorResponse(
            connector_id=connector_id, label=cfg["label"], source_type=cfg["source"],
            status="success", fetched_at=fetched_at, response_time_ms=elapsed,
            records=records, latest_record=latest, raw_payload=raw,
        )

    except httpx.HTTPStatusError as exc:
        elapsed = int((time.monotonic() - t0) * 1000)
        msg = f"HTTP {exc.response.status_code}: {exc.response.text[:300]}"
        logger.error(f"HTTP error  connector={connector_id}  {msg}")
        return ConnectorResponse(
            connector_id=connector_id, label=cfg["label"], source_type=cfg["source"],
            status="error", fetched_at=fetched_at, response_time_ms=elapsed,
            records=0, latest_record="", raw_payload=None, error=msg,
        )

    except httpx.TimeoutException:
        elapsed = int((time.monotonic() - t0) * 1000)
        logger.error(f"Timeout  connector={connector_id}")
        return ConnectorResponse(
            connector_id=connector_id, label=cfg["label"], source_type=cfg["source"],
            status="error", fetched_at=fetched_at, response_time_ms=elapsed,
            records=0, latest_record="", raw_payload=None,
            error="Request timed out after 20 seconds.",
        )

    except Exception as exc:
        elapsed = int((time.monotonic() - t0) * 1000)
        logger.error(f"Unhandled  connector={connector_id}  {exc}")
        return ConnectorResponse(
            connector_id=connector_id, label=cfg["label"], source_type=cfg["source"],
            status="error", fetched_at=fetched_at, response_time_ms=elapsed,
            records=0, latest_record="", raw_payload=None, error=str(exc),
        )


# ─────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────
@app.get("/health", tags=["Infra"])
async def health():
    """Liveness probe."""
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}


@app.get("/api/connectors", tags=["Connectors"])
async def list_connectors():
    """Return all registered connector IDs and labels."""
    return {
        "connectors": [
            {
                "id":       cid,
                "label":    cfg["label"],
                "source":   cfg["source"],
                "disabled": cfg.get("disabled", False),
            }
            for cid, cfg in REGISTRY.items()
        ]
    }


@app.post("/api/connector/fetch", response_model=ConnectorResponse, tags=["Connectors"])
async def fetch_connector(body: FetchRequest):
    """
    **Generic connector fetch.**

    Send `connector_id` from the UI.  
    The backend resolves the real endpoint, auth, and query params,
    calls the external source, normalises the response, and returns
    a standard `ConnectorResponse`.

    ```json
    {
        "connector_id": "openfda-approvals",
        "extra_params": {}
    }
    ```
    """
    return await fetch_from_source(body.connector_id, body.extra_params)


# ─────────────────────────────────────────────────────────
# Global error handler
# ─────────────────────────────────────────────────────────
@app.exception_handler(Exception)
async def _global(request: Request, exc: Exception):
    logger.error(f"Unhandled exception: {exc}")
    return JSONResponse(status_code=500, content={"detail": "Internal server error", "error": str(exc)})
