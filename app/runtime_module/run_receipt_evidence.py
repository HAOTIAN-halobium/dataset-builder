"""Read-only execution and dataset evidence used by the terminal receipt."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

_TERMINAL_STEP_TIMESTAMPS = (
    "done_at",
    "operator_finalized_at",
    "interrupted_at",
    "outcome_marked_at",
)


def collect_run_receipt_evidence(
    *,
    auto_module: Any,
    output_dir: str | Path,
    dataset_run_id: str,
) -> dict[str, Any]:
    """Collect exact run-scoped facts without mutating runtime or dataset files."""

    return {
        "pressure_execution": collect_pressure_execution(auto_module),
        "data_recording": {**collect_data_recording(output_dir, dataset_run_id),
                           "control_recordings": collect_control_recordings(output_dir, dataset_run_id)},
    }


def collect_control_recordings(output_dir, dataset_run_id):
    """Read only the exact run's manifests; never infer association from names."""
    root = Path(output_dir)
    folder = root / 'runs' / dataset_run_id / 'control_recordings'
    recordings = []
    for manifest in sorted(folder.glob('*/recording.json')):
        document = _read_json_object(manifest)
        if document.get('dataset_run_id') != dataset_run_id:
            recordings.append({'state': 'unconfirmed', 'manifest_ref': manifest.relative_to(root).as_posix(),
                               'failure': 'Control recording run identity is missing or different'})
        else:
            recordings.append(dict(document, manifest_ref=manifest.relative_to(root).as_posix()))
    return recordings


def collect_pressure_execution(auto_module: Any) -> dict[str, Any]:
    controller = getattr(auto_module, "controller", None)
    plan = getattr(controller, "plan", None)
    steps = list(getattr(plan, "steps", ()) or ())
    if controller is None or plan is None:
        return {
            "state": "not_available",
            "reason": "pressure-sequence controller was not configured",
            "pressure_run_id": "",
            "plan_id": "",
            "planned_step_count": 0,
            "executed_step_count": 0,
            "groups": [],
            "steps": [],
            "actual_elapsed_sec": None,
            "evidence_refs": [],
        }

    executed_rows: list[dict[str, Any]] = []
    group_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for step in steps:
        source = step.to_dict() if hasattr(step, "to_dict") else dict(step)
        metadata = dict(source.get("metadata") or {})
        started_local = str(metadata.get("pressure_applied_at") or "")
        ended_local = next(
            (
                str(metadata.get(key) or "")
                for key in _TERMINAL_STEP_TIMESTAMPS
                if metadata.get(key)
            ),
            "",
        )
        executed = bool(started_local or metadata.get("pressure_applied"))
        if not executed:
            continue
        row = {
            "group_id": str(source.get("group_id") or "[ungrouped]"),
            "step_id": str(source.get("step_id") or ""),
            "mode": str(source.get("mode") or ""),
            "step_purpose": str(source.get("step_purpose") or ""),
            "target_oil_mbar": source.get("target_oil_mbar"),
            "target_water_mbar": source.get("target_water_mbar"),
            "target_pressures_mbar": dict(metadata.get("pressure_targets_mbar") or {
                'oil': source.get('target_oil_mbar'), 'water': source.get('target_water_mbar')}),
            "status": str(source.get("status") or ""),
            "started_local": started_local,
            "ended_local": ended_local,
            "actual_elapsed_sec": _elapsed_between(started_local, ended_local),
        }
        executed_rows.append(row)
        group_rows[row["group_id"]].append(row)

    groups = []
    for group_id, rows in group_rows.items():
        groups.append(
            {
                "group_id": group_id,
                "executed_step_count": len(rows),
                "step_ids": [row["step_id"] for row in rows],
                "targets_mbar": [
                    [row["target_oil_mbar"], row["target_water_mbar"]]
                    for row in rows
                ],
                "statuses": dict(Counter(row["status"] for row in rows)),
                "channel_targets_mbar": [row['target_pressures_mbar'] for row in rows],
            }
        )

    evidence_refs = []
    for candidate in (
        getattr(controller, "plan_path", None),
        getattr(getattr(controller, "audit_logger", None), "path", None),
        getattr(controller, "transition_metadata_path", None),
    ):
        if candidate:
            evidence_refs.append(str(candidate))

    first_started = next(
        (row["started_local"] for row in executed_rows if row["started_local"]),
        "",
    )
    last_ended = next(
        (row["ended_local"] for row in reversed(executed_rows) if row["ended_local"]),
        "",
    )
    return {
        "state": "available",
        "reason": "",
        "pressure_run_id": str(getattr(controller, "run_id", "") or ""),
        "plan_id": str(getattr(plan, "plan_id", "") or ""),
        "planned_step_count": len(steps),
        "executed_step_count": len(executed_rows),
        "status_counts": dict(
            Counter(str(getattr(step, "status", "") or "") for step in steps)
        ),
        "groups": groups,
        "steps": executed_rows,
        "actual_started_local": first_started,
        "actual_ended_local": last_ended,
        "actual_elapsed_sec": _elapsed_between(first_started, last_ended),
        "evidence_refs": evidence_refs,
    }


