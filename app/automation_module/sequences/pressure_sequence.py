# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import math
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


REGIME_NO_DROP_SUSPECTED_BACKFLOW = "REGIME:NO_DROP_SUSPECTED_BACKFLOW"

OUTCOME_BAD_POINT = "OUTCOME:BAD_POINT"
OUTCOME_INTERRUPTED = "OUTCOME:INTERRUPTED"
OUTCOME_OPERATOR_EARLY_FINALIZED = "OUTCOME:OPERATOR_EARLY_FINALIZED"

BAD_POINT_REASON_NO_DROP_SUSPECTED_BACKFLOW = "NO_DROP_SUSPECTED_BACKFLOW"
BAD_POINT_REASON_MANUAL_BAD_POINT = "MANUAL_BAD_POINT"
BAD_POINT_REASON_UNSTABLE_OR_BALANCE_POINT = "UNSTABLE_OR_BALANCE_POINT"
BAD_POINT_REASON_OTHER = "OTHER"

INTERRUPT_REASON_PUMP_DISCONNECT = "PUMP_DISCONNECT"
INTERRUPT_REASON_OPERATOR_TERMINATED = "OPERATOR_TERMINATED"
INTERRUPT_REASON_OPERATOR_EMERGENCY_STOP = "OPERATOR_EMERGENCY_STOP"

ACTION_MARK_BAD_BY_X = "ACTION:X_MARK_BAD_POINT"
ACTION_MARK_BAD_BY_G = "ACTION:G_MANUAL_BAD_POINT_DISCARD"
ACTION_INTERRUPT_BY_PUMP_DISCONNECT = "ACTION:PUMP_DISCONNECT_INTERRUPT"
ACTION_EMERGENCY_STOP_BY_X = "ACTION:X_EMERGENCY_STOP"

BAD_POINT_REASON_CHOICES = [
    {
        "reason_code": BAD_POINT_REASON_NO_DROP_SUSPECTED_BACKFLOW,
        "reason_label": "No droplet / suspected backflow",
        "regime_code": REGIME_NO_DROP_SUSPECTED_BACKFLOW,
    },
    {
        "reason_code": BAD_POINT_REASON_MANUAL_BAD_POINT,
        "reason_label": "Manual bad point",
        "regime_code": REGIME_NO_DROP_SUSPECTED_BACKFLOW,
    },
    {
        "reason_code": BAD_POINT_REASON_UNSTABLE_OR_BALANCE_POINT,
        "reason_label": "Unstable or balance-point condition",
        "regime_code": REGIME_NO_DROP_SUSPECTED_BACKFLOW,
    },
    {
        "reason_code": BAD_POINT_REASON_OTHER,
        "reason_label": "Other operator-marked negative point",
        "regime_code": REGIME_NO_DROP_SUSPECTED_BACKFLOW,
    },
]

MODE_STARTUP = "startup"
MODE_STEP = "step"
MODE_CUSTOM = "custom"
MODE_MANUAL = "manual"
PLAN_MODES = {MODE_STARTUP, MODE_STEP, MODE_CUSTOM, MODE_MANUAL}

COMPLETION_STEADY_STATE = "steady_state"
COMPLETION_FIXED_DURATION = "fixed_duration"
COMPLETION_OPERATOR = "operator"
COMPLETION_PRESSURE_READY = "pressure_ready"
COMPLETION_POLICIES = {
    COMPLETION_STEADY_STATE,
    COMPLETION_FIXED_DURATION,
    COMPLETION_OPERATOR,
    COMPLETION_PRESSURE_READY,
}

STEP_PURPOSE_MEASUREMENT = "measurement"
STEP_PURPOSE_CONDITIONING = "conditioning"
STEP_PURPOSE_BASIS_WAIT = "basis_wait"
STEP_PURPOSE_TERMINAL_BASIS = "terminal_basis"
STEP_PURPOSES = {
    STEP_PURPOSE_MEASUREMENT,
    STEP_PURPOSE_CONDITIONING,
    STEP_PURPOSE_BASIS_WAIT,
    STEP_PURPOSE_TERMINAL_BASIS,
}

