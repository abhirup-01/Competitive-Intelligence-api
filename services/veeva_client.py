# Sanju changes 2026-07-08 — US 2.3 Veeva claims fetcher.
"""
US 2.3 — Veeva Claims Client
============================
Fetches the Veeva-approved CLAIMS server-side from the same Content API the
frontend uses (dataService.js → get_claims endpoint). The US 2.3 comparison then
uses WHATEVER claims Veeva returns — no therapeutic-area filtering.

Config (.env):
    CONTENT_API_BASE   base host, default is the shared execute-api host
    CONTENT_API_KEY    X-API-KEY for the Content API gateway
    CONTENT_CLAIMS_PATH path of the claims endpoint (default /get_claims)
"""

from __future__ import annotations

import os
import logging

import httpx

logger = logging.getLogger("cts.veeva")

_BASE = os.getenv("CONTENT_API_BASE", "https://9kadvwq6mj.execute-api.us-east-1.amazonaws.com").rstrip("/")
_KEY = os.getenv("CONTENT_API_KEY", "").strip()
_CLAIMS_PATH = os.getenv("CONTENT_CLAIMS_PATH", "/get_claims")


def _claim_text(item: dict) -> str:
    """Best available claim text — mirrors the frontend mapClaimToDoc fallbacks."""
    for key in ("match_text", "claim_text", "claim", "title", "name", "file_name"):
        val = item.get(key)
        if val and str(val).strip():
            return str(val).strip()
    return ""


def fetch_veeva_claims() -> list[str]:
    """
    GET the Veeva claims from the Content API and return them as a list of claim
    text strings (all of them — no therapeutic-area filtering). Returns [] on any
    failure so the endpoint still responds.
    """
    url = f"{_BASE}{_CLAIMS_PATH}"
    headers = {"Content-Type": "application/json"}
    if _KEY:
        headers["X-API-KEY"] = _KEY
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            r = client.get(url, headers=headers)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        logger.warning(f"Veeva claims fetch failed ({url}): {exc}")
        return []

    # Response may be {items:[...]}, {claims:[...]}, a bare array, or a single object.
    if isinstance(data, dict):
        items = data.get("items") or data.get("claims") or [data]
    elif isinstance(data, list):
        items = data
    else:
        items = []

    claims = [t for t in (_claim_text(i) for i in items if isinstance(i, dict)) if t]
    logger.info(f"Fetched {len(claims)} Veeva claim(s) from {url}")
    return claims
