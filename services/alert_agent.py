# Sanju changes 2026-07-08 — US 2.5 Competitive Alert AI agent.
from __future__ import annotations

import json
import logging
from typing import Any

from services import ai_agent

logger = logging.getLogger("cts.alert.agent")

_GAP_TYPES = ["Claims Gap", "Messaging Gap", "Audience Gap", "Channel Gap", "Whitespace"]

_SYSTEM = (
    "You are a pharmaceutical competitive-intelligence analyst. Given a competitor regulatory "
    "event, produce an alert. Return STRICT JSON only:\n"
    '{"what_happened":"<=2 sentences plain English","ai_assessment":"2-3 sentences on the likely '
    'impact on OWN brand positioning","predicted_gap_types":["Claims Gap|Messaging Gap|Audience Gap|'
    'Channel Gap|Whitespace"],"suggested_actions":["immediate action for the Brand Manager"]}. '
    "Never invent regulatory facts beyond what is provided."
)


def ai_available() -> bool:
    return ai_agent.ai_available()


def _extract_json(answer: str) -> Any:
    if not answer:
        return None
    s, e = answer.find("{"), answer.rfind("}")
    if s != -1 and e != -1 and e > s:
        try:
            return json.loads(answer[s:e + 1])
        except Exception:
            return None
    return None


def analyze(event: dict) -> dict:
    if ai_available():
        user = (
            f"Event type: {event.get('event_type')}\nCompetitor: {event.get('competitor_name')}\n"
            f"Product: {event.get('product_name')}\nAuthority: {event.get('authority')}\n"
            f"Date: {event.get('published_date')}\nIndication: {event.get('indication')}\n"
            f"Markets: {', '.join(event.get('markets', []))}\nSource text: {event.get('text', '')[:2000]}"
        )
        parsed = _extract_json(ai_agent.chat(_SYSTEM, user) or "")
        if isinstance(parsed, dict) and "what_happened" in parsed:
            return {
                "what_happened": str(parsed.get("what_happened", ""))[:400],
                "ai_assessment": str(parsed.get("ai_assessment", ""))[:600],
                "predicted_gap_types": [g for g in parsed.get("predicted_gap_types", []) if g in _GAP_TYPES] or ["Claims Gap"],
                "suggested_actions": [str(a) for a in parsed.get("suggested_actions", []) if str(a).strip()] or ["Review the event and monitor."],
                "generated_by": "ai",
            }
        logger.warning("Alert AI output unparseable — using heuristic.")
    return _heuristic(event)


def _heuristic(event: dict) -> dict:
    comp, prod = event.get("competitor_name", "A competitor"), event.get("product_name", "a product")
    et = event.get("event_type", "regulatory event")
    predicted = ["Claims Gap"]
    if event.get("event_type") == "Withdrawal/Recall":
        predicted = ["Whitespace"]
    elif event.get("event_type") == "New Indication":
        predicted = ["Claims Gap", "Audience Gap"]
    return {
        "what_happened": f"{comp} — {prod}: {et} in {event.get('indication') or 'the therapeutic area'} "
                         f"published by {event.get('authority') or 'a regulatory authority'}.",
        "ai_assessment": f"This {et.lower()} may shift competitive positioning for own brand in "
                         f"{event.get('indication') or 'this indication'}. Own messaging and claims should be "
                         f"reviewed against the updated competitor label.",
        "predicted_gap_types": predicted,
        "suggested_actions": ["Review own-brand claims in the affected indication.",
                              "Await the scoped gap analysis re-run before acting."],
        "generated_by": "rule-based",
    }
