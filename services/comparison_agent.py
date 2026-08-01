# Sanju changes 2026-07-08 — US 2.3 (rebuilt) Comparative Claims Analysis agent.
"""
US 2.3 — Comparative Claims Analysis Agent
==========================================
The AI brain for US 2.3. It does ONE job, in ONE LLM call:

  Read the Veeva-approved content and the competitor content, extract the claims,
  bucket each into Safety / Efficacy / Performance, compare them, and return:
    1. a comparison TABLE  (Claim Category, Veeva Claim, Competitor Claim,
       Comparison Summary, Gap Analysis) — exactly the screenshot columns.
    2. a qualitative GAP ASSESSMENT (similarities/differences, strengths/weaknesses,
       missing/underrepresented Veeva claims, content-enhancement opportunities).

It reuses the SAME Azure OpenAI client as US 2.2 (services.ai_agent.chat, config in
.env). If the model is not configured / the call fails, a small keyword heuristic
produces a basic table so the endpoint still works offline.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from services import ai_agent  # reuse the configured Azure OpenAI client

logger = logging.getLogger("cts.comparison")

# The three fixed claim buckets from the screenshot.
CATEGORIES = ["Safety", "Efficacy", "Performance"]


# ─────────────────────────────────────────────────────────────────────────────
# AI path — a single call that returns the whole analysis as STRICT JSON.
# ─────────────────────────────────────────────────────────────────────────────
_SYSTEM = (
    "You are a pharmaceutical competitive-intelligence analyst. You compare claims "
    "from a brand's Veeva-approved materials against a competitor's website content.\n"
    "Extract EVERY distinct claim from BOTH sides and bucket each into exactly one "
    "category: Safety, Efficacy, or Performance. Do NOT limit to one row per category "
    "— a category may have MANY rows. Output ONE row per claim: pair a Veeva claim with "
    "the competitor claim addressing the SAME point; if a claim has no counterpart on the "
    "other side, still output a row with that other side as an empty string. Write a short "
    "Comparison Summary and Gap Analysis for each row. Use every claim from both sides.\n"
    "Then write a qualitative gap assessment. Be factual and compliance-aware: only "
    "suggest enhancements that would be subject to approved evidence.\n"
    "Return STRICT JSON and nothing else, in this exact shape:\n"
    '{\n'
    '  "comparison_table": [\n'
    '    {"claim_category":"Safety|Efficacy|Performance","veeva_claim":"","competitor_claim":"",'
    '"comparison_summary":"","gap_analysis":"","gap_severity":"High Gap|Medium Gap|Low Gap"}\n'
    '  ],\n'
    '  "gap_assessment": {\n'
    '    "similarities_and_differences": [""],\n'
    '    "competitive_strengths_and_weaknesses": [""],\n'
    '    "missing_or_underrepresented_claims": [""],\n'
    '    "content_enhancement_opportunities": [""]\n'
    '  }\n'
    '}\n'
    "gap_severity is 'High Gap' when there is NOTHING in common (the other side has no "
    "matching claim); 'Medium Gap' when both sides address the same point but differ; "
    "'Low Gap' when both claims are closely aligned."
)


def _extract_json(answer: str) -> Any:
    """Tolerate models that wrap JSON in prose/code fences. Returns parsed or None."""
    if not answer:
        return None
    start, end = answer.find("{"), answer.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(answer[start : end + 1])
        except Exception:
            return None
    return None


def _analyze_ai(veeva: str, competitor: str, competitor_name: str) -> dict | None:
    """One LLM call. Returns the analysis dict, or None if unavailable/unparseable."""
    if not ai_agent.ai_available():
        return None
    user = (
        f"Competitor: {competitor_name or 'Competitor'}\n\n"
        f"VEEVA-APPROVED CLAIMS:\n{veeva[:6000]}\n\n"
        f"COMPETITOR CONTENT:\n{competitor[:6000]}"
    )
    parsed = _extract_json(ai_agent.chat(_SYSTEM, user) or "")
    if not isinstance(parsed, dict) or "comparison_table" not in parsed:
        logger.warning("Comparison AI output unparseable — falling back to heuristic.")
        return None
    return parsed


# ─────────────────────────────────────────────────────────────────────────────
# Heuristic fallback — keyword bucketing so the endpoint still runs offline.
# ─────────────────────────────────────────────────────────────────────────────
_CUES = {
    "Safety":      ["safety", "safe", "tolerab", "well tolerated", "adverse", "side effect", "risk"],
    "Efficacy":    ["efficacy", "effective", "response", "survival", "reduction", "remission", "benefit"],
    "Performance": ["performance", "faster", "onset", "duration", "convenien", "dosing", "adherence", "once-daily"],
}


def _sentences(text: str) -> list[str]:
    raw = (text or "").replace("\n", " ").split(".")
    return [s.strip() for s in raw if len(s.strip()) > 15]


def _all_claims(sentences: list[str], category: str) -> list[str]:
    """Every sentence that matches this category's keyword cues (not just the first)."""
    cues = _CUES[category]
    return [s[:300] for s in sentences if any(c in s.lower() for c in cues)]


