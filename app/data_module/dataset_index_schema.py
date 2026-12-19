# -*- coding: utf-8 -*-
"""Small helpers for append-only dataset index schema evolution.

optional only reserves human annotation columns. It deliberately does not rename
historical live/offline columns such as `freq_hz` vs `seq_hz`.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Iterable, List, Sequence
from uuid import uuid4


MANUAL_LABEL_FIELDS = [
    "manual_droplet_state_label",
    "manual_preferred_vision_cartridge",
]

ACQUISITION_PROVENANCE_FIELDS = [
    "droplet_generation_state_sequence",
    "vision_recipe_sequence",
    "vision_epoch_trace_ref",
    "measurement_availability",
    "interruption_reason",
]

SUPPLEMENT_LINEAGE_FIELDS = [
    "offline_supplemented",
    "offline_supplement_path",
]


def with_manual_label_fields(base_header: Iterable[str]) -> List[str]:
    """Return a header with optional human-label columns appended once."""
    header = [str(item) for item in base_header]
    for field in MANUAL_LABEL_FIELDS:
        if field not in header:
            header.append(field)
    for field in ACQUISITION_PROVENANCE_FIELDS:
        if field not in header:
            header.append(field)
    for field in SUPPLEMENT_LINEAGE_FIELDS:
        if field not in header:
            header.append(field)
    return header


def ensure_index_header(path: str | Path, base_header: Iterable[str]) -> List[str]:
    """
    Create or upgrade a macro index CSV header without discarding existing rows.

    The upgrade is intentionally append-only. Existing columns stay in their
    original order, and newly reserved manual-label fields are added at the end.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    expected_header = with_manual_label_fields(base_header)

    if not target.exists():
        _write_rows(target, [expected_header])
        return expected_header

    rows = _read_rows(target)
    if not rows:
        _write_rows(target, [expected_header])
        return expected_header

    current_header = [str(item) for item in rows[0]]
    # Keep the existing order and append every newly declared base/manual field.
    # This supports later schema additions without rewriting historical columns.
    upgraded_header = list(current_header)
    for field in expected_header:
        if field not in upgraded_header:
            upgraded_header.append(field)
    if upgraded_header == current_header:
        return current_header

    missing_fields = [field for field in upgraded_header if field not in current_header]
    max_surplus = max(
        [max(0, len(row) - len(current_header)) for row in rows[1:]] or [0]
    )
    if max_surplus:
        upgraded_header = [
            *upgraded_header,
            *[f"legacy_extra_{index}" for index in range(1, max_surplus + 1)],
        ]
    upgraded_rows = [upgraded_header]
    for row in rows[1:]:
        normalized = list(row[: len(current_header)])
        if len(normalized) < len(current_header):
            normalized.extend([""] * (len(current_header) - len(normalized)))
        normalized.extend([""] * len(missing_fields))
        # Preserve unexpected surplus cells under generated headers rather than
        # silently dropping operator-edited content.
        surplus = list(row[len(current_header) :])
        normalized.extend(surplus)
        if len(surplus) < max_surplus:
            normalized.extend([""] * (max_surplus - len(surplus)))
        upgraded_rows.append(normalized)

    _write_rows(target, upgraded_rows)
    return upgraded_header


def build_index_row(
    active_header: Iterable[str],
    base_header: Iterable[str],
    base_values: Iterable[object],
    extra_values=None,
) -> List[object]:
    """Align one writer row to the active CSV header, leaving future fields blank."""
    row_map = dict(zip([str(item) for item in base_header], list(base_values)))
    for field in MANUAL_LABEL_FIELDS:
        row_map.setdefault(field, "")
    row_map.setdefault("offline_supplemented", "false")
    row_map.setdefault("offline_supplement_path", "")
    row_map.update(dict(extra_values or {}))
    return [row_map.get(str(column), "") for column in active_header]


def backfill_index_field_from_point_metadata(
    path: str | Path,
    points_dir: str | Path,
    field: str,
    *,
    key_field: str = "seq_id",
    rebuild_existing: bool = False,
) -> int:
    """Project point metadata without guessing across repeated legacy sequence IDs."""

    target = Path(path)
    if not target.exists() or target.stat().st_size == 0:
        return 0
    rows = _read_rows(target)
    if not rows or field not in rows[0] or key_field not in rows[0]:
        return 0
    header = list(rows[0])
    field_index = header.index(field)
    key_index = header.index(key_field)
    projected = {}
    from data_module.point_layout import metadata_paths
    for metadata_path in metadata_paths(Path(points_dir).parent):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            continue
        key = str(metadata.get(key_field) or "").strip()
        value = str(metadata.get(field) or "").strip()
        if key and value:
            projected.setdefault(key, []).append(
                {
                    "value": value,
                    "video_refs": _reference_tokens(
                        metadata.get("source_video_ref")
                        or metadata.get("source_video_refs")
                    ),
                }
            )

    changed = 0
    upgraded = [header]
    for source_row in rows[1:]:
        row = list(source_row)
        if len(row) < len(header):
            row.extend([""] * (len(header) - len(row)))
        key = str(row[key_index] or "").strip()
        existing_value = str(row[field_index] or "").strip()
        if existing_value and not rebuild_existing:
            upgraded.append(row)
            continue
        selected_value = _select_projected_value(
            projected.get(key, []),
            _row_reference_tokens(header, row),
        )
        replacement = selected_value if selected_value else (
            "" if rebuild_existing else existing_value
        )
        if replacement != existing_value:
            row[field_index] = replacement
            changed += 1
        upgraded.append(row)
    if changed:
        _write_rows(target, upgraded)
    return changed


def _read_rows(path: Path) -> List[List[str]]:
    with path.open("r", newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def _write_rows(path: Path, rows: Sequence[Sequence[object]]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _reference_tokens(value) -> set[str]:
    parts = value if isinstance(value, (list, tuple, set)) else str(value or "").split(";")
    return {
        Path(str(part).strip()).name.casefold()
        for part in parts
        if str(part or "").strip()
    }


def _row_reference_tokens(header, row) -> set[str]:
    row_map = dict(zip(header, row))
    tokens = set()
    for field in ("video_file", "video_name", "source_video_ref"):
        tokens.update(_reference_tokens(row_map.get(field)))
    return tokens


def _select_projected_value(candidates, row_refs) -> str:
    if not candidates:
        return ""
    matched = [
        candidate
        for candidate in candidates
        if row_refs and row_refs.intersection(candidate["video_refs"])
    ]
    considered = matched or candidates
    values = {str(candidate["value"]) for candidate in considered}
    return values.pop() if len(values) == 1 else ""
