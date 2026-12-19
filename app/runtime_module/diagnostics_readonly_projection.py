"""Plain-data projections for device-free Diagnostics/Maintenance views.

This module normalizes already supplied runtime status and retained evidence.
It never starts a producer, imports a device COMPONENT, opens a device, executes a
verifier or infers a causal/scientific conclusion.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RuntimeHealthRow:
    group: str
    metric: str
    value: str
    availability: str


@dataclass(frozen=True)
class RuntimeHealthProjection:
    source_state: str
    rows: tuple[RuntimeHealthRow, ...]
    limitations: tuple[str, ...]


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    label: str
    evidence_level: str
    source_path: str
    summary: str

    def __post_init__(self) -> None:
        for name, value in (
            ("evidence_id", self.evidence_id),
            ("label", self.label),
            ("evidence_level", self.evidence_level),
            ("source_path", self.source_path),
        ):
            if not value.strip():
                raise ValueError(f"{name} must not be empty")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> EvidenceRecord:
        return cls(
            evidence_id=str(value.get("evidence_id") or ""),
            label=str(value.get("label") or ""),
            evidence_level=str(value.get("evidence_level") or ""),
            source_path=str(value.get("source_path") or ""),
            summary=str(value.get("summary") or ""),
        )


@dataclass(frozen=True)
class EvidenceIndex:
    source_state: str
    records: tuple[EvidenceRecord, ...]
    skipped_count: int
    interpretation_boundary: str = (
        "This read-only index reports retained references and evidence labels only; "
        "it does not execute the referenced verifier or upgrade SIM evidence to HIL."
    )


_HEALTH_FIELDS = (
    ("Acquisition", "Running", ("acquisition", "running")),
    ("Acquisition", "FPS", ("acquisition", "fps")),
    ("Acquisition", "Frame stale", ("acquisition", "stale")),
    ("Acquisition", "Frame age (s)", ("acquisition", "frame_age_sec")),
    ("Acquisition", "Buffer", ("acquisition", "buffer_size")),
    ("Acquisition", "Buffer capacity", ("acquisition", "buffer_capacity")),
    ("Vision", "Running", ("vision", "running")),
    ("Vision", "FPS", ("vision", "fps")),
    ("Vision", "Plugin", ("vision", "plugin")),
    ("Vision", "Last error", ("vision", "last_error")),
    ("Recording", "UI active", ("recording", "ui_active")),
    ("Recording", "UI queue", ("recording", "ui_queue")),
    ("Recording", "UI dropped", ("recording", "ui_dropped")),
    ("Recording", "UI errors", ("recording", "ui_errors")),
    ("Recording", "RAW active", ("recording", "raw_active")),
    ("Recording", "RAW queue", ("recording", "raw_queue")),
    ("Recording", "RAW dropped", ("recording", "raw_dropped")),
    ("Recording", "RAW errors", ("recording", "raw_errors")),
)


def project_runtime_health(value: object) -> RuntimeHealthProjection:
    """Normalize one already supplied status mapping without calling a provider."""

    if value is None:
        payload: Mapping[str, Any] = {}
        source_state = "MISSING"
    elif not isinstance(value, Mapping):
        payload = {}
        source_state = "MALFORMED"
    else:
        supplied = value.get("runtime_status", value)
        payload = supplied if isinstance(supplied, Mapping) else {}
        source_state = "AVAILABLE"

    rows: list[RuntimeHealthRow] = []
    present_count = 0
    invalid_count = 0
    for group, metric, path in _HEALTH_FIELDS:
        current: object = payload
        available = True
        for key in path:
            if not isinstance(current, Mapping) or key not in current:
                available = False
                break
            current = current[key]
        if not available or current is None:
            rendered = "Not reported"
            availability = "NOT REPORTED"
        elif isinstance(current, (bool, int, float, str)):
            rendered = str(current)
            availability = "RETAINED"
            present_count += 1
        else:
            rendered = f"Unsupported {type(current).__name__}"
            availability = "MALFORMED"
            invalid_count += 1
        rows.append(RuntimeHealthRow(group, metric, rendered, availability))

    if source_state == "AVAILABLE":
        if invalid_count:
            source_state = "PARTIAL / MALFORMED"
        elif present_count < len(_HEALTH_FIELDS):
            source_state = "PARTIAL"

    return RuntimeHealthProjection(
        source_state=source_state,
        rows=tuple(rows),
        limitations=(
            "No provider, timer, worker or device is started by this projection.",
            "Displayed status is descriptive retained/plain data, not causal diagnosis.",
        ),
    )


def build_evidence_index(
    values: Iterable[object] | None,
) -> EvidenceIndex:
    """Build a bounded in-memory index from explicitly supplied references."""

    records: list[EvidenceRecord] = []
    skipped_count = 0
    if values is not None:
        for value in values:
            try:
                if isinstance(value, EvidenceRecord):
                    record = value
                elif isinstance(value, Mapping):
                    record = EvidenceRecord.from_mapping(value)
                else:
                    raise TypeError("evidence record must be a mapping")
            except (TypeError, ValueError):
                skipped_count += 1
                continue
            records.append(record)
    source_state = "AVAILABLE" if records else "MISSING"
    if skipped_count:
        source_state = "PARTIAL / MALFORMED" if records else "MALFORMED"
    return EvidenceIndex(
        source_state=source_state,
        records=tuple(records),
        skipped_count=skipped_count,
    )


__all__ = [
    "EvidenceIndex",
    "EvidenceRecord",
    "RuntimeHealthProjection",
    "RuntimeHealthRow",
    "build_evidence_index",
    "project_runtime_health",
]