def _analyze_heuristic(veeva: str, competitor: str) -> dict:
    v_sent, c_sent = _sentences(veeva), _sentences(competitor)
    table, missing = [], []
    for cat in CATEGORIES:
        vlist, clist = _all_claims(v_sent, cat), _all_claims(c_sent, cat)
        # One row per claim; pair by index, leftover claims get an empty counterpart.
        for i in range(max(len(vlist), len(clist))):
            v = vlist[i] if i < len(vlist) else ""
            c = clist[i] if i < len(clist) else ""
            if v and c:
                sev = "Medium Gap"
                summary = f"Both Veeva and the competitor make a {cat.lower()} claim."
                gap = "Claims overlap; verify wording strength against approved evidence."
            elif c and not v:
                sev = "High Gap"   # nothing in common on the Veeva side
                summary = f"Competitor makes a {cat.lower()} claim with nothing comparable in Veeva."
                gap = f"Missing/underrepresented {cat.lower()} claim in Veeva content."
                missing.append(f"{cat}: no approved Veeva claim to counter the competitor.")
            else:
                sev = "High Gap"   # nothing in common on the competitor side
                summary = f"Veeva makes a {cat.lower()} claim with nothing in common on the competitor side."
                gap = f"No competitor claim shares common ground with this {cat.lower()} claim."
            table.append({
                "claim_category": cat,
                "veeva_claim": v,
                "competitor_claim": c,
                "comparison_summary": summary,
                "gap_analysis": gap,
                "gap_severity": sev,
            })
    return {
        "comparison_table": table,
        "gap_assessment": {
            "similarities_and_differences":
                [r["comparison_summary"] for r in table] or ["No comparable claims found in the supplied content."],
            "competitive_strengths_and_weaknesses":
                [r["gap_analysis"] for r in table if r["gap_severity"] == "High Gap"] or ["No clear differentiator identified."],
            "missing_or_underrepresented_claims":
                missing or ["No missing claims identified."],
            "content_enhancement_opportunities":
                missing or ["No enhancement opportunities identified (subject to approved evidence)."],
        },
    }


# ─────────────────────────────────────────────────────────────────────────────
# Public entrypoint
# ─────────────────────────────────────────────────────────────────────────────
def compare_claims(veeva: str, competitor: str, competitor_name: str = "") -> dict:
    """
    Run the comparative claims analysis. AI first; deterministic heuristic fallback.
    Returns {"comparison_table": [...], "gap_assessment": {...}, "generated_by": ...}.
    """
    result = _analyze_ai(veeva, competitor, competitor_name)
    if result is not None:
        result["generated_by"] = "ai"
        return _normalize(result)
    result = _analyze_heuristic(veeva, competitor)
    result["generated_by"] = "rule-based"
    return _normalize(result)


def _norm_severity(r: dict) -> str:
    """Validate gap_severity; if missing/invalid, derive it: nothing in common
    (one side has no matching claim) → 'High Gap', both sides present → 'Medium Gap'."""
    sev = str(r.get("gap_severity", "")).strip().title()
    if sev and not sev.endswith("Gap"):
        sev = f"{sev} Gap"
    if sev in ("High Gap", "Medium Gap", "Low Gap"):
        return sev
    has_v = bool(str(r.get("veeva_claim", "")).strip())
    has_c = bool(str(r.get("competitor_claim", "")).strip())
    return "Medium Gap" if (has_v and has_c) else "High Gap"


def _normalize(result: dict) -> dict:
    """Guarantee every table row and the assessment have all expected keys/strings."""
    rows = []
    for r in result.get("comparison_table", []) or []:
        cat = str(r.get("claim_category", "")).strip().capitalize()
        rows.append({
            "claim_category": cat if cat in CATEGORIES else (r.get("claim_category") or "Performance"),
            "veeva_claim": str(r.get("veeva_claim", "") or ""),
            "competitor_claim": str(r.get("competitor_claim", "") or ""),
            "comparison_summary": str(r.get("comparison_summary", "") or ""),
            "gap_analysis": str(r.get("gap_analysis", "") or ""),
            "gap_severity": _norm_severity(r),
        })
    ga = result.get("gap_assessment", {}) or {}
    assessment = {
        "similarities_and_differences": [str(x) for x in ga.get("similarities_and_differences", []) if str(x).strip()],
        "competitive_strengths_and_weaknesses": [str(x) for x in ga.get("competitive_strengths_and_weaknesses", []) if str(x).strip()],
        "missing_or_underrepresented_claims": [str(x) for x in ga.get("missing_or_underrepresented_claims", []) if str(x).strip()],
        "content_enhancement_opportunities": [str(x) for x in ga.get("content_enhancement_opportunities", []) if str(x).strip()],
    }
    result["comparison_table"] = rows
    result["gap_assessment"] = assessment
    return result