ACQUISITION_DATASET_POINT = "dataset_point"
ACQUISITION_EVIDENCE_ONLY = "evidence_only"
ACQUISITION_POLICIES = {
    ACQUISITION_DATASET_POINT,
    ACQUISITION_EVIDENCE_ONLY,
}

STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"
STATUS_DONE = "done"
STATUS_EXCLUDED = "excluded"
STATUS_INTERRUPTED = "interrupted"
STATUS_TERMINATED = "terminated"
STATUS_OPERATOR_FINALIZED = "operator_finalized"

SUPPORTED_PLAN_SCHEMA_VERSION = 3
PLAN_STATUSES = {
    STATUS_PENDING,
    STATUS_ACTIVE,
    STATUS_DONE,
    STATUS_EXCLUDED,
    STATUS_INTERRUPTED,
    STATUS_TERMINATED,
    STATUS_OPERATOR_FINALIZED,
}

RUNTIME_METADATA_KEYS = {
    "queue_handoff_confirmed_at",
    'operator_pause_id', 'retake_of_step_id', 'retake_of_point_id', 'interrupted_point_id',
    'resume_segment_id', 'source_cycle_id', 'source_group_id',
    'resumed_after_point_id',
    'preparation_source', 'preparation_source_step_id',
    "activated_at",
    "operator_confirmed_for_transition",
    "transition_confirmation_source",
    "confirmed_at",
    "pressure_applied",
    "pressure_applied_at",
    "done_at",
    "interrupted_at",
    "interruption_reason",
    "outcome_code",
    "reason_code",
    "reason_label",
    "action_code",
    "operator_note",
    "outcome_marked_at",
    "operator_finalized_at",
    "operator_finalize_request_time",
    "basis_return_command_time",
    "recorder_stop_time",
    "operator_finalize_commit_time",
}

# These identify an execution, not the reusable pressure protocol.
RUN_BINDING_METADATA_KEYS = {
    "run_id", "run_storage", "study_run_id", "workflow_run_id",
    "study_evidence_dir", "workflow_evidence_dir",
    "pressure_trace_reference", "pressure_trace_reference_scope",
}
PLAN_RUNTIME_METADATA_KEYS = RUN_BINDING_METADATA_KEYS | {
    'operator_pause', 'operator_pause_history',
    "execution_started_at", "execution_clock_domain", "completed_at", "automation_elapsed_sec",
    "basis_confirmed", "basis_confirmed_at", "basis_hold_pending", "basis_hold_step_id",
    "basis_hold_oil_mbar", "basis_hold_water_mbar", "basis_hold_entered_at", "basis_hold_mode",
    "basis_hold_group_id", "basis_hold_confirmed_at",
    "platform_ready", "platform_ready_at", "platform_ready_step_id",
    "manual_priming_confirmed", "manual_priming_confirmed_at",
    "automatic_liquid_path",
    "manual_priming_confirmation_source", "manual_priming_operator_note", "run_authorization_reset_reason",
    "study_cycle_restart_required", "study_cycle_restart_staged", "study_interrupted_cycle_id",
    "study_restart_counter", "study_restart_cycle_id", "study_restart_policy", "study_restart_block_reason",
}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def normalize_bad_point_record(record: Any = None, *, note: str = "") -> Dict[str, Any]:
    """
    Normalize old free-text NOTE input and the new reason-selection input.

    The record keeps dataset_writer unchanged, so this record is the stable
    sequence/audit/metadata vocabulary that later writer schema work can consume.
    """
    if isinstance(record, dict):
        source = dict(record)
        operator_note = str(source.get("operator_note", source.get("note", note)) or "").strip()
        reason_code = str(source.get("reason_code") or BAD_POINT_REASON_NO_DROP_SUSPECTED_BACKFLOW)
        choice = _bad_point_choice_for_reason(reason_code)
        return {
            "outcome_code": str(source.get("outcome_code") or OUTCOME_BAD_POINT),
            "reason_code": reason_code,
            "reason_label": str(source.get("reason_label") or choice["reason_label"]),
            "regime_code": str(source.get("regime_code") or choice["regime_code"]),
            "action_code": str(source.get("action_code") or ACTION_MARK_BAD_BY_X),
            "operator_note": operator_note,
        }
    operator_note = str(record if record is not None else note or "").strip()
    choice = _bad_point_choice_for_reason(BAD_POINT_REASON_NO_DROP_SUSPECTED_BACKFLOW)
    return {
        "outcome_code": OUTCOME_BAD_POINT,
        "reason_code": choice["reason_code"],
        "reason_label": choice["reason_label"],
        "regime_code": choice["regime_code"],
        "action_code": ACTION_MARK_BAD_BY_X,
        "operator_note": operator_note,
    }


