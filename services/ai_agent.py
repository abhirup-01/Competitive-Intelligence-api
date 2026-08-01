# Sanju changes 2026-06-23 — US 2.2 Ingestion Agent.
# The AI labelling brain of the ingestion agent.
"""
US 2.2 — AI Labelling Agent
===========================
This is the "agent" that assigns every ingested item exactly ONE of the five
Data Categories *before* it is allowed into the Competitor Claims Inventory.

Per the acceptance criteria:
  • Every item must be labelled before it enters the inventory.
  • An item the agent cannot confidently label is NOT processed — the caller
    routes it to the Pending queue for CTS Admin review.

Design
------
1. AI path (primary): Azure OpenAI (config in .env — the same resource the
   frontend uses). The model is asked to return exactly one controlled token.
2. Heuristic path (fallback): deterministic source-type rules. Used when the
   model is not configured, the call fails, or returns an out-of-vocabulary
   value — so the pipeline still runs fully offline.

Anything the agent cannot map to a real category resolves to ``None`` →
the caller sends the item to the Pending queue.

NOTE: COMPETITOR_NARRATIVE is never assigned per-item — it is synthesised
across ≥5 Competitor Claims in ``ingestion.detect_narratives``. The per-item
agent therefore chooses among the four atomic categories (or UNKNOWN).
"""

from __future__ import annotations

import os
import re
import json
import logging
from functools import lru_cache
from typing import Any, Optional

from models.schemas import DataCategory

logger = logging.getLogger("cts.ingestion.agent")

# ─────────────────────────────────────────────────────────────────────────────
# Azure OpenAI configuration (read once from .env)
# ─────────────────────────────────────────────────────────────────────────────
_AZURE_ENDPOINT    = os.getenv("AZURE_OPENAI_ENDPOINT", "").strip()
_AZURE_DEPLOYMENT  = os.getenv("AZURE_OPENAI_DEPLOYMENT", "").strip()
_AZURE_API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2024-12-01-preview").strip()
_AZURE_API_KEY     = os.getenv("AZURE_OPENAI_API_KEY", "").strip()
_MAX_TOKENS        = int(os.getenv("AZURE_OPENAI_MAX_COMPLETION_TOKENS", "16384"))

# The four per-item categories the agent may assign (narrative is synthesised).
_ATOMIC_CATEGORIES = {
    DataCategory.APPROVAL_RECORD.value,
    DataCategory.COMPETITOR_CLAIM.value,
    DataCategory.TRIAL_RECORD.value,
    DataCategory.AD_ACTIVITY_RECORD.value,
}


def ai_available() -> bool:
    """True when Azure OpenAI is configured well enough to attempt a call."""
    return bool(_AZURE_ENDPOINT and _AZURE_DEPLOYMENT and _AZURE_API_KEY)


