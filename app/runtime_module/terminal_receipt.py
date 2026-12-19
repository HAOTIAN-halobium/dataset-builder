"""Truthful run-terminal receipt shared by runtime evidence consumers."""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

TERMINAL_RECEIPT_SCHEMA_VERSION = "dataset-builder-terminal-receipt-v2"


class TerminalKind(str, Enum):
    NATURAL_EOF = "natural_eof"
    CONTROLLED_STOP = "controlled_stop"
    OPERATOR_STOP = "operator_stop"
    ROOT_EXCEPTION = "root_exception"
    HARDWARE_ABORT = "hardware_abort"
    ADMISSION_REJECTION = "admission_rejection"


class ArtifactState(str, Enum):
    NOT_EXPECTED = "not_expected"
    MISSING = "missing"
    ZERO_BYTE = "zero_byte"
    PRESENT_UNCONFIRMED = "present_unconfirmed"
    PARTIAL = "partial"
    COMPLETE = "complete"


class ResourceReleaseState(str, Enum):
    CONFIRMED = "confirmed"
    INCOMPLETE = "incomplete"
    NOT_STARTED = "not_started"


@dataclass(frozen=True)
class ArtifactDeclaration:
    artifact_id: str
    path: str
    expected: bool = True
    producer_state: str = "unconfirmed"
    minimum_bytes: int = 1

    def __post_init__(self) -> None:
        if not self.artifact_id.strip():
            raise ValueError("artifact_id must not be empty")
        if self.producer_state not in {"unconfirmed", "partial", "complete"}:
            raise ValueError("producer_state must be unconfirmed, partial or complete")
        if self.minimum_bytes < 1:
            raise ValueError("minimum_bytes must be at least 1")


@dataclass(frozen=True)
class ArtifactOutcome:
    artifact_id: str
    path: str
    expected: bool
    producer_state: str
    state: str
    exists: bool
    size_bytes: int | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ResourceReleaseOutcome:
    state: str
    completed_steps: tuple[str, ...] = ()
    pending_resources: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    scope: str = "application-owned runtime resources"

    def __post_init__(self) -> None:
        ResourceReleaseState(self.state)
        if (
            self.state == ResourceReleaseState.CONFIRMED.value
            and (self.pending_resources or self.errors)
        ):
            raise ValueError(
                "confirmed release cannot contain pending resources or errors"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "completed_steps": list(self.completed_steps),
            "pending_resources": list(self.pending_resources),
            "errors": list(self.errors),
            "scope": self.scope,
        }


