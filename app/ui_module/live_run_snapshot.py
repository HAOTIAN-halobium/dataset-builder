"""Toolkit-neutral immutable projection consumed by the Desktop shell."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any
import math

from automation_module.sequences.pressure_channel_configuration import (
    PressureChannelConfiguration,
    validate_channel_configuration,
)

LIVE_RUN_SNAPSHOT_SCHEMA = "desktop.live-run-snapshot.v1"
_MAPPING_SECTIONS = (
    "identity",
    "workflow",
    "hardware",
    "plan",
    "acquisition",
    "vision",
    "recording",
    "presentation_health",
    "evidence",
)
_SEQUENCE_SECTIONS = ("faults", "commands")


class LiveRunSnapshotContractError(ValueError):
    """Raised when a presentation snapshot cannot satisfy the S1 boundary."""


def validate_command_state(value: Mapping[str, Any]) -> None:
    """Do not turn malformed command availability into a successful UI default."""
    if not isinstance(value, Mapping):
        raise LiveRunSnapshotContractError('command must be a mapping')
    command_id = value.get('command_id')
    if not isinstance(command_id, str) or not command_id.strip():
        raise LiveRunSnapshotContractError('command_id must be a non-empty string')
    if not isinstance(value.get('available'), bool):
        raise LiveRunSnapshotContractError(f'{command_id}: available must be boolean')
    pending = value.get('pending_command_id')
    if pending is not None and (isinstance(pending, bool) or not isinstance(pending, int) or pending < 0):
        raise LiveRunSnapshotContractError(f'{command_id}: invalid pending_command_id')
    for field in ('reason', 'guard_state'):
        if field in value and not isinstance(value[field], str):
            raise LiveRunSnapshotContractError(f'{command_id}: {field} must be a string')


def project_pressure_channels(
    configuration: PressureChannelConfiguration,
    runtime_channels: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    """Join runtime readings to the schema-v3 logical-channel presentation.

    Display names and colours are owned exclusively by the shared pressure
    channel configuration. Runtime data may supply only live mapping and
    measurement fields; it cannot override authoring identity or colour.
    """

    validate_channel_configuration(configuration)
    by_id: dict[str, Mapping[str, Any]] = {}
    for raw_channel in runtime_channels:
        logical_id = str(raw_channel.get("logical_id") or "").strip().lower()
        if not logical_id:
            raise LiveRunSnapshotContractError(
                "runtime pressure channel is missing logical_id"
            )
        if logical_id in by_id:
            raise LiveRunSnapshotContractError(
                f"duplicate runtime pressure channel: {logical_id}"
            )
        by_id[logical_id] = raw_channel

    configured_ids = {channel.channel_id for channel in configuration.channels}
    unknown = sorted(set(by_id) - configured_ids)
    if unknown:
        raise LiveRunSnapshotContractError(
            "runtime pressure channels are absent from the shared configuration: "
            + ", ".join(unknown)
        )

    projected: list[dict[str, Any]] = []
    for channel in configuration.channels:
        runtime = by_id.get(channel.channel_id, {})
        projected.append(
            {
                "logical_id": channel.channel_id,
                "display_name": channel.display_name,
                "color": channel.color,
                "unit": "mbar",
                "physical_index": runtime.get("physical_index"),
                "physical_channel_id": runtime.get("physical_channel_id"),
                "physical_name": runtime.get("physical_name"),
                "controller_id": runtime.get("controller_id"),
                "target": runtime.get("target"),
                "actual": runtime.get("actual"),
                "execution_supported": bool(
                    runtime.get("execution_supported", False)
                ),
            }
        )
    return tuple(projected)


def project_generation_state_view_model(
    view_model: Mapping[str, Any],
) -> dict[str, Any]:
    """Project the established selector view model without changing its semantics.

    The selector/runtime remain authoritative for option identity, availability,
    label-only behavior, recipe state and failure state.  This adapter only
    normalizes those existing fields for LiveRunSnapshot presentation.
    """

    if not isinstance(view_model, Mapping):
        raise LiveRunSnapshotContractError(
            "generation-state view model must be a mapping"
        )
    projected_options: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    raw_options = view_model.get("options")
    if raw_options is None:
        raw_options = ()
    if not isinstance(raw_options, Sequence) or isinstance(
        raw_options, (str, bytes, bytearray)
    ):
        raise LiveRunSnapshotContractError(
            "generation-state options must be a sequence"
        )
    for raw_option in raw_options:
        if not isinstance(raw_option, Mapping):
            raise LiveRunSnapshotContractError(
                "generation-state option must be a mapping"
            )
        state_id = str(raw_option.get("state_id") or "").strip()
        if not state_id or state_id in seen_ids:
            raise LiveRunSnapshotContractError(
                "generation-state option IDs must be non-empty and unique"
            )
        seen_ids.add(state_id)
        mapping = raw_option.get("mapping")
        mapping = dict(mapping) if isinstance(mapping, Mapping) else {}
        projected_options.append(
            {
                "state_id": state_id,
                "display_name_zh": str(
                    raw_option.get("display_name_zh") or state_id
                ),
                "short_alias": str(raw_option.get("short_alias") or state_id),
                "display_order": int(raw_option.get("display_order") or 0),
                "mapping": mapping,
                "warning": bool(raw_option.get("warning", False)),
            }
        )
    return {
        "point_id": str(view_model.get("point_id") or ""),
        "phase": str(view_model.get("phase") or "unavailable"),
        "selected_state_id": str(view_model.get("selected_state_id") or ""),
        "active_state_id": str(view_model.get("active_state_id") or ""),
        "active_recipe_id": str(view_model.get("active_recipe_id") or ""),
        "runtime_recipe_id": str(view_model.get("runtime_recipe_id") or ""),
        "pressure_ready": bool(view_model.get("pressure_ready", False)),
        "timed_observation_sec": view_model.get("timed_observation_sec"),
        "timed_remaining_sec": view_model.get("timed_remaining_sec"),
        "failure": str(view_model.get("failure") or ""),
        "data_accepted": bool(view_model.get("data_accepted", False)),
        "can_select": bool(view_model.get("can_select", False)),
        "can_confirm": bool(view_model.get("can_confirm", False)),
        "can_cancel_switch": bool(
            view_model.get("can_cancel_switch", False)
        ),
        "label_only_mode": bool(view_model.get("label_only_mode", False)),
        "selection_status_message": str(
            view_model.get("selection_status_message") or ""
        ),
        "options": projected_options,
    }


def _freeze(value: Any) -> Any:
    # Snapshot leaves are mostly JSON scalars. Avoid two abstract-container
    # checks for every scalar in every pressure step on each video update.
    if type(value) in (str, int, float, bool, type(None), bytes, bytearray):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class LiveRunSnapshot:
    """Deeply read-only wrapper around a schema-v1 snapshot mapping."""

    revision: int
    captured_monotonic_sec: float
    payload: Mapping[str, Any]

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> LiveRunSnapshot:
        if not isinstance(value, Mapping):
            raise LiveRunSnapshotContractError("snapshot root must be a mapping")
        if value.get("schema_version") != LIVE_RUN_SNAPSHOT_SCHEMA:
            raise LiveRunSnapshotContractError("unsupported LiveRunSnapshot schema")
        revision = value.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise LiveRunSnapshotContractError("snapshot revision must be a non-negative integer")
        monotonic = value.get("captured_monotonic_sec")
        if isinstance(monotonic, bool) or not isinstance(monotonic, (int, float)):
            raise LiveRunSnapshotContractError("captured_monotonic_sec must be numeric")
        if not math.isfinite(float(monotonic)) or float(monotonic) < 0:
            raise LiveRunSnapshotContractError("captured_monotonic_sec must be finite and non-negative")
        for name in _MAPPING_SECTIONS:
            if not isinstance(value.get(name), Mapping):
                raise LiveRunSnapshotContractError(f"snapshot section {name!r} must be a mapping")
        for name in _SEQUENCE_SECTIONS:
            section = value.get(name)
            if not isinstance(section, Sequence) or isinstance(section, (str, bytes, bytearray)):
                raise LiveRunSnapshotContractError(f"snapshot section {name!r} must be a sequence")
        seen_commands: set[str] = set()
        for command in value['commands']:
            validate_command_state(command)
            identity = command['command_id'].strip()
            if identity in seen_commands:
                raise LiveRunSnapshotContractError(f'duplicate command_id: {identity}')
            seen_commands.add(identity)
        return cls(
            revision=revision,
            captured_monotonic_sec=float(monotonic),
            payload=_freeze(value),
        )

    def section(self, name: str) -> Mapping[str, Any]:
        value = self.payload.get(name)
        return value if isinstance(value, Mapping) else MappingProxyType({})

    def sequence(self, name: str) -> tuple[Any, ...]:
        value = self.payload.get(name)
        return value if isinstance(value, tuple) else ()

    def path(self, *keys: str, default: Any = None) -> Any:
        current: Any = self.payload
        for key in keys:
            if not isinstance(current, Mapping) or key not in current:
                return default
            current = current[key]
        return current


__all__ = [
    "LIVE_RUN_SNAPSHOT_SCHEMA",
    "LiveRunSnapshot",
    "LiveRunSnapshotContractError",
    "project_generation_state_view_model",
    "project_pressure_channels",
]
