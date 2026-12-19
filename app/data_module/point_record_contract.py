"""Shared point identity and persistence evidence rules for Live and Offline."""
from collections.abc import Mapping
from typing import Any


def unique_point_droplet_id(structured_id, fallback_id, used_ids):
    """Preserve an unused tracking ID; assign a point-local ID after a reset."""
    try:
        candidate = int(structured_id)
    except (TypeError, ValueError):
        candidate = int(fallback_id)
    if candidate not in used_ids:
        return candidate
    candidate = max(int(fallback_id), 1)
    while candidate in used_ids:
        candidate += 1
    return candidate


def legacy_point_evidence(summary: Mapping[str, Any]) -> dict[str, Any]:
    """Accept declared evidence from callers predating the point_metadata argument.

    New callers pass a separate point payload; display-only summary fields never
    become point metadata just because they were added to the UI.
    """
    names = {"steady_state_trigger_source", "scientific_steady_state_claim",
             "structured_measurements_available_before_release"}
    prefixes = ("vision_admission_", "offline_analysis_", "formal_supplement_")
    return {key: value for key, value in summary.items()
            if key in names or key.startswith(prefixes)}