def _bad_point_choice_for_reason(reason_code: str) -> Dict[str, str]:
    for choice in BAD_POINT_REASON_CHOICES:
        if choice["reason_code"] == reason_code:
            return choice
    return BAD_POINT_REASON_CHOICES[0]


@dataclass
class PressureSequenceStep:
    """
    Persistable description of one pressure-condition point.

    Stores only facts required for planning and audit, without directly controlling the pump.
    The live workflow controller still executes set_pressure after confirmation.
    """

    step_id: str
    mode: str
    target_oil_mbar: float
    target_water_mbar: float
    basis_oil_mbar: float = 0.0
    basis_water_mbar: float = 0.0
    group_id: Optional[str] = None
    locked_group: bool = False
    requires_operator_confirmation: bool = True
    completion_policy: str = COMPLETION_STEADY_STATE
    condition_duration_sec: Optional[float] = None
    step_purpose: str = STEP_PURPOSE_MEASUREMENT
    acquisition_policy: str = ACQUISITION_DATASET_POINT
    status: str = STATUS_PENDING
    regime_code: str = ""
    note: str = ""
    created_at: str = field(default_factory=_now_iso)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.completion_policy = normalize_completion_policy(
            self.completion_policy,
            self.condition_duration_sec,
        )
        self.condition_duration_sec = normalize_condition_duration(
            self.completion_policy,
            self.condition_duration_sec,
        )
        self.step_purpose = normalize_step_purpose(self.step_purpose)
        self.acquisition_policy = normalize_acquisition_policy(self.acquisition_policy)
        validate_step_semantics(self)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "mode": self.mode,
            "target_oil_mbar": float(self.target_oil_mbar),
            "target_water_mbar": float(self.target_water_mbar),
            "basis_oil_mbar": float(self.basis_oil_mbar),
            "basis_water_mbar": float(self.basis_water_mbar),
            "group_id": self.group_id,
            "locked_group": bool(self.locked_group),
            "requires_operator_confirmation": bool(self.requires_operator_confirmation),
            "completion_policy": self.completion_policy,
            "condition_duration_sec": self.condition_duration_sec,
            "step_purpose": self.step_purpose,
            "acquisition_policy": self.acquisition_policy,
            "status": self.status,
            "regime_code": self.regime_code,
            "note": self.note,
            "created_at": self.created_at,
            "metadata": dict(self.metadata or {}),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PressureSequenceStep":
        return cls(
            step_id=str(data.get("step_id") or _new_id("step")),
            mode=str(data.get("mode") or MODE_CUSTOM),
            target_oil_mbar=float(data.get("target_oil_mbar", 0.0)),
            target_water_mbar=float(data.get("target_water_mbar", 0.0)),
            basis_oil_mbar=float(data.get("basis_oil_mbar", 0.0)),
            basis_water_mbar=float(data.get("basis_water_mbar", 0.0)),
            group_id=data.get("group_id"),
            locked_group=bool(data.get("locked_group", False)),
            requires_operator_confirmation=bool(
                data.get("requires_operator_confirmation", True)
            ),
            completion_policy=str(
                data.get("completion_policy") or COMPLETION_STEADY_STATE
            ),
            condition_duration_sec=data.get("condition_duration_sec"),
            step_purpose=str(data.get("step_purpose") or STEP_PURPOSE_MEASUREMENT),
            acquisition_policy=str(
                data.get("acquisition_policy") or ACQUISITION_DATASET_POINT
            ),
            status=str(data.get("status") or STATUS_PENDING),
            regime_code=str(data.get("regime_code") or ""),
            note=str(data.get("note") or ""),
            created_at=str(data.get("created_at") or _now_iso()),
            metadata=dict(data.get("metadata") or {}),
        )

    def is_active_queue_item(self) -> bool:
        return self.status not in {
            STATUS_DONE,
            STATUS_EXCLUDED,
            STATUS_INTERRUPTED,
            STATUS_TERMINATED,
            STATUS_OPERATOR_FINALIZED,
        }


