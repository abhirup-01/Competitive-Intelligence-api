# Sanju changes 2026-06-22 — added as part of US 2.2 (us22_backend) integration.
# US 2.1 + US 2.2 run as one backend on one port (8000).
"""
US 2.2 — In-memory data store.
Replace with PostgreSQL / MongoDB in production.
All state is keyed by cycle_id or item_id.
"""

from typing import Any
from collections import defaultdict

# ── Inventory: all classified items (all 5 data categories)
inventory: list[dict[str, Any]] = []

# ── Ingestion cycles log
cycles: list[dict[str, Any]] = []

# ── Pending queue (could not be labelled)
pending_queue: list[dict[str, Any]] = []

# ── Quarantine log (adverse event language)
quarantine_log: list[dict[str, Any]] = []

# ── Pre-aggregated Ad Activity Summaries (per competitor, per cycle)
ad_summaries: list[dict[str, Any]] = []

# ── Connector failure log
connector_failures: list[dict[str, Any]] = []

# Sanju changes 2026-07-08 — removed US 2.3 AI Gap Analysis state (gap_runs,
# gap_alerts, dismissed_gaps, ip_review_items). US 2.3 was rebuilt as a simpler,
# stateless on-demand "Comparative Claims Analysis" feature that does not persist
# runs in this store (see services/comparison_agent.py).


def reset() -> dict[str, int]:
    """
    Clear ALL stored state (inventory, cycles, pending, quarantine, ad
    summaries, connector failures). Returns the counts that were cleared.
    Useful to prove the pipeline is dynamic: reset → trigger → live data.
    """
    counts = {
        "inventory":          len(inventory),
        "cycles":             len(cycles),
        "pending_queue":      len(pending_queue),
        "quarantine_log":     len(quarantine_log),
        "ad_summaries":       len(ad_summaries),
        "connector_failures": len(connector_failures),
    }
    for bucket in (
        inventory, cycles, pending_queue, quarantine_log, ad_summaries, connector_failures,
    ):
        bucket.clear()
    return counts


def get_inventory_by_category(category: str) -> list[dict[str, Any]]:
    return [i for i in inventory if i.get("data_category") == category]

def get_items_by_cycle(cycle_id: str) -> list[dict[str, Any]]:
    return [i for i in inventory if i.get("ingestion_cycle_id") == cycle_id]

def get_cycle(cycle_id: str) -> dict[str, Any] | None:
    return next((c for c in cycles if c["cycle_id"] == cycle_id), None)

def get_latest_cycle() -> dict[str, Any] | None:
    if not cycles:
        return None
    return sorted(cycles, key=lambda c: c["started_at"], reverse=True)[0]
