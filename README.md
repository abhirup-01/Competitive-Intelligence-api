# CTS Competitive Intelligence — Backend API

Generic FastAPI proxy that sits between the React UI and all external
competitive-intelligence data sources.

**The UI never calls external sources directly.**  
It sends one request → `POST /api/connector/fetch` → backend resolves
the real URL, injects API keys from `.env`, calls the source, normalises
the response, and returns a standard JSON shape.

---

## Project structure

```
backend/
├── main.py            ← FastAPI app + connector registry + fetch logic
├── requirements.txt   ← Python dependencies
├── .env.example       ← Copy to .env and fill in real API keys
└── README.md
```

---

## Quick start

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure secrets
cp .env.example .env
# Open .env and add your API keys

# 4. Run the server
uvicorn main:app --reload --port 8000
```

Swagger UI → http://localhost:8000/docs  
ReDoc      → http://localhost:8000/redoc

---

## API reference

### `GET /health`
Liveness probe. Returns `{ "status": "ok", "timestamp": "..." }`.

---

### `GET /api/connectors`
Lists all registered connector IDs, labels, and source types.

```json
{
  "connectors": [
    { "id": "openfda-approvals", "label": "OpenFDA API — Drug Approvals", "source": "regulatory", "disabled": false },
    ...
  ]
}
```

---

### `POST /api/connector/fetch`
**The single generic endpoint the UI calls.**

**Request body:**
```json
{
  "connector_id": "openfda-approvals",
  "extra_params": {}
}
```

| Field          | Type   | Required | Description                                      |
|---------------|--------|----------|--------------------------------------------------|
| connector_id  | string | ✅       | One of the IDs from `/api/connectors`            |
| extra_params  | object | ❌       | Optional query-param overrides (e.g. `{"limit": 5}`) |

**Response:**
```json
{
  "connector_id":     "openfda-approvals",
  "label":            "OpenFDA API — Drug Approvals",
  "source_type":      "regulatory",
  "status":           "success",
  "fetched_at":       "2026-06-17T06:00:00+00:00",
  "response_time_ms": 312,
  "records":          142,
  "latest_record":    "KEYTRUDA — latest NDA/BLA record",
  "raw_payload":      { ... },
  "error":            null
}
```

`status` is one of `"success"`, `"error"`, or `"disabled"`.

---

## Registered connectors

| connector_id       | Source type  | External URL                                   | Auth            |
|--------------------|-------------|------------------------------------------------|-----------------|
| openfda-approvals  | regulatory  | api.fda.gov/drug/drugsfda.json                 | API key (free)  |
| openfda-labels     | regulatory  | api.fda.gov/drug/label.json                    | API key (free)  |
| ema-epar           | regulatory  | ema.europa.eu                                  | Bearer token    |
| dailymed           | regulatory  | dailymed.nlm.nih.gov                           | None – public   |
| fda-orangebook     | regulatory  | api.fda.gov/drug/drugsfda.json                 | API key (free)  |
| clinicaltrials     | congress    | clinicaltrials.gov/api/v2/studies              | None – public   |
| pubmed             | congress    | eutils.ncbi.nlm.nih.gov                        | API key (free)  |
| europepmc          | congress    | ebi.ac.uk/europepmc                            | None – public   |
| asco               | congress    | meetings.asco.org                              | Public scrape   |
| ada                | congress    | diabetesjournals.org                           | Public scrape   |
| esc                | congress    | escardio.org *(disabled)*                      | Public scrape   |
| ash                | congress    | ash.confex.com *(disabled)*                    | Public scrape   |
| brandwatch         | social      | api.brandwatch.com                             | Bearer (enterprise) |
| sprinklr           | social      | api2.sprinklr.com *(disabled)*                 | Bearer (enterprise) |
| crawl              | social      | Configurable via COMPETITOR_CRAWL_URL          | Public crawl    |
| pathmatics         | adIntel     | api.pathmatics.com                             | API key (enterprise) |
| sensortower        | adIntel     | api.sensortower.com *(disabled)*               | Bearer (enterprise) |

---

## Adding a new connector

1. Add an entry to `REGISTRY` in `main.py` with `url`, `params`, `headers`, `parse`.
2. Add a normaliser branch in `normalise()` that returns `(record_count, latest_record, raw_payload)`.
3. Add any new secrets to `.env.example` and `.env`.
4. No frontend changes needed — the UI uses the connector_id from `SOURCE_GROUPS`.

---

## Environment variables

| Variable               | Used by            | Notes                              |
|------------------------|--------------------|------------------------------------|
| ALLOWED_ORIGINS        | CORS middleware    | Comma-separated list               |
| OPENFDA_API_KEY        | openfda-*          | Free at open.fda.gov               |
| EMA_API_TOKEN          | ema-epar           | Request from EMA portal            |
| NCBI_API_KEY           | pubmed             | Free at ncbi.nlm.nih.gov           |
| BRANDWATCH_TOKEN       | brandwatch         | Enterprise contract                |
| BRANDWATCH_PROJECT_ID  | brandwatch         | Enterprise contract                |
| SPRINKLR_TOKEN         | sprinklr           | Enterprise contract                |
| COMPETITOR_CRAWL_URL   | crawl              | Comma-separated domains            |
| PATHMATICS_API_KEY     | pathmatics         | Enterprise contract                |
| PATHMATICS_ADVERTISER_ID | pathmatics       | Enterprise contract                |
| SENSORTOWER_TOKEN      | sensortower        | Enterprise contract                |

<!-- ── Sanju changes 2026-06-22 — US 2.2 (us22_backend) integrated ── -->

## US 2.2 — Competitor Claims Inventory (added 2026-06-22)

The US 2.2 ingestion app (`us22_backend`) was copied into this folder. Its
routers are mounted onto the **same** `main:app` as the connector proxy above
(see the "Sanju changes" block in `main.py`), so one server serves both.

Modules added: `models/schemas.py`, `core/store.py`, `services/ingestion.py`,
`routers/routes.py`.

Run (same app as before):

```bash
uvicorn main:app --reload --port 8000
```

US 2.2 endpoints (Postman):

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/ingestion/trigger` | Run one ingestion cycle |
| GET  | `/api/ingestion/cycles` | List cycle records |
| GET  | `/api/ingestion/cycles/{cycle_id}` | Full cycle details |
| GET  | `/api/ingestion/cycles/latest/summary` | Latest cycle summary |
| GET  | `/api/inventory` | Query the Competitor Claims Inventory |
| GET  | `/api/inventory/stats` | Counts by category / reliability / competitor |
| GET  | `/api/pending` | Items awaiting CTS Admin review |
| POST | `/api/pending/{id}/resolve` | Assign a category, move to inventory |
| GET  | `/api/quarantine` | Adverse-event items (routed to Medical Affairs) |
| POST | `/api/quarantine/{id}/review` | Mark reviewed |
| GET  | `/api/ad-summaries` | Pre-aggregated per-competitor ad summaries |

Data is in-memory (`core/store.py`) and AI calls are stubbed — POST
`/api/ingestion/trigger` first, then read the other endpoints.

<!-- ── end Sanju changes 2026-06-22 ── -->