@dataclass(frozen=True)
class TerminalReceipt:
    run_id: str
    terminal_kind: str
    terminal_reason: str
    endpoint_scope: str
    started_utc: str
    ended_utc: str
    started_local: str
    ended_local: str
    local_timezone: str
    elapsed_sec: float
    planned_phases: tuple[str, ...]
    completed_phases: tuple[str, ...]
    last_completed_stage: str
    artifacts: tuple[ArtifactOutcome, ...]
    resource_release: ResourceReleaseOutcome
    pressure_execution: Mapping[str, Any] | None = None
    data_recording: Mapping[str, Any] | None = None
    evidence_collection: Mapping[str, Any] | None = None
    root_fault: Mapping[str, Any] | None = None
    profile_identities: tuple[tuple[str, str], ...] = ()
    structured_evidence_ref: str = ""
    schema_version: str = TERMINAL_RECEIPT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        terminal_kind = TerminalKind(self.terminal_kind)
        if not self.run_id.strip():
            raise ValueError("run_id must not be empty")
        if not self.endpoint_scope.strip():
            raise ValueError("endpoint_scope must not be empty")
        if not math.isfinite(self.elapsed_sec) or self.elapsed_sec < 0.0:
            raise ValueError("elapsed_sec must be finite and non-negative")
        unknown_completed = set(self.completed_phases) - set(self.planned_phases)
        if unknown_completed:
            raise ValueError(
                "completed_phases must be a subset of planned_phases: "
                f"{sorted(unknown_completed)}"
            )
        if terminal_kind in {
            TerminalKind.ROOT_EXCEPTION,
            TerminalKind.HARDWARE_ABORT,
        }:
            fault_id = str((self.root_fault or {}).get("fault_id") or "")
            if not fault_id:
                raise ValueError(f"{terminal_kind.value} requires a root fault_id")

    @property
    def software_outcome_class(self) -> str:
        return {
            TerminalKind.NATURAL_EOF.value: "completed_endpoint",
            TerminalKind.CONTROLLED_STOP.value: "controlled_stop",
            TerminalKind.OPERATOR_STOP.value: "operator_stop",
            TerminalKind.ROOT_EXCEPTION.value: "adverse_exception",
            TerminalKind.HARDWARE_ABORT.value: "adverse_hardware_abort",
            TerminalKind.ADMISSION_REJECTION.value: "rejected_before_run",
        }[self.terminal_kind]

    @property
    def phase_completion(self) -> str:
        if not self.completed_phases:
            return "not_started"
        if self.planned_phases == self.completed_phases:
            return "complete"
        if set(self.completed_phases) == set(self.planned_phases):
            return "complete"
        return "partial"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "terminal_kind": self.terminal_kind,
            "terminal_reason": self.terminal_reason,
            "software_outcome_class": self.software_outcome_class,
            "endpoint_scope": self.endpoint_scope,
            "started_utc": self.started_utc,
            "ended_utc": self.ended_utc,
            "started_local": self.started_local,
            "ended_local": self.ended_local,
            "local_timezone": self.local_timezone,
            "elapsed_sec": self.elapsed_sec,
            "planned_phases": list(self.planned_phases),
            "completed_phases": list(self.completed_phases),
            "phase_completion": self.phase_completion,
            "last_completed_stage": self.last_completed_stage,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "resource_release": self.resource_release.to_dict(),
            "pressure_execution": dict(self.pressure_execution or {}),
            "data_recording": dict(self.data_recording or {}),
            "evidence_collection": dict(self.evidence_collection or {}),
            "root_fault": dict(self.root_fault) if self.root_fault else None,
            "profile_identities": dict(self.profile_identities),
            "structured_evidence_ref": self.structured_evidence_ref,
            "interpretation_boundary": (
                "Software execution and retained-artifact evidence only; this "
                "receipt does not prove that the intended physical state occurred."
            ),
        }

    def render_human_text(self) -> str:
        data = self.to_dict()
        artifact_lines = [
            "  - {artifact_id}: {state}; path={path}; bytes={size}".format(
                artifact_id=item["artifact_id"],
                state=item["state"],
                path=item["path"],
                size="unknown" if item["size_bytes"] is None else item["size_bytes"],
            )
            for item in data["artifacts"]
        ]
        fault = data["root_fault"] or {}
        profiles = data["profile_identities"]
        pressure = data["pressure_execution"]
        recording = data["data_recording"]
        pressure_group_lines = [
            "  - {group_id}: {count} steps; targets={targets}; statuses={statuses}".format(
                group_id=item.get("group_id") or "[ungrouped]",
                count=item.get("executed_step_count", 0),
                targets=item.get("targets_mbar", []),
                statuses=item.get("statuses", {}),
            )
            for item in pressure.get("groups", [])
        ]
        point_lines = [
            "  - {point_id} / {seq_id}: group={group}; step={step}; "
            "status={status}; droplets={droplets}; videos={videos}".format(
                point_id=item.get("point_id") or "[unknown]",
                seq_id=item.get("seq_id") or "[unknown]",
                group=item.get("pressure_sequence_group_id") or "[not linked]",
                step=item.get("pressure_sequence_step_id") or "[not linked]",
                status=item.get("record_status") or "[unknown]",
                droplets=(
                    "unknown"
                    if item.get("droplet_count") is None
                    else item.get("droplet_count")
                ),
                videos=len(item.get("video_refs", [])),
            )
            for item in recording.get("points", [])
        ]
        lines = [
            "Dataset Builder run receipt",
            f"Schema: {data['schema_version']}",
            f"Run ID: {data['run_id']}",
            f"Terminal kind: {data['terminal_kind']}",
            f"Terminal reason: {data['terminal_reason'] or '[not supplied]'}",
            f"Software outcome: {data['software_outcome_class']}",
            f"Endpoint scope: {data['endpoint_scope']}",
            "Local run time: "
            + _format_human_datetime(data["started_local"])
            + " to "
            + _format_human_datetime(data["ended_local"])
            + f" ({data['local_timezone'] or 'local timezone not identified'})",
            f"Started (UTC): {data['started_utc']}",
            f"Ended (UTC): {data['ended_utc']}",
            f"Actual program elapsed (s): {data['elapsed_sec']}",
            f"Phase completion: {data['phase_completion']}",
            "Planned phases: " + ", ".join(data["planned_phases"]),
            "Completed phases: " + ", ".join(data["completed_phases"]),
            f"Last completed stage: {data['last_completed_stage'] or '[none]'}",
            "Artifacts:",
            *(artifact_lines or ["  - [none declared]"]),
            f"Resource release: {data['resource_release']['state']}",
            "Pending resources: "
            + ", ".join(data["resource_release"]["pending_resources"]),
            f"Root fault ID: {fault.get('fault_id', '') or '[none]'}",
            "Profiles: "
            + ", ".join(f"{key}={value}" for key, value in profiles.items()),
            "Pressure execution: "
            + f"{pressure.get('executed_step_count', 0)} executed / "
            + f"{pressure.get('planned_step_count', 0)} planned steps; "
            + f"pressure_run_id={pressure.get('pressure_run_id') or '[none]'}; "
            + f"actual_elapsed_sec={pressure.get('actual_elapsed_sec')}",
            "Executed pressure groups:",
            *(pressure_group_lines or ["  - [none executed]"]),
            "Recorded data: "
            + f"points={recording.get('committed_point_count', 0)}; "
            + f"attempts={recording.get('record_attempt_count', 0)}; "
            + f"droplets={recording.get('recorded_droplet_count', 0)}; "
            + f"videos={recording.get('referenced_video_count', 0)}",
            "Recorded points:",
            *(point_lines or ["  - [none committed]"]),
            "Receipt evidence collection: "
            + str(data["evidence_collection"].get("state") or "not_configured")
            + (
                "; " + str(data["evidence_collection"].get("reason"))
                if data["evidence_collection"].get("reason")
                else ""
            ),
            "Structured evidence: "
            + (data["structured_evidence_ref"] or "[not linked]"),
            "Interpretation boundary: " + data["interpretation_boundary"],
        ]
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class TerminalReceiptWriteResult:
    json_path: str
    text_path: str