def _recording_details(metadata: Mapping[str, Any], evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Project recorded facts only; do not infer timing from filenames or steps."""
    evidence = evidence or {}
    results = metadata.get("recording_result") or {}
    streams = metadata.get("recording_streams") or {}
    timing = {
        "start_boundary": metadata.get("condition_timer_start_boundary"),
        "clock_domain": metadata.get("condition_timer_clock_domain"),
        "start_monotonic_sec": metadata.get("condition_timer_start_monotonic_sec"),
        "timer": metadata.get("condition_timer"),
    }
    recordings: dict[str, Any] = {}
    for stream in ("ui", "raw"):
        result = results.get(stream) or {}
        requested = result.get("requested", streams.get(stream))
        status = result.get("status") or evidence.get(stream + "_status") or {}
        # Unrequested recorder objects may still retain the previous point's
        # status. Never project its duration or failure onto this point.
        if requested is False:
            recordings[stream] = {"requested": False, "errors": []}
            continue
        writer_status = status.get("last_recording_status") or status.get("writer_status") or status
        errors = []
        for source in (status, writer_status):
            fault = source.get("fault") or {}
            for error in (source.get("last_error"), source.get("last_cleanup_error"),
                          source.get("status_error"), fault.get("message")):
                if error and str(error) not in errors:
                    errors.append(str(error))
        recordings[stream] = {
            "requested": requested,
            "file": result.get("file"),
            "state": writer_status.get("state"),
            "playback_duration_sec": writer_status.get("playback_duration_sec"),
            "presentation_origin_monotonic": writer_status.get("presentation_origin_monotonic"),
            "stop_requested_monotonic": writer_status.get("presentation_stop_monotonic"),
            "errors": errors,
        }
    return {"measurement_timing": timing, "recording_details": recordings}


def _all_recorded_video_refs(metadata: Mapping[str, Any], source_refs: list[str]) -> list[str]:
    """Receipt inventory includes UI replay without changing Offline sources."""
    refs = list(source_refs)
    for result in (metadata.get("recording_result") or {}).values():
        if result.get("requested") is True and result.get("file"):
            refs.append(str(result["file"]))
    return list(dict.fromkeys(refs))


def _initialization_evidence(root: Path, metadata: Mapping[str, Any]) -> dict[str, Any]:
    reference = str(metadata.get('initialization_ref') or '')
    if not reference:
        return {}
    state = _read_json_object(root / reference)
    from data_module.initialization_summary import initialization_summary
    return {'initialization_recordings': [_read_json_object(root / ref) for ref in state.get('recording_refs', [])],
            'initialization_observations': dict(state.get('observations') or {}),
            'initialization_observation_notes': list(state.get('observation_notes') or []),
            'initialization_timing_interruption': state.get('timing_interruption'),
            'initialization_pressure_origin': state.get('pressure_origin'),
            'initialization_summary': initialization_summary(root.resolve(), reference)}


def collect_data_recording(
    output_dir: str | Path,
    dataset_run_id: str,
) -> dict[str, Any]:
    root = Path(output_dir)
    run_id = str(dataset_run_id)
    points: list[dict[str, Any]] = []
    from data_module.point_layout import metadata_paths
    for metadata_path in metadata_paths(root):
        metadata = _read_json_object(metadata_path)
        if str(metadata.get("run_id") or "") != run_id:
            continue
        assets = dict(metadata.get("assets") or {})
        droplet_ref = str(assets.get("droplet_table_ref") or "")
        video_refs = [
            str(item)
            for item in (assets.get("source_video_refs") or ())
            if str(item or "").strip()
        ]
        points.append(
            {
                "point_id": str(metadata.get("point_id") or ""),
                "seq_id": str(metadata.get("seq_id") or ""),
                "pressure_sequence_group_id": str(
                    metadata.get("pressure_sequence_group_id") or ""
                ),
                "pressure_sequence_step_id": str(
                    metadata.get("pressure_sequence_step_id") or ""
                ),
                "record_status": str(metadata.get("record_status") or ""),
                "measurement_availability": metadata.get("measurement_availability"),
                "observation_evidence": metadata.get("observation_evidence"),
                "initialization_summary_status": metadata.get("initialization_summary_status"),
                "planned_path": metadata.get("planned_path"),
                "droplet_count": _count_csv_rows(_resolve_ref(root, droplet_ref)),
                "droplet_table_ref": droplet_ref,
                "source_video_refs": video_refs,
                "video_refs": _all_recorded_video_refs(metadata, video_refs),
                "recording_streams": metadata.get("recording_streams"),
                "recording_result": metadata.get("recording_result"),
                **_recording_details(metadata),
                "pressure_trace_ref": str(metadata.get("pressure_trace_ref") or ""),
                "timeline_ref": str(metadata.get("timeline_ref") or ""),
                "point_metadata_ref": _relative_or_absolute(root, metadata_path),
                "initialization_id": metadata.get("initialization_id"),
                "initialization_ref": metadata.get("initialization_ref"),
                "initialization_events_ref": metadata.get("initialization_events_ref"),
                "algorithm_snapshots_ref": assets.get("algorithm_snapshots_ref"),
                "initialization_kind": metadata.get("initialization_kind", "unknown"),
                "is_first_initialization_attempt": metadata.get("is_first_initialization_attempt"),
                "is_first_initialization_complete": metadata.get("is_first_initialization_complete"),
                "representative_measurements_ref": assets.get("representative_measurements_ref"),
                "actual_algorithm": metadata.get("actual_algorithm"),
                **_initialization_evidence(root, metadata),
            }
        )

    attempts = []
    for attempt_path in sorted((root / "point_attempts").glob("*.json")):
        attempt = _read_json_object(attempt_path)
        if str(attempt.get("run_id") or "") != run_id:
            continue
        point_metadata = dict(attempt.get("point_metadata") or {})
        attempts.append(
            {
                "point_id": str(attempt.get("point_id") or ""),
                "seq_id": str(attempt.get("seq_id") or ""),
                "pressure_sequence_group_id": str(
                    point_metadata.get("pressure_sequence_group_id") or ""
                ),
                "pressure_sequence_step_id": str(
                    point_metadata.get("pressure_sequence_step_id") or ""
                ),
                "record_status": str(attempt.get("record_status") or ""),
                "interruption_reason": str(attempt.get("interruption_reason") or ""),
                "buffered_droplet_count": int(
                    attempt.get("buffered_droplet_count") or 0
                ),
                "video_refs": _all_recorded_video_refs(
                    point_metadata, [str(item) for item in attempt.get("video_refs") or ()]),
                "attempt_ref": _relative_or_absolute(root, attempt_path),
                "recording_streams": point_metadata.get("recording_streams"),
                "recording_result": point_metadata.get("recording_result"),
                **_recording_details(point_metadata, attempt.get("evidence")),
                **_initialization_evidence(root, point_metadata),
                **{key: point_metadata.get(key) for key in (
                    'initialization_id', 'initialization_kind', 'initialization_ref', 'initialization_events_ref',
                    'is_first_initialization_attempt', 'is_first_initialization_complete', 'actual_algorithm')},
            }
        )

    all_videos = sorted(
        {
            video
            for item in (*points, *attempts)
            for video in item.get("video_refs", ())
        }
    )
    return {
        "state": "available",
        "reason": "",
        "dataset_run_id": run_id,
        "committed_point_count": len(points),
        "record_attempt_count": len(attempts),
        "recorded_droplet_count": sum(
            int(item["droplet_count"] or 0) for item in points
        ),
        "referenced_video_count": len(all_videos),
        "video_refs": all_videos,
        "points": points,
        "attempts": attempts,
        "evidence_refs": [
            str(root / "dataset_index_v2.csv"),
            str(root / "points"),
            str(root / "point_catalog.jsonl"),
            str(root / "sequence"),
            str(root / "point_attempts"),
        ],
    }


def _read_json_object(path: Path) -> Mapping[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _count_csv_rows(path: Path | None) -> int | None:
    if path is None or not path.is_file():
        return None
    try:
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            return sum(1 for _ in csv.DictReader(handle))
    except (OSError, csv.Error):
        return None


def _resolve_ref(root: Path, reference: str) -> Path | None:
    if not reference:
        return None
    path = Path(reference)
    return path if path.is_absolute() else root / path


def _relative_or_absolute(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _elapsed_between(started: str, ended: str) -> float | None:
    if not started or not ended:
        return None
    try:
        value = (datetime.fromisoformat(ended) - datetime.fromisoformat(started)).total_seconds()
    except (TypeError, ValueError):
        return None
    return max(0.0, float(value))


__all__ = [
    "collect_data_recording",
    "collect_pressure_execution",
    "collect_run_receipt_evidence",
]
