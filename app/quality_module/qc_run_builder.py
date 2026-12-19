"""Build conservative QC sidecars from existing dataset files."""

from __future__ import annotations

import csv
import json
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from data_module.pressure_telemetry_sidecar import (
    PRESSURE_TELEMETRY_FILENAME,
    PRESSURE_TELEMETRY_REQUIRED_FIELDS,
)

from .qc_asset_scanner import (
    extract_seq_id,
    read_csv_header,
    read_csv_rows,
    resolve_dataset_asset,
    split_asset_references,
)
from .qc_sidecar import write_qc_outputs
from .qc_vocabulary import (
    FLAG_SEVERITY_ERROR,
    QC_STATUS_FAILED_BASIC_INTEGRITY,
    QC_STATUS_PASSED_BASIC_INTEGRITY,
)


LIVE_INDEX_FILENAME = "dataset_index.csv"
OFFLINE_INDEX_FILENAME = "corrected_dataset_index.csv"

LIVE_MICRO_REQUIRED_COLUMNS = [
    "drop_index",
    "timestamp",
    "diameter_um",
    "flow_tag",
    "inst_hz",
    "pressure_window_valid",
    "pressure_trace_file",
]
OFFLINE_MICRO_REQUIRED_COLUMNS = [
    "drop_index",
    "video_time_sec",
    "diameter_um",
    "flow_tag",
    "inst_hz",
]

JsonDict = dict[str, Any]


def refresh_qc_for_dataset(dataset_dir: str | Path, index_filename: str | None = None) -> JsonDict:
    """Serialize every QC entry point and leave evidence of interrupted refresh."""
    from runtime_module.exclusive_application_mode import ExclusiveApplicationMode
    from runtime_module.storage_protection import atomic_document

    root = Path(dataset_dir)
    guard = ExclusiveApplicationMode("derived_qc", root / "qc" / "refresh.lock")
    if not guard.acquire():
        raise RuntimeError("QC refresh already running for this dataset; retry after it finishes")
    status_path = root / "qc" / "refresh_status.json"
    status = {"state": "running", "index_filename": index_filename,
              "started_at": time.time(), "source_commits_unchanged": True}
    try:
        atomic_document(status_path, status)
        try:
            result = _refresh_qc_for_dataset(root, index_filename)
        except Exception as exc:
            status.update(state="failed", error=f"{type(exc).__name__}: {exc}", finished_at=time.time())
            try:
                atomic_document(status_path, status)
            except OSError:
                pass  # The durable 'running' marker still means QC is incomplete.
            raise
        status.update(state="complete", finished_at=time.time())
        atomic_document(status_path, status)
        return result
    finally:
        guard.release()


def _refresh_qc_for_dataset(dataset_dir: str | Path, index_filename: str | None = None) -> JsonDict:
    """Refresh quality sidecar QC files for one dataset output folder."""
    dataset_root = Path(dataset_dir)
    selected_index = _select_index_file(dataset_root, index_filename)
    index_path = dataset_root / selected_index

    if not index_path.exists():
        return write_qc_outputs(
            dataset_root,
            [],
            index_filename=selected_index,
            run_flags=[
                _flag(
                    "missing_macro_index",
                    f"Macro index file was not found: {selected_index}",
                    {"path": str(index_path)},
                )
            ],
        )

    header, rows = read_csv_rows(index_path)
    mode = _detect_mode(selected_index, header)
    identity_queues = _load_v2_identity_queues(dataset_root)
    pressure_trace_inventory = _load_pressure_trace_inventory(dataset_root)
    point_reports = [
        _build_point_report(
            dataset_root,
            row,
            row_number,
            mode,
            identity_queues=identity_queues,
            pressure_trace_inventory=pressure_trace_inventory,
        )
        for row_number, row in enumerate(rows, start=2)
    ]
    return write_qc_outputs(
        dataset_root,
        point_reports,
        index_filename=selected_index,
        run_flags=[],
    )


def _select_index_file(dataset_root: Path, index_filename: str | None) -> str:
    if index_filename:
        return index_filename
    if (dataset_root / LIVE_INDEX_FILENAME).exists():
        return LIVE_INDEX_FILENAME
    if (dataset_root / OFFLINE_INDEX_FILENAME).exists():
        return OFFLINE_INDEX_FILENAME
    return LIVE_INDEX_FILENAME


