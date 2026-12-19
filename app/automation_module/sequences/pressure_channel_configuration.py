"""Channel-neutral authoring metadata for pressure workflow schema v3.

Schema v3 retains historical oil/water fields for legacy compatibility.
Explicit channel maps carry generic 1--4 channel targets through authoring,
run admission and execution; display names never select control semantics.
"""

from __future__ import annotations

import json
import math
import os
import re
import uuid
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CHANNEL_CONFIGURATION_METADATA_KEY = "pressure_channel_configuration"
CHANNEL_TARGETS_METADATA_KEY = "pressure_targets_mbar"
CHANNEL_BASIS_METADATA_KEY = "pressure_basis_mbar"
CHANNEL_CONFIGURATION_VERSION = 1
CHANNEL_PROFILE_SCHEMA_VERSION = 1
MIN_PRESSURE_CHANNELS = 1
MAX_PRESSURE_CHANNELS = 4

_CHANNEL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class PressureChannelDefinition:
    channel_id: str
    display_name: str
    color: str
    runtime_role: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "channel_id": self.channel_id,
            "display_name": self.display_name,
            "color": self.color,
            "runtime_role": self.runtime_role,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PressureChannelDefinition:
        return cls(
            channel_id=str(data.get("channel_id") or "").strip().lower(),
            display_name=str(data.get("display_name") or "").strip(),
            color=str(data.get("color") or "").strip().lower(),
            runtime_role=str(data.get("runtime_role") or "").strip().lower(),
        )


@dataclass(frozen=True)
class PressureChannelConfiguration:
    channels: tuple[PressureChannelDefinition, ...]
    profile_name: str = ""
    version: int = CHANNEL_CONFIGURATION_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": int(self.version),
            "profile_name": str(self.profile_name or ""),
            "channels": [channel.to_dict() for channel in self.channels],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PressureChannelConfiguration:
        channels = tuple(
            PressureChannelDefinition.from_dict(item)
            for item in list(data.get("channels") or [])
            if isinstance(item, Mapping)
        )
        result = cls(
            version=int(data.get("version", CHANNEL_CONFIGURATION_VERSION)),
            profile_name=str(data.get("profile_name") or "").strip(),
            channels=channels,
        )
        validate_channel_configuration(result)
        return result


def default_channel_configuration() -> PressureChannelConfiguration:
    return PressureChannelConfiguration(
        profile_name="Oil / Water",
        channels=(
            PressureChannelDefinition("oil", "Oil", "#e6a24d", "oil"),
            PressureChannelDefinition("water", "Water", "#55bfe7", "water"),
        ),
    )


def validate_channel_configuration(
    configuration: PressureChannelConfiguration,
) -> None:
    if int(configuration.version) != CHANNEL_CONFIGURATION_VERSION:
        raise ValueError("unsupported pressure-channel configuration version")
    count = len(configuration.channels)
    if count < MIN_PRESSURE_CHANNELS or count > MAX_PRESSURE_CHANNELS:
        raise ValueError("pressure workflows require 1 to 4 channels")
    ids: set[str] = set()
    names: set[str] = set()
    roles: set[str] = set()
    for channel in configuration.channels:
        if not _CHANNEL_ID_PATTERN.fullmatch(channel.channel_id):
            raise ValueError(
                f"invalid pressure channel ID '{channel.channel_id}'; use lowercase letters, digits and underscores"
            )
        if channel.channel_id in ids:
            raise ValueError(f"duplicate pressure channel ID: {channel.channel_id}")
        ids.add(channel.channel_id)
        name_key = channel.display_name.casefold()
        if not name_key:
            raise ValueError("pressure channel names cannot be empty")
        if name_key in names:
            raise ValueError(f"duplicate pressure channel name: {channel.display_name}")
        names.add(name_key)
        if not _COLOR_PATTERN.fullmatch(channel.color):
            raise ValueError(
                f"pressure channel '{channel.channel_id}' colour must use #RRGGBB"
            )
        if channel.runtime_role:
            if channel.runtime_role not in {"oil", "water"}:
                raise ValueError("runtime_role must be oil, water or empty")
            if channel.runtime_role in roles:
                raise ValueError(f"duplicate runtime role: {channel.runtime_role}")
            roles.add(channel.runtime_role)


