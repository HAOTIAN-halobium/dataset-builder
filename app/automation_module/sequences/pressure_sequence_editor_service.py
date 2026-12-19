# -*- coding: utf-8 -*-

"""Pressure-plan editing boundary with no pump or experiment execution access."""

from __future__ import annotations

import math
import uuid
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .pressure_channel_configuration import (
    basis_pressures_from_metadata,
    channel_configuration_from_metadata,
    compatibility_values,
    runtime_channel_block_reason,
    store_target_pressures,
    target_pressures_from_metadata,
)

from .pressure_sequence import (
    COMPLETION_FIXED_DURATION,
    COMPLETION_STEADY_STATE,
    MODE_CUSTOM,
    MODE_STARTUP,
    MODE_STEP,
    STATUS_EXCLUDED,
    STATUS_PENDING,
    PressureSequencePlan,
    PressureSequenceStep,
    normalize_completion_policy,
    normalize_condition_duration,
)
from .closed_hysteresis_step import ClosedHysteresisStepSpec


class PressureSequenceEditError(ValueError):
    """Raised when an editor command would violate the plan boundary."""


@dataclass(frozen=True)
class PressureSequenceEditorPorts:
    """Narrow callbacks supplied by the host without exposing runtime objects."""

    plan_getter: Callable[[], PressureSequencePlan]
    append_custom_step: Callable[..., PressureSequenceStep]
    commit_edit: Callable[[str, Optional[str], Dict[str, Any]], None]
    load_template: Callable[[str], Dict[str, Any]]
    export_template: Callable[[str, str], Path]
    flush: Optional[Callable[[], None]] = None
    new_run: Optional[Callable[[], Dict[str, Any]]] = None
    resume_run: Optional[Callable[[str], Dict[str, Any]]] = None
    list_saved_runs: Optional[Callable[[], list[Dict[str, Any]]]] = None
    quarantine_corrupt_plan: Optional[Callable[[str], Path]] = None
    append_startup_step: Optional[Callable[..., PressureSequenceStep]] = None
    configure_step_execution: Optional[
        Callable[[str, str, Optional[float], bool], PressureSequenceStep]
    ] = None
    set_auto_advance_enabled: Optional[Callable[[bool], bool]] = None
    append_closed_hysteresis_group: Optional[
        Callable[[Dict[str, Any], str], PressureSequenceStep]
    ] = None
    remove_pending_locked_group: Optional[Callable[[str], Dict[str, Any]]] = None
    select_builder_mode: Optional[Callable[[str], str]] = None
    confirm_startup_basis: Optional[Callable[[float, float, str, bool], Dict[str, Any]]] = None
    confirm_channel_basis: Optional[Callable[[dict[str, float], str, bool], Dict[str, Any]]] = None
    remembered_basis_getter: Optional[Callable[[], Dict[str, Any]]] = None
    remembered_basis_saver: Optional[Callable[[float, float], Any]] = None
    current_pressure_getter: Optional[Callable[[], Any]] = None
    basis_tolerance_mbar: float = 6.0
    validate_pressure_pair: Optional[Callable[[float, float], Any]] = None
    safety_limits_getter: Optional[Callable[[], Dict[str, Any]]] = None
    platform_startup_profile_getter: Optional[Callable[[], Dict[str, Any]]] = None
    apply_platform_startup_profile: Optional[
        Callable[[Dict[str, Any], Dict[str, str]], Dict[str, Any]]
    ] = None
    confirm_manual_priming: Optional[Callable[[str, str], Dict[str, Any]]] = None
    template_load_block_reason: Optional[Callable[[], str]] = None