def _detect_mode(index_filename: str, header: list[str]) -> str:
    if index_filename == OFFLINE_INDEX_FILENAME or "micro_csv_file" in header:
        return "offline"
    return "live"


def _build_point_report(
    dataset_root: Path,
    row: JsonDict,
    row_number: int,
    mode: str,
    *,
    identity_queues: dict[str, deque[JsonDict]] | None = None,
    pressure_trace_inventory: dict[str, JsonDict] | None = None,
) -> JsonDict:
    seq_id = _seq_id_for_row(row, row_number, mode)
    identity = _resolve_point_identity(
        row,
        row_number,
        seq_id,
        identity_queues=identity_queues,
    )
    total_droplets = _int_or_zero(row.get("total_droplets"))
    flags: list[JsonDict] = []
    assets = {
        "micro_csv": _micro_csv_asset(dataset_root, row, seq_id, total_droplets, mode, flags),
        "pressure_trace": _pressure_trace_asset(
            dataset_root,
            identity,
            total_droplets,
            mode,
            flags,
            pressure_trace_inventory=pressure_trace_inventory,
        ),
    }
    # Absence of retained evidence media is separate from acquisition failure.
    evidence = dict(row)
    if identity.get('identity_source') != 'legacy_row_fallback':
        from data_module.point_layout import point_directory
        metadata = point_directory(dataset_root, identity['point_id']) / 'point_metadata.json'
        if metadata.is_file():
            try:
                evidence.update(json.loads(metadata.read_text(encoding='utf-8')))
            except (OSError, TypeError, ValueError):
                flags.append(_flag('unreadable_point_metadata', 'Point metadata could not be read.'))
    assets.update(_optional_video_assets(dataset_root, evidence))
    status = str(evidence.get('record_status') or '').lower()
    if (status.startswith(('interrupted', 'aborted')) or status in {'operator_early_finalized', 'failed', 'recording_failed', 'steady_final150_incomplete'}):
        flags.append(_flag('acquisition_incomplete', 'The acquisition was interrupted or ended early.',
                           {'record_status': status, 'interruption_reason': evidence.get('interruption_reason', '')}))
    for stream, result in (evidence.get('recording_result') or {}).items():
        if result.get('requested') is False:
            continue
        recorded = result.get('status') or {}
        writer = recorded.get('last_recording_status') or recorded.get('writer_status') or recorded
        errors = []
        for source in (recorded, writer):
            fault = source.get('fault') or {}
            errors.extend(str(value) for value in (source.get('last_error'), source.get('last_cleanup_error'),
                          source.get('status_error'), fault.get('message')) if value)
        if errors or writer.get('state') in {'failed', 'fault', 'error'}:
            flags.append(_flag('recording_failure', 'Recording failed during acquisition.',
                               {'stream': stream, 'state': writer.get('state'), 'errors': list(dict.fromkeys(errors))}))
    qc_status = QC_STATUS_FAILED_BASIC_INTEGRITY if flags else QC_STATUS_PASSED_BASIC_INTEGRITY

    return {
        **identity,
        "seq_id": seq_id,
        "source_row": row_number,
        "execution_mode": mode,
        "qc_status": qc_status,
        "total_droplets": total_droplets,
        "manual_labels": {
            "droplet_generation_state": row.get("droplet_generation_state", ""),
            "preferred_vision_cartridge": row.get("preferred_vision_cartridge", ""),
            "annotation_status": _annotation_status(row),
            "note": "Missing manual labels are intentionally not treated as QC warnings in quality.",
        },
        "assets": assets,
        "flags": flags,
    }


def _load_v2_identity_queues(dataset_root: Path) -> dict[str, deque[JsonDict]]:
    """Load append-order Dataset v2 identities for legacy-index row joins."""

    path = dataset_root / "dataset_index_v2.csv"
    queues: dict[str, deque[JsonDict]] = defaultdict(deque)
    if not path.is_file():
        return queues
    try:
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                seq_id = str(row.get("seq_id") or "").strip()
                run_id = str(row.get("run_id") or "").strip()
                point_id = str(row.get("point_id") or "").strip()
                if seq_id and run_id and point_id:
                    queues[seq_id].append(
                        {
                            "run_id": run_id,
                            "point_id": point_id,
                            "identity_source": "dataset_v2_index",
                        }
                    )
    except (OSError, csv.Error):
        return defaultdict(deque)
    return queues


