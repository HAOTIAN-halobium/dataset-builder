"""Atomic Offline session manifests and read-only evidence projection."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from runtime_module.offline_execution import OfflineWorkerEvent, WorkerEventKind
from runtime_module.offline_job_contract import OfflineJobSpec

SCHEMA_VERSION = "db-offline-session-v1"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class OfflineItemState(StrEnum):
    DRAFT = "draft"
    PREFLIGHT_FAILED = "preflight_failed"
    READY = "ready"
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"
    SKIPPED = "skipped"
    FAILED = "failed"
    STOP_REQUESTED = "stop_requested"
    STOPPED = "stopped"
    CANCELLED = "cancelled"


class OfflineSessionState(StrEnum):
    READY = "ready"
    RUNNING = "running"
    COMPLETED = "completed"
    COMPLETED_WITH_FAILURES = "completed_with_failures"
    STOP_REQUESTED = "stop_requested"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True)
class OfflineEvidenceRecord:
    session_id: str
    manifest_path: str
    state: str
    passed: int
    failed: int
    stopped: int
    updated_at_utc: str


def _job_payload(job: OfflineJobSpec) -> dict[str, Any]:
    return {
        "job_id": job.job_id,
        "mode": job.mode.value,
        "source": {
            "stable_id": job.source.stable_id,
            "path": str(job.source.path.resolve()),
            "run_id": job.source.run_id,
            "point_id": job.source.point_id,
            "media_id": job.source.media_id,
            "sequence": job.source.sequence,
            "size": job.source.path.stat().st_size,
            "mtime_ns": job.source.path.stat().st_mtime_ns,
        },
        "output_dir": str(job.output_dir.resolve()),
        "profile": [job.profile.profile_id, job.profile.version],
        "geometry": {
            "channel_width_um": job.geometry.channel_width_um,
            "channel_height_um": job.geometry.channel_height_um,
            "calibration_id": job.geometry.calibration_id,
            "calibration_version": job.geometry.calibration_version,
        },
        "pressure": {
            "targets_mbar": [list(item) for item in job.pressure.targets_mbar],
            "transition_from_mbar": [
                list(item) for item in job.pressure.transition_from_mbar
            ],
            "provenance": job.pressure.provenance,
            "source_ref": job.pressure.source_ref,
        },
        "analysis_parameters": dict(job.analysis_parameters),
        "save_data": job.save_data,
        "selected": job.selected,
        "compatibility_profile": job.compatibility_profile,
    }


class OfflineSessionStore:
    """Authoritative manifest writer; Review receives only its read projection."""

    def __init__(self, output_root: str | Path) -> None:
        self.output_root = Path(output_root).resolve()
        if not self.output_root.is_dir():
            raise ValueError("offline output root must be an existing directory")

    def create(
        self,
        session_id: str,
        jobs: tuple[OfflineJobSpec, ...],
    ) -> Path:
        if not session_id.strip() or not jobs:
            raise ValueError("session_id and jobs are required")
        session_dir = self.output_root / session_id
        if session_dir.exists():
            raise FileExistsError("offline session output already exists")
        for job in jobs:
            job.validate()
            source_parent = job.source.path.resolve().parent
            if source_parent == self.output_root or source_parent in self.output_root.parents:
                raise ValueError("offline session output cannot be the source tree")
        session_dir.mkdir(parents=False, exist_ok=False)
        now = _utc_now()
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "session_id": session_id,
            "state": OfflineSessionState.READY.value,
            "created_at_utc": now,
            "updated_at_utc": now,
            "stop_semantics": "stop-after-current",
            "jobs": [
                {
                    "spec": _job_payload(job),
                    "state": OfflineItemState.READY.value,
                    "attempts": [],
                    "terminal_receipt": None,
                }
                for job in jobs
            ],
            "events": [],
        }
        path = session_dir / "session_manifest.json"
        self._write_atomic(path, manifest)
        return path

    def load(self, session_id: str) -> dict[str, Any]:
        path = self.output_root / session_id / "session_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("unsupported offline session manifest schema")
        if manifest.get("session_id") != session_id:
            raise ValueError("offline session identity mismatch")
        return manifest

    def record_event(self, event: OfflineWorkerEvent) -> None:
        manifest = self.load(event.session_id)
        jobs = {item["spec"]["job_id"]: item for item in manifest["jobs"]}
        state_by_event = {
            WorkerEventKind.ITEM_STARTED: OfflineItemState.RUNNING.value,
            WorkerEventKind.ITEM_PASSED: OfflineItemState.PASSED.value,
            WorkerEventKind.ITEM_SKIPPED: OfflineItemState.SKIPPED.value,
            WorkerEventKind.ITEM_FAILED: OfflineItemState.FAILED.value,
        }
        if event.job_id and event.job_id in jobs and event.kind in state_by_event:
            item = jobs[event.job_id]
            item["state"] = state_by_event[event.kind]
            if event.kind is WorkerEventKind.ITEM_STARTED:
                item["attempts"].append(
                    {"attempt": event.attempt, "started_at_utc": _utc_now()}
                )
            if event.kind in {
                WorkerEventKind.ITEM_PASSED,
                WorkerEventKind.ITEM_SKIPPED,
                WorkerEventKind.ITEM_FAILED,
            }:
                item["terminal_receipt"] = {
                    "state": state_by_event[event.kind],
                    "detail": event.detail,
                    "attempt": event.attempt,
                    "finished_at_utc": _utc_now(),
                }
        manifest["events"].append(
            {
                "kind": event.kind.value,
                "job_id": event.job_id,
                "detail": event.detail,
                "attempt": event.attempt,
                "at_utc": _utc_now(),
            }
        )
        if event.kind is WorkerEventKind.SESSION_COMPLETED:
            has_failures = any(
                item["state"] == OfflineItemState.FAILED.value
                for item in manifest["jobs"]
            )
            manifest["state"] = (
                OfflineSessionState.COMPLETED_WITH_FAILURES.value
                if has_failures
                else OfflineSessionState.COMPLETED.value
            )
        elif event.kind is WorkerEventKind.SESSION_STOPPED:
            manifest["state"] = OfflineSessionState.STOPPED.value
        elif event.kind is WorkerEventKind.SESSION_FAILED:
            manifest["state"] = OfflineSessionState.FAILED.value
        elif event.kind is WorkerEventKind.STOP_REQUESTED:
            manifest["state"] = OfflineSessionState.STOP_REQUESTED.value
        else:
            manifest["state"] = OfflineSessionState.RUNNING.value
        manifest["updated_at_utc"] = _utc_now()
        self._write_atomic(
            self.output_root / event.session_id / "session_manifest.json",
            manifest,
        )

    def resumable_job_ids(self, session_id: str) -> tuple[str, ...]:
        manifest = self.load(session_id)
        return tuple(
            item["spec"]["job_id"]
            for item in manifest["jobs"]
            if item["state"]
            in {
                OfflineItemState.READY.value,
                OfflineItemState.QUEUED.value,
                OfflineItemState.FAILED.value,
                OfflineItemState.STOPPED.value,
            }
        )

    def assert_compatible_resume(
        self,
        session_id: str,
        jobs: tuple[OfflineJobSpec, ...],
    ) -> None:
        manifest = self.load(session_id)
        retained = [item["spec"] for item in manifest["jobs"]]
        proposed = [_job_payload(job) for job in jobs]
        if retained != proposed:
            raise ValueError("resume configuration differs; create a new Offline session")

    @staticmethod
    def _write_atomic(path: Path, payload: dict[str, Any]) -> None:
        pending = path.with_suffix(path.suffix + ".pending")
        with pending.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(pending, path)


class OfflineEvidenceIndex:
    """Read-only manifest projection; it exposes no queue commands."""

    def __init__(self, output_root: str | Path) -> None:
        self.output_root = Path(output_root).resolve()

    def records(self) -> tuple[OfflineEvidenceRecord, ...]:
        records: list[OfflineEvidenceRecord] = []
        if not self.output_root.is_dir():
            return ()
        for path in sorted(self.output_root.glob("*/session_manifest.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("schema_version") != SCHEMA_VERSION:
                continue
            states = [item.get("state") for item in payload.get("jobs", [])]
            records.append(
                OfflineEvidenceRecord(
                    session_id=str(payload.get("session_id") or ""),
                    manifest_path=str(path),
                    state=str(payload.get("state") or "unknown"),
                    passed=states.count(OfflineItemState.PASSED.value),
                    failed=states.count(OfflineItemState.FAILED.value),
                    stopped=states.count(OfflineItemState.STOPPED.value),
                    updated_at_utc=str(payload.get("updated_at_utc") or ""),
                )
            )
        return tuple(records)


__all__ = [
    "SCHEMA_VERSION",
    "OfflineEvidenceIndex",
    "OfflineEvidenceRecord",
    "OfflineItemState",
    "OfflineSessionState",
    "OfflineSessionStore",
]
