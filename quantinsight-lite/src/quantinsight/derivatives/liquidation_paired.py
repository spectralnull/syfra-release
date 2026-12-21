"""Causal publication checks for heatmap zones."""
from __future__ import annotations
from .liquidation_research_data import digest, instant, observation_rows


def _publication(snapshot):
    if snapshot.get("forecast_kind") != "published_closed_interval_scenario":
        raise ValueError("not_as_published")
    if not all(snapshot.get(key) for key in ("effective_at", "published_at", "calculated_at")):
        raise ValueError("publication_clock_missing")
    effective = instant(snapshot["effective_at"])
    published = instant(snapshot["published_at"])
    calculated = instant(snapshot["calculated_at"])
    if not effective <= calculated <= published:
        raise ValueError("non_monotonic_publication")
    return effective, calculated, published


def _known_inputs(snapshot, calculated):
    if not snapshot.get("arrived_at") or not snapshot.get("source_data"):
        return "missing_source_availability"
    if digest(snapshot["source_data"]) != snapshot.get("source_hash"):
        return "source_hash_mismatch"
    for row in observation_rows(snapshot):
        if row["arrived_at"] is None:
            return "unknown_source_arrival"
        if instant(row["arrived_at"]) > calculated:
            return "input_arrived_after_calculation"
    return None
