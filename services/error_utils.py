# Sanju changes 2026-06-29 — Connector error humaniser.
"""
Turn raw connector errors (HTML pages, raw JSON bodies, low-level socket
exceptions) into short, human-readable reasons for the UI and the downloadable
run log. Raw HTML/JSON dumps like
    "HTTP 404: <!DOCTYPE html><html ...><title>Not Found ...</title>..."
become
    "Not found — the source endpoint or resource is unavailable. (HTTP 404: Not Found | American Diabetes Association)"
"""

from __future__ import annotations

import re
import json

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE  = re.compile(r"\s+")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)

# Friendly explanation per HTTP status code.
_HTTP_MESSAGES: dict[int, str] = {
    400: "Bad request — the source rejected the request parameters.",
    401: "Authentication failed — the API key or token is missing or invalid.",
    403: "Access forbidden — the credentials lack permission for this source.",
    404: "Not found — the source endpoint or resource is unavailable.",
    405: "The source does not allow this request method.",
    408: "The source took too long to respond (request timeout).",
    409: "The source reported a conflict with the current resource state.",
    410: "The source resource is no longer available.",
    422: "The source could not process the request parameters.",
    429: "Rate limited — too many requests were made to this source.",
    500: "The source had an internal error and is temporarily unavailable.",
    502: "The source gateway is temporarily unavailable.",
    503: "The source is temporarily unavailable (service unavailable).",
    504: "The source gateway timed out.",
}


def _strip_html(text: str) -> str:
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<!DOCTYPE[^>]*>", " ", text, flags=re.I)
    text = _TAG_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def _extract_body_reason(body: str, max_len: int = 160) -> str:
    """Pull a short, meaningful phrase out of an error body (JSON or HTML)."""
    body = (body or "").strip()
    if not body:
        return ""
    # JSON body — surface the most descriptive field.
    if body[:1] in "{[":
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                for k in ("error_description", "message", "detail", "error", "title", "reason"):
                    v = data.get(k)
                    if isinstance(v, str) and v.strip():
                        return v.strip()[:max_len]
        except Exception:
            pass
    # HTML body — prefer the <title>, else strip all tags.
    mt = _TITLE_RE.search(body)
    if mt:
        title = _WS_RE.sub(" ", mt.group(1)).strip()
        if title:
            return title[:max_len]
    if "<" in body and ">" in body:
        return _strip_html(body)[:max_len]
    return body[:max_len]


def humanize_connector_error(raw: str | None, max_len: int = 240) -> str:
    """Convert a raw connector error string into a clean, readable reason."""
    if not raw:
        return "Unknown source error."
    text = str(raw).strip()
    low  = text.lower()

    # Network / DNS resolution failures.
    if ("getaddrinfo failed" in low or "11001" in low
            or "name or service not known" in low
            or "failed to establish a new connection" in low
            or "nodename nor servname" in low):
        return ("Network error — the source host could not be reached "
                "(DNS lookup failed). Check connectivity or the source URL.")
    if "connection refused" in low or "10061" in low:
        return "Network error — the source refused the connection."
    if "connection reset" in low or "10054" in low:
        return "Network error — the connection to the source was reset."

    # TLS / SSL certificate problems.
    if "certificate_verify_failed" in low or ("ssl" in low and "certificate" in low):
        return ("Secure connection failed — the source's SSL certificate "
                "could not be verified.")
    if "ssl" in low and "handshake" in low:
        return "Secure connection failed — the SSL handshake with the source failed."

    # Timeouts.
    if "timed out" in low or "timeout" in low:
        return "The source did not respond in time (request timed out)."

    # HTTP status pattern: "HTTP <code>: <body>".
    m = re.match(r"\s*HTTP\s+(\d{3})\s*[:\-]?\s*(.*)", text, flags=re.S | re.I)
    if m:
        code = int(m.group(1))
        friendly = _HTTP_MESSAGES.get(code, f"The source returned HTTP {code}.")
        detail = _extract_body_reason(m.group(2))
        if detail:
            return f"{friendly} (HTTP {code}: {detail})"[:max_len + 40]
        return f"{friendly} (HTTP {code})"

    # JSON / HTML body without an HTTP prefix.
    detail = _extract_body_reason(text)
    if detail and detail != text:
        return detail[:max_len]

    # Last resort: strip any markup and trim.
    cleaned = _strip_html(text)
    return (cleaned[:max_len] or "Unknown source error.")
