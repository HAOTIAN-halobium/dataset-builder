"""Immutable contracts for algorithm/profile/filter/tracking vision recipes."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping


class VisionRecipeError(ValueError):
    """Raised when a recipe asset is missing, inconsistent, or invalid."""


def deep_freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): deep_freeze(item) for key, item in sorted(value.items())}
        )
    if isinstance(value, (list, tuple)):
        return tuple(deep_freeze(item) for item in value)
    return value


def deep_thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): deep_thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [deep_thaw(item) for item in value]
    return value


@dataclass(frozen=True)
class ResolvedVisionRecipe:
    recipe_id: str
    plugin_name: str
    runtime_mode: str
    execution_mode: str
    manifest_id: str
    implementation: str
    parameter_profile_id: str
    filter_profile_id: str
    tracking_profile_id: str
    parameter_values: Mapping[str, Any]
    filter_values: Mapping[str, Any]
    tracking_values: Mapping[str, Any]
    source_files: tuple[str, ...]
    snapshot_sha256: str
    unsupported_state_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "unsupported_state_ids": list(self.unsupported_state_ids),
            "recipe_id": self.recipe_id,
            "plugin_name": self.plugin_name,
            "runtime_mode": self.runtime_mode,
            "execution_mode": self.execution_mode,
            "manifest_id": self.manifest_id,
            "implementation": self.implementation,
            "parameter_profile_id": self.parameter_profile_id,
            "filter_profile_id": self.filter_profile_id,
            "tracking_profile_id": self.tracking_profile_id,
            "parameter_values": deep_thaw(self.parameter_values),
            "filter_values": deep_thaw(self.filter_values),
            "tracking_values": deep_thaw(self.tracking_values),
            "source_files": list(self.source_files),
            "snapshot_sha256": self.snapshot_sha256,
        }
