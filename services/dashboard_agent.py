# Sanju changes 2026-07-08 — US 2.4 Competitive Intelligence Dashboard agent.
from __future__ import annotations

import re
import json
import logging
from typing import Any, Optional

from services import ai_agent

logger = logging.getLogger("cts.dashboard.agent")

_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "for", "with", "on", "is", "are", "was", "be", "this", "that", "it", "as", "from", "vs", "than", "no", "not"}
_TOPICS = ["efficacy", "safety", "tolerability", "dosing convenience", "mechanism of action", "cost and access", "quality of life", "real-world evidence"]


def ai_available() -> bool:
    return ai_agent.ai_available()


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP and len(w) > 2}


def _similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _best(text: str, candidates: list[str]) -> float:
    return max((_similarity(text, c) for c in candidates), default=0.0)


def _extract_json(answer: str) -> Any:
    if not answer:
        return None
    for o, c in (("{", "}"), ("[", "]")):
        s, e = answer.find(o), answer.rfind(c)
        if s != -1 and e != -1 and e > s:
            try:
                return json.loads(answer[s:e + 1])
            except Exception:
                continue
    return None


_SYSTEM = (
    "You are a pharmaceutical competitive-intelligence analyst. Compare competitor claims "
    "against a brand's Veeva-approved claims and produce a gap analysis for a dashboard.\n"
    "Classify each gap as one of: Claims Gap, Messaging Gap, Audience Gap, Channel Gap.\n"
    "Score four dimensions 0/50/100 each: Relevance, Competitor Strength, Own Exposure, Recency, "
    "with a one-sentence rationale each. Also identify Whitespace opportunities (topics NO ONE covers) "
    "with an opportunity_strength 0-100, and Parity areas (both sides equivalent).\n"
    "Return STRICT JSON only:\n"
    '{"gaps":[{"gap_type":"","description":"","competitor_names":[""],'
    '"dimension_scores":[{"dimension":"Relevance","score":0,"rationale":""}],'
    '"signal_types":[""],"sources":[""],"indication":"","audience_segment":""}],'
    '"whitespace":[{"topic_or_audience":"","description":"","opportunity_strength":0}],'
    '"parity":[{"area":"","description":"","competitor_names":[""]}]}'
)


def analyze(veeva_claims: list[str], competitor_content: str, competitor_name: str,
            indication: Optional[str]) -> dict:
    if ai_available():
        user = (
            f"Competitor: {competitor_name or 'Competitor'}\nIndication: {indication or 'unspecified'}\n\n"
            f"VEEVA-APPROVED CLAIMS:\n" + "\n".join(f"- {c}" for c in veeva_claims[:60]) +
            f"\n\nCOMPETITOR CONTENT:\n{competitor_content[:6000]}"
        )
        parsed = _extract_json(ai_agent.chat(_SYSTEM, user) or "")
        if isinstance(parsed, dict) and "gaps" in parsed:
            parsed["generated_by"] = "ai"
            return parsed
        logger.warning("Dashboard AI output unparseable — using heuristic.")
    result = _heuristic(veeva_claims, competitor_content, competitor_name, indication)
    result["generated_by"] = "rule-based"
    return result


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in (text or "").replace("\n", " ").split(".") if len(s.strip()) > 15]


def _heuristic(veeva_claims: list[str], competitor_content: str, competitor_name: str,
               indication: Optional[str]) -> dict:
    comp_sent = _sentences(competitor_content)
    gaps = []
    for s in comp_sent:
        if _best(s, veeva_claims) >= 0.4:
            continue
        gaps.append({
            "gap_type": "Claims Gap",
            "description": f"Competitor claim with no Veeva equivalent: {s[:200]}",
            "competitor_names": [competitor_name or "Competitor"],
            "dimension_scores": [
                {"dimension": "Relevance", "score": 50, "rationale": "Related to the indication."},
                {"dimension": "Competitor Strength", "score": 50, "rationale": "Established competitor."},
                {"dimension": "Own Exposure", "score": 100, "rationale": "No approved Veeva claim covers this."},
                {"dimension": "Recency", "score": 100, "rationale": "Recently detected."},
            ],
            "signal_types": ["Competitor Claim"],
            "sources": ["Competitor content"],
            "indication": indication,
            "audience_segment": None,
        })
    covered = " ".join(veeva_claims + comp_sent).lower()
    whitespace = [{
        "topic_or_audience": t,
        "description": f"No competitor or Veeva content addresses '{t}'.",
        "opportunity_strength": 60,
    } for t in _TOPICS if t.split()[0] not in covered]
    parity = []
    for s in comp_sent:
        if _best(s, veeva_claims) >= 0.4:
            parity.append({
                "area": s[:80],
                "description": f"Own brand and competitor are equivalent: {s[:200]}",
                "competitor_names": [competitor_name or "Competitor"],
            })
    return {"gaps": gaps, "whitespace": whitespace, "parity": parity}