@dataclass
class PressureSequencePlan:
    """Pressure-sequence plan for a single run."""

    plan_id: str
    basis_oil_mbar: float = 0.0
    basis_water_mbar: float = 0.0
    schema_version: int = 3
    auto_advance_enabled: bool = False
    created_at: str = field(default_factory=_now_iso)
    steps: List[PressureSequenceStep] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "plan_id": self.plan_id,
            "basis_oil_mbar": float(self.basis_oil_mbar),
            "basis_water_mbar": float(self.basis_water_mbar),
            "auto_advance_enabled": bool(self.auto_advance_enabled),
            "created_at": self.created_at,
            "steps": [step.to_dict() for step in self.steps],
            "metadata": dict(self.metadata or {}),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PressureSequencePlan":
        return cls(
            plan_id=str(data.get("plan_id") or _new_id("plan")),
            basis_oil_mbar=float(data.get("basis_oil_mbar", 0.0)),
            basis_water_mbar=float(data.get("basis_water_mbar", 0.0)),
            schema_version=int(data.get("schema_version", 1)),
            auto_advance_enabled=bool(data.get("auto_advance_enabled", False)),
            created_at=str(data.get("created_at") or _now_iso()),
            steps=[
                PressureSequenceStep.from_dict(item)
                for item in list(data.get("steps") or [])
                if isinstance(item, dict)
            ],
            metadata=dict(data.get("metadata") or {}),
        )

    def save_json(self, path: str | Path) -> Path:
        validate_pressure_sequence_plan(self)
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

    @classmethod
    def load_json(cls, path: str | Path) -> "PressureSequencePlan":
        from .pressure_template_input import parse_json, validate_template_payload
        data = parse_json(Path(path).read_text(encoding="utf-8-sig"))
        validate_template_payload(data, "steps")
        if not isinstance(data, dict):
            raise ValueError("pressure sequence plan JSON must contain an object")
        # Validate the file boundary before permissive legacy field defaults.
        # Otherwise an unrelated JSON object becomes an empty replacement plan,
        # and malformed step entries can be silently discarded by from_dict.
        steps = data.get("steps")
        if not isinstance(steps, list) or any(not isinstance(item, dict) for item in steps):
            raise ValueError("pressure sequence template must contain a steps array of objects")
        plan = cls.from_dict(data)
        validate_pressure_sequence_plan(plan)
        return plan

    def active_steps(self) -> List[PressureSequenceStep]:
        return [step for step in self.steps if step.is_active_queue_item()]

    def find_step(self, step_id: str) -> Optional[PressureSequenceStep]:
        for step in self.steps:
            if step.step_id == step_id:
                return step
        return None

    def append_step(self, step: PressureSequenceStep) -> PressureSequenceStep:
        self.steps.append(step)
        return step


