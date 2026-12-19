from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable, Mapping


PRESSURE_TELEMETRY_FILENAME = "pressure_trace_v2.csv"
PRESSURE_TELEMETRY_REQUIRED_FIELDS = [
    "schema_version",
    "run_id",
    "pressure_sample_id",
    "timestamp_utc_ns",
    "timestamp_monotonic_ns",
    "oil_target_mbar",
    "water_target_mbar",
    "oil_actual_mbar",
    "water_actual_mbar",
    "pressure_source_id",
    "pressure_sample_valid",
    "invalid_reason",
    "intake_mode",
    "auto_state",
    "sequence_step_id",
]
PRESSURE_TELEMETRY_READABLE_FIELDS = [
    "timestamp_local_iso",
    "elapsed_run_sec",
    "runtime_phase",
    "point_id",
    "seq_id",
    "oil_error_mbar",
    "water_error_mbar",
]
PRESSURE_TELEMETRY_HEADER = [
    *PRESSURE_TELEMETRY_REQUIRED_FIELDS,
    *PRESSURE_TELEMETRY_READABLE_FIELDS,
]


def pressure_telemetry_path(output_dir, *, run_id=None) -> Path:
    root = Path(output_dir)
    if run_id is None or not str(run_id).strip():
        return root / PRESSURE_TELEMETRY_FILENAME
    return root / "runs" / _safe_token(run_id) / PRESSURE_TELEMETRY_FILENAME


def ensure_pressure_telemetry_sidecar(output_dir, *, run_id=None) -> Path:
    target = pressure_telemetry_path(output_dir, run_id=run_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or target.stat().st_size == 0:
        _write_rows(target, [PRESSURE_TELEMETRY_HEADER])
    else:
        with target.open("r", newline="", encoding="utf-8-sig") as handle:
            existing_header = next(csv.reader(handle), [])
        if existing_header != PRESSURE_TELEMETRY_HEADER:
            raise ValueError(
                "pressure telemetry output schema differs from the active run schema"
            )
    return target


def append_pressure_telemetry_sample(path, sample: Mapping[str, object]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or target.stat().st_size == 0:
        _write_rows(target, [PRESSURE_TELEMETRY_HEADER])
    with target.open("a", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerow(
            [sample.get(field, "") for field in PRESSURE_TELEMETRY_HEADER]
        )


def read_pressure_telemetry_samples(path):
    target = Path(path)
    if not target.exists():
        return []
    with target.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return []
        missing = [
            field
            for field in PRESSURE_TELEMETRY_REQUIRED_FIELDS
            if field not in reader.fieldnames
        ]
        if missing:
            raise ValueError(
                "Incompatible pressure telemetry sidecar; missing fields: "
                + ", ".join(missing)
            )
        return [dict(row) for row in reader]


def _write_rows(path: Path, rows: Iterable[Iterable[object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows([list(row) for row in rows])


def _safe_token(value) -> str:
    source = str(value)
    safe = "".join(char if char.isalnum() or char in "_-" else "_" for char in source)
    return safe.strip("_") or "RUN_UNKNOWN"
