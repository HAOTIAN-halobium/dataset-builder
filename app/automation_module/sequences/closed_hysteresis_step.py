# -*- coding: utf-8 -*-

"""Pure planning contract for the operator-supervised closed step loop."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
import math

from .pressure_sequence import MODE_STEP, PressureSequenceStep
from .pressure_channel_configuration import (
    PressureChannelConfiguration, compatibility_values, normalized_pressure_map,
    store_basis_pressures, store_channel_configuration, store_target_pressures,
)


STEP_SEQUENCE_MODE = "STEP_CLOSED_HYSTERESIS"
SEGMENT_DESCEND_BOUNDARY = "DESCEND_BOUNDARY"
SEGMENT_ASCEND_CLOSURE = "ASCEND_CLOSURE"
SEGMENT_DESCEND_RETURN = "DESCEND_RETURN"

BOUNDARY_SOURCE_MANUAL = "manual"
BOUNDARY_SOURCE_HARD_QC = "hard_qc"
BOUNDARY_SOURCE_BACKFLOW_MONITOR = "backflow_monitor"

BOUNDARY_UNDECIDED = "UNDECIDED"
BOUNDARY_DROPLET_PRESENT = "DROPLET_PRESENT"
BOUNDARY_NO_DROP_SUSPECTED = "NO_DROP_SUSPECTED"
BOUNDARY_NO_DROP_CONFIRMED = "NO_DROP_CONFIRMED"
BOUNDARY_BACKFLOW_SUSPECTED = "BACKFLOW_SUSPECTED"


@dataclass(frozen=True)
class BoundaryObservation:
    """Normalized observation port; manual grants authority only to manual input."""

    decision_status: str = BOUNDARY_UNDECIDED
    decision_source: str = BOUNDARY_SOURCE_MANUAL
    observed_at: str = ""
    observation_duration_sec: Optional[float] = None
    confidence: Optional[float] = None
    evidence: str = ""
    operator_confirmed: bool = False
    automation_authorized: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision_status": str(self.decision_status),
            "decision_source": str(self.decision_source),
            "observed_at": str(self.observed_at),
            "observation_duration_sec": self.observation_duration_sec,
            "confidence": self.confidence,
            "evidence": str(self.evidence),
            "operator_confirmed": bool(self.operator_confirmed),
            "automation_authorized": bool(self.automation_authorized),
        }

    def authorizes_manual_no_drop(self) -> bool:
        return bool(
            self.decision_source == BOUNDARY_SOURCE_MANUAL
            and self.operator_confirmed
            and self.decision_status
            in {BOUNDARY_NO_DROP_CONFIRMED, BOUNDARY_BACKFLOW_SUSPECTED}
        )


@dataclass(frozen=True)
class ClosedHysteresisStepSpec:
    """Channel-role based definition independent of pump COMPONENT operations."""

    fixed_logical_name: str
    stepped_logical_name: str
    fixed_target_mbar: float
    initiation_target_mbar: float
    step_mbar: float
    closure_target_mbar: float
    basis_oil_mbar: float
    basis_water_mbar: float
    fixed_physical_index: Optional[int] = None
    stepped_physical_index: Optional[int] = None
    stepped_safe_min_mbar: Optional[float] = None
    # Present only for channel-neutral plans; legacy two-channel files retain
    # their original fields and execution semantics.
    channel_configuration: Optional[PressureChannelConfiguration] = None
    fixed_pressures_mbar: Dict[str, float] = field(default_factory=dict)
    basis_pressures_mbar: Dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, source: Mapping[str, Any]) -> "ClosedHysteresisStepSpec":
        spec = cls(
            fixed_logical_name=str(source.get("fixed_logical_name") or "").strip().lower(),
            stepped_logical_name=str(source.get("stepped_logical_name") or "").strip().lower(),
            fixed_target_mbar=_one_decimal(source.get("fixed_target_mbar"), "fixed target"),
            initiation_target_mbar=_one_decimal(
                source.get("initiation_target_mbar"), "initiation target"
            ),
            step_mbar=_one_decimal(source.get("step_mbar"), "step magnitude"),
            closure_target_mbar=_one_decimal(
                source.get("closure_target_mbar"), "closure target"
            ),
            basis_oil_mbar=_one_decimal(source.get("basis_oil_mbar"), "basis oil"),
            basis_water_mbar=_one_decimal(source.get("basis_water_mbar"), "basis water"),
            fixed_physical_index=_optional_int(source.get("fixed_physical_index")),
            stepped_physical_index=_optional_int(source.get("stepped_physical_index")),
            stepped_safe_min_mbar=_optional_pressure(source.get("stepped_safe_min_mbar")),
            channel_configuration=(
                PressureChannelConfiguration.from_dict(source["pressure_channel_configuration"])
                if "pressure_channel_configuration" in source else None
            ),
            fixed_pressures_mbar=dict(source.get("fixed_pressures_mbar") or {}),
            basis_pressures_mbar=dict(source.get("pressure_basis_mbar") or {}),
        )
        spec.validate()
        return spec

    def validate(self) -> None:
        if self.channel_configuration is None:
            supported = {"oil", "water"}
            if self.fixed_logical_name not in supported or self.stepped_logical_name not in supported:
                raise ValueError("Legacy hysteresis requires oil and water channels")
            if self.fixed_logical_name == self.stepped_logical_name:
                raise ValueError("fixed and stepped pressure channels must be different")
        else:
            ids = {channel.channel_id for channel in self.channel_configuration.channels}
            if self.stepped_logical_name not in ids:
                raise ValueError("Choose a configured scanning channel")
            if set(self.fixed_pressures_mbar) != ids - {self.stepped_logical_name}:
                raise ValueError("Every other channel requires an explicit fixed pressure")
            normalized_pressure_map(self.basis_pressures_mbar, self.channel_configuration, label="basis")
            normalized_pressure_map(self.pressure_targets(self.initiation_target_mbar), self.channel_configuration, label="targets")
        if self.step_mbar <= 0.0:
            raise ValueError("step magnitude must be greater than zero")
        if self.stepped_safe_min_mbar is None:
            raise ValueError("stepped-channel safe minimum is required for bounded descent")
        if self.closure_target_mbar < self.initiation_target_mbar:
            raise ValueError("closure target must not be below the initiation target")
        if (_ticks(self.closure_target_mbar) - _ticks(self.initiation_target_mbar)) % _ticks(
            self.step_mbar
        ):
            raise ValueError("closure range must be exactly divisible by the step magnitude")
        if (
            self.stepped_safe_min_mbar is not None
            and self.initiation_target_mbar < self.stepped_safe_min_mbar
        ):
            raise ValueError("initiation target is below the stepped-channel safe minimum")

    def pressure_pair(self, stepped_target_mbar: float) -> Tuple[float, float]:
        target = _one_decimal(stepped_target_mbar, "stepped target")
        if self.channel_configuration is not None:
            return compatibility_values(self.channel_configuration, self.pressure_targets(target))
        if self.fixed_logical_name == "oil":
            return self.fixed_target_mbar, target
        return target, self.fixed_target_mbar

    def pressure_targets(self, stepped_target_mbar: float) -> Dict[str, float]:
        """Keep every fixed channel when realizing a dynamic scan step."""
        if self.channel_configuration is None:
            oil, water = self.pressure_pair(stepped_target_mbar)
            return {"oil": oil, "water": water}
        return {
            **{key: _one_decimal(value, key) for key, value in self.fixed_pressures_mbar.items()},
            self.stepped_logical_name: _one_decimal(stepped_target_mbar, "stepped target"),
        }

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "sequence_mode": STEP_SEQUENCE_MODE,
            "fixed_logical_name": self.fixed_logical_name,
            "stepped_logical_name": self.stepped_logical_name,
            "fixed_target_mbar": self.fixed_target_mbar,
            "initiation_target_mbar": self.initiation_target_mbar,
            "step_mbar": self.step_mbar,
            "closure_target_mbar": self.closure_target_mbar,
            "basis_oil_mbar": self.basis_oil_mbar,
            "basis_water_mbar": self.basis_water_mbar,
            "fixed_physical_index": self.fixed_physical_index,
            "stepped_physical_index": self.stepped_physical_index,
            "stepped_safe_min_mbar": self.stepped_safe_min_mbar,
        }
        if self.channel_configuration is not None:
            result.update(
                pressure_channel_configuration=self.channel_configuration.to_dict(),
                fixed_pressures_mbar=dict(self.fixed_pressures_mbar),
                pressure_basis_mbar=dict(self.basis_pressures_mbar),
            )
        return result


def make_closed_hysteresis_step(
    spec: ClosedHysteresisStepSpec,
    *,
    group_id: str,
    step_id: str,
    stepped_target_mbar: float,
    segment_id: str,
    visit_index: int,
    segment_index: int,
    requires_operator_confirmation: bool = False,
) -> PressureSequenceStep:
    oil, water = spec.pressure_pair(stepped_target_mbar)
    step = PressureSequenceStep(
        step_id=str(step_id),
        mode=MODE_STEP,
        target_oil_mbar=oil,
        target_water_mbar=water,
        basis_oil_mbar=spec.basis_oil_mbar,
        basis_water_mbar=spec.basis_water_mbar,
        group_id=str(group_id),
        locked_group=True,
        requires_operator_confirmation=bool(requires_operator_confirmation),
        metadata={
            "pressure_sequence_mode": STEP_SEQUENCE_MODE,
            "segment_id": str(segment_id),
            "path_role": str(segment_id),
            "visit_index": int(visit_index),
            "segment_index": int(segment_index),
            "stepped_target_mbar": _one_decimal(stepped_target_mbar, "stepped target"),
            "fixed_logical_name": spec.fixed_logical_name,
            "stepped_logical_name": spec.stepped_logical_name,
            "fixed_physical_index": spec.fixed_physical_index,
            "stepped_physical_index": spec.stepped_physical_index,
            "locked_group_policy": "no_reorder_or_midgroup_insert",
        },
    )
    if spec.channel_configuration is not None:
        store_channel_configuration(step.metadata, spec.channel_configuration)
        store_basis_pressures(step.metadata, spec.channel_configuration, spec.basis_pressures_mbar)
        store_target_pressures(step.metadata, spec.channel_configuration, spec.pressure_targets(stepped_target_mbar))
    return step


def next_descending_target(
    spec: ClosedHysteresisStepSpec,
    current_target_mbar: float,
) -> Optional[float]:
    candidate_ticks = _ticks(current_target_mbar) - _ticks(spec.step_mbar)
    candidate = candidate_ticks / 10.0
    if spec.stepped_safe_min_mbar is not None and candidate < spec.stepped_safe_min_mbar:
        return None
    return candidate


def realize_closed_return_targets(
    spec: ClosedHysteresisStepSpec,
    p_off_mbar: float,
) -> Tuple[List[float], List[float]]:
    """Return ascent and final-descent targets without duplicate turn points."""

    p_off_ticks = _ticks(p_off_mbar)
    step_ticks = _ticks(spec.step_mbar)
    initiation_ticks = _ticks(spec.initiation_target_mbar)
    closure_ticks = _ticks(spec.closure_target_mbar)
    first_ascent = p_off_ticks + step_ticks
    ascent = list(range(first_ascent, closure_ticks + 1, step_ticks))
    final_descent = list(range(closure_ticks - step_ticks, initiation_ticks - 1, -step_ticks))
    return [item / 10.0 for item in ascent], [item / 10.0 for item in final_descent]


def stepped_target_from_step(step: PressureSequenceStep, spec: ClosedHysteresisStepSpec) -> float:
    if "stepped_target_mbar" in dict(step.metadata or {}):
        return float(step.metadata["stepped_target_mbar"])
    return float(
        step.target_water_mbar
        if spec.stepped_logical_name == "water"
        else step.target_oil_mbar
    )


def group_steps(steps: Iterable[PressureSequenceStep], group_id: str) -> List[PressureSequenceStep]:
    return [step for step in steps if str(step.group_id or "") == str(group_id)]


def _ticks(value: Any) -> int:
    return int(round(float(value) * 10.0))


def _one_decimal(value: Any, label: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be numeric") from exc
    rounded = round(parsed, 1)
    if not math.isfinite(parsed) or parsed < 0:
        raise ValueError(f"{label} must be a finite non-negative pressure")
    if abs(parsed - rounded) > 1e-9:
        raise ValueError(f"{label} supports at most one decimal place")
    return rounded


def _optional_pressure(value: Any) -> Optional[float]:
    if value in {None, ""}:
        return None
    return _one_decimal(value, "safe minimum")


def _optional_int(value: Any) -> Optional[int]:
    if value in {None, ""}:
        return None
    return int(value)