class TerminalReceiptSession:
    """Mutable run-local draft finalized once cleanup evidence is available."""

    def __init__(
        self,
        output_dir: str | Path,
        *,
        endpoint_scope: str,
        planned_phases: Sequence[str],
        run_id: str | None = None,
        started_utc: str | None = None,
        started_local: str | None = None,
        local_timezone: str | None = None,
        started_monotonic: float | None = None,
    ) -> None:
        self.output_dir = Path(output_dir)
        self.run_id = str(run_id or f"LIVE_{uuid.uuid4().hex[:16].upper()}")
        self.endpoint_scope = str(endpoint_scope)
        self.planned_phases = tuple(str(item) for item in planned_phases)
        self.completed_phases: list[str] = []
        self.last_completed_stage = ""
        self.terminal_kind = TerminalKind.ADMISSION_REJECTION
        self.terminal_reason = "run did not reach an admitted endpoint"
        self.root_fault: dict[str, Any] | None = None
        self.profile_identities: dict[str, str] = {}
        self.structured_evidence_ref = ""
        self._artifacts: dict[str, ArtifactDeclaration] = {}
        now_local = datetime.now().astimezone()
        self._started_utc = str(
            started_utc or datetime.now(timezone.utc).isoformat()
        )
        self._started_local = str(started_local or now_local.isoformat())
        self._local_timezone = str(local_timezone or now_local.tzname() or "")
        self._started_monotonic = (
            float(started_monotonic)
            if started_monotonic is not None
            else time.monotonic()
        )
        self._run_evidence_provider: Callable[[], Mapping[str, Any]] | None = None
        self._lock = threading.RLock()

    def update_run_id(self, run_id: str) -> None:
        normalized = str(run_id).strip()
        if not normalized:
            raise ValueError("run_id must not be empty")
        with self._lock:
            self.run_id = normalized

    def complete_phase(self, phase: str, *, stage: str | None = None) -> None:
        normalized = str(phase)
        if normalized not in self.planned_phases:
            raise ValueError(f"phase is not planned: {normalized}")
        with self._lock:
            if normalized not in self.completed_phases:
                self.completed_phases.append(normalized)
            self.last_completed_stage = str(stage or normalized)

    def set_terminal(
        self,
        kind: TerminalKind | str,
        reason: str,
        *,
        root_fault: Mapping[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self.terminal_kind = TerminalKind(kind)
            self.terminal_reason = str(reason)
            self.root_fault = dict(root_fault) if root_fault is not None else None

    def declare_artifact(self, declaration: ArtifactDeclaration) -> None:
        with self._lock:
            self._artifacts[declaration.artifact_id] = declaration

    def set_profile_identity(self, name: str, value: str) -> None:
        with self._lock:
            self.profile_identities[str(name)] = str(value)

    def set_structured_evidence_ref(self, reference: str) -> None:
        with self._lock:
            self.structured_evidence_ref = str(reference)

    def set_run_evidence_provider(
        self,
        provider: Callable[[], Mapping[str, Any]],
    ) -> None:
        with self._lock:
            self._run_evidence_provider = provider

    def get_live_status(self) -> dict[str, Any]:
        """Return a read-only draft projection without inspecting or writing files."""

        with self._lock:
            basename = f"run_terminal_receipt_{_safe_filename_token(self.run_id)}"
            return {
                "state": "running_draft",
                "run_id": self.run_id,
                "planned_phases": list(self.planned_phases),
                "completed_phases": list(self.completed_phases),
                "last_completed_stage": self.last_completed_stage,
                "structured_evidence_ref": self.structured_evidence_ref,
                "terminal_receipt_path": str(
                    self.output_dir / f"{basename}.json"
                ),
                "human_receipt_path": str(
                    self.output_dir / f"{basename}.txt"
                ),
                "artifacts": [
                    {
                        "artifact_id": item.artifact_id,
                        "path": item.path,
                        "producer_state": item.producer_state,
                        "expected": item.expected,
                    }
                    for item in self._artifacts.values()
                ],
            }

    def finalize(
        self,
        resource_release: ResourceReleaseOutcome,
    ) -> tuple[TerminalReceipt, TerminalReceiptWriteResult]:
        with self._lock:
            ended_local = datetime.now().astimezone()
            pressure_execution: Mapping[str, Any] = {}
            data_recording: Mapping[str, Any] = {}
            evidence_collection: Mapping[str, Any] = {
                "state": "not_configured",
                "reason": "run evidence provider was not configured",
            }
            if self._run_evidence_provider is not None:
                try:
                    evidence = dict(self._run_evidence_provider())
                    pressure_execution = dict(evidence.get("pressure_execution") or {})
                    data_recording = dict(evidence.get("data_recording") or {})
                    evidence_collection = {"state": "complete", "reason": ""}
                except Exception as error:  # noqa: BLE001 - preserve the terminal receipt
                    evidence_collection = {
                        "state": "unavailable",
                        "reason": f"{type(error).__name__}: {error}"[:640],
                    }
            receipt = build_terminal_receipt(
                run_id=self.run_id,
                terminal_kind=self.terminal_kind,
                terminal_reason=self.terminal_reason,
                endpoint_scope=self.endpoint_scope,
                started_utc=self._started_utc,
                ended_utc=datetime.now(timezone.utc).isoformat(),
                started_local=self._started_local,
                ended_local=ended_local.isoformat(),
                local_timezone=self._local_timezone,
                elapsed_sec=max(0.0, time.monotonic() - self._started_monotonic),
                planned_phases=self.planned_phases,
                completed_phases=tuple(self.completed_phases),
                last_completed_stage=self.last_completed_stage,
                artifact_declarations=tuple(self._artifacts.values()),
                resource_release=resource_release,
                pressure_execution=pressure_execution,
                data_recording=data_recording,
                evidence_collection=evidence_collection,
                root_fault=self.root_fault,
                profile_identities=self.profile_identities,
                structured_evidence_ref=self.structured_evidence_ref,
            )
        result = write_terminal_receipt_bundle(
            receipt,
            self.output_dir,
            basename=f"run_terminal_receipt_{_safe_filename_token(receipt.run_id)}",
        )
        return receipt, result


def inspect_declared_artifact(
    declaration: ArtifactDeclaration,
) -> ArtifactOutcome:
    path = Path(declaration.path)
    if not declaration.expected:
        return ArtifactOutcome(
            declaration.artifact_id,
            str(path),
            False,
            declaration.producer_state,
            ArtifactState.NOT_EXPECTED.value,
            path.exists(),
            path.stat().st_size if path.is_file() else None,
            "artifact was not declared as an expected output",
        )
    if not path.is_file():
        return ArtifactOutcome(
            declaration.artifact_id,
            str(path),
            True,
            declaration.producer_state,
            ArtifactState.MISSING.value,
            False,
            None,
            "declared output file was not found",
        )
    size = path.stat().st_size
    if size == 0:
        state = ArtifactState.ZERO_BYTE
        reason = "declared output exists but contains zero bytes"
    elif declaration.producer_state == "partial":
        state = ArtifactState.PARTIAL
        reason = "producer explicitly reported partial output"
    elif (
        declaration.producer_state == "complete"
        and size >= declaration.minimum_bytes
    ):
        state = ArtifactState.COMPLETE
        reason = "producer confirmed completion and minimum size was met"
    else:
        state = ArtifactState.PRESENT_UNCONFIRMED
        reason = "file presence alone does not confirm successful completion"
    return ArtifactOutcome(
        declaration.artifact_id,
        str(path),
        True,
        declaration.producer_state,
        state.value,
        True,
        size,
        reason,
    )


def build_terminal_receipt(
    *,
    run_id: str,
    terminal_kind: TerminalKind | str,
    terminal_reason: str,
    endpoint_scope: str,
    started_utc: str,
    ended_utc: str,
    started_local: str | None = None,
    ended_local: str | None = None,
    local_timezone: str = "",
    elapsed_sec: float,
    planned_phases: Sequence[str],
    completed_phases: Sequence[str],
    last_completed_stage: str,
    artifact_declarations: Iterable[ArtifactDeclaration],
    resource_release: ResourceReleaseOutcome,
    pressure_execution: Mapping[str, Any] | None = None,
    data_recording: Mapping[str, Any] | None = None,
    evidence_collection: Mapping[str, Any] | None = None,
    root_fault: Mapping[str, Any] | None = None,
    profile_identities: Mapping[str, str] | None = None,
    structured_evidence_ref: str = "",
) -> TerminalReceipt:
    kind = TerminalKind(terminal_kind).value
    return TerminalReceipt(
        run_id=str(run_id),
        terminal_kind=kind,
        terminal_reason=str(terminal_reason),
        endpoint_scope=str(endpoint_scope),
        started_utc=str(started_utc),
        ended_utc=str(ended_utc),
        started_local=str(started_local or started_utc),
        ended_local=str(ended_local or ended_utc),
        local_timezone=str(local_timezone or "UTC"),
        elapsed_sec=float(elapsed_sec),
        planned_phases=tuple(str(item) for item in planned_phases),
        completed_phases=tuple(str(item) for item in completed_phases),
        last_completed_stage=str(last_completed_stage),
        artifacts=tuple(
            inspect_declared_artifact(item) for item in artifact_declarations
        ),
        resource_release=resource_release,
        pressure_execution=dict(pressure_execution or {}),
        data_recording=dict(data_recording or {}),
        evidence_collection=dict(evidence_collection or {}),
        root_fault=dict(root_fault) if root_fault is not None else None,
        profile_identities=tuple(
            sorted(
                (str(key), str(value))
                for key, value in (profile_identities or {}).items()
            )
        ),
        structured_evidence_ref=str(structured_evidence_ref),
    )


def write_terminal_receipt_bundle(
    receipt: TerminalReceipt,
    output_dir: str | Path,
    *,
    basename: str = "run_terminal_receipt",
) -> TerminalReceiptWriteResult:
    if Path(basename).name != basename or not basename.strip():
        raise ValueError("basename must be one non-empty local name")
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    json_path = target_dir / f"{basename}.json"
    text_path = target_dir / f"{basename}.txt"
    _atomic_write_text(
        json_path,
        json.dumps(
            receipt.to_dict(),
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
        )
        + "\n",
    )
    _atomic_write_text(text_path, receipt.render_human_text())
    return TerminalReceiptWriteResult(str(json_path), str(text_path))


def _atomic_write_text(target: Path, content: str) -> None:
    pending = target.with_name(target.name + ".pending")
    pending.unlink(missing_ok=True)
    try:
        with pending.open("x", encoding="utf-8", newline="\n") as handle:
            written = handle.write(content)
            if written != len(content):
                raise OSError(
                    f"terminal receipt short write: expected {len(content)}, "
                    f"wrote {written}"
                )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)


def _safe_filename_token(value: str) -> str:
    token = "".join(
        character if character.isalnum() or character in {"-", "_"} else "_"
        for character in str(value)
    ).strip("_")
    return (token or "unknown_run")[:128]


def _format_human_datetime(value: str) -> str:
    try:
        return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M:%S %z")
    except (TypeError, ValueError):
        return str(value or "[not recorded]")


__all__ = [
    "TERMINAL_RECEIPT_SCHEMA_VERSION",
    "ArtifactDeclaration",
    "ArtifactOutcome",
    "ArtifactState",
    "ResourceReleaseOutcome",
    "ResourceReleaseState",
    "TerminalKind",
    "TerminalReceipt",
    "TerminalReceiptSession",
    "TerminalReceiptWriteResult",
    "build_terminal_receipt",
    "inspect_declared_artifact",
    "write_terminal_receipt_bundle",
]
