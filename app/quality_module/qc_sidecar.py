"""Writers for quality QC sidecar files."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypedDict, cast

from .qc_vocabulary import (
    DISABLED_UNVALIDATED_CHECKS,
    QC_SCHEMA_VERSION,
    QC_STATUS_FAILED_BASIC_INTEGRITY,
    QC_STATUS_INSUFFICIENT_DATA,
    QC_STATUS_PASSED_BASIC_INTEGRITY,
)


QC_ROOT_NAME = "qc"
POINTS_DIR_NAME = "points"
JsonDict = dict[str, Any]


class QCOutputPaths(TypedDict):
    """Canonical filesystem locations generated for one dataset run."""

    dataset_dir: Path
    dataset_folder_name: str
    qc_dir: Path
    points_dir: Path
    qc_index_json: Path
    qc_index_csv: Path


def sanitize_dataset_folder_name(output_dir: str | Path) -> str:
    """Return a Windows-safe dataset folder name for qc/<dataset_name>/."""
    raw_name = Path(output_dir).resolve().name
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name).strip(" ._")
    return safe_name or "dataset_run"


def build_qc_output_paths(dataset_dir: str | Path) -> QCOutputPaths:
    """Build the canonical quality QC output paths for one dataset folder."""
    dataset_root = Path(dataset_dir)
    dataset_folder_name = sanitize_dataset_folder_name(dataset_root)
    qc_dir = dataset_root / QC_ROOT_NAME / dataset_folder_name
    points_dir = qc_dir / POINTS_DIR_NAME
    return {
        "dataset_dir": dataset_root,
        "dataset_folder_name": dataset_folder_name,
        "qc_dir": qc_dir,
        "points_dir": points_dir,
        "qc_index_json": qc_dir / "qc_index.json",
        "qc_index_csv": qc_dir / "qc_index.csv",
    }


def write_qc_outputs(
    dataset_dir: str | Path,
    point_reports: list[JsonDict],
    *,
    index_filename: str,
    run_flags: list[JsonDict] | None = None,
) -> JsonDict:
    """Write qc_index.json, qc_index.csv, and per-point JSON reports."""
    paths = build_qc_output_paths(dataset_dir)
    paths["points_dir"].mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    source_fingerprint = _source_index_fingerprint(
        paths["dataset_dir"] / index_filename
    )

    for point in point_reports:
        detail_name = _point_detail_name(point)
        detail_path = paths["points_dir"] / detail_name
        point["detail_file"] = _relative_to_dataset(detail_path, paths["dataset_dir"])
        _write_json(
            detail_path,
            {
                "schema_version": QC_SCHEMA_VERSION,
                "generated_at_utc": generated_at,
                "source_index_fingerprint": source_fingerprint,
                **point,
            },
        )

    status = _summarize_status(point_reports, run_flags or [])
    index_report = {
        "schema_version": QC_SCHEMA_VERSION,
        "generated_at": generated_at,
        "generated_at_utc": generated_at,
        "source_index_fingerprint": source_fingerprint,
        "dataset_output_dir": str(paths["dataset_dir"].resolve()),
        "dataset_folder_name": paths["dataset_folder_name"],
        "index_filename": index_filename,
        "qc_status": status,
        "summary": _build_summary(point_reports, run_flags or []),
        "run_flags": run_flags or [],
        "disabled_checks": DISABLED_UNVALIDATED_CHECKS,
        "points": [_point_summary(point) for point in point_reports],
    }
    _write_json(paths["qc_index_json"], index_report)
    _write_csv(
        paths["qc_index_csv"],
        cast(list[JsonDict], index_report["points"]),
    )
    return index_report


def _summarize_status(point_reports: list[JsonDict], run_flags: list[JsonDict]) -> str:
    if any(flag.get("severity") == "error" for flag in run_flags):
        return QC_STATUS_INSUFFICIENT_DATA
    if any(point.get("qc_status") == QC_STATUS_FAILED_BASIC_INTEGRITY for point in point_reports):
        return QC_STATUS_FAILED_BASIC_INTEGRITY
    if not point_reports:
        return QC_STATUS_INSUFFICIENT_DATA
    return QC_STATUS_PASSED_BASIC_INTEGRITY


def _build_summary(point_reports: list[JsonDict], run_flags: list[JsonDict]) -> JsonDict:
    failed = sum(
        1 for point in point_reports
        if point.get("qc_status") == QC_STATUS_FAILED_BASIC_INTEGRITY
    )
    passed = sum(
        1 for point in point_reports
        if point.get("qc_status") == QC_STATUS_PASSED_BASIC_INTEGRITY
    )
    return {
        "total_points": len(point_reports),
        "passed_basic_integrity": passed,
        "failed_basic_integrity": failed,
        "run_flag_count": len(run_flags),
    }


def _point_summary(point: JsonDict) -> JsonDict:
    flags = point.get("flags") or []
    return {
        "run_id": point.get("run_id", ""),
        "point_id": point.get("point_id", ""),
        "seq_id": point.get("seq_id", ""),
        "identity_source": point.get("identity_source", ""),
        "source_row": point.get("source_row", ""),
        "qc_status": point.get("qc_status", ""),
        "flag_count": len(flags),
        "flags": "|".join(flag.get("code", "") for flag in flags),
        "micro_csv_exists": point.get("assets", {}).get("micro_csv", {}).get("exists", ""),
        "pressure_trace_exists": point.get("assets", {}).get("pressure_trace", {}).get("exists", ""),
        "raw_video_exists": point.get("assets", {}).get("raw_video", {}).get("exists", ""),
        "ui_video_exists": point.get("assets", {}).get("ui_video", {}).get("exists", ""),
        "detail_file": point.get("detail_file", ""),
    }


def _write_csv(path: Path, rows: list[JsonDict]) -> None:
    fieldnames = [
        "run_id",
        "point_id",
        "seq_id",
        "identity_source",
        "source_row",
        "qc_status",
        "flag_count",
        "flags",
        "micro_csv_exists",
        "pressure_trace_exists",
        "raw_video_exists",
        "ui_video_exists",
        "detail_file",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = _temporary_sibling(path)
    try:
        with temp_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow({field: row.get(field, "") for field in fieldnames})
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _write_json(path: Path, payload: JsonDict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = _temporary_sibling(path)
    try:
        with temp_path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _temporary_sibling(path: Path) -> Path:
    descriptor, raw_path = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    os.close(descriptor)
    return Path(raw_path)


def _source_index_fingerprint(path: Path) -> JsonDict:
    if not path.exists():
        return {
            "path": str(path),
            "exists": False,
            "sha256": "",
            "size_bytes": 0,
            "modified_ns": 0,
        }
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    stat = path.stat()
    return {
        "path": str(path),
        "exists": True,
        "sha256": digest.hexdigest(),
        "size_bytes": int(stat.st_size),
        "modified_ns": int(stat.st_mtime_ns),
    }


def _relative_to_dataset(path: Path, dataset_dir: Path) -> str:
    try:
        return str(path.relative_to(dataset_dir)).replace("\\", "/")
    except ValueError:
        return str(path)


def _point_detail_name(point: JsonDict) -> str:
    """Return a bounded filename containing the full Dataset point identity."""

    raw_identity = [
        str(point.get("run_id") or "RUN_UNKNOWN"),
        str(point.get("point_id") or "POINT_UNKNOWN"),
        str(point.get("seq_id") or "SEQ_UNKNOWN"),
    ]
    tokens = [
        _safe_identity_token(raw_identity[0]),
        _safe_identity_token(raw_identity[1]),
        _safe_identity_token(raw_identity[2]),
    ]
    # The digest is always present and is computed from the unsanitized,
    # case-sensitive identity. This prevents Windows filename collisions such
    # as `run/a` versus `run:a`, or identities that differ only by case.
    digest = hashlib.sha256(
        json.dumps(raw_identity, ensure_ascii=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()[:16]
    stem = f"{'__'.join(tokens)}__{digest}"
    if len(stem) > 180:
        stem = f"{tokens[0][:48]}__{tokens[1][:72]}__{tokens[2][:32]}__{digest}"
    return f"{stem}_qc.json"


def _safe_identity_token(value: object) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip(" ._")
    return token or "UNKNOWN"