def _load_pressure_trace_inventory(dataset_root: Path) -> dict[str, JsonDict]:
    """Read each canonical pressure trace once and index real samples by run."""

    candidates = [dataset_root / PRESSURE_TELEMETRY_FILENAME]
    candidates.extend(
        sorted((dataset_root / "runs").glob(f"*/{PRESSURE_TELEMETRY_FILENAME}"))
    )
    inventory: dict[str, JsonDict] = {}
    required = list(PRESSURE_TELEMETRY_REQUIRED_FIELDS)
    for path in candidates:
        if not path.is_file():
            continue
        try:
            with path.open("r", newline="", encoding="utf-8-sig") as handle:
                reader = csv.DictReader(handle)
                header = list(reader.fieldnames or [])
                missing = [field for field in required if field not in header]
                grouped: dict[str, JsonDict] = {}
                if path.parent.parent.name == "runs":
                    grouped[path.parent.name] = {
                        "sample_count": 0,
                        "valid_sample_count": 0,
                    }
                if not missing:
                    for row in reader:
                        run_id = str(row.get("run_id") or "").strip()
                        if not run_id:
                            continue
                        summary = grouped.setdefault(
                            run_id,
                            {"sample_count": 0, "valid_sample_count": 0},
                        )
                        summary["sample_count"] += 1
                        if str(row.get("pressure_sample_valid") or "").upper() == "TRUE":
                            summary["valid_sample_count"] += 1
                for run_id, summary in grouped.items():
                    inventory[run_id] = {
                        "path": _relative_path(path, dataset_root),
                        "required_columns": required,
                        "columns": header,
                        "missing_columns": missing,
                        "schema_ok": not missing,
                        **summary,
                    }
        except (OSError, UnicodeError, csv.Error):
            continue
    return inventory


def _resolve_point_identity(
    row: JsonDict,
    row_number: int,
    seq_id: str,
    *,
    identity_queues: dict[str, deque[JsonDict]] | None,
) -> JsonDict:
    run_id = str(row.get("run_id") or "").strip()
    point_id = str(row.get("point_id") or "").strip()
    if run_id and point_id:
        return {
            "run_id": run_id,
            "point_id": point_id,
            "identity_source": "source_index",
        }

    queue = (identity_queues or {}).get(seq_id)
    if queue:
        return dict(queue.popleft())

    # Historical indexes predate Dataset v2. Row identity is explicit so a
    # repeated SEQ token cannot overwrite another derived QC detail.
    fallback_run = "legacy_dataset"
    fallback_point = f"legacy_row_{int(row_number):06d}_{seq_id or 'SEQ_UNKNOWN'}"
    return {
        "run_id": fallback_run,
        "point_id": fallback_point,
        "identity_source": "legacy_row_fallback",
    }


def _seq_id_for_row(row: JsonDict, row_number: int, mode: str) -> str:
    if mode == "live":
        return str(row.get("seq_id") or f"ROW_{row_number:03d}").strip()
    return extract_seq_id(
        row.get("micro_csv_file"),
        row.get("video_name"),
        fallback=f"ROW_{row_number:03d}",
    )


def _micro_csv_asset(
    dataset_root: Path,
    row: JsonDict,
    seq_id: str,
    total_droplets: int,
    mode: str,
    flags: list[JsonDict],
) -> JsonDict:
    if total_droplets <= 0:
        return {"expected": False, "exists": False, "path": ""}

    if mode == "offline":
        filename = str(row.get("micro_csv_file") or "").strip()
        expected_path = (dataset_root / filename if filename and len(Path(filename).parts) > 1 else dataset_root / "sequences" / filename) if filename else dataset_root / "sequences"
        required_columns = OFFLINE_MICRO_REQUIRED_COLUMNS
    else:
        filename = f"{seq_id}.csv"
        expected_path = dataset_root / "sequences" / filename
        required_columns = LIVE_MICRO_REQUIRED_COLUMNS

    if mode == "live":
        from data_module.point_layout import resolve_sequence_table
        expected_path = resolve_sequence_table(dataset_root, seq_id) or expected_path
    exists = expected_path.exists()
    asset = {
        "expected": True,
        "exists": exists,
        "path": _relative_path(expected_path, dataset_root),
        "required_columns": required_columns,
        "schema_ok": False,
    }
    if not exists:
        flags.append(_flag("missing_micro_csv", "Expected micro CSV was not found.", asset))
        return asset

    header = read_csv_header(expected_path)
    missing_columns = [column for column in required_columns if column not in header]
    asset["columns"] = header
    asset["missing_columns"] = missing_columns
    asset["schema_ok"] = not missing_columns
    if missing_columns:
        flags.append(
            _flag(
                "micro_schema_mismatch",
                "Micro CSV is missing required columns.",
                {"path": asset["path"], "missing_columns": missing_columns},
            )
        )
    return asset