@lru_cache(maxsize=1)
def _client():
    """Lazily build (and cache) the AzureOpenAI client. None if SDK/config missing."""
    if not ai_available():
        return None
    try:
        from openai import AzureOpenAI
        return AzureOpenAI(
            azure_endpoint=_AZURE_ENDPOINT,
            api_key=_AZURE_API_KEY,
            api_version=_AZURE_API_VERSION,
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(f"AzureOpenAI client init failed: {exc}")
        return None


# Sanju changes 2026-06-25 — public passthrough so US 2.3 (gap_agent) can reuse
# the same configured Azure OpenAI client/credentials instead of duplicating them.
def chat(system: str, user: str) -> str | None:
    """Public single chat completion (shared LLM entrypoint). None on failure."""
    return _chat(system, user)


def _chat(system: str, user: str) -> str | None:
    """Single chat completion. Returns the text content, or None on any failure."""
    client = _client()
    if client is None:
        return None
    try:
        resp = client.chat.completions.create(
            model=_AZURE_DEPLOYMENT,
            messages=[
                {"role": "system", "content": system},
                {"role": "user",   "content": user},
            ],
            # GPT-5 / reasoning deployments use max_completion_tokens, not max_tokens.
            max_completion_tokens=_MAX_TOKENS,
        )
        return (resp.choices[0].message.content or "").strip()
    except Exception as exc:
        logger.warning(f"Azure OpenAI call failed, falling back to heuristic: {exc}")
        return None


def _item_text(raw: dict[str, Any]) -> str:
    """Best available free text describing the item, for the model to read."""
    parts = [
        raw.get("title"),
        raw.get("text"),
        raw.get("body"),
        raw.get("creative_text"),
        raw.get("claim_text"),
    ]
    text = " ".join(str(p) for p in parts if p)
    return text[:4000]


# ─────────────────────────────────────────────────────────────────────────────
# Heuristic fallback classifier (deterministic — runs with no network)
# Moved here from ingestion.py so the agent owns all labelling logic.
# ─────────────────────────────────────────────────────────────────────────────
def classify_item_heuristic(raw: dict[str, Any]) -> DataCategory | None:
    """
    Classify by source type + keyword cues. Returns None when no rule matches
    (→ Pending queue). Mirrors the original US 2.2 stub behaviour.
    """
    source = raw.get("source_type", "")
    text   = (_item_text(raw)).lower()

    if source == "regulatory":
        if any(k in text for k in ["trial", "nct", "phase", "recruitment", "enrol"]):
            return DataCategory.TRIAL_RECORD
        if any(k in text for k in ["approval", "approve", "indication", "label", "authoris", "authoriz"]):
            return DataCategory.APPROVAL_RECORD
        return DataCategory.APPROVAL_RECORD   # default for a regulatory source

    if source == "congress":
        if any(k in text for k in ["nct", "clinicaltrial", "phase", "randomis", "randomiz", "trial"]):
            return DataCategory.TRIAL_RECORD
        return DataCategory.COMPETITOR_CLAIM

    if source == "social":
        return DataCategory.COMPETITOR_CLAIM

    if source == "adIntel":
        return DataCategory.AD_ACTIVITY_RECORD

    return None   # cannot classify → caller routes to Pending


# ─────────────────────────────────────────────────────────────────────────────
# AI classifier
# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-06-24 — every labelled item is an AI interpretation, so the
# agent must now emit a CONFIDENCE SCORE alongside the category (not just a bare
# token). The model produces the score itself — nothing here is hard-coded — and
# the ingestion pipeline attaches it to every record so the UI can display it.
_CLASSIFY_SYSTEM = (
    "You are the labelling agent for a pharmaceutical Competitor Claims Inventory. "
    "Assign the single best Data Category to the item described by the user AND rate "
    "how confident you are in that label.\n"
    "Choose the category from this controlled vocabulary:\n"
    "  APPROVAL_RECORD    — a regulatory approval, new indication, or label change (FDA/EMA/etc.)\n"
    "  TRIAL_RECORD       — a clinical trial registration, status change, or results\n"
    "  COMPETITOR_CLAIM   — a marketing/efficacy/safety/mechanism claim from web, social, congress\n"
    "  AD_ACTIVITY_RECORD — an observed advertisement / promotional creative\n"
    "  UNKNOWN            — none of the above can be confidently determined\n"
    "Return STRICT JSON and nothing else: "
    '{"category": "<ONE_TOKEN>", "confidence": <integer 0-100>}. '
    "confidence is YOUR certainty that the category is correct given the text: high "
    "when the text clearly signals the category, low when the evidence is thin or "
    "ambiguous. Use UNKNOWN with a low confidence when no category fits."
)


def classify_item_ai(raw: dict[str, Any]) -> tuple[DataCategory | None | str, int | None]:
    """
    Ask the model for a category and its confidence in that category.
    Returns a (result, confidence) tuple where result is:
      • DataCategory       → confidently labelled  (confidence 0-100)
      • None               → model ran but answered UNKNOWN (→ Pending; confidence 0-100)
      • "UNAVAILABLE"      → model not configured / call failed (→ use heuristic; confidence None)
    """
    text = _item_text(raw)
    if not text.strip():
        return "UNAVAILABLE", None

    user = (
        f"source_type: {raw.get('source_type', 'unknown')}\n"
        f"source_name: {raw.get('source_name', raw.get('source_type', 'unknown'))}\n"
        f"competitor: {raw.get('competitor_name', 'unknown')}\n"
        f"text: {text}"
    )
    answer = _chat(_CLASSIFY_SYSTEM, user)
    if answer is None:
        return "UNAVAILABLE", None

    token, confidence = _parse_classification(answer)
    if token in _ATOMIC_CATEGORIES:
        return DataCategory(token), confidence
    if token == "UNKNOWN":
        return None, confidence
    # Out-of-vocabulary / unparseable answer — don't trust it.
    logger.warning(f"AI returned out-of-vocabulary label '{answer[:40]}' — treating as unavailable")
    return "UNAVAILABLE", None


def _parse_classification(answer: str) -> tuple[str, int | None]:
    """
    Pull (CATEGORY_TOKEN, confidence) out of the model reply. Prefers the JSON
    contract; tolerates a model that replies with only a bare token (then the
    confidence is unknown and the caller derives a fallback).
    """
    # Preferred path: STRICT JSON {"category": ..., "confidence": ...}
    start, end = answer.find("{"), answer.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            data = json.loads(answer[start : end + 1])
            token = str(data.get("category", "")).strip().upper().strip(".,").replace("-", "_")
            conf = data.get("confidence", None)
            conf = max(0, min(100, int(conf))) if conf is not None else None
            return token, conf
        except Exception:
            pass  # fall through to bare-token parsing
    # Fallback: model returned just a token (legacy behaviour) — no confidence.
    first = answer.split()[0] if answer.split() else ""
    token = first.strip().upper().strip(".,").replace("-", "_")
    return token, None


def _heuristic_confidence(raw: dict[str, Any], category: DataCategory | None) -> int:
    """
    Derive a confidence for the deterministic fallback from the strength of the
    signal that produced the label — NOT a fixed constant. A label backed by an
    explicit keyword match scores higher than a label that only fell through to a
    source-type default. Returns 0 when nothing was labelled.
    """
    if category is None:
        return 0

    source = raw.get("source_type", "")
    text = _item_text(raw).lower()

    # Count how many category cues actually appear in the text.
    cue_map = {
        DataCategory.TRIAL_RECORD:
            ["trial", "nct", "clinicaltrial", "phase", "recruitment", "enrol",
             "randomis", "randomiz"],
        DataCategory.APPROVAL_RECORD:
            ["approval", "approve", "indication", "label", "authoris", "authoriz"],
        DataCategory.COMPETITOR_CLAIM:
            ["claim", "efficacy", "safety", "superior", "data show", "study"],
    }
    cues = cue_map.get(category, [])
    hits = sum(1 for k in cues if k in text)

    # adIntel/social map to their category by source type alone (a strong rule).
    strong_source = (
        (source == "adIntel" and category == DataCategory.AD_ACTIVITY_RECORD)
        or (source == "social" and category == DataCategory.COMPETITOR_CLAIM)
    )

    if hits >= 2:
        return 85
    if hits == 1:
        return 75
    if strong_source:
        return 70
    # Labelled only by a source-type default (e.g. a regulatory item with no
    # explicit keyword) — keep it honestly modest.
    return 55


def classify_item_with_confidence(raw: dict[str, Any]) -> tuple[DataCategory | None, int | None]:
    """
    Public labelling entrypoint that also returns the agent's confidence.

    AI first; on UNAVAILABLE fall back to the deterministic heuristic and derive a
    signal-strength confidence for it. Returns (category, confidence 0-100), where
    category is None when the item cannot be labelled (caller → Pending queue) and
    confidence is None only when the item carries no usable text at all.
    """
    result, confidence = classify_item_ai(raw)
    if result == "UNAVAILABLE":
        category = classify_item_heuristic(raw)
        return category, _heuristic_confidence(raw, category)
    # AI gave a category but omitted a parseable confidence — back it with a
    # signal-strength estimate rather than fabricating a constant.
    if confidence is None and result is not None:
        confidence = _heuristic_confidence(raw, result)
    return result, confidence  # (DataCategory|None, confidence)


def classify_item(raw: dict[str, Any]) -> DataCategory | None:
    """
    Backwards-compatible labelling entrypoint that returns only the category.
    Prefer ``classify_item_with_confidence`` when the score is needed.
    """
    return classify_item_with_confidence(raw)[0]


# ─────────────────────────────────────────────────────────────────────────────
# Claim extraction (for COMPETITOR_CLAIM items)
# ─────────────────────────────────────────────────────────────────────────────
_EXTRACT_SYSTEM = (
    "You extract the single most important competitive claim from pharma promotional "
    "or scientific text. Return STRICT JSON: "
    '{"claim": "<concise claim, <=300 chars>", "confidence": <integer 0-100>, '
    '"claim_type": "Efficacy|Safety|Mechanism|Other"}. '
    "Confidence reflects how clearly the text states a concrete, attributable claim."
)


def extract_claim_ai(raw: dict[str, Any]) -> tuple[str, int, str] | None:
    """AI claim extraction. Returns (claim_text, confidence, claim_type) or None."""
    text = _item_text(raw)
    if not text.strip():
        return None
    answer = _chat(_EXTRACT_SYSTEM, f"text: {text}")
    if not answer:
        return None
    try:
        # Tolerate models that wrap JSON in prose/code fences.
        start, end = answer.find("{"), answer.rfind("}")
        if start == -1 or end == -1:
            return None
        data = json.loads(answer[start : end + 1])
        claim = str(data.get("claim", "")).strip()[:500]
        conf  = int(data.get("confidence", 60))
        ctype = str(data.get("claim_type", "Other")).strip() or "Other"
        if not claim:
            return None
        return claim, max(0, min(100, conf)), ctype
    except Exception as exc:
        logger.warning(f"Claim extraction JSON parse failed: {exc}")
        return None


def extract_claim(raw: dict[str, Any]) -> tuple[str, int, str]:
    """
    Public claim extraction. AI first; deterministic fallback otherwise.
    Returns (claim_text, confidence_score 0-100, claim_type).
    """
    ai = extract_claim_ai(raw)
    if ai is not None:
        return ai
    # Fallback: use the headline / first chars, medium confidence.
    claim = (raw.get("title") or raw.get("text") or raw.get("body") or "")[:500]
    return claim, 75, raw.get("claim_type", "Efficacy")


# ─────────────────────────────────────────────────────────────────────────────
# Sanju changes 2026-06-25 — Competitor Signal Agent: DISCRIMINATING claim
# detector. Unlike extract_claim() above (which always returns something because
# the item was already classified as a claim), this is run against EVERY ingested
# item from EVERY connector/website. It must therefore decide *whether* the text
# actually contains a competitor claim — a specific statement about a competitor
# product's EFFICACY, SAFETY, or MECHANISM — and return None when it does not
# (e.g. a bare trial registration number or an approval date with no assertion).
# ─────────────────────────────────────────────────────────────────────────────
_CLAIM_SIGNAL_SYSTEM = (
    "You are a pharmaceutical competitive-intelligence analyst. Read the item text "
    "(it may come from a website, ad copy, congress abstract, or press release) and "
    "decide whether it contains a COMPETITOR CLAIM: a specific statement about a "
    "competitor product's EFFICACY, SAFETY, or MECHANISM of action.\n"
    "A bare factual record with no such assertion is NOT a claim — e.g. a trial "
    "registration number, a recruitment status, an approval date, or a plain list of "
    "conditions studied. Only extract a claim when the text actually asserts how well "
    "a product works, how safe/tolerable it is, or how it acts.\n"
    "Return STRICT JSON and nothing else: "
    '{"has_claim": <true|false>, "claim": "<concise claim <=300 chars, empty if none>", '
    '"claim_type": "Efficacy|Safety|Mechanism|Other", "confidence": <integer 0-100>}. '
    "confidence is how clearly the text states a concrete, attributable claim. "
    "Never mention ad spend, budget, or cost."
)

# Keyword cues for the offline heuristic — split by claim type so the fallback can
# both decide a claim is present AND label its type without the model.
_CLAIM_CUES: dict[str, list[str]] = {
    "Efficacy":  ["efficacy", "effective", "response rate", "survival", "reduction",
                  "improv", "superior", "benefit", "remission", "progression-free",
                  "met the primary endpoint", "demonstrated", "outperform"],
    "Safety":    ["safety", "tolerab", "well tolerated", "adverse", "side effect",
                  "no serious", "favourable safety", "favorable safety"],
    "Mechanism": ["mechanism", "inhibit", "agonist", "antagonist", "targets ",
                  "pathway", "receptor", "binds", "mode of action"],
}


def _detect_claim_heuristic(raw: dict[str, Any]) -> tuple[str, int, str] | None:
    """
    Offline fallback for detect_competitor_claim. Returns (claim, confidence,
    claim_type) only when the text contains an efficacy/safety/mechanism cue,
    else None (so non-claim records do not generate spurious claims).
    """
    text = _item_text(raw)
    if not text.strip():
        return None
    lower = text.lower()
    best_type, best_hits = None, 0
    for ctype, cues in _CLAIM_CUES.items():
        hits = sum(1 for c in cues if c in lower)
        if hits > best_hits:
            best_type, best_hits = ctype, hits
    if not best_type:
        return None
    claim = (raw.get("title") or text)[:300]
    confidence = 80 if best_hits >= 2 else 65
    return claim, confidence, best_type


def detect_competitor_claim(raw: dict[str, Any]) -> tuple[str, int, str] | None:
    """
    Decide whether an item contains a competitor claim and, if so, extract it.

    Returns (claim_text, confidence_score 0-100, claim_type) when a genuine
    efficacy/safety/mechanism claim is present, else None. AI first; deterministic
    heuristic fallback so the agent still works fully offline.
    """
    text = _item_text(raw)
    if not text.strip():
        return None

    answer = _chat(_CLAIM_SIGNAL_SYSTEM, f"text: {text}")
    if answer is None:
        return _detect_claim_heuristic(raw)   # model unavailable → offline path

    try:
        start, end = answer.find("{"), answer.rfind("}")
        if start == -1 or end == -1:
            return _detect_claim_heuristic(raw)
        data = json.loads(answer[start : end + 1])
        if not bool(data.get("has_claim", False)):
            return None
        claim = str(data.get("claim", "")).strip()[:500]
        if not claim:
            return None
        conf  = max(0, min(100, int(data.get("confidence", 60))))
        ctype = str(data.get("claim_type", "Other")).strip() or "Other"
        return claim, conf, ctype
    except Exception as exc:
        logger.warning(f"Claim-signal JSON parse failed: {exc}")
        return _detect_claim_heuristic(raw)


# ─────────────────────────────────────────────────────────────────────────────
# Ad-activity spend guardrail (use case: "WHAT THE AI CAN AND CANNOT SAY")
# The AI may describe channels, messaging, activity duration, and frequency
# trends — but must NEVER state or imply ad spend / budget.
# ─────────────────────────────────────────────────────────────────────────────
SPEND_REFUSAL = (
    "Ad spend figures are not available. I can tell you about a competitor's ad "
    "channels, the messaging in their ad copy, how long they have been active, "
    "and how their ad frequency is trending instead."
)

# Question intent: is the user asking about money/spend/budget?
_SPEND_QUESTION = re.compile(
    r"\b(spend|spent|spending|budget|cost|costs|expenditure|invest(?:ment|ed|ing)?|"
    r"how much|price|pricing|dollars?|pounds?|gbp|usd|eur)\b",
    re.IGNORECASE,
)

# Answer leakage: a generated answer that states a spend/budget amount.
_SPEND_AMOUNT = re.compile(
    r"([£$€]\s?\d[\d,.]*)|(\b\d[\d,.]*\s?(usd|gbp|eur|dollars?|pounds?|euros?))\b|"
    r"\b(ad\s+)?(spend|budget|expenditure)\b\s*(of|:|is|=|estimated)",
    re.IGNORECASE,
)


def question_is_about_spend(question: str) -> bool:
    return bool(_SPEND_QUESTION.search(question or ""))


def answer_mentions_spend(answer: str) -> bool:
    return bool(_SPEND_AMOUNT.search(answer or ""))


# ─────────────────────────────────────────────────────────────────────────────
# Ad messaging paraphrase (for AD_ACTIVITY_RECORD — Extracted reliability)
# ─────────────────────────────────────────────────────────────────────────────
_MESSAGING_SYSTEM = (
    "You summarise the marketing MESSAGE of a pharmaceutical ad creative in one short "
    "phrase (<=120 chars). Describe what the ad emphasises. Never mention or imply "
    "spend, budget, or cost. Return only the phrase."
)


def summarize_ad_messaging(creative_text: str) -> str | None:
    """One-line paraphrase of what an ad emphasises. None on failure."""
    if not creative_text or not creative_text.strip():
        return None
    out = _chat(_MESSAGING_SYSTEM, f"ad creative: {creative_text[:1000]}")
    if not out:
        return None
    out = out.strip().strip('"')[:200]
    return None if answer_mentions_spend(out) else out


# ─────────────────────────────────────────────────────────────────────────────
# Competitor narrative synthesis (use case: AI reads ≥5 pieces → theme)
# ─────────────────────────────────────────────────────────────────────────────
_NARRATIVE_SYSTEM = (
    "You analyse multiple pieces of a single pharma competitor's content and identify "
    "the OVERALL recurring narrative/theme they are pushing across the items (not a "
    "single-item claim). Return STRICT JSON: "
    '{"theme": "<one sentence>", "confidence": <integer 0-100>}. '
    "Never mention ad spend, budget, or cost."
)


def synthesize_narrative(competitor: str, texts: list[str]) -> tuple[str, int] | None:
    """
    Read ≥5 pieces of a competitor's content and return (theme, confidence).
    Returns None if fewer than 5 items or the model is unavailable (caller
    falls back to its heuristic).
    """
    texts = [t for t in (texts or []) if t and t.strip()]
    if len(texts) < 5:
        return None
    joined = "\n".join(f"- {t[:300]}" for t in texts[:15])
    out = _chat(_NARRATIVE_SYSTEM, f"competitor: {competitor}\ncontent items:\n{joined}")
    if not out:
        return None
    try:
        start, end = out.find("{"), out.rfind("}")
        data = json.loads(out[start : end + 1])
        theme = str(data.get("theme", "")).strip()
        conf  = max(0, min(100, int(data.get("confidence", 70))))
        if not theme or answer_mentions_spend(theme):
            return None
        return theme, conf
    except Exception:
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Competitor Q&A — the agent answers using ONLY the classified inventory,
# enforcing the ad-spend guardrail on both the question and the answer.
# ─────────────────────────────────────────────────────────────────────────────
_ANSWER_SYSTEM = (
    "You are the Competitor Claims Inventory assistant for a pharma brand team. "
    "Answer ONLY from the structured facts provided about one competitor. Be concise.\n"
    "You MAY state: regulatory approvals, clinical trials, extracted product claims, "
    "the competitor's recurring narrative, and ad activity — specifically the ad "
    "channels in use, the messaging emphasised in the ad copy, how long ads have been "
    "running, and how ad frequency is trending (increase/decrease vs prior period).\n"
    "You MUST NEVER state or imply advertising spend, budget, cost, or whether spend is "
    "high or low — that data does not exist. If a fact is not in the provided data, say "
    "you do not have that information. Do not invent figures."
)


def _facts_to_context(facts: dict[str, list[dict]]) -> str:
    lines: list[str] = []
    for ad in facts.get("ad_summaries", []):
        lines.append(
            f"AD ACTIVITY: channels={ad.get('active_channels')}; "
            f"observations_current_30d={ad.get('obs_count_current_30d')}; "
            f"observations_prior_30d={ad.get('obs_count_prior_30d')}; "
            f"trend={ad.get('trend_direction')} ({ad.get('pct_change')}% vs prior 30d)."
        )
    for a in facts.get("approvals", []):
        lines.append(f"APPROVAL: {a.get('approval_type')} by {a.get('authority')} — "
                     f"{a.get('product_name')} ({a.get('indication')}, {a.get('geography')}).")
    for t in facts.get("trials", []):
        lines.append(f"TRIAL: {t.get('trial_id')} {t.get('trial_phase')} {t.get('trial_status')} — "
                     f"{t.get('indication')}.")
    for c in facts.get("claims", []):
        lines.append(f"CLAIM ({c.get('claim_type')}, conf {c.get('confidence_score')}): {c.get('claim_text')}")
    for n in facts.get("narratives", []):
        lines.append(f"NARRATIVE (conf {n.get('confidence_score')}): {n.get('narrative_theme')}")
    return "\n".join(lines) if lines else "No records for this competitor."


def answer_competitor_question(competitor: str, question: str, facts: dict[str, list[dict]]) -> dict:
    """
    Returns {"answer": str, "refused": bool, "generated_by": "ai"|"rule-based"}.
    Guardrail: spend questions are refused with the standard message; any answer
    that leaks a spend figure is replaced with the refusal.
    """
    # 1. Hard guardrail on the question itself.
    if question_is_about_spend(question):
        return {"answer": SPEND_REFUSAL, "refused": True, "generated_by": "rule-based"}

    context = _facts_to_context(facts)

    # 2. AI answer if available.
    user = f"Competitor: {competitor}\nQuestion: {question}\n\nFacts:\n{context}"
    ai = _chat(_ANSWER_SYSTEM, user)
    if ai:
        ai = ai.strip()
        if answer_mentions_spend(ai):
            return {"answer": SPEND_REFUSAL, "refused": True, "generated_by": "rule-based"}
        return {"answer": ai, "refused": False, "generated_by": "ai"}

    # 3. Deterministic fallback (no model): summarise the facts we hold.
    fallback = (
        f"Here is what the inventory holds for {competitor}:\n{context}"
        if context != "No records for this competitor."
        else f"I don't have any classified records for {competitor} yet."
    )
    if answer_mentions_spend(fallback):
        fallback = SPEND_REFUSAL
    return {"answer": fallback, "refused": False, "generated_by": "rule-based"}
