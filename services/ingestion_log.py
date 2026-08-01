# Sanju changes 2026-06-29 — Ingestion Run Log.
"""
US 2.2 — Ingestion Run Log
==========================
Every ingestion run — successful AND failed — is logged with:
  • cycle ID
  • triggered-by + status + start/finish timestamps
  • item counts per Data Category (and total / pending / quarantined)
  • each connector failure: connector name, error type, REASON, and timestamp

The same cycle record that the in-memory store keeps is ALSO appended to two
files on the backend so there is a durable, downloadable audit trail:

  logs/ingestion_runs.log    — human-readable text, one block per run
  logs/ingestion_runs.jsonl  — one JSON object per run (machine-readable)

The download endpoint (routers/routes.py) streams either the rendered text log
or the raw JSON, assembled from these records.
"""

from __future__ import annotations

import os
import json
import logging
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("cts.ingestion.log")

# logs/ lives next to the backend package root (…/Competitive-intelligence-backend/logs)
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR       = _BACKEND_ROOT / "logs"
TEXT_LOG      = LOG_DIR / "ingestion_runs.log"
JSONL_LOG     = LOG_DIR / "ingestion_runs.jsonl"


def _ensure_dir() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def format_cycle_text(cycle: dict[str, Any]) -> str:
    """Render one cycle record as a human-readable log block."""
    counts = cycle.get("item_counts", {}) or {}
    lines = [
        "=" * 78,
        f"INGESTION RUN  {cycle.get('cycle_id', '—')}   [{str(cycle.get('status', 'unknown')).upper()}]",
        f"  Triggered by : {cycle.get('triggered_by', '—')}",
        f"  Started      : {cycle.get('started_at', '—')}",
        f"  Completed    : {cycle.get('completed_at', '—')}",
        f"  Total new    : {cycle.get('total_items', 0)} item(s)",
        f"  Pending      : {cycle.get('pending_count', 0)}",
        f"  Quarantined  : {cycle.get('quarantined_count', 0)}",
        "  Item counts per Data Category:",
    ]
    if counts:
        for category, n in counts.items():
            lines.append(f"      - {category:<22} {n}")
    else:
        lines.append("      (none)")

    failures = cycle.get("connector_failures", []) or []
    if failures:
        lines.append(f"  Connector failures ({len(failures)}):")
        for f in failures:
            lines.append(
                f"      ✗ {f.get('connector_name', 'unknown')} "
                f"[{f.get('error_type', 'error')}] @ {f.get('timestamp', '—')}"
            )
            lines.append(f"          reason: {f.get('error_detail', 'no detail provided')}")
    else:
        lines.append("  Connector failures: none")

    # If the whole run failed, surface the fatal reason.
    if cycle.get("failure_reason"):
        lines.append(f"  RUN FAILURE REASON: {cycle['failure_reason']}")

    lines.append("")
    return "\n".join(lines)


def write_cycle_log(cycle: dict[str, Any]) -> None:
    """
    Append a completed (or failed) cycle to the durable backend log files.
    Never raises — logging must not break the ingestion pipeline.
    """
    try:
        _ensure_dir()
        with TEXT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(format_cycle_text(cycle))
        with JSONL_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(cycle, default=str) + "\n")
        logger.info(f"Ingestion run logged to {TEXT_LOG.name}: {cycle.get('cycle_id')}")
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(f"Could not write ingestion run log: {exc}")


def build_log_text(cycles: list[dict[str, Any]]) -> str:
    """Render the full set of cycle records (newest first) as a text report."""
    header = [
        "CTS Competitive Intelligence — Ingestion Run Log",
        f"Generated : {datetime.now(timezone.utc).isoformat()}",
        f"Total runs: {len(cycles)}",
        "",
    ]
    ordered = sorted(cycles, key=lambda c: c.get("started_at", ""), reverse=True)
    body = [format_cycle_text(c) for c in ordered]
    return "\n".join(header) + "\n" + "".join(body)


# ─────────────────────────────────────────────────────────────────────────────
# PDF report — Sanju changes 2026-06-29. The downloadable run log is a PDF so it
# is a clean, shareable document (built with reportlab).
# ─────────────────────────────────────────────────────────────────────────────
# Display labels for the five Data Categories (order matches the UI stat cards).
_PDF_CATEGORIES = [
    ("APPROVAL_RECORD",      "Approval",   "#0E7C5A"),
    ("COMPETITOR_CLAIM",     "Claims",     "#1F3A8A"),
    ("COMPETITOR_NARRATIVE", "Narratives", "#5B21B6"),
    ("TRIAL_RECORD",         "Trial",      "#9A3412"),
    ("AD_ACTIVITY_RECORD",   "Ad Activity","#92400E"),
]
_PDF_STATUS_COLOR = {"completed": "#16A34A", "partial": "#D97706", "failed": "#DC2626"}