def _pressure_trace_asset(
    dataset_root: Path,
    identity: JsonDict,
    total_droplets: int,
    mode: str,
    flags: list[JsonDict],
    *,
    pressure_trace_inventory: dict[str, JsonDict] | None = None,
) -> JsonDict:
    if mode != "live" or total_droplets <= 0:
        return {"expected": False, "exists": False, "path": ""}

    run_id = str(identity.get("run_id") or "").strip()
    source = dict((pressure_trace_inventory or {}).get(run_id) or {})
    asset = {
        "expected": True,
        "exists": bool(source),
        "run_id": run_id,
        "path": str(source.get("path") or ""),
        "required_columns": list(PRESSURE_TELEMETRY_REQUIRED_FIELDS),
        "columns": list(source.get("columns") or []),
        "missing_columns": list(source.get("missing_columns") or []),
        "schema_ok": bool(source.get("schema_ok", False)),
        "sample_count": int(source.get("sample_count", 0) or 0),
        "valid_sample_count": int(source.get("valid_sample_count", 0) or 0),
    }
    if not source:
        flags.append(
            _flag(
                "missing_pressure_trace",
                "No canonical pressure samples were found for the point run.",
                asset,
            )
        )
        return asset
    if not asset["schema_ok"]:
        flags.append(
            _flag(
                "pressure_trace_schema_mismatch",
                "Canonical pressure trace is missing required columns.",
                {
                    "path": asset["path"],
                    "missing_columns": asset["missing_columns"],
                },
            )
        )
    elif asset["sample_count"] <= 0 or asset["valid_sample_count"] <= 0:
        flags.append(
            _flag(
                "empty_pressure_trace",
                "Canonical pressure trace has no valid samples for the point run.",
                asset,
            )
        )
    return asset


def _optional_video_assets(dataset_root: Path, row: JsonDict) -> JsonDict:
    groups = {'raw_video': [], 'ui_video': [], 'other_video': []}
    references = split_asset_references(row.get('video_file') or row.get('video_name'))
    references += list((row.get('assets') or {}).get('source_video_refs') or [])
    processed_ui = row.get('processed_ui_video_ref')
    if processed_ui:
        groups['ui_video'].append(str(processed_ui))
    declared_roles = {}
    for stream in ('ui', 'raw'):
        result = (row.get('recording_result') or {}).get(stream) or {}
        if result.get('requested') is not False and result.get('file'):
            declared_roles[str(result['file'])] = stream + '_video'
            references.append(str(result['file']))
    for reference in dict.fromkeys(references):
        if reference == processed_ui:
            continue
        name = Path(reference).name.upper()
        role = declared_roles.get(reference) or ('ui_video' if 'UI_' in name or '_UI.' in name else
                'raw_video' if 'RAW_' in name or '_RAW.' in name else 'other_video')
        groups[role].append(reference)
    assets = {}
    for role, references in groups.items():
        paths = [resolve_dataset_asset(dataset_root, ref) for ref in references]
        missing = [_relative_path(path, dataset_root) for path in paths if not path.is_file()]
        assets[role] = dict(required=False, expected=bool(paths), exists=bool(paths) and not missing,
                            path=';'.join(_relative_path(path, dataset_root) for path in paths),
                            missing_paths=missing,
                            retention_status='not_referenced' if not paths else 'missing' if missing else 'present')
    return assets


def _annotation_status(row: JsonDict) -> str:
    state = str(row.get("droplet_generation_state", "")).strip()
    cartridge = str(row.get("preferred_vision_cartridge", "")).strip()
    return "provided" if state or cartridge else "pending"


def _flag(code: str, message: str, evidence: JsonDict | None = None) -> JsonDict:
    return {
        "code": code,
        "severity": FLAG_SEVERITY_ERROR,
        "message": message,
        "evidence": evidence or {},
    }


def _int_or_zero(value: object) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def _relative_path(path: Path, dataset_root: Path) -> str:
    try:
        return str(path.relative_to(dataset_root)).replace("\\", "/")
    except ValueError:
        return str(path)
