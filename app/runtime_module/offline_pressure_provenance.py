"""Explicit pressure-transition provenance for offline replay."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Mapping
from pathlib import Path
from data_module.point_layout import point_directory
from typing import Optional, Tuple


PressurePair = Tuple[float, float]


def parse_optional_pressure_pair(text: str) -> Optional[PressurePair]:
    """Parse ``oil,water``; a blank value deliberately means unknown."""

    value = str(text or "").strip()
    if not value:
        return None
    parts = [part.strip() for part in value.replace("，", ",").split(",")]
    if len(parts) != 2 or not all(parts):
        raise ValueError('Before-transition pressure requires both oil and water values, for example 90,90.')
    pair = (float(parts[0]), float(parts[1]))
    if not all(math.isfinite(item) for item in pair):
        raise ValueError('Before-transition pressures must be finite numbers.')
    return pair


def explicit_before_pair_from_mapping(row: Mapping) -> Optional[PressurePair]:
    """Read only explicit v2 before-pressure columns from an index row."""

    oil = _finite_or_none(row.get("oil_target_before_mbar"))
    water = _finite_or_none(row.get("water_target_before_mbar"))
    if oil is None and water is None:
        return None
    if oil is None or water is None:
        raise ValueError('Source index has incomplete before-transition pressure evidence; automatic filling is rejected.')
    return oil, water


def resolve_v2_transition_for_video(dataset_root, video_path) -> Optional[dict]:
    """Resolve one exact v2 point/video join, or return unknown when absent."""

    root = Path(dataset_root)
    index_path = root / "dataset_index_v2.csv"
    if not index_path.is_file():
        return None
    target_path = Path(video_path).resolve()
    matches = []
    with index_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            point_id = str(row.get("point_id") or "").strip()
            metadata_path = point_directory(root, point_id) / "point_metadata.json" if point_id else root / "missing"
            if not point_id or not metadata_path.is_file():
                continue
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            refs = [str(metadata.get("source_video_ref") or "")]
            refs.extend(
                str(item)
                for item in dict(metadata.get("assets") or {}).get(
                    "source_video_refs", []
                )
            )
            if any(_source_ref_matches(part, target_path, root) for item in refs if item for part in item.split(";")):
                matches.append((row, metadata_path))
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError(
            f'The v2 index contains {len(matches)} points referencing the same video; automatic pressure-evidence selection is rejected.'
        )

    row, metadata_path = matches[0]
    metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
    if metadata.get('pressure_data_profile') == 'channels-v1':
        from automation_module.sequences.pressure_channel_configuration import PressureChannelConfiguration, normalized_pressure_map
        config = PressureChannelConfiguration.from_dict(metadata['pressure_channel_configuration'])
        targets = normalized_pressure_map(metadata.get('pressure_targets_mbar'), configuration=config, label="offline pressure")
        before = metadata.get('pressure_before_mbar') or {}
        if before:
            before = normalized_pressure_map(before, configuration=config, label="offline pressure")
        trace = str(metadata.get('channel_pressure_trace_ref') or '')
        if trace and not Path(trace).is_absolute():
            trace = str((root / trace).resolve())
        return dict(pressure_data_profile='channels-v1', channel_pressure_context={
            'pressure_data_profile': 'channels-v1',
            'pressure_channel_configuration': config.to_dict(),
            'physical_pressure_channels': dict(metadata.get('physical_pressure_channels') or {}),
            'pressure_targets_mbar': targets, 'pressure_before_mbar': before,
            'channel_pressure_trace_ref': trace,
            'source_pressure_point_ref': str(metadata_path.resolve())},
            source_ref=f"{index_path.resolve()}::{row.get('point_id', '')}",
            point_metadata_path=str(metadata_path.resolve()))
    transition_from = explicit_before_pair_from_mapping(row)
    oil_after = _finite_or_none(row.get("oil_target_after_mbar"))
    water_after = _finite_or_none(row.get("water_target_after_mbar"))
    if oil_after is None or water_after is None:
        raise ValueError('The v2 index has incomplete after-transition pressure evidence.')
    return {
        "transition_from": transition_from,
        "transition_after": (oil_after, water_after),
        "source_ref": f"{index_path.resolve()}::{row.get('point_id', '')}",
        "point_metadata_path": str(metadata_path.resolve()),
    }


def build_pressure_transition_provenance(
    transition_from: Optional[PressurePair],
    *,
    source: str,
    source_ref: str = "",
) -> dict:
    """Build truthful metadata without reconstructing missing pressure history."""

    normalized_source = str(source or "unknown")
    if transition_from is None:
        normalized_source = "unknown"
    else:
        transition_from = _validate_pressure_pair(transition_from)
    return {
        "pressure_transition_provenance": normalized_source,
        "pressure_transition_source_ref": str(source_ref or ""),
        "pressure_transition_before_oil_mbar": (
            "" if transition_from is None else float(transition_from[0])
        ),
        "pressure_transition_before_water_mbar": (
            "" if transition_from is None else float(transition_from[1])
        ),
    }


def _finite_or_none(value) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError('Pressure evidence must contain finite numbers.')
    return parsed


def _validate_pressure_pair(value) -> PressurePair:
    try:
        oil, water = value
        pair = float(oil), float(water)
    except (TypeError, ValueError):
        raise ValueError('Pressure evidence requires both oil and water values.')
    if not all(math.isfinite(item) for item in pair):
        raise ValueError('Pressure evidence must contain finite numbers.')
    return pair


def _source_ref_matches(source_ref: str, target_path: Path, root: Path) -> bool:
    ref = Path(str(source_ref))
    return (ref if ref.is_absolute() else root / ref).resolve() == target_path