class PressureSequenceEditorService:
    """
    Edit pending custom rows only.

    This service intentionally cannot apply pressure, start recording, advance
    steady-state logic, or write datasets. Its only persisted effects are the
    pressure plan and the controller-owned audit sidecar.
    """

    def __init__(self, ports: PressureSequenceEditorPorts):
        self._ports = ports
        self._revision = 0

    def snapshot(self) -> Dict[str, Any]:
        plan = self._plan()
        channel_configuration = channel_configuration_from_metadata(plan.metadata)
        channel_runtime_reason = runtime_channel_block_reason(channel_configuration)
        basis_pressures = basis_pressures_from_metadata(
            plan.metadata,
            channel_configuration,
            fallback_oil=plan.basis_oil_mbar,
            fallback_water=plan.basis_water_mbar,
        )
        builder_mode = self._builder_mode(plan)
        rows = []
        for index, step in enumerate(plan.steps, start=1):
            editable = self._is_editable(step) and not channel_runtime_reason
            restorable = self._is_restorable(step)
            removable_group = self._is_removable_locked_group(step, plan)
            rows.append(
                {
                    **step.to_dict(),
                    "target_pressures_mbar": target_pressures_from_metadata(
                        step.metadata,
                        channel_configuration,
                        fallback_oil=step.target_oil_mbar,
                        fallback_water=step.target_water_mbar,
                    ),
                    "display_index": index,
                    "editable": editable,
                    "restorable": restorable,
                    "removable_group": removable_group,
                    "can_move_up": editable and self._adjacent_editable_index(index - 1, -1) is not None,
                    "can_move_down": editable and self._adjacent_editable_index(index - 1, 1) is not None,
                }
            )
        return {
            "revision": self._revision,
            "plan_id": plan.plan_id,
            "basis_oil_mbar": float(plan.basis_oil_mbar),
            "basis_water_mbar": float(plan.basis_water_mbar),
            "pressure_channel_configuration": channel_configuration.to_dict(),
            "basis_pressures_mbar": basis_pressures,
            "runtime_channel_block_reason": channel_runtime_reason,
            "rows": rows,
            "active_step_count": len(plan.active_steps()),
            "can_load_template": not self._template_load_block_reason(),
            "safety_limits": self._read_safety_limits(),
            "saved_runs": self.list_saved_runs(),
            "builder_mode": builder_mode,
            "basis_confirmed": plan.metadata.get("basis_confirmed") is True,
            "basis_confirmed_at": str(plan.metadata.get("basis_confirmed_at") or ""),
            "basis_reconfirm_allowed": all(
                step.status in {STATUS_PENDING, STATUS_EXCLUDED}
                for step in plan.steps
            ),
            "remembered_basis": self._read_remembered_basis(),
            "auto_advance_enabled": bool(plan.auto_advance_enabled),
            "platform_startup_profile": self.get_platform_startup_profile(),
            "manual_priming_confirmed": bool(
                plan.metadata.get("manual_priming_confirmed", False)
            ),
            "platform_ready": bool(plan.metadata.get("platform_ready", False)),
        }

    def get_platform_startup_profile(self) -> Dict[str, Any]:
        if self._ports.platform_startup_profile_getter is None:
            return {}
        return dict(self._ports.platform_startup_profile_getter() or {})

    def apply_platform_startup_profile(
        self,
        *,
        conditioning_oil_mbar: float,
        conditioning_water_mbar: float,
        conditioning_duration_sec: float,
        basis_oil_mbar: float,
        basis_water_mbar: float,
        basis_wait_sec: float,
        manual_priming_required: bool = True,
    ) -> Dict[str, Any]:
        """Validate runtime overrides before forwarding a profile snapshot."""

        if self._ports.apply_platform_startup_profile is None:
            raise PressureSequenceEditError("platform-startup profile interface is unavailable")
        if self._plan().steps:
            raise PressureSequenceEditError('Platform startup configuration can be applied only to an empty plan')
        conditioning_oil, conditioning_water = self._validated_pair(
            conditioning_oil_mbar, conditioning_water_mbar
        )
        basis_oil, basis_water = self._validated_pair(
            basis_oil_mbar, basis_water_mbar
        )
        conditioning_duration = float(conditioning_duration_sec)
        basis_wait = float(basis_wait_sec)
        if not math.isfinite(conditioning_duration) or conditioning_duration <= 0:
            raise PressureSequenceEditError('High-pressure preconditioning duration must be greater than 0 s')
        if not math.isfinite(basis_wait) or basis_wait < 0:
            raise PressureSequenceEditError('Run-basis wait duration cannot be negative')
        base = self.get_platform_startup_profile()
        if not base:
            raise PressureSequenceEditError('No system platform-startup profile is available')
        payload = deepcopy(base)
        payload["conditioning"] = {
            "oil_mbar": conditioning_oil,
            "water_mbar": conditioning_water,
            "duration_sec": conditioning_duration,
        }
        payload["basis"] = {
            "oil_mbar": basis_oil,
            "water_mbar": basis_water,
            "wait_sec": basis_wait,
        }
        payload["manual_priming_required"] = bool(manual_priming_required)
        sources = {
            "conditioning_oil_mbar": "runtime_override",
            "conditioning_water_mbar": "runtime_override",
            "conditioning_duration_sec": "runtime_override",
            "basis_oil_mbar": "runtime_override",
            "basis_water_mbar": "runtime_override",
            "basis_wait_sec": "runtime_override",
            "manual_priming_required": "runtime_override",
        }
        result = dict(self._ports.apply_platform_startup_profile(payload, sources) or {})
        self._revision += 1
        return result

    def confirm_manual_priming(
        self,
        note: str = "",
        *,
        confirmation_source: str = "editor_mouse",
    ) -> Dict[str, Any]:
        if self._ports.confirm_manual_priming is None:
            raise PressureSequenceEditError("manual priming confirmation is unavailable")
        result = dict(
            self._ports.confirm_manual_priming(
                str(note or ""), str(confirmation_source or "operator")
            )
            or {}
        )
        self._revision += 1
        return result

    def list_saved_runs(self) -> list[Dict[str, Any]]:
        if self._ports.list_saved_runs is None:
            return []
        return list(self._ports.list_saved_runs() or [])

    def start_new_run(self) -> Dict[str, Any]:
        if self._ports.new_run is None:
            raise PressureSequenceEditError("new-run operation is unavailable")
        result = dict(self._ports.new_run() or {})
        self._revision += 1
        return result

    def resume_latest_run(self) -> Dict[str, Any]:
        if self._ports.resume_run is None:
            raise PressureSequenceEditError("resume-run operation is unavailable")
        current_run_id = str(self._plan().metadata.get("run_id") or "")
        candidate = next(
            (
                item
                for item in self.list_saved_runs()
                if bool(item.get("has_plan"))
                and str(item.get("run_id") or "") != current_run_id
                and not str(item.get("run_id") or "").startswith("legacy_root_")
            ),
            None,
        )
        if candidate is None:
            raise PressureSequenceEditError('No other pressure sequence run is available to resume')
        result = dict(self._ports.resume_run(str(candidate["run_id"])) or {})
        self._revision += 1
        return result

    def quarantine_latest_corrupt_run(self) -> Dict[str, Any]:
        if self._ports.quarantine_corrupt_plan is None:
            raise PressureSequenceEditError("corrupt-plan quarantine is unavailable")
        candidate = next(
            (
                item
                for item in self.list_saved_runs()
                if item.get("load_status") == "corrupt" and item.get("plan_path")
            ),
            None,
        )
        if candidate is None:
            raise PressureSequenceEditError('No damaged pressure sequence plan was found')
        target = self._ports.quarantine_corrupt_plan(str(candidate["plan_path"]))
        return {
            "source_path": str(candidate["plan_path"]),
            "quarantine_path": str(target),
        }

    def add(
        self,
        oil_mbar: float,
        water_mbar: float,
        note: str = "",
        *,
        completion_policy: str = COMPLETION_STEADY_STATE,
        condition_duration_sec: Optional[float] = None,
        requires_operator_confirmation: bool = True,
    ) -> PressureSequenceStep:
        oil, water = self._validated_pair(oil_mbar, water_mbar)
        policy, duration = self._validated_completion(
            completion_policy,
            condition_duration_sec,
        )
        execution = {
            "completion_policy": policy,
            "condition_duration_sec": duration,
            "requires_operator_confirmation": bool(requires_operator_confirmation),
        }
        uses_legacy_defaults = bool(
            policy == COMPLETION_STEADY_STATE
            and duration is None
            and requires_operator_confirmation
        )
        builder_mode = self._builder_mode(self._plan())
        if builder_mode == MODE_STEP:
            raise PressureSequenceEditError(
                'Step mode requires a closed-loop hysteresis group; standalone pressure rows cannot be added'
            )
        if builder_mode == MODE_STARTUP:
            if self._ports.append_startup_step is None:
                raise PressureSequenceEditError("startup row editing is unavailable")
            step = (
                self._ports.append_startup_step(oil, water, str(note or ""))
                if uses_legacy_defaults
                else self._ports.append_startup_step(
                    oil,
                    water,
                    str(note or ""),
                    **execution,
                )
            )
        else:
            step = (
                self._ports.append_custom_step(oil, water, str(note or ""))
                if uses_legacy_defaults
                else self._ports.append_custom_step(
                    oil,
                    water,
                    str(note or ""),
                    **execution,
                )
            )
        self._revision += 1
        return step

    def select_mode(self, mode: str) -> str:
        normalized = str(mode or "").strip().lower()
        if self._plan().steps:
            raise PressureSequenceEditError('Pressure sequence mode can be selected only for an empty plan')
        if self._ports.select_builder_mode is None:
            raise PressureSequenceEditError("pressure sequence mode selection is unavailable")
        result = str(self._ports.select_builder_mode(normalized))
        self._revision += 1
        return result

    def confirm_startup_basis(
        self,
        oil_mbar: float | dict[str, float],
        water_mbar: float | None = None,
        *,
        note: str = "",
        override_out_of_tolerance: bool = False,
    ) -> Dict[str, Any]:
        plan = self._plan()
        if not (
            plan.metadata.get("basis_confirmation_required")
            or self._builder_mode(plan) in {MODE_STARTUP, MODE_STEP}
        ):
            raise PressureSequenceEditError('This pressure sequence does not require run-basis confirmation')
        if isinstance(oil_mbar, dict):
            from .pressure_channel_configuration import normalized_pressure_map, legacy_oil_water_configuration
            config = channel_configuration_from_metadata(plan.metadata)
            values = normalized_pressure_map(oil_mbar, config, label='run basis')
            if legacy_oil_water_configuration(config):
                return self.confirm_startup_basis(values['oil'], values['water'], note=note,
                    override_out_of_tolerance=override_out_of_tolerance)
            if self._ports.confirm_channel_basis is None or self._ports.current_pressure_getter is None:
                raise PressureSequenceEditError('All-channel basis confirmation is unavailable')
            actual = self._ports.current_pressure_getter()
            if not isinstance(actual, dict) or any(actual.get(k) is None or not math.isfinite(float(actual[k])) for k in values):
                raise PressureSequenceEditError('Valid readback is required for every basis channel')
            deviation = max(abs(values[k] - float(actual[k])) for k in values)
            tolerance = max(0.0, float(self._ports.basis_tolerance_mbar))
            if deviation > tolerance and not override_out_of_tolerance:
                return dict(confirmed=False, requires_override=True, deviation_mbar=deviation, tolerance_mbar=tolerance)
            result = self._ports.confirm_channel_basis(values, note, override_out_of_tolerance)
            self._revision += 1
            return result
        if water_mbar is None:
            raise PressureSequenceEditError('Both legacy basis values are required')
        oil, water = self._validated_pair(oil_mbar, water_mbar)
        deviation = self._basis_deviation(oil, water)
        tolerance = max(0.0, float(self._ports.basis_tolerance_mbar))
        if deviation is not None and deviation > tolerance and not override_out_of_tolerance:
            return {
                "confirmed": False,
                "requires_override": True,
                "deviation_mbar": deviation,
                "tolerance_mbar": tolerance,
            }
        if self._ports.confirm_startup_basis is None:
            raise PressureSequenceEditError("startup basis confirmation is unavailable")
        result = dict(
            self._ports.confirm_startup_basis(
                oil,
                water,
                str(note or ""),
                bool(override_out_of_tolerance),
            )
            or {}
        )
        if self._ports.remembered_basis_saver is not None:
            self._ports.remembered_basis_saver(oil, water)
        self._revision += 1
        return result

    def add_closed_hysteresis_group(
        self,
        *,
        fixed_logical_name: str,
        stepped_logical_name: str,
        fixed_target_mbar: float,
        initiation_target_mbar: float,
        step_mbar: float,
        closure_target_mbar: float,
        note: str = "",
    ) -> PressureSequenceStep:
        """Validate and append one locked manual group without running hardware."""

        plan = self._plan()
        if self._builder_mode(plan) != MODE_STEP:
            raise PressureSequenceEditError('Select step mode first')
        if plan.metadata.get("basis_confirmed") is not True:
            raise PressureSequenceEditError('Confirm the run basis first')
        if plan.steps:
            raise PressureSequenceEditError('Only one independent step group is supported per run')
        fixed_name = str(fixed_logical_name or "").strip().lower()
        stepped_name = str(stepped_logical_name or "").strip().lower()
        if {fixed_name, stepped_name} != {"oil", "water"}:
            raise PressureSequenceEditError('The fixed and stepped channels must map to distinct oil and water channels')

        fixed_target = self._strict_one_decimal_pressure(fixed_target_mbar, "fixed")
        initiation = self._strict_one_decimal_pressure(initiation_target_mbar, "initiation")
        step_value = self._strict_one_decimal_pressure(step_mbar, "step")
        closure = self._strict_one_decimal_pressure(closure_target_mbar, "closure")
        if fixed_name == "oil":
            self._validated_pair(fixed_target, initiation)
            self._validated_pair(fixed_target, closure)
        else:
            self._validated_pair(initiation, fixed_target)
            self._validated_pair(closure, fixed_target)

        limits = self._read_safety_limits()
        fixed_limit = self._require_channel_limit(limits, fixed_name)
        stepped_limit = self._require_channel_limit(limits, stepped_name)
        config = {
            "fixed_logical_name": fixed_name,
            "stepped_logical_name": stepped_name,
            "fixed_target_mbar": fixed_target,
            "initiation_target_mbar": initiation,
            "step_mbar": step_value,
            "closure_target_mbar": closure,
            "basis_oil_mbar": float(plan.basis_oil_mbar),
            "basis_water_mbar": float(plan.basis_water_mbar),
            "fixed_physical_index": fixed_limit.get("physical_index"),
            "stepped_physical_index": stepped_limit.get("physical_index"),
            "stepped_safe_min_mbar": stepped_limit.get("safe_min_mbar"),
        }
        try:
            ClosedHysteresisStepSpec.from_mapping(config)
        except ValueError as exc:
            raise PressureSequenceEditError(str(exc)) from exc
        if self._ports.append_closed_hysteresis_group is None:
            raise PressureSequenceEditError('Closed-loop hysteresis group interface unavailable')
        step = self._ports.append_closed_hysteresis_group(config, str(note or ""))
        self._revision += 1
        return step

    def update(
        self,
        step_id: str,
        *,
        oil_mbar: float | None = None,
        water_mbar: float | None = None,
        target_pressures_mbar: dict[str, float] | None = None,
        note: str = "",
        completion_policy: str = COMPLETION_STEADY_STATE,
        condition_duration_sec: Optional[float] = None,
        requires_operator_confirmation: bool = True,
    ) -> PressureSequenceStep:
        step = self._require_editable(step_id)
        before_metadata = deepcopy(step.metadata)
        before = self._editable_values(step)
        updated_metadata = deepcopy(step.metadata)
        configuration = channel_configuration_from_metadata(self._plan().metadata)
        if target_pressures_mbar is not None:
            targets = store_target_pressures(
                updated_metadata, configuration, target_pressures_mbar
            )
            oil, water = compatibility_values(
                configuration,
                targets,
                fallback_oil=step.target_oil_mbar,
                fallback_water=step.target_water_mbar,
            )
            if not runtime_channel_block_reason(configuration):
                oil, water = self._validated_pair(oil, water)
        else:
            if oil_mbar is None or water_mbar is None:
                raise PressureSequenceEditError("pressure targets are required")
            oil, water = self._validated_pair(oil_mbar, water_mbar)
            targets = target_pressures_from_metadata(
                step.metadata,
                configuration,
                fallback_oil=oil,
                fallback_water=water,
            )
            by_role = {
                channel.runtime_role: channel.channel_id
                for channel in configuration.channels
                if channel.runtime_role
            }
            if by_role.get("oil"):
                targets[by_role["oil"]] = oil
            if by_role.get("water"):
                targets[by_role["water"]] = water
            store_target_pressures(updated_metadata, configuration, targets)
        policy, duration = self._validated_completion(
            completion_policy,
            condition_duration_sec,
        )
        step.target_oil_mbar = oil
        step.target_water_mbar = water
        step.note = str(note or "")
        step.completion_policy = policy
        step.condition_duration_sec = duration
        step.requires_operator_confirmation = bool(requires_operator_confirmation)
        step.metadata = updated_metadata
        try:
            self._commit(
                "custom_step_edited",
                step,
                {"before": before, "after": self._editable_values(step)},
            )
        except Exception:
            step.target_oil_mbar = float(before["target_oil_mbar"])
            step.target_water_mbar = float(before["target_water_mbar"])
            step.note = str(before["note"])
            step.completion_policy = str(before["completion_policy"])
            step.condition_duration_sec = before["condition_duration_sec"]
            step.requires_operator_confirmation = bool(
                before["requires_operator_confirmation"]
            )
            step.metadata = before_metadata
            raise
        return step

    def duplicate(self, step_id: str) -> PressureSequenceStep:
        source = self._require_editable(step_id)
        plan = self._plan()
        source_index = plan.steps.index(source)
        duplicate = PressureSequenceStep(
            step_id=self._new_custom_step_id(),
            mode=source.mode,
            target_oil_mbar=float(source.target_oil_mbar),
            target_water_mbar=float(source.target_water_mbar),
            basis_oil_mbar=float(source.basis_oil_mbar),
            basis_water_mbar=float(source.basis_water_mbar),
            requires_operator_confirmation=True,
            completion_policy=source.completion_policy,
            condition_duration_sec=source.condition_duration_sec,
            note=str(source.note or ""),
            metadata={
                **deepcopy(source.metadata or {}),
                "append_policy": f"insert_after_selected_{source.mode}",
                "duplicated_from_step_id": source.step_id,
            },
        )
        plan.steps.insert(source_index + 1, duplicate)
        try:
            self._commit(
                "custom_step_duplicated",
                duplicate,
                {"source_step_id": source.step_id, "insert_index": source_index + 1},
            )
        except Exception:
            plan.steps.remove(duplicate)
            raise
        return duplicate

    def move(self, step_id: str, direction: int) -> PressureSequenceStep:
        if int(direction) not in {-1, 1}:
            raise PressureSequenceEditError("move direction must be -1 or 1")
        step = self._require_editable(step_id)
        plan = self._plan()
        source_index = plan.steps.index(step)
        target_index = self._adjacent_editable_index(source_index, int(direction))
        if target_index is None:
            raise PressureSequenceEditError("pressure step cannot cross a locked or non-editable row")
        plan.steps[source_index], plan.steps[target_index] = (
            plan.steps[target_index],
            plan.steps[source_index],
        )
        try:
            self._commit(
                "custom_step_reordered",
                step,
                {"from_index": source_index, "to_index": target_index},
            )
        except Exception:
            plan.steps[source_index], plan.steps[target_index] = (
                plan.steps[target_index],
                plan.steps[source_index],
            )
            raise
        return step

    def exclude(self, step_id: str) -> PressureSequenceStep:
        step = self._require_editable(step_id)
        before_status = step.status
        before_metadata = deepcopy(step.metadata)
        step.status = STATUS_EXCLUDED
        step.metadata["excluded_by_sequence_editor"] = True
        try:
            self._commit("custom_step_excluded_by_editor", step, {})
        except Exception:
            step.status = before_status
            step.metadata = before_metadata
            raise
        return step

    def restore(self, step_id: str) -> PressureSequenceStep:
        step = self._require_step(step_id)
        if not self._is_restorable(step):
            raise PressureSequenceEditError("only editor-excluded custom rows can be restored")
        self._validated_pair(step.target_oil_mbar, step.target_water_mbar)
        before_status = step.status
        before_metadata = deepcopy(step.metadata)
        step.status = STATUS_PENDING
        step.metadata.pop("excluded_by_sequence_editor", None)
        try:
            self._commit("custom_step_restored_by_editor", step, {})
        except Exception:
            step.status = before_status
            step.metadata = before_metadata
            raise
        return step

    def remove_pending_locked_group(self, step_id: str) -> Dict[str, Any]:
        """Request atomic removal through the controller-owned boundary."""

        step = self._require_step(step_id)
        if not self._is_removable_locked_group(step, self._plan()):
            raise PressureSequenceEditError(
                'Only an unstarted locked step group can be removed, as a whole'
            )
        if self._ports.remove_pending_locked_group is None:
            raise PressureSequenceEditError('Locked step-group removal interface unavailable')
        result = dict(
            self._ports.remove_pending_locked_group(str(step.group_id or "")) or {}
        )
        self._revision += 1
        return result

    def _template_load_block_reason(self) -> str:
        if self._ports.template_load_block_reason is not None:
            return self._ports.template_load_block_reason()
        plan = self._plan()
        if plan.metadata.get("execution_started_at") or any(
            step.status not in {STATUS_PENDING, STATUS_EXCLUDED} for step in plan.steps
        ):
            return "template loading requires a run that has not started"
        return ""

    def load_template(self, path: str | Path) -> Dict[str, Any]:
        block_reason = self._template_load_block_reason()
        if block_reason:
            raise PressureSequenceEditError(block_reason)
        self._preflight_template(path)
        result = self._ports.load_template(str(path))
        if not bool(result.get("loaded")):
            raise PressureSequenceEditError(str(result.get("message") or "template load rejected"))
        self._revision += 1
        return dict(result)

    def _preflight_template(self, path: str | Path) -> None:
        """Reject malformed or unsafe templates before they mutate the run plan."""
        try:
            template = PressureSequencePlan.load_json(path)
        except (TypeError, ValueError) as exc:
            detail = str(exc)
            if "step_id" in detail and "unique" in detail:
                detail = "template contains duplicate step id"
            raise PressureSequenceEditError(
                f"template validation failed: {detail}"
            ) from exc
        seen_step_ids = set()
        configuration = channel_configuration_from_metadata(template.metadata)
        basis_pressures_from_metadata(
            template.metadata,
            configuration,
            fallback_oil=template.basis_oil_mbar,
            fallback_water=template.basis_water_mbar,
        )
        for step in template.steps:
            if step.step_id in seen_step_ids:
                raise PressureSequenceEditError(
                    f"template contains duplicate step id: {step.step_id}"
                )
            seen_step_ids.add(step.step_id)
            if not step.is_active_queue_item():
                continue
            target_pressures_from_metadata(
                step.metadata,
                configuration,
                fallback_oil=step.target_oil_mbar,
                fallback_water=step.target_water_mbar,
            )
            oil, water = self._validated_pair(
                step.target_oil_mbar,
                step.target_water_mbar,
            )
            if oil != float(step.target_oil_mbar) or water != float(step.target_water_mbar):
                raise PressureSequenceEditError(
                    f"template step {step.step_id} pressure must use at most one decimal place"
                )

    def export_template(self, path: str | Path, template_name: str = "") -> Path:
        target = self._ports.export_template(str(path), str(template_name or ""))
        self._revision += 1
        return Path(target)

    def flush(self) -> None:
        """Persist the deferred derived projection at an explicit UI boundary."""

        if self._ports.flush is not None:
            self._ports.flush()

    def set_auto_advance_enabled(self, enabled: bool) -> bool:
        if self._ports.set_auto_advance_enabled is None:
            raise PressureSequenceEditError("auto-advance setting is unavailable")
        result = bool(self._ports.set_auto_advance_enabled(bool(enabled)))
        self._revision += 1
        return result

    def _plan(self) -> PressureSequencePlan:
        plan = self._ports.plan_getter()
        if not isinstance(plan, PressureSequencePlan):
            raise PressureSequenceEditError("pressure plan is unavailable")
        return plan

    def _validated_pair(self, oil_mbar: float, water_mbar: float) -> tuple[float, float]:
        oil = self._normalized_pressure(oil_mbar, "oil")
        water = self._normalized_pressure(water_mbar, "water")
        if self._ports.validate_pressure_pair is not None:
            try:
                accepted = self._ports.validate_pressure_pair(oil, water)
            except Exception as exc:
                raise PressureSequenceEditError(str(exc)) from exc
            if accepted is False:
                raise PressureSequenceEditError("pressure pair was rejected by the safety boundary")
        return oil, water

    @staticmethod
    def _validated_completion(policy: str, duration_sec: Any) -> tuple[str, Optional[float]]:
        normalized = normalize_completion_policy(policy, duration_sec)
        duration = normalize_condition_duration(normalized, duration_sec)
        return normalized, duration

    @staticmethod
    def _normalized_pressure(value: float, label: str) -> float:
        try:
            normalized = round(float(value), 1)
        except (TypeError, ValueError) as exc:
            raise PressureSequenceEditError(f"{label} pressure must be numeric") from exc
        if not math.isfinite(normalized):
            raise PressureSequenceEditError(f"{label} pressure must be finite")
        return normalized

    @staticmethod
    def _strict_one_decimal_pressure(value: float, label: str) -> float:
        """Reject hidden precision instead of silently changing a manual plan."""

        try:
            raw = float(value)
        except (TypeError, ValueError) as exc:
            raise PressureSequenceEditError(f"{label} pressure must be numeric") from exc
        if not math.isfinite(raw):
            raise PressureSequenceEditError(f"{label} pressure must be finite")
        normalized = round(raw, 1)
        if not math.isclose(raw, normalized, rel_tol=0.0, abs_tol=1e-9):
            raise PressureSequenceEditError(
                f"{label} pressure must use at most one decimal place"
            )
        return normalized

    def _require_step(self, step_id: str) -> PressureSequenceStep:
        step = self._plan().find_step(str(step_id))
        if step is None:
            raise PressureSequenceEditError(f"unknown pressure step: {step_id}")
        return step

    def _require_editable(self, step_id: str) -> PressureSequenceStep:
        step = self._require_step(step_id)
        if not self._is_editable(step):
            raise PressureSequenceEditError("only pending custom rows are editable")
        return step

    def _is_editable(self, step: PressureSequenceStep) -> bool:
        return bool(
            step.mode in {MODE_CUSTOM, MODE_STARTUP}
            and step.status == STATUS_PENDING
            and not step.locked_group
        )

    def _is_restorable(self, step: PressureSequenceStep) -> bool:
        return bool(
            step.mode in {MODE_CUSTOM, MODE_STARTUP}
            and step.status == STATUS_EXCLUDED
            and (step.metadata or {}).get("excluded_by_sequence_editor") is True
        )

    @staticmethod
    def _is_removable_locked_group(
        step: PressureSequenceStep,
        plan: PressureSequencePlan,
    ) -> bool:
        group_id = str(step.group_id or "")
        if step.mode != MODE_STEP or not step.locked_group or not group_id:
            return False
        members = [item for item in plan.steps if str(item.group_id or "") == group_id]
        return bool(
            members
            and all(
                item.mode == MODE_STEP
                and item.locked_group
                and item.status in {STATUS_PENDING, STATUS_EXCLUDED}
                for item in members
            )
        )

    def _adjacent_editable_index(self, source_index: int, direction: int) -> Optional[int]:
        target_index = int(source_index) + int(direction)
        steps = self._plan().steps
        if target_index < 0 or target_index >= len(steps):
            return None
        return target_index if self._is_editable(steps[target_index]) else None

    def _new_custom_step_id(self) -> str:
        existing = {step.step_id for step in self._plan().steps}
        while True:
            prefix = "startup_editor" if self._builder_mode(self._plan()) == MODE_STARTUP else "custom_editor"
            candidate = f"{prefix}_{uuid.uuid4().hex[:10]}"
            if candidate not in existing:
                return candidate

    @staticmethod
    def _editable_values(step: PressureSequenceStep) -> Dict[str, Any]:
        return {
            "target_oil_mbar": float(step.target_oil_mbar),
            "target_water_mbar": float(step.target_water_mbar),
            "note": str(step.note or ""),
            "completion_policy": step.completion_policy,
            "condition_duration_sec": step.condition_duration_sec,
            "requires_operator_confirmation": bool(
                step.requires_operator_confirmation
            ),
        }

    def _commit(self, event: str, step: PressureSequenceStep, payload: Dict[str, Any]) -> None:
        self._ports.commit_edit(str(event), step.step_id, dict(payload or {}))
        self._revision += 1

    def _read_safety_limits(self) -> Dict[str, Any]:
        if self._ports.safety_limits_getter is None:
            return {}
        try:
            value = self._ports.safety_limits_getter()
        except Exception as exc:
            return {"status": "unavailable", "message": str(exc)}
        return dict(value) if isinstance(value, dict) else {}

    @staticmethod
    def _require_channel_limit(limits: Dict[str, Any], logical_name: str) -> Dict[str, Any]:
        value = limits.get(str(logical_name))
        if not isinstance(value, dict):
            raise PressureSequenceEditError(
                f'Cannot obtain {logical_name} channel pressure safety limits; step-group creation rejected'
            )
        if value.get("safe_min_mbar") is None or value.get("safe_max_mbar") is None:
            raise PressureSequenceEditError(
                f'{logical_name} channel has incomplete pressure safety limits; step-group creation rejected'
            )
        return dict(value)

    @staticmethod
    def _builder_mode(plan: PressureSequencePlan) -> str:
        configured = str(plan.metadata.get("builder_mode") or "").strip().lower()
        if configured in {MODE_CUSTOM, MODE_STARTUP, MODE_STEP}:
            return configured
        modes = {step.mode for step in plan.steps}
        if modes == {MODE_STEP}:
            return MODE_STEP
        return MODE_STARTUP if modes == {MODE_STARTUP} else MODE_CUSTOM

    def _read_remembered_basis(self) -> Dict[str, Any]:
        if self._ports.remembered_basis_getter is None:
            return {"available": False, "oil_mbar": None, "water_mbar": None}
        value = self._ports.remembered_basis_getter()
        return dict(value) if isinstance(value, dict) else {"available": False}

    def _basis_deviation(self, oil_mbar: float, water_mbar: float) -> Optional[float]:
        if self._ports.current_pressure_getter is None:
            return None
        current = self._ports.current_pressure_getter()
        if isinstance(current, dict):
            real_oil = current.get("oil_mbar")
            real_water = current.get("water_mbar")
        else:
            real_oil, real_water = current
        if real_oil is None or real_water is None:
            return None
        return max(
            abs(float(real_oil) - float(oil_mbar)),
            abs(float(real_water) - float(water_mbar)),
        )