def _esc(value: Any) -> str:
    """Escape text for reportlab Paragraph (XML) markup."""
    from xml.sax.saxutils import escape
    return escape("" if value is None else str(value))


def build_log_pdf(cycles: list[dict[str, Any]]) -> bytes:
    """
    Render the run log as a PDF document (newest run first). Each run shows the
    cycle ID, status, timestamps, item counts per Data Category, and every
    connector failure with its (already humanised) reason + timestamp.
    """
    from io import BytesIO
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable,
    )

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, title="Ingestion Run Log",
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
    )
    styles = getSampleStyleSheet()
    title_style = styles["Title"]
    run_style   = ParagraphStyle("run", parent=styles["Heading2"], spaceBefore=10, spaceAfter=2, fontSize=12)
    small       = ParagraphStyle("small", parent=styles["BodyText"], fontSize=8.5, textColor=colors.HexColor("#444444"), leading=12)
    fail_style  = ParagraphStyle("fail", parent=styles["BodyText"], fontSize=8.5, textColor=colors.HexColor("#B91C1C"), leading=12, spaceBefore=1)

    story: list = [
        Paragraph("CTS Competitive Intelligence — Ingestion Run Log", title_style),
        Paragraph(
            f"Generated: {_esc(datetime.now(timezone.utc).isoformat())} "
            f"&nbsp;·&nbsp; Total runs: {len(cycles)}", small,
        ),
        Spacer(1, 6),
    ]

    ordered = sorted(cycles, key=lambda c: c.get("started_at", ""), reverse=True)
    if not ordered:
        story.append(Paragraph("No ingestion runs have been logged yet.", small))

    for c in ordered:
        status = str(c.get("status", "unknown"))
        sc = _PDF_STATUS_COLOR.get(status, "#374151")
        story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#E5E7EB"), spaceBefore=6, spaceAfter=2))
        story.append(Paragraph(
            f'{_esc(c.get("cycle_id", "—"))} &nbsp; '
            f'<font color="{sc}"><b>[{_esc(status.upper())}]</b></font>', run_style,
        ))
        story.append(Paragraph(
            f'Triggered by: {_esc(c.get("triggered_by", "—"))} &nbsp;|&nbsp; '
            f'Started: {_esc(c.get("started_at", "—"))} &nbsp;|&nbsp; '
            f'Completed: {_esc(c.get("completed_at", "—"))}<br/>'
            f'Total new: {c.get("total_items", 0)} &nbsp;|&nbsp; '
            f'Pending: {c.get("pending_count", 0)} &nbsp;|&nbsp; '
            f'Quarantined: {c.get("quarantined_count", 0)}', small,
        ))

        counts = c.get("item_counts", {}) or {}
        header_row = [lbl for _, lbl, _ in _PDF_CATEGORIES]
        value_row  = [str(counts.get(key, 0)) for key, _, _ in _PDF_CATEGORIES]
        table = Table([header_row, value_row], hAlign="LEFT", colWidths=[34 * mm] * len(_PDF_CATEGORIES))
        style_cmds = [
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F4F6")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#374151")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        for idx, (_, _, color) in enumerate(_PDF_CATEGORIES):
            style_cmds.append(("TEXTCOLOR", (idx, 1), (idx, 1), colors.HexColor(color)))
            style_cmds.append(("FONTNAME", (idx, 1), (idx, 1), "Helvetica-Bold"))
        table.setStyle(TableStyle(style_cmds))
        story.append(Spacer(1, 3))
        story.append(table)

        if c.get("failure_reason"):
            story.append(Paragraph(f'Run failure: {_esc(c["failure_reason"])}', fail_style))

        failures = c.get("connector_failures", []) or []
        if failures:
            story.append(Paragraph(f"Connector failures ({len(failures)}):", small))
            for f in failures:
                story.append(Paragraph(
                    f'- <b>{_esc(f.get("connector_name", "unknown"))}</b> '
                    f'[{_esc(f.get("error_type", "error"))}] @ {_esc(f.get("timestamp", "—"))}<br/>'
                    f'&nbsp;&nbsp;&nbsp;&nbsp;{_esc(f.get("error_detail", "no detail provided"))}',
                    fail_style,
                ))
        else:
            story.append(Paragraph("Connector failures: none", small))
        story.append(Spacer(1, 4))

    doc.build(story)
    return buf.getvalue()