def create_empty_plan(
    *,
    basis_oil_mbar: float = 0.0,
    basis_water_mbar: float = 0.0,
    plan_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> PressureSequencePlan:
    return PressureSequencePlan(
        plan_id=str(plan_id or _new_id("plan")),
        basis_oil_mbar=float(basis_oil_mbar),
        basis_water_mbar=float(basis_water_mbar),
        metadata=dict(metadata or {}),
    )


def normalize_completion_policy(policy: Any, duration_sec: Any = None) -> str:
    normalized = str(policy or COMPLETION_STEADY_STATE).strip().lower()
    if normalized not in COMPLETION_POLICIES:
        raise ValueError(f"unsupported completion policy: {policy}")
    if normalized != COMPLETION_FIXED_DURATION and duration_sec not in {None, ""}:
        raise ValueError(
            "condition duration is only valid for fixed_duration completion"
        )
    return normalized


def normalize_condition_duration(policy: str, duration_sec: Any) -> Optional[float]:
    if policy != COMPLETION_FIXED_DURATION:
        return None
    try:
        duration = float(duration_sec)
    except (TypeError, ValueError) as exc:
        raise ValueError("fixed_duration completion requires a duration") from exc
    if not (duration > 0.0 and duration < float("inf")):
        raise ValueError("fixed duration must be finite and greater than zero")
    return duration


def normalize_step_purpose(value: Any) -> str:
    normalized = str(value or STEP_PURPOSE_MEASUREMENT).strip().lower()
    if normalized not in STEP_PURPOSES:
        raise ValueError(f"unsupported pressure-step purpose: {value}")
    return normalized


def normalize_acquisition_policy(value: Any) -> str:
    normalized = str(value or ACQUISITION_DATASET_POINT).strip().lower()
    if normalized not in ACQUISITION_POLICIES:
        raise ValueError(f"unsupported pressure-step acquisition policy: {value}")
    return normalized


def validate_pressure_sequence_plan(plan: PressureSequencePlan) -> None:
    """Fail closed on malformed or unsupported sequence plans."""

    if not str(plan.plan_id or "").strip():
        raise ValueError("pressure sequence plan_id cannot be empty")
    if not 1 <= int(plan.schema_version) <= SUPPORTED_PLAN_SCHEMA_VERSION:
        raise ValueError(
            "unsupported pressure sequence schema_version: "
            f"{plan.schema_version}; supported range is 1-{SUPPORTED_PLAN_SCHEMA_VERSION}"
        )
    step_ids = [str(step.step_id or "").strip() for step in plan.steps]
    if any(not step_id for step_id in step_ids):
        raise ValueError("pressure sequence step_id cannot be empty")
    if len(step_ids) != len(set(step_ids)):
        raise ValueError("pressure sequence step_id values must be unique")
    for step in plan.steps:
        if not (
            math.isfinite(float(step.target_oil_mbar))
            and math.isfinite(float(step.target_water_mbar))
        ):
            raise ValueError(f"pressure target must be finite: {step.step_id}")
        if step.metadata.get("recording_scope") == "initialization" and not plan.metadata.get("liquid_path_template"):
            raise ValueError("Initialization recording belongs to an independent liquid-path template")
        validate_step_semantics(step)


def validate_step_semantics(step: PressureSequenceStep) -> None:
    """Reject plans that could silently write control steps as Dataset points."""

    if not isinstance(step.mode, str) or step.mode not in PLAN_MODES:
        raise ValueError(f"unsupported pressure-step mode: {step.mode}")
    if not isinstance(step.status, str) or step.status not in PLAN_STATUSES:
        raise ValueError(f"unsupported pressure-step status: {step.status}")
    from contracts_module.recording_selection import recording_selection
    if any(key in step.metadata for key in (
        "recording_streams", "video_recording_policy", "raw_recording_required", "ui_recording_required",
    )):
        selected = recording_selection(step.metadata)
        conditioning_video = (step.step_purpose == "conditioning"
            and step.completion_policy == "fixed_duration")
        if step.acquisition_policy == ACQUISITION_EVIDENCE_ONLY and (selected.ui or selected.raw) and not conditioning_video:
            raise ValueError("Only fixed-duration conditioning control steps support video")

    if step.step_purpose == STEP_PURPOSE_MEASUREMENT:
        if step.acquisition_policy != ACQUISITION_DATASET_POINT:
            raise ValueError("measurement steps must use dataset_point acquisition")
        if step.completion_policy == COMPLETION_PRESSURE_READY:
            raise ValueError("measurement steps cannot complete on pressure readiness alone")
        return
    if step.acquisition_policy != ACQUISITION_EVIDENCE_ONLY:
        raise ValueError("control steps must use evidence_only acquisition")
    if step.completion_policy not in {
        COMPLETION_FIXED_DURATION,
        COMPLETION_PRESSURE_READY,
    }:
        raise ValueError(
            "control steps require fixed_duration or pressure_ready completion"
        )
    if (
        step.step_purpose == STEP_PURPOSE_TERMINAL_BASIS
        and step.completion_policy != COMPLETION_PRESSURE_READY
    ):
        raise ValueError("terminal_basis must complete after pressure readiness")


def build_custom_sequence(
    targets: Iterable[Tuple[float, float]],
    *,
    basis: Tuple[float, float] = (0.0, 0.0),
    plan_id: Optional[str] = None,
) -> PressureSequencePlan:
    plan = create_empty_plan(
        basis_oil_mbar=float(basis[0]),
        basis_water_mbar=float(basis[1]),
        plan_id=plan_id,
        metadata={"builder": MODE_CUSTOM},
    )
    for index, (oil, water) in enumerate(targets, start=1):
        plan.append_step(
            PressureSequenceStep(
                step_id=f"custom_{index:03d}",
                mode=MODE_CUSTOM,
                target_oil_mbar=float(oil),
                target_water_mbar=float(water),
                basis_oil_mbar=plan.basis_oil_mbar,
                basis_water_mbar=plan.basis_water_mbar,
                requires_operator_confirmation=True,
            )
        )
    return plan


def build_startup_sequence(
    targets: Iterable[Tuple[float, float]],
    *,
    basis: Tuple[float, float] = (0.0, 0.0),
    plan_id: Optional[str] = None,
) -> PressureSequencePlan:
    plan = create_empty_plan(
        basis_oil_mbar=float(basis[0]),
        basis_water_mbar=float(basis[1]),
        plan_id=plan_id,
        metadata={"builder": MODE_STARTUP, "basis_policy": "operator_confirmed"},
    )
    for index, (oil, water) in enumerate(targets, start=1):
        plan.append_step(
            PressureSequenceStep(
                step_id=f"startup_{index:03d}",
                mode=MODE_STARTUP,
                target_oil_mbar=float(oil),
                target_water_mbar=float(water),
                basis_oil_mbar=plan.basis_oil_mbar,
                basis_water_mbar=plan.basis_water_mbar,
                requires_operator_confirmation=True,
                metadata={"return_to_basis_after_step": True},
            )
        )
    return plan


def build_step_sequence(
    start: Tuple[float, float],
    delta: Tuple[float, float],
    count: int,
    *,
    basis: Tuple[float, float] = (0.0, 0.0),
    plan_id: Optional[str] = None,
    group_id: Optional[str] = None,
    exclude_indices: Optional[Iterable[int]] = None,
) -> PressureSequencePlan:
    # Human-facing step indices are one-based, matching how operators review
    # generated pressure tables before running them.
    excluded: Set[int] = {int(item) for item in (exclude_indices or [])}
    group = str(group_id or _new_id("step_group"))
    plan = create_empty_plan(
        basis_oil_mbar=float(basis[0]),
        basis_water_mbar=float(basis[1]),
        plan_id=plan_id,
        metadata={
            "builder": MODE_STEP,
            "locked_group_id": group,
            "excluded_indices": sorted(excluded),
        },
    )
    for index in range(max(0, int(count))):
        human_index = index + 1
        is_excluded = human_index in excluded
        plan.append_step(
            PressureSequenceStep(
                step_id=f"{group}_{human_index:03d}",
                mode=MODE_STEP,
                target_oil_mbar=float(start[0]) + index * float(delta[0]),
                target_water_mbar=float(start[1]) + index * float(delta[1]),
                basis_oil_mbar=plan.basis_oil_mbar,
                basis_water_mbar=plan.basis_water_mbar,
                group_id=group,
                locked_group=True,
                requires_operator_confirmation=True,
                status=STATUS_EXCLUDED if is_excluded else STATUS_PENDING,
                regime_code=REGIME_NO_DROP_SUSPECTED_BACKFLOW if is_excluded else "",
                note="excluded during step-plan build" if is_excluded else "",
                metadata={
                    "step_index": human_index,
                    "excluded_at_plan_build": bool(is_excluded),
                    "locked_group_policy": "no_reorder_or_midgroup_insert",
                },
            )
        )
    return plan


def mark_step_excluded(
    plan: PressureSequencePlan,
    step_id: str,
    *,
    note: str = "",
    regime_code: str = REGIME_NO_DROP_SUSPECTED_BACKFLOW,
) -> PressureSequenceStep:
    step = plan.find_step(step_id)
    if step is None:
        raise KeyError(f"unknown pressure sequence step: {step_id}")
    step.status = STATUS_EXCLUDED
    step.regime_code = str(regime_code)
    step.note = str(note or "")
    return step


def clone_plan_as_template(
    plan: PressureSequencePlan,
    *,
    template_name: Optional[str] = None,
) -> PressureSequencePlan:
    """
    Create a reusable template copy from any run plan.

    Runtime-only state is removed so a later run cannot accidentally inherit
    "already applied" or "already done" pressure-step state from old data.
    """

    metadata = {key: value for key, value in (plan.metadata or {}).items() if key not in PLAN_RUNTIME_METADATA_KEYS}
    metadata.update(
        {
            "source_plan_id": plan.plan_id,
            "template_kind": "pressure_sequence_template",
        }
    )
    if template_name:
        metadata["template_name"] = str(template_name)
    template = PressureSequencePlan(
        plan_id=_new_id("template"),
        basis_oil_mbar=plan.basis_oil_mbar,
        basis_water_mbar=plan.basis_water_mbar,
        schema_version=plan.schema_version,
        # Auto-advance is run-local consent and must not enter a reusable
        # template, even when the source run had it enabled.
        auto_advance_enabled=False,
        metadata=metadata,
        steps=[clone_step_for_template(step) for step in plan.steps],
    )
    if "canonical_plan_sha256" in metadata:
        from .workflow_execution_contract import canonical_plan_sha256
        template.metadata["canonical_plan_sha256"] = canonical_plan_sha256(template)
    return template


def clone_template_for_run(
    template_plan: PressureSequencePlan,
    *,
    template_path: Optional[str | Path] = None,
) -> PressureSequencePlan:
    """Create a fresh run-local plan from a reusable template plan."""

    from .workflow_execution_contract import canonical_plan_sha256

    stored_template_sha256 = str(
        (template_plan.metadata or {}).get("canonical_plan_sha256") or ""
    )
    computed_template_sha256 = canonical_plan_sha256(template_plan)
    if stored_template_sha256 and stored_template_sha256 != computed_template_sha256:
        raise ValueError(
            "pressure sequence template canonical hash does not match its content"
        )
    metadata = {key: value for key, value in (template_plan.metadata or {}).items() if key not in PLAN_RUNTIME_METADATA_KEYS}
    metadata.update(
        {
            "source": "pressure_sequence_template",
            "source_template_plan_id": template_plan.plan_id,
            "source_template_sha256": computed_template_sha256,
        }
    )
    if template_path is not None:
        metadata["source_template_path"] = str(template_path)
    return PressureSequencePlan(
        plan_id=_new_id("plan"),
        basis_oil_mbar=template_plan.basis_oil_mbar,
        basis_water_mbar=template_plan.basis_water_mbar,
        schema_version=template_plan.schema_version,
        # Every fresh run starts supervised. The operator may opt in again for
        # that run after reviewing its concrete queue.
        auto_advance_enabled=False,
        metadata=metadata,
        steps=[clone_step_for_template(step) for step in template_plan.steps],
    )


def clone_step_for_template(step: PressureSequenceStep) -> PressureSequenceStep:
    """Copy one step while stripping state that belongs only to a finished run."""

    status = step.status if step.status == STATUS_EXCLUDED else STATUS_PENDING
    metadata = {
        key: value
        for key, value in dict(step.metadata or {}).items()
        if key not in RUNTIME_METADATA_KEYS and key not in RUN_BINDING_METADATA_KEYS
    }
    regime_code = step.regime_code if status == STATUS_EXCLUDED else ""
    note = step.note if status == STATUS_EXCLUDED or step.status == STATUS_PENDING else ""
    return PressureSequenceStep(
        step_id=step.step_id,
        mode=step.mode,
        target_oil_mbar=step.target_oil_mbar,
        target_water_mbar=step.target_water_mbar,
        basis_oil_mbar=step.basis_oil_mbar,
        basis_water_mbar=step.basis_water_mbar,
        group_id=step.group_id,
        locked_group=step.locked_group,
        requires_operator_confirmation=step.requires_operator_confirmation,
        completion_policy=step.completion_policy,
        condition_duration_sec=step.condition_duration_sec,
        step_purpose=step.step_purpose,
        acquisition_policy=step.acquisition_policy,
        status=status,
        regime_code=regime_code,
        note=note,
        metadata=metadata,
    )
