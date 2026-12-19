"""Pure pre-device run-admission dependency graph for runtime."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any


class GateStatus(str, Enum):
    PASS = "pass"
    WARN = "warn"
    BLOCK = "block"
    SKIPPED = "skipped"


KNOWN_GATE_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "output": (),
    "input_frame": (),
    "geometry": ("input_frame",),
    "calibration": ("input_frame",),
    "roi": ("geometry",),
    "label_profile": (),
    "vision_recipe": ("roi",),
    "pressure_template": (),
    "pressure_safety": ("pressure_template",),
    "dataset_write": ("output",),
}


@dataclass(frozen=True)
class AdmissionGate:
    gate_id: str
    status: GateStatus
    reason_code: str
    message: str
    resolved_identity: str = ""
    evidence_paths: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, source: Mapping[str, Any]) -> AdmissionGate:
        gate_id = str(source.get("gate_id") or "").strip()
        if gate_id not in KNOWN_GATE_DEPENDENCIES:
            raise ValueError(f"unknown admission gate: {gate_id}")
        return cls(
            gate_id=gate_id,
            status=GateStatus(str(source.get("status") or "")),
            reason_code=str(source.get("reason_code") or "").strip(),
            message=str(source.get("message") or "").strip(),
            resolved_identity=str(source.get("resolved_identity") or "").strip(),
            evidence_paths=tuple(
                str(item).strip()
                for item in list(source.get("evidence_paths") or [])
                if str(item).strip()
            ),
            dependencies=KNOWN_GATE_DEPENDENCIES[gate_id],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "status": self.status.value,
            "reason_code": self.reason_code,
            "message": self.message,
            "resolved_identity": self.resolved_identity,
            "evidence_paths": list(self.evidence_paths),
            "dependencies": list(self.dependencies),
        }


@dataclass(frozen=True)
class RunAdmissionReport:
    gates: tuple[AdmissionGate, ...]
    execution_intent: dict[str, Any]
    schema_version: int = 1

    @property
    def admitted(self) -> bool:
        return not any(
            item.status in {GateStatus.BLOCK, GateStatus.SKIPPED}
            for item in self.gates
        )

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "admitted": self.admitted,
            "gates": [item.to_dict() for item in self.gates],
            "execution_intent": dict(self.execution_intent),
        }
        normalized = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return {**payload, "admission_sha256": hashlib.sha256(normalized).hexdigest()}

    def render_human_summary(self) -> str:
        intent = self.execution_intent
        lines = [
            "Dataset Builder — Run admission summary",
            f"Decision: {'READY FOR OPERATOR REVIEW' if self.admitted else 'BLOCKED'}",
            f"Mode: {intent.get('runtime_mode', 'unavailable')}",
            f"Output: {intent.get('output_root', 'unavailable')}",
            f"Pressure plan: {intent.get('pressure_plan_id', 'unavailable')}",
            f"Recording: {intent.get('recording_policy', 'unavailable')}",
            f"ROI profile: {intent.get('roi_profile_id', 'unavailable')}",
            f"Label profile: {intent.get('label_profile_id', 'unavailable')}",
            f"Vision recipe: {intent.get('vision_recipe_id', 'unavailable')}",
            "Ordered pressure phases:",
        ]
        phases = list(intent.get("pressure_phases") or [])
        lines.extend(
            f"  {index}. {item.get('step_id', '?')}: "
            f"O={item.get('target_oil_mbar', '?')} mbar, "
            f"W={item.get('target_water_mbar', '?')} mbar, "
            f"completion={item.get('completion_policy', '?')}"
            for index, item in enumerate(phases, start=1)
            if isinstance(item, Mapping)
        )
        lines.append("Admission gates:")
        lines.extend(
            f"  [{item.status.value.upper()}] {item.gate_id}: "
            f"{item.reason_code} — {item.message}"
            for item in self.gates
        )
        return "\n".join(lines)

    def save_bundle(self, json_path: str | Path) -> tuple[Path, Path]:
        machine = Path(json_path)
        human = machine.with_suffix(".txt")
        machine.parent.mkdir(parents=True, exist_ok=True)
        machine.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        human.write_text(self.render_human_summary(), encoding="utf-8")
        return machine, human


def evaluate_run_admission(
    gates: list[AdmissionGate], execution_intent: Mapping[str, Any]
) -> RunAdmissionReport:
    by_id = {item.gate_id: item for item in gates}
    if len(by_id) != len(gates):
        raise ValueError("admission gate IDs must be unique")
    missing = [gate_id for gate_id in KNOWN_GATE_DEPENDENCIES if gate_id not in by_id]
    if missing:
        raise ValueError(f"required admission gates missing: {', '.join(missing)}")
    resolved: dict[str, AdmissionGate] = {}
    for gate_id, dependencies in KNOWN_GATE_DEPENDENCIES.items():
        gate = by_id[gate_id]
        invalidating = [
            dependency
            for dependency in dependencies
            if resolved[dependency].status in {GateStatus.BLOCK, GateStatus.SKIPPED}
        ]
        if invalidating:
            gate = replace(
                gate,
                status=GateStatus.SKIPPED,
                reason_code="UPSTREAM_INVALID",
                message=f"Skipped because upstream gate(s) failed: {', '.join(invalidating)}",
                resolved_identity="",
            )
        resolved[gate_id] = replace(gate, dependencies=dependencies)
    return RunAdmissionReport(
        gates=tuple(resolved[gate_id] for gate_id in KNOWN_GATE_DEPENDENCIES),
        execution_intent=dict(execution_intent),
    )


def report_from_dict(source: Mapping[str, Any]) -> RunAdmissionReport:
    raw_gates = source.get("gates") or []
    if not isinstance(raw_gates, list):
        raise TypeError("gates must be a list")
    intent = source.get("execution_intent") or {}
    if not isinstance(intent, Mapping):
        raise TypeError("execution_intent must be a mapping")
    return evaluate_run_admission(
        [AdmissionGate.from_dict(item) for item in raw_gates if isinstance(item, Mapping)],
        intent,
    )


__all__ = [
    "KNOWN_GATE_DEPENDENCIES",
    "AdmissionGate",
    "GateStatus",
    "RunAdmissionReport",
    "evaluate_run_admission",
    "report_from_dict",
]
