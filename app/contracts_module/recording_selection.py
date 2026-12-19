"""Serializable video choices shared by authoring, runtime and evidence readers.

Absent fields retain paired recording.
This module does not start recorders or grant scientific admission.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

PAIRED = "ui_raw_paired"
UI_ONLY = "ui_only"
RAW_ONLY = "raw_only"
NONE = "none"


@dataclass(frozen=True)
class RecordingSelection:
    ui: bool
    raw: bool

    @property
    def policy(self) -> str:
        return {(True, True): PAIRED, (True, False): UI_ONLY,
                (False, True): RAW_ONLY, (False, False): NONE}[self.ui, self.raw]

    def to_dict(self) -> dict[str, bool]:
        return {"ui": self.ui, "raw": self.raw}


def selection_for_policy(policy: str) -> RecordingSelection:
    if policy == UI_ONLY:
        return RecordingSelection(True, False)
    if policy == RAW_ONLY:
        return RecordingSelection(False, True)
    if policy == PAIRED:
        return RecordingSelection(True, True)
    if policy == NONE:
        return RecordingSelection(False, False)
    raise ValueError(f"Unsupported video recording policy: {policy}")


def recording_selection(metadata: Mapping[str, Any] | None) -> RecordingSelection:
    """Read strict booleans; contradictory legacy and explicit fields are errors."""
    metadata = metadata or {}
    explicit = metadata.get("recording_streams")
    if "recording_streams" in metadata:
        if (not isinstance(explicit, Mapping) or set(explicit) != {"ui", "raw"}
                or any(type(explicit[key]) is not bool for key in ("ui", "raw"))):
            raise ValueError("recording_streams requires exactly UI and RAW boolean values")
        selection = RecordingSelection(explicit["ui"], explicit["raw"])
        policy = metadata.get("video_recording_policy")
        if policy and selection_for_policy(str(policy)) != selection:
            raise ValueError("recording_streams conflicts with video_recording_policy")
    else:
        selection = selection_for_policy(str(metadata.get("video_recording_policy") or PAIRED))
    for stream in ("raw", "ui"):
        key = f"{stream}_recording_required"
        if key in metadata and (type(metadata[key]) is not bool or metadata[key] != getattr(selection, stream)):
            raise ValueError(f"{key} conflicts with the recording selection")
    return selection


def with_recording_selection(metadata: Mapping[str, Any], selection: RecordingSelection) -> dict[str, Any]:
    """An explicit editor action replaces only the old video-choice fields."""
    result = dict(metadata)
    result.update(recording_streams=selection.to_dict(), video_recording_policy=selection.policy,
                  raw_recording_required=selection.raw, ui_recording_required=selection.ui)
    if selection.raw:
        result.pop("raw_recording_omission_reason", None)
    else:
        result["raw_recording_omission_reason"] = (
            "operator_selected_ui_only" if selection.ui else "operator_selected_no_video")
    return result