def channel_configuration_from_metadata(
    metadata: Mapping[str, Any] | None,
) -> PressureChannelConfiguration:
    raw = dict(metadata or {}).get(CHANNEL_CONFIGURATION_METADATA_KEY)
    if raw is None:
        return default_channel_configuration()
    if not isinstance(raw, Mapping):
        raise TypeError(f"{CHANNEL_CONFIGURATION_METADATA_KEY} must be an object")
    return PressureChannelConfiguration.from_dict(raw)


def explicit_channel_configuration_from_metadata(
    metadata: Mapping[str, Any] | None,
) -> PressureChannelConfiguration | None:
    """Return only an explicitly stored, versioned channel configuration."""

    raw = dict(metadata or {}).get(CHANNEL_CONFIGURATION_METADATA_KEY)
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise TypeError(f"{CHANNEL_CONFIGURATION_METADATA_KEY} must be an object")
    return PressureChannelConfiguration.from_dict(raw)


def store_channel_configuration(
    metadata: MutableMapping[str, Any],
    configuration: PressureChannelConfiguration,
) -> None:
    validate_channel_configuration(configuration)
    metadata[CHANNEL_CONFIGURATION_METADATA_KEY] = configuration.to_dict()


def normalized_pressure_map(
    values: Mapping[str, Any],
    configuration: PressureChannelConfiguration,
    *,
    label: str,
) -> dict[str, float]:
    if set(values) != {channel.channel_id for channel in configuration.channels}:
        raise ValueError(f'{label} must cover exactly the configured channels')
    result: dict[str, float] = {}
    for channel in configuration.channels:
        if channel.channel_id not in values:
            raise ValueError(f"{label} is missing channel '{channel.display_name}'")
        try:
            raw = float(values[channel.channel_id])
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"{label} for '{channel.display_name}' must be numeric"
            ) from exc
        if not math.isfinite(raw):
            raise ValueError(f"{label} for '{channel.display_name}' must be finite")
        rounded = round(raw, 1)
        if not math.isclose(raw, rounded, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(
                f"{label} for '{channel.display_name}' must use at most one decimal place"
            )
        result[channel.channel_id] = rounded
    return result


def compatibility_values(
    configuration: PressureChannelConfiguration,
    values: Mapping[str, Any],
    *,
    fallback_oil: float = 0.0,
    fallback_water: float = 0.0,
) -> tuple[float, float]:
    by_role = {
        channel.runtime_role: channel.channel_id
        for channel in configuration.channels
        if channel.runtime_role
    }
    oil_id = by_role.get("oil")
    water_id = by_role.get("water")
    oil = float(values[oil_id]) if oil_id and oil_id in values else float(fallback_oil)
    water = (
        float(values[water_id])
        if water_id and water_id in values
        else float(fallback_water)
    )
    return round(oil, 1), round(water, 1)


def target_pressures_from_metadata(
    metadata: Mapping[str, Any] | None,
    configuration: PressureChannelConfiguration,
    *,
    fallback_oil: float,
    fallback_water: float,
) -> dict[str, float]:
    raw = dict(metadata or {}).get(CHANNEL_TARGETS_METADATA_KEY)
    if isinstance(raw, Mapping):
        return normalized_pressure_map(raw, configuration, label="pressure target")
    if not legacy_oil_water_configuration(configuration):
        raise ValueError('An explicit pressure map is required for non-legacy channels')
    by_role = {
        channel.runtime_role: channel.channel_id
        for channel in configuration.channels
        if channel.runtime_role
    }
    result = {channel.channel_id: 0.0 for channel in configuration.channels}
    if by_role.get("oil"):
        result[by_role["oil"]] = float(fallback_oil)
    if by_role.get("water"):
        result[by_role["water"]] = float(fallback_water)
    return result


def basis_pressures_from_metadata(
    metadata: Mapping[str, Any] | None,
    configuration: PressureChannelConfiguration,
    *,
    fallback_oil: float,
    fallback_water: float,
) -> dict[str, float]:
    raw = dict(metadata or {}).get(CHANNEL_BASIS_METADATA_KEY)
    if isinstance(raw, Mapping):
        return normalized_pressure_map(raw, configuration, label="basis pressure")
    return target_pressures_from_metadata(
        {},
        configuration,
        fallback_oil=fallback_oil,
        fallback_water=fallback_water,
    )


def store_basis_pressures(
    metadata: MutableMapping[str, Any],
    configuration: PressureChannelConfiguration,
    values: Mapping[str, Any],
) -> dict[str, float]:
    normalized = normalized_pressure_map(values, configuration, label="basis pressure")
    metadata[CHANNEL_BASIS_METADATA_KEY] = normalized
    return normalized


def store_target_pressures(
    metadata: MutableMapping[str, Any],
    configuration: PressureChannelConfiguration,
    values: Mapping[str, Any],
) -> dict[str, float]:
    normalized = normalized_pressure_map(values, configuration, label="pressure target")
    metadata[CHANNEL_TARGETS_METADATA_KEY] = normalized
    return normalized


def runtime_channel_block_reason(configuration: PressureChannelConfiguration) -> str:
    try:
        validate_channel_configuration(configuration)
    except (TypeError, ValueError) as exc:
        return str(exc)
    return ''


def legacy_oil_water_configuration(configuration: PressureChannelConfiguration) -> bool:
    return (len(configuration.channels) == 2 and
            {c.channel_id: c.runtime_role for c in configuration.channels} == {'oil': 'oil', 'water': 'water'})


def save_channel_profile(
    path: str | Path,
    configuration: PressureChannelConfiguration,
) -> Path:
    validate_channel_configuration(configuration)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    payload = {
        "schema_version": CHANNEL_PROFILE_SCHEMA_VERSION,
        "pressure_channel_configuration": configuration.to_dict(),
    }
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return target


def load_channel_profile(path: str | Path) -> PressureChannelConfiguration:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise TypeError("pressure-channel profile must contain an object")
    if int(payload.get("schema_version", 0)) != CHANNEL_PROFILE_SCHEMA_VERSION:
        raise ValueError("unsupported pressure-channel profile schema version")
    raw = payload.get("pressure_channel_configuration")
    if not isinstance(raw, Mapping):
        raise TypeError("pressure-channel profile is missing its configuration")
    return PressureChannelConfiguration.from_dict(raw)


def configuration_with_count(
    count: int,
    *,
    profile_name: str = "",
) -> PressureChannelConfiguration:
    palette = ("#e6a24d", "#55bfe7", "#9f86e8", "#63c692")
    defaults = (("oil", "Oil", "oil"), ("water", "Water", "water"))
    channels: list[PressureChannelDefinition] = []
    for index in range(int(count)):
        if index < len(defaults):
            channel_id, name, role = defaults[index]
        else:
            channel_id, name, role = f"channel_{index + 1}", f"Channel {index + 1}", ""
        channels.append(
            PressureChannelDefinition(channel_id, name, palette[index], role)
        )
    result = PressureChannelConfiguration(tuple(channels), profile_name=profile_name)
    validate_channel_configuration(result)
    return result


__all__ = [
    "CHANNEL_BASIS_METADATA_KEY",
    "CHANNEL_CONFIGURATION_METADATA_KEY",
    "CHANNEL_TARGETS_METADATA_KEY",
    "MAX_PRESSURE_CHANNELS",
    "MIN_PRESSURE_CHANNELS",
    "PressureChannelConfiguration",
    "PressureChannelDefinition",
    "basis_pressures_from_metadata",
    "channel_configuration_from_metadata",
    "compatibility_values",
    "configuration_with_count",
    "default_channel_configuration",
    "explicit_channel_configuration_from_metadata",
    "load_channel_profile",
    "normalized_pressure_map",
    "runtime_channel_block_reason",
    "save_channel_profile",
    "store_basis_pressures",
    "store_channel_configuration",
    "store_target_pressures",
    "target_pressures_from_metadata",
    "validate_channel_configuration",
]
