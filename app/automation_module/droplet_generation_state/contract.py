"""Typed contracts shared by the selector, runtime and presentation layers."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Mapping


class MappingKind(str, Enum):
    RECIPE = "recipe"
    UNSELECTED = "unselected"
    NO_APPLICABLE = "no_applicable"
    OPERATOR_TIMED_FALLBACK = "operator_timed_fallback"


class CompletionPolicy(str, Enum):
    STEADY_THEN_FINAL_COUNT = "steady_then_final_count"
    TIMED_OBSERVATION_NO_VISION = "timed_observation_no_vision"


class SelectorPhase(str, Enum):
    IDLE = "idle"
    AWAITING_SELECTION = "awaiting_selection"
    SELECTED = "selected"
    SWITCHING = "switching"
    ACTIVE = "active"
    TIMED_OBSERVATION = "timed_observation"
    FAILED = "failed"
    LOCKED = "locked"


@dataclass(frozen=True)
class StateMapping:
    kind: MappingKind
    recipe_id: str = ""
    fallback_recipe_id: str = ""

    @classmethod
    def from_mapping(cls, source: Mapping[str, Any]) -> "StateMapping":
        kind = MappingKind(str(source.get("kind") or MappingKind.UNSELECTED.value))
        recipe_id = str(source.get("recipe_id") or "").strip()
        fallback_recipe_id = str(source.get("fallback_recipe_id") or "").strip()
        if kind is MappingKind.RECIPE and not recipe_id:
            raise ValueError("recipe mapping requires recipe_id")
        if kind is not MappingKind.RECIPE and recipe_id:
            raise ValueError(f"{kind.value} mapping cannot carry recipe_id")
        if kind is not MappingKind.RECIPE and fallback_recipe_id:
            raise ValueError(f"{kind.value} mapping cannot carry fallback_recipe_id")
        return cls(
            kind=kind,
            recipe_id=recipe_id,
            fallback_recipe_id=fallback_recipe_id,
        )

    @property
    def completion_policy(self) -> CompletionPolicy:
        if self.kind is MappingKind.RECIPE:
            return CompletionPolicy.STEADY_THEN_FINAL_COUNT
        return CompletionPolicy.TIMED_OBSERVATION_NO_VISION


@dataclass(frozen=True)
class StateOption:
    state_id: str
    display_name_zh: str
    short_alias: str
    display_order: int
    enabled: bool
    mapping: StateMapping

    @classmethod
    def from_mapping(cls, source: Mapping[str, Any]) -> "StateOption":
        state_id = str(source.get("state_id") or "").strip()
        if not state_id or ";" in state_id:
            raise ValueError("state_id must be non-empty and cannot contain ';'")
        return cls(
            state_id=state_id,
            display_name_zh=str(source.get("display_name_zh") or state_id),
            short_alias=str(source.get("short_alias") or state_id),
            display_order=int(source.get("display_order") or 0),
            enabled=bool(source.get("enabled", True)),
            mapping=StateMapping.from_mapping(dict(source.get("mapping") or {})),
        )

    def to_dict(self) -> dict[str, Any]:
        # This small, scalar-only view is requested on every Live update.
        # Keep a detached result without recursive dataclass/deepcopy traversal.
        return {
            "state_id": self.state_id,
            "display_name_zh": self.display_name_zh,
            "short_alias": self.short_alias,
            "display_order": self.display_order,
            "enabled": self.enabled,
            "mapping": {
                "kind": self.mapping.kind.value,
                "recipe_id": self.mapping.recipe_id,
                "fallback_recipe_id": self.mapping.fallback_recipe_id,
                "completion_policy": self.mapping.completion_policy.value,
            },
            "warning": self.mapping.kind is MappingKind.UNSELECTED,
        }


@dataclass(frozen=True)
class VisionEpoch:
    epoch_id: str
    state_id: str
    recipe_id: str
    mapping_kind: str
    completion_policy: str
    start_monotonic_sec: float
    start_frame_id: int | None
    start_video_time_sec: float | None
    snapshot_sha256: str = ""
    switch_reason: str = "operator_confirmed"
    switch_result: str = "active"
    end_monotonic_sec: float | None = None
    end_frame_id: int | None = None
    end_video_time_sec: float | None = None
    discarded_event_count: int = 0
    gap_reason: str = ""
    switch_requested_monotonic_sec: float | None = None
    switch_requested_frame_id: int | None = None
    switch_requested_video_time_sec: float | None = None
    dispatch_request_id: int | None = None
    worker_generation: int | None = None
    first_accepted_frame_id: int | None = None
    first_accepted_video_time_sec: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
