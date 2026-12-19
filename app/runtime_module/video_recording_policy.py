"""Selected-stream recording contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from contracts_module.recording_selection import (recording_selection, selection_for_policy, UI_ONLY, RAW_ONLY, NONE)

VIDEO_POLICY_UI_RAW_PAIRED = "ui_raw_paired"
def resolve_point_video_recording_policy(
    point_metadata: Mapping[str, Any] | None,
    *,
    target_oil_mbar: float,
    target_water_mbar: float,
) -> str:
    """Validate the explicit stream selection and any redundant flags."""
    return recording_selection(point_metadata).policy


def is_ui_only_recording_policy(policy: str) -> bool:
    return policy == UI_ONLY


def required_recorders_are_active(
    policy: str,
    *,
    ui_active: bool,
    raw_active: bool,
) -> bool:
    selected = selection_for_policy(policy)
    return (bool(ui_active), bool(raw_active)) == (selected.ui, selected.raw)


def recording_health_failure(
    policy: str,
    status: Mapping[str, Any] | None,
    *,
    recording_expected_active: bool = False,
    recording_stopping: bool = False,
) -> str:
    """Return a fail-closed reason or an empty string for the active policy."""

    values = dict(status or {})
    ui_active = values.get("ui_active")
    raw_active = values.get("raw_active")
    if policy == NONE:
        if ui_active is True or raw_active is True:
            return "unexpected_video_recording_active"
        return ""
    if policy == RAW_ONLY:
        if bool(values.get("raw_failed")):
            return "raw_recording_failure"
        if recording_expected_active and raw_active is not True:
            return "unexpected_raw_recording_inactive"
        if ui_active is True:
            return "unexpected_ui_recording_active"
        return ""
    if bool(values.get("ui_failed")):
        return "ui_recording_failure"
    if is_ui_only_recording_policy(policy):
        if recording_expected_active and ui_active is not True:
            return "unexpected_ui_recording_inactive"
        if raw_active is True:
            return "unexpected_raw_recording_active"
        return ""
    if bool(values.get("raw_failed")):
        return "raw_recording_failure"
    if recording_expected_active and (ui_active is not True or raw_active is not True):
        return "recording_pair_inactive"
    if (not recording_stopping and
        isinstance(ui_active, bool)
        and isinstance(raw_active, bool)
        and ui_active != raw_active
    ):
        return "recording_pair_mismatch"
    return ""
