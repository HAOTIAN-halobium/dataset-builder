# -*- coding: utf-8 -*-

from __future__ import annotations

import time
import math
import uuid
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, cast

import numpy as np
from automation_module.sequences.closed_hysteresis_step import ClosedHysteresisStepSpec

from automation_module.sequences import (
    ACQUISITION_EVIDENCE_ONLY,
    ACTION_MARK_BAD_BY_G,
    BOUNDARY_BACKFLOW_SUSPECTED,
    BOUNDARY_NO_DROP_CONFIRMED,
    BOUNDARY_SOURCE_MANUAL,
    COMPLETION_FIXED_DURATION,
    COMPLETION_OPERATOR,
    COMPLETION_PRESSURE_READY,
    COMPLETION_STEADY_STATE,
    ConditionTimer,
    PressureConditionClock,
    SEGMENT_ASCEND_CLOSURE,
    SEGMENT_DESCEND_BOUNDARY,
    SEGMENT_DESCEND_RETURN,
    STEP_SEQUENCE_MODE,
    STEP_PURPOSE_TERMINAL_BASIS,
    normalize_bad_point_record,
)
from automation_module.droplet_generation_state import SelectorPhase
from data_module.human_label_contract import confirmed_human_label
from data_module.steady_state_provenance import (
    STEADY_TRIGGER_AUTOMATIC,
    STEADY_TRIGGER_NOT_TRIGGERED,
    STEADY_TRIGGER_OPERATOR_FORCED,
    STEADY_TRIGGER_SOURCES,
    scientific_steady_state_claim,
)
from hardware_module.pump_safety_lock import PumpPressureSafetyError
from runtime_module.workflow_state import (
    STATE_AUTO_RECOVERY_REQUIRED,
    STATE_AUTO_SEQUENCE_PREVIEW,
    STATE_CALIBRATING,
    STATE_CAMERA_ERROR,
    STATE_CONFIRM_BALANCE,
    STATE_CONFIRM_CALIBRATION,
    STATE_MANUAL_BALANCE,
    STATE_MANUAL_CAPTURE_READY,
    STATE_MANUAL_RECORDING,
    STATE_OPERATOR_FINALIZING,
    STATE_PRE_CALIBRATION,
    STATE_PROMPT_NEXT,
    STATE_PUMP_ERROR,
    STATE_RECORDING_STEADY,
    STATE_STARTUP_BASIS_HOLD,
    STATE_WAIT_HARDWARE,
    STATE_WAIT_MICRO_STEADY,
    WorkflowStateSnapshot,
    coerce_workflow_state,
)
from runtime_module.vision_admission_gate import VisionAdmissionGate
from contracts_module.recording_selection import RAW_ONLY, NONE, selection_for_policy
from runtime_module.video_recording_policy import (
    VIDEO_POLICY_UI_RAW_PAIRED,
    is_ui_only_recording_policy,
    recording_health_failure,
    required_recorders_are_active,
    resolve_point_video_recording_policy,
)
NO_DROP_SUSPECTED_BACKFLOW_REMARK = "REGIME:NO_DROP_SUSPECTED_BACKFLOW"
MANUAL_EMERGENCY_STOP_REMARK = "INTERRUPT:MANUAL_EMERGENCY_STOP"
EARLY_FINALIZE_TAGS = {
    "NO_DROPLET_GENERATION",
    "BACKFLOW_OBSERVED",
    "HARDWARE_ISSUE",
    "CUSTOM",
}
EARLY_FINALIZE_TAG_LABELS = {
    "NO_DROPLET_GENERATION": 'No droplet generation',
    "BACKFLOW_OBSERVED": 'Backflow observed',
    "HARDWARE_ISSUE": 'Hardware issue',
    "CUSTOM": 'Custom',
}


def _timed_observation_seconds(selector: Any) -> float:
    try:
        value = float(getattr(selector, "timed_observation_sec", 360.0))
    except (TypeError, ValueError):
        value = 360.0
    return value if value > 0.0 else 360.0


def _timed_observation_label(selector: Any, *, english: bool = False) -> str:
    seconds = _timed_observation_seconds(selector)
    minutes = seconds / 60.0
    if abs(minutes - round(minutes)) < 1e-9:
        amount = str(int(round(minutes)))
        return f"{amount} min" if english else f'{amount} min'
    amount = f"{seconds:g}"
    return f"{amount} s" if english else f'{amount} s'


def _required_float(mapping: dict[str, Any], key: str, context: str) -> float:
    """Read a required numeric state field without silently accepting None."""
    value = mapping.get(key)
    if value is None:
        raise ValueError(f"{context} is missing required field: {key}")
    return float(value)


@dataclass()
class LiveFlowController:
    """
    Workflow-control layer for the live application.

    Responsible for:
    - State transitions
    - Recording and sequence control
    - Workflow actions bound to keys

    Not responsible for:
    - Vision algorithm implementation
    - UI composition and drawing
    - Low-level pump or camera COMPONENT details
    """

    # These collaborators intentionally come from the runtime composition root.
    # Their concrete implementations and test doubles share behavior, not one
    # inheritance tree, so ``Any`` is more truthful here than bare ``object``.
    pump: Any
    writer: Any
    recorder_ui: Any
    recorder_raw: Any
    vision_worker: Any
    calibrator: Any
    detector: Any
    transition_manager: Any
    auto_module: Any
    record_target_count: int
    start_dual_recording: Any
    request_next_targets: Any
    start_ui_only_recording: Any | None = None
    start_raw_only_recording: Any | None = None
    request_bad_point_note: Any | None = None
    request_bad_point_note_async: bool = False
    request_sequence_editor: Any | None = None
    request_early_finalize_tag: Any | None = None
    emergency_stop_record: dict[str, Any] = field(default_factory=dict)
    emergency_stop_reason_pending: bool = False
    stop_reason_gate: Any = None
    timeline_synchronizer: Any | None = None
    pump_command_fault_handler: Any | None = None
    generation_state_selector: Any | None = None
    vision_recipe_dispatcher: Any | None = None
    experiment_identity: dict[str, str] = field(default_factory=dict)
    generation_state_label_only: bool = False
    calibration_workspace: Any | None = None
    visual_admission_delay_sec: float = 0.0

    auto_state: int = STATE_MANUAL_BALANCE
    intake_mode: str = "MANUAL"
    recorded_drops_count: int = 0
    total_droplets: int = 0
    recent_diameters: list[Any] = field(default_factory=list)
    recent_tags: list[Any] = field(default_factory=list)
    recent_timestamps: list[Any] = field(default_factory=list)
    calibration_frames: list[Any] = field(default_factory=list)
    vision_host_capabilities: dict[str, Any] = field(default_factory=dict)
    vision_switch_event_drains: list[Any] = field(default_factory=list)

    scientific_channel_configuration: dict[str, Any] = field(default_factory=dict)
    scientific_mapping: dict[str, int] = field(default_factory=dict)
    scientific_targets: dict[str, float] = field(default_factory=dict)
    scientific_actual: dict[str, float | None] = field(default_factory=dict)
    pressure_command_path: str = ""
    manual_p_oil: float = 0.0
    manual_p_water: float = 0.0
    real_p_oil: float = 0.0
    real_p_water: float = 0.0
    step_coarse: float = 10.0
    step_fine: float = 5.0

    pulse_oil_end_time: float = 0.0
    pulse_water_end_time: float = 0.0
    pre_pulse_oil_target: float = 0.0
    pre_pulse_water_target: float = 0.0
    pulse_delta_mbar: float = 100.0
    pulse_duration_sec: float = 1.2

    is_marking_event: bool = False
    last_refill_time: float = field(default_factory=time.time)
    last_pump_read_time: float = 0.0
    pressure_ready_sample_id: int = 0
    last_pressure_ready_sample_time: float = 0.0
    current_seq_start_time: float = 0.0
    current_seq_start_monotonic: float = 0.0
    pump_is_offline: bool = False
    pump_error_count: int = 0
    state_before_error: int | None = None
    last_reconnect_time: float = 0.0
    status_message: str = ""
    status_message_until: float = 0.0
    emergency_stop_oil_mbar: float = 0.0
    emergency_stop_water_mbar: float = 0.0
    controlled_stop_basis_oil_mbar: float = 60.0
    controlled_stop_basis_water_mbar: float = 60.0
    control_stop_video_delay_sec: float = 2.0
    control_stop_context: dict[str, Any] = field(default_factory=dict)
    pending_control_action: str = ""
    pending_control_until: float = 0.0
    bad_point_request_pending: bool = False
    unknown_transition_counter: int = 0
    basis_pressure_ready: bool = False
    early_finalize_cover_armed: bool = False
    early_finalize_cover_armed_until: float = 0.0
    early_finalize_cover_timeout_sec: float = 5.0
    early_finalize_context: dict[str, Any] = field(default_factory=dict)
    pending_recording_stop_result: dict[str, Any] = field(default_factory=dict)
    auto_recovery_cleanup_pending: bool = False
    timed_fallback_cover_armed: bool = False
    timed_fallback_cover_armed_until: float = 0.0
    timed_fallback_cover_timeout_sec: float = 5.0
    operator_timed_observation_context: dict[str, Any] = field(default_factory=dict)
    auto_advance_pending: dict[str, Any] = field(default_factory=dict)
    sequence_decision_wait_started: float | None = None
    condition_timer: ConditionTimer = field(default_factory=ConditionTimer)
    continuous_condition_window: bool = False
    production_experience_rules: dict[str, Any] = field(default_factory=dict)
    production_experience_decision: dict[str, Any] = field(default_factory=dict)
    pressure_condition_clock: PressureConditionClock = field(
        default_factory=PressureConditionClock
    )
    control_sequence_context: dict[str, Any] = field(default_factory=dict)
    active_completion_policy: str = COMPLETION_STEADY_STATE
    active_steady_trigger_source: str = STEADY_TRIGGER_NOT_TRIGGERED
    camera_is_stale: bool = False
    camera_stall_latched: bool = False
    camera_state_before_stall: int | None = None
    camera_capture_interrupted: bool = False
    camera_interruption_quarantined: bool = False
    camera_interruption_cleanup_pending: bool = False
    camera_stall_reason: str = ""
    recording_failure_latched: bool = False
    active_video_recording_policy: str = VIDEO_POLICY_UI_RAW_PAIRED
    recording_expected_active: bool = False
    simulation_point_seconds: float | None = field(default=None, init=False)
    initialization_recording: Any = None
    control_recording: Any = None
    sequence_pause: Any = None
    non_point_control_active: bool = False
    generation_dispatch_result_id: int = 0
    visual_admission_gate: VisionAdmissionGate = field(init=False)
    visual_admission_suppressed_frame_count: int = 0
    visual_admission_last_frame_id: int | None = None
    visual_admission_last_frame_timestamp: float | None = None

    def __post_init__(self):
        self.storage_failure_handler: Any = None
        self.visual_admission_gate = VisionAdmissionGate(
            delay_sec=max(0.0, float(self.visual_admission_delay_sec)),
            clock_domain="monotonic",
        )
        self.pressure_condition_clock.tolerance_mbar = float(
            getattr(self.transition_manager, "tolerance_mbar", 4.0)
        )
        required_samples = getattr(
            self.transition_manager, "required_consecutive_samples", None
        )
        if required_samples is not None:
            self.pressure_condition_clock.required_consecutive_samples = max(
                1, int(required_samples)
            )

    def get_intake_mode_label(self):
        return str(self.intake_mode or "MANUAL").upper()

    def update_vision_host_capabilities(self, capabilities):
        self.vision_host_capabilities = (
            dict(capabilities) if isinstance(capabilities, dict) else {}
        )

    def supports_counted_capture(self):
        return bool(
            self.vision_host_capabilities.get("counting_declared", True)
        )

    def is_automation_available(self):
        return bool(self._call_auto_module("is_available", default=False))

    def get_automation_status_label(self):
        return "READY" if self.is_automation_available() else "UNAVAILABLE"

    def get_generation_state_view_model(self) -> Dict[str, Any]:
        getter = getattr(self.generation_state_selector, "get_view_model", None)
        if not callable(getter):
            return {
                "phase": "unavailable",
                "options": [],
                "data_accepted": True,
                "can_select": False,
                "can_confirm": False,
            }
        raw_view = getter()
        view: Dict[str, Any] = dict(raw_view) if isinstance(raw_view, dict) else {}
        workflow_allows_selection = self.auto_state in {
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
        }
        if self.generation_state_label_only:
            workflow_allows_selection = workflow_allows_selection or self.auto_state in {
                STATE_RECORDING_STEADY,
                STATE_MANUAL_RECORDING,
            }
        phase = str(view.get("phase") or "idle")
        can_select = bool(
            workflow_allows_selection
            and view.get("point_id")
            and phase not in {"idle", "locked", "switching"}
        )
        view["can_select"] = can_select
        view["can_confirm"] = bool(
            can_select
            and view.get("selected_state_id")
            and phase not in {"switching", "locked"}
        )
        if can_select:
            selection_status_message = (
                'Select a generation label for this point. Confirmation keeps the current vision cartridge.'
                if self.generation_state_label_only
                else 'Select the generation-state policy for this point.'
            )
        elif not view.get("point_id"):
            selection_status_message = (
                'No active measurement point. Control steps do not require a generation label.'
            )
        elif self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
            selection_status_message = (
                'Point interrupted or recovering; generation labels cannot be changed.'
            )
        elif phase == SelectorPhase.LOCKED.value:
            selection_status_message = 'The generation label for this point is locked.'
        elif phase == SelectorPhase.SWITCHING.value:
            selection_status_message = 'Generation-state policy switching; another selection is temporarily unavailable.'
        else:
            selection_status_message = 'Generation labels cannot be changed in the current phase.'
        view["selection_status_message"] = selection_status_message
        view["can_cancel_switch"] = bool(
            not self._experience_suppressed()
            and not self.generation_state_label_only
            and workflow_allows_selection
            and phase == "switching"
        )
        if self.generation_state_label_only or self._experience_suppressed():
            status_getter = getattr(self.vision_worker, "get_status", None)
            try:
                worker_status = (
                    dict(cast(Any, status_getter)() or {})
                    if callable(status_getter)
                    else {}
                )
            except Exception:
                worker_status = {}
            view["label_only_mode"] = True
            view["runtime_recipe_id"] = str(
                worker_status.get("active_recipe_id") or ""
            )
            view["data_accepted"] = phase != SelectorPhase.TIMED_OBSERVATION.value
        return view

    def get_operator_control_view_model(self) -> Dict[str, Any]:
        """Combine selector state with a presentation-only finalize control."""

        view = dict(self.get_generation_state_view_model())
        view["emergency_stop_reason"] = {
            **self.emergency_stop_record,
            "pending": self.emergency_stop_reason_pending,
            "tag_options": dict(EARLY_FINALIZE_TAG_LABELS),
        }
        view["manual_capture_rearm"] = self.manual_capture_can_rearm()
        sequence = self.get_pressure_sequence_status()
        preview_states = {STATE_CONFIRM_CALIBRATION, STATE_MANUAL_CAPTURE_READY, STATE_PROMPT_NEXT}
        preview_reason = str(sequence.get("startup_block_reason") or "")
        if self.auto_state in {STATE_AUTO_RECOVERY_REQUIRED, STATE_CAMERA_ERROR, STATE_PUMP_ERROR}:
            preview_reason = self.status_message or "Restore the failed device or finish recovery before preview"
        elif self.auto_state not in preview_states:
            preview_reason = "Complete calibration and return to capture standby before preview"
        elif not bool(getattr(self.calibrator, "geometry_ready", getattr(self.calibrator, "is_calibrated", False))):
            preview_reason = "Confirm channel calibration before sequence preview"
        elif self.camera_is_stale:
            preview_reason = "Camera frames are stale; restore acquisition before preview"
        elif self.pump_is_offline:
            preview_reason = "Pressure device is offline"
        view["sequence_preview"] = {
            "eligible": not bool(preview_reason), "reason": preview_reason,
            "active": self.auto_state == STATE_AUTO_SEQUENCE_PREVIEW,
        }
        view["restore_preparation"] = {
            "eligible": (
                self.auto_state == STATE_CAMERA_ERROR and not self.camera_is_stale
            ) or (
                self.auto_state in {STATE_AUTO_RECOVERY_REQUIRED, STATE_PROMPT_NEXT}
                and bool(sequence.get("restart_preparation_available"))
                and not self.camera_is_stale and not self.pump_is_offline
                and not self.recording_expected_active
                and not self.early_finalize_context
                and not self.control_stop_context
            ),
        }
        is_closed_step = bool(sequence.get("closed_hysteresis_active"))
        segment = str(sequence.get("closed_hysteresis_segment") or "")
        if is_closed_step:
            button_labels = {
                SEGMENT_DESCEND_BOUNDARY: 'Confirm no droplets\nStart ascending',
                SEGMENT_ASCEND_CLOSURE: 'Confirm no droplets\nContinue ascending',
                SEGMENT_DESCEND_RETURN: 'Confirm no droplets\nFinish loop',
            }
            button_label = button_labels.get(segment, 'End current\nstep phase')
            if sequence.get('closed_hysteresis_returns_to_basis'):
                button_label = 'Confirm no droplets\nFinish loop'
            mode_label = 'Closed-loop hysteresis steps'
        else:
            button_label = 'End\ncurrent point'
            mode_label = 'Startup mode'
        view["operator_finalize"] = {
            "eligible": bool(sequence.get("early_finalize_eligible")),
            "cover_armed": bool(sequence.get("early_finalize_cover_armed")),
            "pending": bool(sequence.get("early_finalize_pending")),
            "awaiting_tag": bool(sequence.get("early_finalize_awaiting_tag")),
            "tag_submitted": bool(sequence.get("early_finalize_tag_submitted")),
            "recovery": bool(sequence.get("early_finalize_recovery")),
            "retry_safe": bool(sequence.get("early_finalize_retry_safe")),
            "button_label": button_label,
            "mode_label": mode_label,
            "tag_options": [
                {
                    "tag_code": tag_code,
                    "display_name_zh": EARLY_FINALIZE_TAG_LABELS[tag_code],
                    "custom_note_required": tag_code == "CUSTOM",
                }
                for tag_code in (
                    "NO_DROPLET_GENERATION",
                    "BACKFLOW_OBSERVED",
                    "HARDWARE_ISSUE",
                    "CUSTOM",
                )
            ],
        }
        if is_closed_step:
            current = sequence.get("current_step")
            try:
                target = self._closed_step_finalize_target(sequence, current)
                view["operator_finalize"]["action_targets_mbar"] = (
                    dict(target) if isinstance(target, dict)
                    else {"oil": target[0], "water": target[1]}
                )
            except (KeyError, TypeError, ValueError, PumpPressureSafetyError) as exc:
                view["operator_finalize"]["eligible"] = False
                view["operator_finalize"]["action_target_error"] = str(exc)
        fallback_eligible = self._timed_fallback_is_eligible()
        cover_expired = bool(
            self.timed_fallback_cover_armed
            and self.timed_fallback_cover_armed_until > 0.0
            and time.monotonic() >= self.timed_fallback_cover_armed_until
        )
        if self.timed_fallback_cover_armed and (not fallback_eligible or cover_expired):
            self.timed_fallback_cover_armed = False
            self.timed_fallback_cover_armed_until = 0.0
        view["operator_timed_fallback"] = {
            "eligible": bool(fallback_eligible),
            "cover_armed": bool(self.timed_fallback_cover_armed),
            "duration_sec": _timed_observation_seconds(
                self.generation_state_selector
            ),
            "button_label": (
                'Switch to\n'
                + _timed_observation_label(
                    self.generation_state_selector,
                    english=True,
                )
                + ' observation'
            ),
            "mode_label": 'Steady-state measurement unavailable',
        }
        view["emergency_stop"] = {
            "eligible": bool(self._state_allows_control_stop()),
            "cover_armed": bool(
                self.pending_control_action == "emergency_stop"
                and time.time() <= self.pending_control_until
            ),
            "pending": bool(
                self.control_stop_context.get("action_code") == "emergency_stop"
            ),
        }
        if self.emergency_stop_reason_pending:
            # Production retries open the reason gate before any recovery work.
            view["restore_preparation"]["eligible"] = bool(
                getattr(self, 'stop_reason_gate', None) is not None and not self.control_stop_context)
            view["sequence_preview"].update(eligible=False, reason="Save the emergency-stop reason before continuing")
        elif (self.emergency_stop_record.get("zero_on_reconnect")
              and not self.emergency_stop_record.get("sequence_audit_error")
              and self.auto_state == STATE_AUTO_RECOVERY_REQUIRED
              and not self.pump_is_offline and not self.camera_is_stale
              and not self.control_stop_context):
            view["restore_preparation"]["eligible"] = True
        return view

    def select_generation_state(self, state_id):
        selector = self.generation_state_selector
        if selector is None or not self.get_generation_state_view_model().get("can_select"):
            return False
        return bool(selector.select(str(state_id)))

    def confirm_generation_state_selection(self):
        selector = self.generation_state_selector
        if selector is None or not self.get_generation_state_view_model().get("can_confirm"):
            return False
        if self.generation_state_label_only or self._experience_suppressed():
            status_getter = getattr(self.vision_worker, "get_status", None)
            worker_status = (
                dict(cast(Any, status_getter)() or {})
                if callable(status_getter)
                else {}
            )
            selector.confirm_label(
                str(worker_status.get("active_recipe_id") or ""),
                str(worker_status.get("active_snapshot_sha256") or ""),
                worker_generation=worker_status.get("generation"),
            )
            self._update_generation_point_metadata()
            self.set_status_message(
                ('Generation label recorded; empirical exclusion remains active and measurement stays off.'
                 if self._experience_suppressed() else 'Generation label recorded; the current default vision cartridge remains active.'),
                duration_sec=5.0,
            )
            return True
        # A recipe switch temporarily removes visual admission. Fixed-time
        # conditions must not consume that interval as scientific run time.
        if self.active_completion_policy == COMPLETION_FIXED_DURATION:
            if self.continuous_condition_window and self.condition_timer.state == "running":
                self.set_status_message("Continuous measurement is running; recipe changes require ending this attempt first.", duration_sec=8.0)
                return False
            self.condition_timer.pause()
        self._drain_published_vision_events_before_switch()
        self._sync_generation_runtime_evidence()
        request = dict(selector.confirm_selection())
        self._reset_recipe_local_analysis()
        self._update_generation_point_metadata()
        dispatcher = self.vision_recipe_dispatcher
        cancel_pending = getattr(dispatcher, "cancel_pending", None)
        if callable(cancel_pending):
            cancel_pending()
        if request["mapping_kind"] == "recipe":
            if dispatcher is None:
                selector.mark_recipe_failed(
                    request["state_id"], "vision recipe dispatcher unavailable"
                )
                return False
            try:
                dispatch_request_id = dispatcher.submit(
                    state_id=request["state_id"],
                    recipe_id=request["recipe_id"],
                    context_id=str(selector.get_view_model().get("point_id") or ""),
                )
                selector.bind_dispatch_request(dispatch_request_id)
            except Exception as exc:
                selector.mark_recipe_failed(
                    request["state_id"], f"{type(exc).__name__}: {exc}"
                )
                self._update_generation_point_metadata()
                return False
            self.set_status_message(
                'Switching vision recipe. Video and pressure recording continue; droplet data acceptance is paused.',
                duration_sec=6.0,
            )
        else:
            self.set_status_message(
                f'No recipe enabled for this state. After pressure convergence, run {_timed_observation_label(selector)} observation without measurement.',
                duration_sec=6.0,
            )
        return True

    def cancel_generation_state_switch(self):
        selector = self.generation_state_selector
        view = self.get_generation_state_view_model()
        if selector is None or not view.get("can_cancel_switch"):
            return False
        dispatcher = self.vision_recipe_dispatcher
        cancel_pending = getattr(dispatcher, "cancel_pending", None)
        raw_outcome = cast(Any, cancel_pending)() if callable(cancel_pending) else None
        outcome: dict[str, Any] = (
            dict(raw_outcome) if isinstance(raw_outcome, dict) else {}
        )
        if str(outcome.get("status") or "") == "active":
            selector.mark_recipe_active(
                str(outcome.get("state_id") or view.get("selected_state_id") or ""),
                str(outcome.get("recipe_id") or ""),
                str(outcome.get("snapshot_sha256") or ""),
                dispatch_request_id=outcome.get("cancelled_request_id"),
                worker_generation=outcome.get("generation"),
            )
            self._update_generation_point_metadata()
            self.set_status_message(
                'Recipe activation completed before cancellation. The active recipe remains; another state may be selected.',
                duration_sec=8.0,
            )
            return False
        cancelled = selector.cancel_recipe_switch()
        self._update_generation_point_metadata()
        if cancelled:
            self.set_status_message('Recipe switch cancelled. Confirm again or select another generation state.')
        return bool(cancelled)

    def poll_generation_state_runtime(self, current_time=None):
        """Advance asynchronous switching/timed completion without blocking UI."""

        selector = self.generation_state_selector
        if selector is None:
            return False
        set_timer_running = getattr(selector, "set_timed_observation_running", None)
        if callable(set_timer_running):
            set_timer_running(
                not self.camera_is_stale
                and not self.pump_is_offline
                and not self.recording_failure_latched
                and self._required_recorders_are_active(),
                now=current_time,
            )
        # In label-only mode the worker recipe is owned by the global runtime
        # configuration. Old dispatcher results must never reclaim that owner.
        dispatcher = self.vision_recipe_dispatcher
        if dispatcher is not None and not self.generation_state_label_only and not self._experience_suppressed():
            result = dispatcher.poll()
            current_point_id = str(selector.get_view_model().get("point_id") or "")
            if result and str(result.get("context_id") or "") != current_point_id:
                result = None
            if result and int(result["request_id"]) != self.generation_dispatch_result_id:
                self.generation_dispatch_result_id = int(result["request_id"])
                if result["status"] == "active":
                    self._sync_generation_runtime_evidence()
                    selector.mark_recipe_active(
                        result["state_id"],
                        result["recipe_id"],
                        result.get("snapshot_sha256", ""),
                        dispatch_request_id=result.get("request_id"),
                        worker_generation=result.get("worker_generation"),
                    )
                    self.detector.reset()
                    if (
                        self.get_generation_state_view_model().get("pressure_ready")
                        and self.visual_admission_gate.allows_measurement()
                    ):
                        self.auto_state = STATE_WAIT_MICRO_STEADY
                        self._start_condition_timer_after_admission(current_time)
                    self.set_status_message('Vision recipe switched; droplet data acceptance resumed.')
                else:
                    self._sync_generation_runtime_evidence()
                    selector.mark_recipe_failed(
                        result["state_id"],
                        result.get("reason", ""),
                        result.get("snapshot_sha256", ""),
                        dispatch_request_id=result.get("request_id"),
                        worker_generation=result.get("worker_generation"),
                    )
                    self.set_status_message(
                        'Vision recipe switch failed; the previous plugin is retained safely and droplet data acceptance is blocked.',
                        duration_sec=8.0,
                    )
                self._update_generation_point_metadata()
        if (
            self.auto_state
            in {STATE_WAIT_HARDWARE, STATE_WAIT_MICRO_STEADY}
            and not self.camera_is_stale
            and not self.pump_is_offline
            and self.active_completion_policy != COMPLETION_FIXED_DURATION
            and selector.timed_observation_complete(current_time)
        ):
            return self._complete_timed_generation_observation()
        return False

    def update_generation_frame_context(self, frame_id, frame_timestamp):
        if self.visual_admission_gate.active:
            self.visual_admission_suppressed_frame_count += 1
            try:
                self.visual_admission_last_frame_id = int(frame_id)
            except (TypeError, ValueError):
                self.visual_admission_last_frame_id = None
            try:
                self.visual_admission_last_frame_timestamp = float(frame_timestamp)
            except (TypeError, ValueError):
                self.visual_admission_last_frame_timestamp = None
        selector = self.generation_state_selector
        if selector is None:
            return
        video_time = None
        if self.current_seq_start_monotonic > 0.0:
            try:
                video_time = max(
                    0.0,
                    float(frame_timestamp) - self.current_seq_start_monotonic,
                )
            except (TypeError, ValueError):
                video_time = None
        selector.update_frame_context(frame_id, video_time)

    def get_workflow_state_snapshot(self):
        """Expose an immutable presentation snapshot from the state owner."""

        return WorkflowStateSnapshot(
            state=coerce_workflow_state(self.auto_state),
            intake_mode=self.get_intake_mode_label(),
            status_message=self.get_active_status_message(),
        ).to_dict()

    def _calibration_replacement_admission(self) -> tuple[bool, str]:
        safe_states = {
            STATE_MANUAL_BALANCE,
            STATE_CONFIRM_BALANCE,
            STATE_PRE_CALIBRATION,
            STATE_CONFIRM_CALIBRATION,
            STATE_MANUAL_CAPTURE_READY,
            STATE_PROMPT_NEXT,
        }
        if self.auto_state not in safe_states:
            return False, 'Calibration cannot be replaced during recording, pressure adjustment or recovery.'
        if self.control_stop_context or self.early_finalize_context:
            return False, 'Stop processing is incomplete; calibration cannot be replaced.'
        if bool(getattr(self.recorder_ui, "is_recording", False)) or bool(
            getattr(self.recorder_raw, "is_recording", False)
        ):
            return False, 'Recording is active; calibration cannot be replaced.'
        return True, ""

    def get_calibration_workspace_view_model(self) -> dict[str, Any]:
        allowed, reason = self._calibration_replacement_admission()
        workspace = self.calibration_workspace
        if workspace is None:
            return {
                "phase": "legacy",
                "active_snapshot_id": "",
                "active_um_per_pixel": None,
                "candidate_available": False,
                "action_available": False,
                "reason": 'Calibration workspace unavailable.',
            }
        return workspace.view(action_available=allowed, reason=reason)

    def request_calibration_workspace(self, options=None) -> bool:
        allowed, reason = self._calibration_replacement_admission()
        if not allowed:
            self.set_status_message(reason, duration_sec=5.0)
            return False
        if self.calibration_workspace is None:
            self.set_status_message('Calibration workspace unavailable.', duration_sec=5.0)
            return False
        options = dict(options or {})
        payload = options.get('snapshot')
        if payload is not None:
            from vision_module.calibration.calibration_snapshot import CalibrationSnapshot
            from runtime_module.calibration_selection import compatible_geometry
            snapshot = CalibrationSnapshot.from_dict(payload)
            if not compatible_geometry(snapshot, self.calibration_workspace.frame_binding or {}):
                raise ValueError('Calibration coordinates do not match the confirmed live frame and ROI')
            self.calibration_workspace.select_snapshot(snapshot)
            self.auto_state = STATE_CONFIRM_CALIBRATION
            return self.confirm_calibration_from_ui() if options.get('confirmed') is True else True
        self.calibration_workspace.begin(measurement_mode=options.get('measurement_mode'),
                                         real_width_um=options.get('real_width_um'))
        self.calibration_frames.clear()
        self.auto_state = STATE_CALIBRATING
        self.set_status_message(
            'Preparing candidate calibration; the current calibration remains active until confirmed.', duration_sec=5.0
        )
        return True

    def get_calibration_preview_calibrator(self):
        workspace = self.calibration_workspace
        if workspace is None:
            return self.calibrator
        return workspace.candidate_calibrator or self.calibrator

    def consume_calibration_frame(self, raw_frame) -> bool:
        """Own calibration-frame capture and trigger the 30-frame preview."""

        if self.auto_state != STATE_CALIBRATING:
            return False
        self.calibration_frames.append(raw_frame.copy())
        if len(self.calibration_frames) != 30:
            return False

        preview_calibrator = self.get_calibration_preview_calibrator()
        preview_calibrator.auto_calibrate(self.calibration_frames)
        self.resolve_calibration_attempt(preview_calibrator.geometry_ready)
        return True

    def commit_calibration_workspace(self) -> bool:
        allowed, reason = self._calibration_replacement_admission()
        if not allowed:
            self.set_status_message(reason, duration_sec=5.0)
            return False
        workspace = self.calibration_workspace
        if workspace is None:
            return bool(getattr(self.calibrator, "is_calibrated", False))
        try:
            snapshot = workspace.commit(
                evidence={"calibration_frame_count": len(self.calibration_frames)}
            )
        except Exception as exc:
            self.set_status_message(
                f'Candidate calibration commit failed; the previous calibration remains active: {type(exc).__name__}: {exc}',
                duration_sec=8.0,
            )
            return False
        self.calibration_frames.clear()
        self.writer.measurement_unit = 'um' if self.calibrator.is_calibrated else 'px'
        self.set_status_message(
            f'Calibration committed: {snapshot.calibration_id}', duration_sec=5.0
        )
        return True

    def confirm_calibration_from_ui(self) -> bool:
        if self.auto_state != STATE_CONFIRM_CALIBRATION:
            return False
        if not self.commit_calibration_workspace():
            return False
        self.enter_manual_capture_ready_state()
        return True

    def cancel_calibration_from_ui(self) -> bool:
        if self.auto_state not in {STATE_CALIBRATING, STATE_CONFIRM_CALIBRATION}:
            return False
        self.cancel_calibration_workspace("operator_cancelled")
        self.auto_state = STATE_PRE_CALIBRATION
        return True

    def cancel_calibration_workspace(self, reason="operator_cancelled") -> None:
        workspace = self.calibration_workspace
        if workspace is not None:
            workspace.cancel(str(reason))
        self.calibration_frames.clear()

    def resolve_calibration_attempt(self, calibrated):
        """Accept the calibrator result without allowing main.py to mutate state."""

        if self.auto_state != STATE_CALIBRATING:
            return False
        workspace = self.calibration_workspace
        accepted = bool(calibrated)
        if workspace is not None:
            accepted = workspace.mark_preview(accepted)
        if accepted:
            self.auto_state = STATE_CONFIRM_CALIBRATION
        else:
            self.auto_state = STATE_PRE_CALIBRATION
            self.calibration_frames.clear()
        return True

    def enter_pump_error_state(self, previous_state=None):
        """Single production transition boundary used by the pump policy."""

        if previous_state is not None:
            self.state_before_error = previous_state
        elif self.auto_state != STATE_PUMP_ERROR:
            self.state_before_error = self.auto_state
        self.auto_state = STATE_PUMP_ERROR
        return True

    def _handle_pressure_safety_error(self, exc):
        message = str(exc)
        print(f"\n[PumpSafety] ❌ {message}")
        self.set_status_message(message, duration_sec=5.0)
        return False

    def _handle_pump_command_failure(self, exc):
        """Delegate COMPONENT command failures to the shared pump runtime policy."""
        handler = self.pump_command_fault_handler
        if callable(handler):
            handler(self, exc)
        else:
            self.pump_is_offline = True
            self.state_before_error = self.auto_state
            self.auto_state = STATE_PUMP_ERROR
            self.set_status_message(
                f"Pump command failed: {type(exc).__name__}: {exc}",
                duration_sec=5.0,
            )
        return False

    def update_camera_health(self, is_stale, reason=""):
        """Latch camera loss without issuing any pressure command."""
        stale = bool(is_stale)
        self.camera_is_stale = stale
        if not stale or self.camera_stall_latched:
            return False

        self.camera_stall_latched = True
        self.camera_stall_reason = str(reason or "camera_frame_stale")
        self.camera_state_before_stall = self.auto_state
        if self.non_point_control_active:
            self._enter_auto_recovery('control_camera_stall', RuntimeError(self.camera_stall_reason))
            return True
        active_capture_states = {
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
            STATE_RECORDING_STEADY,
            STATE_MANUAL_RECORDING,
            STATE_OPERATOR_FINALIZING,
        }
        self.camera_capture_interrupted = bool(
            self.auto_state in active_capture_states
            or getattr(self.recorder_ui, "is_recording", False)
            or getattr(self.recorder_raw, "is_recording", False)
        )
        # Enter the fault state before recorder or persistence calls can fail.
        self.auto_state = STATE_CAMERA_ERROR
        self.camera_interruption_cleanup_pending = True
        self._finish_camera_interruption()
        return True

    def _finish_camera_interruption(self) -> bool:
        try:
            recording = self.stop_active_recording()
            if self.camera_capture_interrupted:
                self.mark_sequence_interrupted("camera_stall")
                quarantine = getattr(self.writer, "quarantine_current_sequence", None)
                if callable(quarantine):
                    quarantine("camera_stall", evidence=recording)
                    self.camera_interruption_quarantined = True
        except Exception as exc:  # noqa: BLE001 - keep the fault locked until operator retry or END LIVE
            self.set_status_message(
                f"Camera fault cleanup pending: {type(exc).__name__}: {exc}. "
                "Restore frames and retry recovery, or END LIVE.", duration_sec=86400.0,
            )
            return False
        self.camera_interruption_cleanup_pending = False
        self.set_status_message(
            "Camera stalled. Pressure held; restore frames and press ENTER.",
            duration_sec=86400.0,
        )
        return True

    def acknowledge_camera_recovery(self):
        if self.auto_state != STATE_CAMERA_ERROR:
            return False
        if self.camera_is_stale:
            self.set_status_message(
                "Camera is still stale; recovery remains locked.",
                duration_sec=3.0,
            )
            return True

        if self.camera_interruption_cleanup_pending and not self._finish_camera_interruption():
            return True
        interrupted = bool(self.camera_capture_interrupted)
        previous_state = self.camera_state_before_stall
        if interrupted:
            if not self.camera_interruption_quarantined:
                self.writer.abort_sequence()
            if str(self.intake_mode or "").upper() == "AUTO":
                self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
            else:
                self.enter_manual_capture_ready_state()
        else:
            self.auto_state = (
                previous_state
                if previous_state is not None and previous_state != STATE_CAMERA_ERROR
                else STATE_MANUAL_BALANCE
            )

        self.camera_stall_latched = False
        self.camera_state_before_stall = None
        self.camera_capture_interrupted = False
        self.camera_interruption_quarantined = False
        self.camera_interruption_cleanup_pending = False
        self.camera_stall_reason = ""
        self.set_status_message(
            "Camera recovery acknowledged. Interrupted points were not committed."
            if interrupted
            else "Camera recovery acknowledged.",
            duration_sec=5.0,
        )
        return True

    def update_recording_health(self, recording_status):
        if self.auto_recovery_cleanup_pending:
            # Recovery owns both recorders and the original point until drain
            # finishes. A temporarily mismatched pair is not a second failure.
            return False
        status = recording_status if isinstance(recording_status, dict) else {}
        failure_reason = recording_health_failure(
            self.active_video_recording_policy,
            status,
            recording_expected_active=self.recording_expected_active,
            recording_stopping=bool(getattr(self, '_fixed_recording_drain', None) or
                (self.sequence_pause is not None and self.sequence_pause.record.get('phase') == 'closing')),
        )
        if not failure_reason or self.recording_failure_latched:
            return False
        self.recording_failure_latched = True
        storage_handler = getattr(self, 'storage_failure_handler', None)
        if callable(storage_handler):
            from runtime_module.storage_protection import StorageWriteError
            storage_handler(StorageWriteError('Recording output failure: ' + failure_reason))
            return True
        try:
            recording = self.stop_active_recording()
        except Exception as exc:
            self.writer.update_current_point_metadata({"interruption_reason": failure_reason})
            self._enter_auto_recovery("recording_shutdown", exc, recording_stop_error=exc)
            return True
        self.mark_sequence_interrupted(failure_reason)
        quarantine = getattr(self.writer, "quarantine_current_sequence", None)
        if callable(quarantine):
            quarantine(failure_reason, evidence=recording)
        else:
            self.writer.abort_sequence()
        if str(self.intake_mode or "").upper() == "AUTO":
            self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
        else:
            self.enter_manual_capture_ready_state()
        policy_label = self.active_video_recording_policy
        self.set_status_message(
            f"{policy_label} recording ownership failed; partial files retained "
            "and point not committed.",
            duration_sec=10.0,
        )
        return True

    def current_channel_targets(self):
        if self.scientific_mapping:
            return dict(self.scientific_targets)
        return {"oil": self.manual_p_oil, "water": self.manual_p_water}

    def _step_channel_targets(self, step, *, basis=False):
        source = step if isinstance(step, dict) else step.to_dict()
        if not self.scientific_mapping:
            prefix = 'basis' if basis else 'target'
            return (float(source[prefix + '_oil_mbar']), float(source[prefix + '_water_mbar']))
        metadata = dict(source.get('metadata') or {})
        key = 'pressure_basis_mbar' if basis else 'pressure_targets_mbar'
        values = metadata.get(key)
        if values is None and basis:
            values = self.get_pressure_sequence_status().get(key)
        return self._validate_channel_targets(values)

    def _validate_channel_targets(self, values):
        if not isinstance(values, dict) or set(values) != set(self.scientific_mapping):
            raise ValueError('Every participating channel requires an explicit target')
        targets = {str(k): float(v) for k, v in values.items()}
        for channel, value in targets.items():
            if not math.isfinite(value):
                raise ValueError('Pressure targets must be finite')
            self._validate_pressure_target(channel, value)
        return targets

    def _record_channel_command(self, channel, target, accepted, error=''):
        if self.pressure_command_path:
            with open(self.pressure_command_path, 'a', encoding='utf-8') as stream:
                summary = self._call_auto_module('get_sequence_summary', default={}) or {}
                step = summary.get('current_step') or {}
                stream.write(json.dumps(dict(run_id=getattr(self.writer, 'run_id', ''), plan_id=summary.get('plan_id', ''),
                    step_id=step.get('step_id', ''), point_id=getattr(self.writer, 'current_point_id', ''),
                    channel_id=channel, physical_channel=self.scientific_mapping[channel],
                    target_mbar=target, accepted=accepted, error=error,
                    timestamp_monotonic_ns=time.monotonic_ns(), timestamp_utc_ns=time.time_ns())) + '\n')

    def _zero_scientific_channels(self):
        errors = []
        # Keep trying every channel even if a device command or audit write fails.
        for channel in self.scientific_mapping:
            try:
                self.pump.set_pressure(channel, 0.0)
                self.scientific_targets[channel] = 0.0
            except Exception as exc:
                errors.append(f'{channel}: {exc}')
            try:
                self._record_channel_command(channel, 0.0, not any(e.startswith(channel + ':') for e in errors), '; '.join(errors))
            except Exception as exc:
                errors.append(f'command record: {exc}')
        if errors:
            raise RuntimeError('; '.join(errors))

    def _apply_target(self, target):
        if not self.scientific_mapping:
            return self._apply_pressure_pair(*target)
        targets = self._validate_channel_targets(target)
        try:
            if all(v == 0.0 for v in targets.values()):
                self._zero_scientific_channels()
            else:
                for channel, value in targets.items():
                    try:
                        self.pump.set_pressure(channel, value)
                    except Exception as exc:
                        self._record_channel_command(channel, value, False, str(exc))
                        raise
                    self.scientific_targets[channel] = value
                    self._record_channel_command(channel, value, True)
            self.manual_p_oil = targets.get('oil', 0.0)
            self.manual_p_water = targets.get('water', 0.0)
            self.pressure_condition_clock.arm_channels(targets, sample_token=self.pressure_ready_sample_id,
                                                       source='accepted_channel_commands')
            return True
        except Exception as exc:
            try:
                self._zero_scientific_channels()
            except Exception as stop_error:
                exc.add_note(f'Zero recovery incomplete: {stop_error}')
            return self._handle_pump_command_failure(exc)

    def _arm_target(self, target):
        if self.scientific_mapping:
            self.transition_manager.set_channel_targets(self._validate_channel_targets(target), sample_token=self.pressure_ready_sample_id)
        else:
            self._set_transition_target(*target)

    def _zero_target(self):
        return {name: 0.0 for name in self.scientific_mapping} if self.scientific_mapping else (0.0, 0.0)

    def _validate_pressure_target(self, logical_name, target_pressure):
        if getattr(self, '_pump_fault_requires_reprepare', False) and float(target_pressure) != 0.0:
            raise PumpPressureSafetyError('Pump fault latched; end Live and prepare again before applying pressure')
        validator = getattr(self.pump, "validate_pressure_target", None)
        if callable(validator):
            validator(logical_name, float(target_pressure))
            return
        range_getter = getattr(self.pump, "get_pressure_range", None)
        if callable(range_getter):
            minimum, maximum = cast(Any, range_getter)(logical_name)
            target = float(target_pressure)
            if target != 0.0 and not float(minimum) <= target <= float(maximum):
                raise PumpPressureSafetyError(
                    f"Pump range blocked {logical_name}={target:.1f} mbar: "
                    f"hardware range is {float(minimum):.1f}~{float(maximum):.1f} mbar."
                )

    def _set_transition_target(self, oil_mbar, water_mbar):
        """Arm the pressure-ready gate without reusing a pre-command sample."""
        if bool(getattr(self.transition_manager, "uses_sample_token", False)):
            self.transition_manager.set_target(
                float(oil_mbar),
                float(water_mbar),
                sample_token=self.pressure_ready_sample_id,
            )
            return
        self.transition_manager.set_target(float(oil_mbar), float(water_mbar))

    def validate_pressure_pair_for_editor(self, oil_mbar, water_mbar):
        """Read-only preflight used by the decoupled sequence editor."""
        validator = getattr(self.pump, "validate_pressure_target", None)
        range_getter = getattr(self.pump, "get_pressure_range", None)
        if not callable(validator) and not callable(range_getter):
            raise PumpPressureSafetyError(
                "Pressure editor blocked non-verifiable targets: "
                "the current pump exposes neither a safety validator nor a pressure range."
            )
        self._validate_pressure_target("oil", float(oil_mbar))
        self._validate_pressure_target("water", float(water_mbar))
        return True

    def get_pressure_limits_for_editor(self):
        """Expose range facts without exposing the pump object to the editor."""
        safety_getter = getattr(self.pump, "get_pressure_safety_limits", None)
        if callable(safety_getter):
            limits = safety_getter()
            return dict(limits) if isinstance(limits, dict) else {}
        range_getter = getattr(self.pump, "get_pressure_range", None)
        if not callable(range_getter):
            return {"status": "unavailable", "message": "pump range capability unavailable"}
        result = {}
        for logical_name in (self.scientific_mapping or {"oil": 0, "water": 1}):
            minimum, maximum = cast(Any, range_getter)(logical_name)
            result[logical_name] = {
                "logical_name": logical_name,
                "min_mbar": float(minimum),
                "max_mbar": float(maximum),
                "safe_min_mbar": min(0.0, float(minimum)),
                "safe_max_mbar": max(0.0, float(maximum)),
                "safety_factor": 1.0,
                "range_source": "hardware_without_safety_wrapper",
            }
        return result

    def _apply_pressure_pair(self, oil_mbar, water_mbar, *, update_manual=True):
        """
        Apply oil/water together through the pump safety boundary.

        We preflight both channels before sending either command, so an unsafe
        target cannot leave the UI state half-updated or the hardware half-set.
        """
        if self.scientific_mapping:
            raise ValueError('Use the complete channel target map for this run')
        oil_mbar = float(oil_mbar)
        water_mbar = float(water_mbar)
        try:
            self._validate_pressure_target("oil", oil_mbar)
            self._validate_pressure_target("water", water_mbar)
            self.pump.set_pressure("oil", oil_mbar)
            self.pump.set_pressure("water", water_mbar)
        except PumpPressureSafetyError as exc:
            return self._handle_pressure_safety_error(exc)
        except Exception as exc:
            return self._handle_pump_command_failure(exc)
        if update_manual:
            self.manual_p_oil = oil_mbar
            self.manual_p_water = water_mbar
        self.pressure_condition_clock.arm(
            oil_mbar,
            water_mbar,
            sample_token=self.pressure_ready_sample_id,
            source="accepted_pair_command",
        )
        return True

    def _apply_single_pressure(self, logical_name, target_pressure, *, update_manual=True):
        target_pressure = float(target_pressure)
        try:
            self._validate_pressure_target(logical_name, target_pressure)
            self.pump.set_pressure(logical_name, target_pressure)
        except PumpPressureSafetyError as exc:
            return self._handle_pressure_safety_error(exc)
        except Exception as exc:
            return self._handle_pump_command_failure(exc)
        if update_manual:
            if logical_name == "oil":
                self.manual_p_oil = target_pressure
            elif logical_name == "water":
                self.manual_p_water = target_pressure
        self.pressure_condition_clock.arm(
            self.manual_p_oil,
            self.manual_p_water,
            sample_token=self.pressure_ready_sample_id,
            source=f"accepted_{logical_name}_command",
        )
        return True

    def advance_pressure_condition_clock(self, now=None):
        """Observe only fresh pump samples; this clock never controls the pump."""

        current = time.monotonic() if now is None else float(now)
        if self.scientific_mapping:
            return self.pressure_condition_clock.observe_channels(self.scientific_actual, sample_token=self.pressure_ready_sample_id, now=current)
        return self.pressure_condition_clock.observe(
            self.real_p_oil,
            self.real_p_water,
            sample_token=self.pressure_ready_sample_id,
            now=current,
        )

    def get_pressure_sequence_status(self) -> dict[str, Any]:
        status = self._call_auto_module("get_sequence_summary", default={})
        result = dict(status) if isinstance(status, dict) else {}
        waiting = bool(
            self.auto_state == STATE_PROMPT_NEXT
            and str(self.intake_mode or "").upper() == "AUTO"
            and isinstance(result.get("next_step"), dict)
            and not self.auto_advance_pending
        )
        result["decision_waiting"] = waiting
        result["decision_wait_elapsed_sec"] = (
            max(0.0, time.monotonic() - self.sequence_decision_wait_started)
            if waiting and self.sequence_decision_wait_started is not None else None
        )
        result["decision_hold_targets"] = self.current_channel_targets()
        eligible = self._early_finalize_is_eligible()
        cover_expired = bool(
            self.early_finalize_cover_armed
            and self.early_finalize_cover_armed_until > 0.0
            and time.monotonic() >= self.early_finalize_cover_armed_until
        )
        if self.early_finalize_cover_armed and (not eligible or cover_expired):
            self.early_finalize_cover_armed = False
            self.early_finalize_cover_armed_until = 0.0
        finalize_active = bool(
            self.auto_state == STATE_OPERATOR_FINALIZING
            and self.early_finalize_context
        )
        finalize_tag_submitted = bool(
            finalize_active
            and str(self.early_finalize_context.get("tag_code") or "").strip()
        )
        result.update(
            {
                "runtime_state": int(self.auto_state),
                "real_oil_mbar": self.real_p_oil,
                "real_water_mbar": self.real_p_water,
                "early_finalize_eligible": eligible,
                "early_finalize_cover_armed": bool(self.early_finalize_cover_armed),
                "early_finalize_pending": finalize_active,
                "early_finalize_awaiting_tag": bool(
                    finalize_active and not finalize_tag_submitted
                ),
                "early_finalize_tag_submitted": finalize_tag_submitted,
                "early_finalize_recovery": bool(
                    self.auto_state == STATE_AUTO_RECOVERY_REQUIRED
                    and self.early_finalize_context
                ),
                "early_finalize_retry_safe": bool(
                    self.early_finalize_context.get("recovery_retry_safe", False)
                ),
                "basis_hold": self.auto_state == STATE_STARTUP_BASIS_HOLD,
                "basis_pressure_ready": bool(self.basis_pressure_ready),
                "condition_completion_policy": self.control_sequence_context.get("completion_policy", self.active_completion_policy),
                "condition_timer": self.condition_timer.snapshot(),
                "pressure_condition_clock": self.pressure_condition_clock.snapshot(),
            }
        )
        current = result.get("current_step") if isinstance(result, dict) else None
        metadata = current.get("metadata", {}) if isinstance(current, dict) else {}
        is_closed_step = bool(
            isinstance(current, dict)
            and str(current.get("mode") or "").lower() == "step"
            and metadata.get("pressure_sequence_mode") == STEP_SEQUENCE_MODE
        )
        segment = str(metadata.get("segment_id") or "")
        returns_to_basis = bool(is_closed_step and self._closed_step_returns_to_basis(result, current))
        result.update(
            {
                "closed_hysteresis_active": is_closed_step,
                "closed_hysteresis_segment": segment,
                "closed_hysteresis_returns_to_basis": returns_to_basis,
                "operator_finalize_kind": "step_boundary" if is_closed_step else "startup_keep",
                "operator_finalize_closed_label": self._closed_step_action_label(segment, armed=False, returns_to_basis=returns_to_basis)
                if is_closed_step
                else "ARM EARLY FINISH",
                "operator_finalize_armed_label": self._closed_step_action_label(segment, armed=True, returns_to_basis=returns_to_basis)
                if is_closed_step
                else "FINISH + KEEP DATA",
            }
        )
        return result

    def get_active_status_message(self, now=None):
        current_time = time.monotonic() if now is None else float(now)
        if not self.status_message:
            return ""
        if current_time > float(self.status_message_until or 0.0):
            self.status_message = ""
            self.status_message_until = 0.0
            return ""
        return str(self.status_message)

    def set_status_message(self, message, duration_sec=3.5):
        text = str(message or "").strip()
        self.status_message = text
        if not text:
            self.status_message_until = 0.0
            return
        self.status_message_until = time.monotonic() + max(0.0, float(duration_sec))

    def reset_sequence_analysis_state(self):
        self.condition_timer.stop()
        self.control_sequence_context.clear()
        self.active_completion_policy = COMPLETION_STEADY_STATE
        self.active_video_recording_policy = VIDEO_POLICY_UI_RAW_PAIRED
        self.recording_expected_active = False
        self.active_steady_trigger_source = STEADY_TRIGGER_NOT_TRIGGERED
        self.vision_worker.reset()
        self.recent_diameters.clear()
        self.recent_tags.clear()
        self.recent_timestamps.clear()
        self.total_droplets = 0
        self.recorded_drops_count = 0
        self.is_marking_event = False
        self.detector.reset()

    def _set_steady_state_provenance(
        self,
        trigger_source=None,
        outcome=None,
        *,
        interruption_reason="",
    ):
        """Persist orthogonal trigger source and terminal completion outcome."""

        if trigger_source is not None:
            source = str(trigger_source)
            if source not in STEADY_TRIGGER_SOURCES:
                raise ValueError(f"unsupported steady trigger source: {source}")
            locked = self.active_steady_trigger_source in {
                STEADY_TRIGGER_AUTOMATIC,
                STEADY_TRIGGER_OPERATOR_FORCED,
            }
            if locked and source != self.active_steady_trigger_source:
                raise RuntimeError("steady trigger source is already locked for this point")
            self.active_steady_trigger_source = source
        source = self.active_steady_trigger_source
        resolved_outcome = str(outcome or "pending")
        values = {
            "steady_state_trigger_source": source,
            "steady_state_outcome": resolved_outcome,
            "scientific_steady_state_claim": scientific_steady_state_claim(
                source, resolved_outcome
            ),
        }
        if interruption_reason:
            values["steady_state_interruption_reason"] = str(interruption_reason)
        updater = getattr(self.writer, "update_current_point_metadata", None)
        if callable(updater):
            updater(values)
        return values

    def _persist_sequence_attempt_outcome(self, reason, *, evidence=None):
        recorder = getattr(self.writer, "record_sequence_attempt_outcome", None)
        if not callable(recorder):
            return None
        return recorder(
            str(reason or "runtime_interruption"),
            evidence={
                "intake_mode": str(self.intake_mode or ""),
                "auto_state": self.auto_state,
                "steady_state_trigger_source": self.active_steady_trigger_source,
                **dict(evidence or {}),
            },
        )

    def _experience_suppressed(self):
        return bool(getattr(self, "production_experience_decision", {}).get("measurement_suppressed"))

    def _experience_point_metadata(self, metadata, targets):
        from automation_module.production_experience import evaluate, apply_to_point
        plugin = getattr(self.vision_worker, "plugin", None)
        snapshot = dict(getattr(plugin, "resolved_recipe_snapshot", {}) or {})
        decision = evaluate(getattr(self, "production_experience_rules", {}), targets,
            snapshot.get("unsupported_state_ids", []),
            purpose=metadata.get("pressure_sequence_step_purpose", "measurement"),
            acquisition=metadata.get("pressure_sequence_acquisition_policy", "dataset_point"))
        return apply_to_point(metadata, decision)

    def _set_worker_analysis_enabled(self, enabled, reason=""):
        if enabled and self._experience_suppressed():
            enabled, reason = False, "empirical_rule_cartridge_unsupported"
        setter = getattr(self.vision_worker, "set_analysis_enabled", None)
        if callable(setter):
            return setter(bool(enabled), reason=str(reason or ""))
        if not enabled:
            invalidator = getattr(self.vision_worker, "invalidate_results", None)
            if callable(invalidator):
                return invalidator()
        return None

    def _update_visual_admission_metadata(self, extra=None):
        updater = getattr(self.writer, "update_current_point_metadata", None)
        if not callable(updater):
            return
        payload = {
            "vision_admission_policy_id": "transition_visual_admission_quarantine_v1",
            "vision_admission_delay_sec": max(
                0.0, float(self.visual_admission_delay_sec)
            ),
            "vision_admission_clock_domain": "monotonic",
            "vision_admission_raw_retained_from_t0": selection_for_policy(self.active_video_recording_policy).raw,
            "vision_admission_ui_retained_from_t0": selection_for_policy(self.active_video_recording_policy).ui,
            "vision_admission_pressure_retained_from_t0": True,
            "structured_measurements_available_before_release": False,
            "vision_admission_engineering_limit": (
                "operator-approved delay; not a universal clearing-time claim"
            ),
        }
        payload.update(dict(extra or {}))
        updater(payload)

    def _begin_visual_admission_quarantine(self):
        self.visual_admission_suppressed_frame_count = 0
        self.visual_admission_last_frame_id = None
        self.visual_admission_last_frame_timestamp = None
        self.visual_admission_gate.start(self.current_seq_start_monotonic)
        if self.visual_admission_gate.active:
            self._set_worker_analysis_enabled(
                False, reason="transition_visual_admission_quarantine"
            )
        self._update_visual_admission_metadata(
            {
                "vision_admission_status": (
                    "suppressed" if self.visual_admission_gate.active else "admitted"
                ),
                "vision_admission_release_timestamp_monotonic": "",
                "vision_admission_release_frame_id": "",
                "vision_admission_suppressed_frame_count": 0,
                "vision_admission_counting_reset_count": 0,
            }
        )

    def advance_visual_admission(self, current_time=None):
        now = time.monotonic() if current_time is None else float(current_time)
        if not self.visual_admission_gate.advance(now):
            return False
        resetter = getattr(self.vision_worker, "reset_counting_state", None)
        if callable(resetter):
            resetter()
        else:
            invalidator = getattr(self.vision_worker, "invalidate_results", None)
            if callable(invalidator):
                invalidator()
        self.recent_diameters.clear()
        self.recent_tags.clear()
        self.recent_timestamps.clear()
        self.total_droplets = 0
        self.recorded_drops_count = 0
        self.detector.reset()
        self._set_worker_analysis_enabled(True)
        self._update_visual_admission_metadata(
            {
                "vision_admission_status": "admitted",
                "vision_admission_release_timestamp_monotonic": now,
                "vision_admission_release_frame_id": (
                    self.visual_admission_last_frame_id
                    if self.visual_admission_last_frame_id is not None
                    else ""
                ),
                "vision_admission_release_frame_timestamp": (
                    self.visual_admission_last_frame_timestamp
                    if self.visual_admission_last_frame_timestamp is not None
                    else ""
                ),
                "vision_admission_suppressed_frame_count": int(
                    self.visual_admission_suppressed_frame_count
                ),
                "vision_admission_counting_reset_count": 1,
            }
        )
        self.set_status_message('The 2 s visual admission delay has ended; accepting droplets for this point.')
        return True

    def _release_visual_admission(self):
        gate = getattr(self, "visual_admission_gate", None)
        was_active = bool(getattr(gate, "active", False))
        cancel = getattr(gate, "cancel", None)
        if callable(cancel):
            cancel()
        self._set_worker_analysis_enabled(True)
        return was_active

    def _reset_recipe_local_analysis(self):
        invalidate = getattr(self.vision_worker, "invalidate_results", None)
        if callable(invalidate):
            invalidate()
        else:
            self.vision_worker.reset()
        self.recent_diameters.clear()
        self.recent_tags.clear()
        self.recent_timestamps.clear()
        self.detector.reset()

    def _drain_published_vision_events_before_switch(self):
        """Consume already-published old-recipe events before invalidation."""
        getter = getattr(self.vision_worker, "get_new_events", None)
        if not callable(getter):
            return 0
        events = list(cast(Any, getter)() or [])
        droplet_events = [
            event
            for event in events
            if getattr(event, "event_type", "") == "new_droplet_detected"
            and getattr(event, "droplet", None) is not None
        ]
        self.consume_droplet_events(droplet_events)
        event_types = Counter(
            str(getattr(event, "event_type", "unknown") or "unknown")
            for event in events
        )
        self.vision_switch_event_drains.append(
            {
                "drained_monotonic_sec": time.monotonic(),
                "total_count": len(events),
                "consumed_droplet_count": len(droplet_events),
                "unconsumed_non_droplet_count": len(events) - len(droplet_events),
                "event_type_counts": dict(sorted(event_types.items())),
            }
        )
        return len(droplet_events)

    def _begin_generation_state_point(self):
        """Create a fresh selector context for the writer's current point."""

        if self.generation_state_selector is None:
            return
        cancel_pending = getattr(self.vision_recipe_dispatcher, "cancel_pending", None)
        if callable(cancel_pending):
            cancel_pending()
        self.generation_state_selector.begin_point(
            getattr(self.writer, "current_point_id", self.writer.current_seq_id)
        )
        self.timed_fallback_cover_armed = False
        self.timed_fallback_cover_armed_until = 0.0
        self.operator_timed_observation_context = {}
        self.generation_dispatch_result_id = 0
        self.vision_switch_event_drains.clear()
        self._update_generation_point_metadata()

    def _update_generation_point_metadata(self):
        selector = self.generation_state_selector
        update = getattr(self.writer, "update_current_point_metadata", None)
        if selector is None or not callable(update):
            return
        self._sync_generation_runtime_evidence()
        epochs = selector.epoch_records()
        state_tokens = []
        for item in epochs:
            state_id = str(item.get("state_id") or "")
            if state_id and (not state_tokens or state_tokens[-1] != state_id):
                state_tokens.append(state_id)
        state_sequence = ";".join(state_tokens)
        recipe_tokens = []
        for item in epochs:
            recipe_id = str(item.get("recipe_id") or item.get("mapping_kind") or "")
            switch_result = str(item.get("switch_result") or "active")
            recipe_tokens.append(
                recipe_id if switch_result == "active" else f"{switch_result}:{recipe_id}"
            )
        recipe_sequence = ";".join(recipe_tokens)
        view = selector.get_view_model()
        active_state = str(
            view.get("active_state_id") or view.get("selected_state_id") or ""
        )
        active_recipe_epochs = [
            item
            for item in epochs
            if str(item.get("switch_result") or "active") == "active"
            and str(item.get("recipe_id") or "")
        ]
        availability = "unavailable_state_unconfirmed"
        if epochs:
            final_epoch = epochs[-1]
            final_result = str(final_epoch.get("switch_result") or "active")
            final_recipe = str(final_epoch.get("recipe_id") or "")
            if final_result != "active":
                availability = (
                    "partial_before_recipe_switch_failure"
                    if active_recipe_epochs
                    else "unavailable_recipe_switch_failed"
                )
            elif str(final_epoch.get("mapping_kind") or "") == "operator_timed_fallback":
                availability = "unavailable_operator_timed_fallback"
            elif final_recipe:
                availability = "available"
            else:
                availability = (
                    "partial_before_no_recipe"
                    if active_recipe_epochs
                    else "unavailable_no_vision_recipe"
                )
        point_id = str(getattr(self.writer, "current_point_id", "") or "")
        values = {
            "droplet_generation_state_sequence": state_sequence,
            "vision_recipe_sequence": recipe_sequence,
            "vision_epoch_records": epochs,
            "vision_epoch_trace_ref": (
                str(self.writer.current_point_metadata.get("point_path") or f"points/{point_id}") + "/vision_epochs.jsonl" if epochs else ""
            ),
            "measurement_availability": availability,
            "vision_switch_event_drains": list(self.vision_switch_event_drains),
        }
        timed_reason = str(view.get("timed_observation_reason") or "")
        if timed_reason:
            values["operator_timed_observation_override"] = {
                "reason": timed_reason,
                "source_recipe_id": str(
                    view.get("timed_observation_source_recipe_id") or ""
                ),
                "confirmed_monotonic_sec": view.get(
                    "timed_observation_started_at"
                ),
                **dict(self.operator_timed_observation_context or {}),
            }
        if active_state:
            values.update(
                confirmed_human_label(
                    active_state,
                    provenance="live_operator_state_selector",
                ).to_storage()
            )
        if self.production_experience_decision:
            values["production_experience"] = dict(self.production_experience_decision)
        if self._experience_suppressed():
            values.update(measurement_availability="unavailable_cartridge_unsupported", campaign_eligible=False)
        update(values)

    def _sync_generation_runtime_evidence(self):
        selector = self.generation_state_selector
        if selector is None:
            return
        get_status = getattr(self.vision_worker, "get_status", None)
        update = getattr(selector, "update_runtime_evidence", None)
        if not callable(get_status) or not callable(update):
            return
        raw_status = cast(Any, get_status)()
        status: dict[str, Any] = (
            dict(raw_status) if isinstance(raw_status, dict) else {}
        )
        update(
            discard_counter=status.get(
                "discarded_event_count",
                status.get("stale_generation_discard_count", 0),
            )
        )

    def _finalize_generation_provenance(self, reason):
        selector = self.generation_state_selector
        if selector is None or selector.phase is SelectorPhase.IDLE:
            return
        selector.close_point(str(reason))
        self._update_generation_point_metadata()

    def _complete_timed_generation_observation(self):
        selector = self.generation_state_selector
        try:
            self.stop_active_recording()
            self._set_steady_state_provenance(
                outcome="timed_observation_complete",
            )
            self._finalize_generation_provenance("timed_observation_completed")
            scale = (
                float(getattr(self.calibrator, "um_per_pixel", 0.0) or 0.0)
                if bool(getattr(self.calibrator, "is_calibrated", False))
                else 0.0
            )
            commit = getattr(self.writer, "commit_timed_observation_sequence", None)
            if not callable(commit):
                raise RuntimeError("writer lacks timed-observation commit support")
            commit(scale)
        except Exception as exc:
            self._latch_writer_commit_failure(exc)
            return True
        completed_step = self._mark_sequence_step_done_after_capture()
        if self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
            return True
        basis_hold_ready = self._return_to_runtime_basis_if_needed(completed_step)
        if not basis_hold_ready and self.auto_state not in {
            STATE_STARTUP_BASIS_HOLD,
            STATE_PUMP_ERROR,
        }:
            self.auto_state = STATE_PROMPT_NEXT
        self.set_status_message(
            f'{_timed_observation_label(selector)}observation without a recipe completed; measurement fields remain empty.',
            duration_sec=7.0,
        )
        return True

    def stop_active_recording(self, *, link_raw_video=True):
        # Also reached from pause, emergency and operator cancellation. No
        # partially prepared point may survive into the next capture.
        self._fixed_recording_drain = None
        if self.control_recording is not None and self.control_recording.owned:
            return self.control_recording.stop("live_interrupted_or_ended")
        if self.initialization_recording is not None and self.initialization_recording.owned:
            return self.initialization_recording.stop("live_interrupted_or_ended")
        # The condition clock never keeps advancing after recording ownership
        # has been released. Successful fixed-time completion is already in the
        # completed state; abort/fault paths retain an explicit paused state.
        condition_timer = getattr(self, "condition_timer", None)
        if condition_timer is not None:
            condition_timer.pause()
        self.recording_expected_active = False
        pending = self.pending_recording_stop_result
        stopped_paths = list(pending.get('paths', []))
        final_ui_name = pending.get('ui_name')
        final_raw_name = pending.get('raw_name')
        stop_errors = []
        ui_owned = bool(self.recorder_ui.is_recording or getattr(self.recorder_ui, "writer", None) is not None)
        raw_owned = bool(self.recorder_raw.is_recording or getattr(self.recorder_raw, "writer", None) is not None)
        ui_path = self._recorder_current_path(self.recorder_ui) if ui_owned else ""
        raw_path = self._recorder_current_path(self.recorder_raw) if raw_owned else ""
        try:
            if self.recorder_ui.is_recording or (
                getattr(self.recorder_ui, "writer", None) is not None
            ):
                final_ui_name = self.recorder_ui.stop()
        except BaseException as exc:
            stop_errors.append(("UI recorder stop", exc))
            if isinstance(getattr(self.recorder_ui, 'pending_metadata', None), tuple):
                final_ui_name = self.recorder_ui.current_filename
        finally:
            if ui_path:
                stopped_paths.append(ui_path)
        try:
            if self.recorder_raw.is_recording or (
                getattr(self.recorder_raw, "writer", None) is not None
            ):
                final_raw_name = self.recorder_raw.stop()
        except BaseException as exc:
            stop_errors.append(("RAW recorder stop", exc))
            if isinstance(getattr(self.recorder_raw, 'pending_metadata', None), tuple):
                final_raw_name = self.recorder_raw.current_filename
        finally:
            if raw_path:
                stopped_paths.append(raw_path)
        if link_raw_video and final_raw_name and final_raw_name not in getattr(self.writer, 'current_videos', []):
            try:
                self.writer.link_video(final_raw_name)
            except BaseException as exc:
                stop_errors.append(("RAW video link", exc))
        if self._ui_only_recording_active() and final_ui_name:
            try:
                if final_ui_name not in getattr(self.writer, "current_videos", []):
                    self.writer.link_video(final_ui_name)
            except BaseException as exc:
                stop_errors.append(("UI video link", exc))
        self._release_visual_admission()
        result = {
            "ui_name": final_ui_name,
            "raw_name": final_raw_name,
            "paths": stopped_paths,
            "ui_status": self._selected_recorder_status("ui", self.recorder_ui),
            "raw_status": self._selected_recorder_status("raw", self.recorder_raw),
        }
        if ui_owned or raw_owned or pending:
            updater = getattr(self.writer, "update_current_point_metadata", None)
            if callable(updater):
                try:
                    updater({"recording_result": {
                        "ui": {"requested": selection_for_policy(self.active_video_recording_policy).ui,
                               "file": (self.writer.video_reference(final_ui_name) if final_ui_name and hasattr(self.writer, "video_reference") else final_ui_name), "status": result["ui_status"]},
                        "raw": {"requested": selection_for_policy(self.active_video_recording_policy).raw,
                                "file": (self.writer.video_reference(final_raw_name) if final_raw_name and hasattr(self.writer, "video_reference") else final_raw_name), "status": result["raw_status"]},
                    }})
                except Exception as exc:
                    stop_errors.append(("recording result metadata", exc))
        if stop_errors:
            self.pending_recording_stop_result = result
            from runtime_module.storage_protection import StorageWriteError
            error_type = StorageWriteError if any(isinstance(exc, OSError) for _, exc in stop_errors) else RuntimeError
            error = error_type("recording shutdown failed after both recorders were attempted")
            for label, exc in stop_errors:
                _add_note = getattr(error, "add_note", None)
                if callable(_add_note):
                    _add_note(f"{label}: {type(exc).__name__}: {exc}")
            raise error
        self.pending_recording_stop_result = {}
        return result

    def _selected_recorder_status(self, stream, recorder):
        requested = getattr(selection_for_policy(self.active_video_recording_policy), stream)
        if not requested:
            return {"requested": False, "state": "not_requested"}
        return {**self._recorder_status_snapshot(recorder), "requested": True}

    def _recorder_status_snapshot(self, recorder):
        getter = getattr(recorder, "get_status", None)
        if callable(getter):
            try:
                raw_status = cast(Any, getter)()
                return dict(raw_status) if isinstance(raw_status, dict) else {}
            except Exception as exc:
                return {"status_error": f"{type(exc).__name__}: {exc}"}
        status = getattr(recorder, "last_recording_status", None)
        return dict(status or {}) if isinstance(status, dict) else {}

    def _recorder_current_path(self, recorder):
        current_path = str(getattr(recorder, "current_filepath", "") or "")
        if current_path:
            return current_path
        current_name = str(getattr(recorder, "current_filename", "") or "")
        output_dir = getattr(recorder, "output_dir", "")
        if current_name and output_dir:
            return str(Path(output_dir) / current_name)
        return ""

    def _delete_recording_assets(self, paths):
        for path_text in paths or []:
            path = Path(path_text)
            for candidate in [path, path.with_suffix(".metadata.json")]:
                try:
                    if candidate.exists():
                        candidate.unlink()
                except Exception as exc:
                    print(f"[Builder] ⚠️ Failed to delete discarded video asset: {candidate} ({exc})")

    def mark_sequence_interrupted(self, reason="pump_disconnect"):
        self._fixed_recording_drain = None
        self._set_steady_state_provenance(
            outcome="interrupted",
            interruption_reason=str(reason),
        )
        self._persist_sequence_attempt_outcome(reason)
        if str(self.intake_mode or "").upper() == "AUTO":
            try:
                self._call_required_auto_module("mark_interrupted", str(reason))
            except Exception as exc:
                self._enter_auto_recovery("mark_interrupted", exc)
                return
        self.condition_timer.stop()
        self.control_sequence_context.clear()
        self.set_status_message('Pressure sequence paused because the pump connection failed.', duration_sec=5.0)

    def commit_recorded_sequence(self):
        self.stop_active_recording()

        if self.active_steady_trigger_source == STEADY_TRIGGER_AUTOMATIC:
            self._set_steady_state_provenance(
                STEADY_TRIGGER_AUTOMATIC,
                "steady_final150_complete",
            )
        elif self.active_steady_trigger_source == STEADY_TRIGGER_OPERATOR_FORCED:
            self._set_steady_state_provenance(
                STEADY_TRIGGER_OPERATOR_FORCED,
                "forced_final150_complete",
            )
        else:
            self._set_steady_state_provenance(
                outcome="counted_final_window_complete",
            )

        final_dias = self.recent_diameters[-self.record_target_count :]
        final_times = self.recent_timestamps[-self.record_target_count :]
        real_mean = float(np.mean(final_dias)) if final_dias else 0.0
        real_std = float(np.std(final_dias)) if final_dias else 0.0

        real_freq = 0.0
        if len(final_times) > 1:
            total_dt = final_times[-1] - final_times[0]
            if total_dt > 0:
                real_freq = (len(final_times) - 1) / total_dt

        current_scale = self.calibrator.um_per_pixel
        self._finalize_generation_provenance("steady_capture_completed")
        self.writer.commit_sequence(real_mean, real_std, real_freq, current_scale)
        return real_mean

    def _configure_condition_completion(self, point_metadata):
        metadata = dict(point_metadata or {})
        self.continuous_condition_window = (
            metadata.get("technical_interruption_policy") == "retain_incomplete_no_pause_splicing"
        )
        policy = str(
            metadata.get("condition_completion_policy")
            or COMPLETION_STEADY_STATE
        )
        if policy not in {
            COMPLETION_STEADY_STATE,
            COMPLETION_FIXED_DURATION,
            COMPLETION_OPERATOR,
        }:
            raise ValueError(f"unsupported condition completion policy: {policy}")
        self.active_completion_policy = policy
        self.condition_timer.stop()
        if policy == COMPLETION_FIXED_DURATION:
            duration = metadata.get("condition_duration_sec")
            if duration is None:
                raise ValueError("fixed-duration condition requires duration_sec")
            self.condition_timer.configure(float(duration))

    def _start_condition_timer_after_admission(self, now=None):
        if self.active_completion_policy != COMPLETION_FIXED_DURATION:
            return
        if self.condition_timer.state == "running" or (
            self.continuous_condition_window and self.condition_timer.state != "idle"
        ):
            return
        if not self._fixed_condition_inputs_are_admitted():
            return
        started_at = float(time.monotonic() if now is None else now)
        self.condition_timer.start(started_at)
        updater = getattr(self.writer, "update_current_point_metadata", None)
        if callable(updater):
            updater(
                {
                    "condition_timer_start_boundary": (
                        "pressure_ready_and_visual_admission_released"
                    ),
                    "condition_timer_clock_domain": "monotonic",
                    "condition_timer_start_monotonic_sec": started_at,
                    "scientific_steady_state_claim": False,
                }
            )

    def _fixed_condition_inputs_are_admitted(self) -> bool:
        """Return whether fixed-time evidence is currently safe to accumulate."""

        if not self.visual_admission_gate.allows_measurement():
            return False
        if self.camera_is_stale or self.camera_stall_latched or self.pump_is_offline or self.recording_failure_latched:
            return False
        if not self._required_recorders_are_active():
            return False
        selector = self.generation_state_selector
        if (
            not self.generation_state_label_only
            and not self._experience_suppressed()
            and selector is not None
            and selector.phase is not SelectorPhase.ACTIVE
        ):
            return False
        return True

    def _ui_only_recording_active(self) -> bool:
        return is_ui_only_recording_policy(self.active_video_recording_policy)

    def _required_recorders_are_active(self) -> bool:
        return required_recorders_are_active(
            self.active_video_recording_policy,
            ui_active=bool(getattr(self.recorder_ui, "is_recording", False)),
            raw_active=bool(getattr(self.recorder_raw, "is_recording", False)),
        )

    def advance_condition_runtime(self, current_time=None):
        """Advance an admitted fixed-time condition independently of events."""

        if self.active_completion_policy != COMPLETION_FIXED_DURATION:
            return False
        if self.auto_state != STATE_WAIT_MICRO_STEADY:
            return False
        if getattr(self, '_fixed_recording_drain', None):
            return self._complete_fixed_duration_condition(current_time)
        if not self._fixed_condition_inputs_are_admitted():
            if self.continuous_condition_window and self.condition_timer.state in {"running", "paused"}:
                self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
                try:
                    recording = self.stop_active_recording()
                    self.mark_sequence_interrupted("continuous_measurement_admission_lost")
                    self.writer.quarantine_current_sequence("continuous_measurement_admission_lost", evidence=recording)
                except Exception as exc:
                    self.set_status_message(f"Continuous window interrupted; cleanup pending: {exc}", duration_sec=86400.0)
                    return False
                self.set_status_message("Continuous window interrupted; incomplete evidence retained. Restart from the declared cycle anchor and reauthorize.", duration_sec=86400.0)
                return False
            self.condition_timer.pause(current_time)
            return False
        if self.condition_timer.state == "paused":
            self.condition_timer.start(current_time)
        if not self.condition_timer.advance(current_time):
            return False
        return self._complete_fixed_duration_condition(current_time)

    def _complete_fixed_duration_condition(self, current_time=None):
        snapshot = self.condition_timer.snapshot(current_time)
        try:
            # Request both drains on the owner, then poll on later ticks. File
            # ownership and the current pressure step stay unchanged meanwhile.
            if not self._fixed_recorders_drained():
                return False
            # The drain gate already excludes new measurements. Spread the
            # expensive row formatting across ticks, before journal mutation.
            drain = getattr(self, "_fixed_recording_drain", None)
            payload = None
            if drain is not None:
                if "payload" not in drain:
                    prepare = getattr(self.writer, "prepare_fixed_rows", None)
                    drain["payload"] = prepare() if callable(prepare) else None
                payload = drain["payload"]
                if payload is not None and not payload.advance(self.writer):
                    self.set_status_message("Saving measurements; next pressure step waits for commit.")
                    return False
            self.stop_active_recording()
            self._set_steady_state_provenance(
                outcome="fixed_duration_complete",
            )
            updater = getattr(self.writer, "update_current_point_metadata", None)
            if callable(updater):
                updater(
                    {
                        "condition_timer": snapshot,
                        "condition_completion_policy": COMPLETION_FIXED_DURATION,
                        "condition_completion_outcome": "fixed_duration_complete",
                        "scientific_steady_state_claim": False,
                    }
                )
            self._finalize_generation_provenance("fixed_duration_complete")
            commit = getattr(self.writer, "commit_fixed_duration_sequence", None)
            if not callable(commit):
                raise RuntimeError("writer lacks fixed-duration commit support")
            scale = float(getattr(self.calibrator, "um_per_pixel", 0.0) or 0.0)
            if payload is None:
                commit(scale)
            else:
                commit(scale, prepared_rows=payload)
        except Exception as exc:
            self._fixed_recording_drain = None
            self._latch_writer_commit_failure(exc)
            return True

        self._fixed_recording_drain = None
        completed_step = self._mark_sequence_step_done_after_capture()
        if self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
            return True
        pause = self.sequence_pause
        if pause is not None and completed_step is not None and pause.point_completed(completed_step):
            return True
        basis_hold_ready = self._return_to_runtime_basis_if_needed(completed_step)
        if not basis_hold_ready:
            self._stage_general_auto_advance(completed_step)
        if self.auto_state not in {
            STATE_STARTUP_BASIS_HOLD,
            STATE_AUTO_RECOVERY_REQUIRED,
            STATE_PUMP_ERROR,
        }:
            self.auto_state = STATE_PROMPT_NEXT
        self.set_status_message(
            'Fixed-duration point completed and saved; steady state is not asserted.',
            duration_sec=7.0,
        )
        return True

    def _fixed_recorders_drained(self):
        context = getattr(self, '_fixed_recording_drain', None)
        if context is None:
            recorders = [r for r in (self.recorder_ui, self.recorder_raw)
                         if r.is_recording or getattr(r, 'writer', None) is not None]
            # Legacy recorders retain their synchronous contract. DatasetBuilder's
            # UI/RAW implementations both expose nonblocking drain operations.
            if not all(callable(getattr(r, 'request_stop', None)) and
                       callable(getattr(r, 'stop_ready', None)) for r in recorders):
                return True
            context = {'started': time.monotonic(), 'recorders': recorders}
            self._fixed_recording_drain = context
            self.recording_expected_active = False
            errors = []
            for recorder in recorders:
                try:
                    recorder.request_stop()
                except Exception as exc:
                    errors.append(f'{type(exc).__name__}: {exc}')
            if errors:
                raise RuntimeError('Recording drain request failed: ' + '; '.join(errors))
        ready = [recorder.stop_ready() for recorder in context['recorders']]
        if all(ready):
            return True
        # Preserve the previous RAW ownership budget (pull join + writer join,
        # three seconds each), without blocking the owner's heartbeat.
        if time.monotonic() - context['started'] > 6.0:
            raise RuntimeError('Recording drain timed out; handles retained, point not committed')
        self.set_status_message('Saving recordings; next pressure step waits for completion.')
        return False

    def _complete_operator_condition(self):
        """Commit an explicitly operator-completed admitted window as non-steady."""

        try:
            self.stop_active_recording()
            self._set_steady_state_provenance(
                outcome="operator_complete",
            )
            updater = getattr(self.writer, "update_current_point_metadata", None)
            if callable(updater):
                updater(
                    {
                        "condition_completion_policy": COMPLETION_OPERATOR,
                        "condition_completion_outcome": "operator_complete",
                        "scientific_steady_state_claim": False,
                    }
                )
            self._finalize_generation_provenance("operator_complete")
            commit = getattr(self.writer, "commit_operator_completed_sequence", None)
            if not callable(commit):
                raise RuntimeError("writer lacks operator-completion commit support")
            commit(float(getattr(self.calibrator, "um_per_pixel", 0.0) or 0.0))
        except Exception as exc:
            self._latch_writer_commit_failure(exc)
            return True

        completed_step = self._mark_sequence_step_done_after_capture()
        if self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
            return True
        basis_hold_ready = self._return_to_runtime_basis_if_needed(completed_step)
        if not basis_hold_ready:
            self._stage_general_auto_advance(completed_step)
        if self.auto_state not in {
            STATE_STARTUP_BASIS_HOLD,
            STATE_AUTO_RECOVERY_REQUIRED,
            STATE_PUMP_ERROR,
        }:
            self.auto_state = STATE_PROMPT_NEXT
        self.set_status_message(
            'Point ended by the operator and saved; steady state is not asserted.',
            duration_sec=7.0,
        )
        return True

    def _commit_recorded_sequence_fail_closed(self):
        """Keep ambiguous writer outcomes available for operator reconciliation."""

        try:
            return self.commit_recorded_sequence()
        except Exception as exc:
            self._latch_writer_commit_failure(exc)
            return None

    def _latch_writer_commit_failure(self, exc):
        """Preserve ambiguous writer evidence and block automatic continuation."""

        # DatasetWriter owns the durable transaction journal. Evidence may
        # already exist while one or both indexes do not, so neither abort nor
        # automatic retry is safe at this boundary.
        self.storage_commit_uncertain = True
        # Revoke advancement before any evidence sink can fail a second time.
        self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
        self.auto_advance_pending = {}
        self.condition_timer.stop()
        self.intake_mode = (
            "AUTO_RECOVERY"
            if str(self.intake_mode or "").upper() == "AUTO"
            else "MANUAL_RECOVERY"
        )
        evidence_errors = []
        storage_handler = getattr(self, 'storage_failure_handler', None)
        if isinstance(exc, OSError) and callable(storage_handler):
            try:
                storage_handler(exc)
            except Exception as stop_error:
                evidence_errors.append(f'storage stop: {stop_error}')
        try:
            self._set_steady_state_provenance(
                outcome="commit_failed", interruption_reason="dataset_commit_failed")
        except Exception as metadata_error:
            evidence_errors.append(f'point metadata: {metadata_error}')
        try:
            self._persist_sequence_attempt_outcome(
                "dataset_commit_failed", evidence={"error": f"{type(exc).__name__}: {exc}"})
        except Exception as audit_error:
            evidence_errors.append(f'sequence evidence: {audit_error}')
        message = (
            f'Point save/finalization failed; automatic continuation blocked. Review retained recordings and data: {type(exc).__name__}: {exc}'
        )
        if evidence_errors:
            message += ' | ' + '; '.join(evidence_errors)
        self.set_status_message(message, duration_sec=3600.0)
        print(f"\n[Builder] ❌ {message}")

    def enter_manual_capture_ready_state(self):
        """Keep the current calibration, clear analysis state from the previous condition, and enter manual mode ready for acquisition."""
        self.reset_sequence_analysis_state()
        self.auto_state = STATE_MANUAL_CAPTURE_READY

    def start_manual_capture_session(self, raw_frame):
        """Start the default manual semi-automatic path through the steady gate."""
        if self.simulation_point_seconds is not None:
            return self.start_steady_gated_capture(
                raw_frame, recording_role="manual", apply_pressure=True, transition_from=None,
                point_metadata={"condition_completion_policy": "fixed_duration",
                                "condition_duration_sec": self.simulation_point_seconds,
                                "recording_streams": {"ui": True, "raw": True}})
        return self.start_steady_gated_capture(
            raw_frame,
            recording_role="manual",
            apply_pressure=True,
            # Manual adjustment/calibration does not preserve a trustworthy

            # than fabricating a zero-sized transition.
            transition_from=None,
        )

    def confirm_current_sequence_step(self, raw_frame, *, confirmation_source="operator"):
        """Command-boundary adapter over the existing ENTER sequence path."""

        if str(self.intake_mode or "").upper() != "AUTO":
            raise RuntimeError("pressure sequence mode is not active")
        if self.auto_state not in {
            STATE_AUTO_SEQUENCE_PREVIEW,
            STATE_PROMPT_NEXT,
            STATE_STARTUP_BASIS_HOLD,
        }:
            raise RuntimeError("current pressure sequence state is not confirmable")
        if raw_frame is None:
            raise RuntimeError("no live frame is available for step confirmation")
        if self.auto_state == STATE_STARTUP_BASIS_HOLD:
            if not self.basis_pressure_ready:
                raise RuntimeError("Wait for the confirmed run basis before continuing")
            return self._confirm_startup_basis_hold(raw_frame)
        accepted = bool(self._begin_auto_sequence_step_with_context(raw_frame, confirmation_source=confirmation_source))
        if not accepted or self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
            raise RuntimeError(self.status_message or "Sequence step was not started")
        return True

    def restore_run_preparation(self):
        if getattr(self, '_pump_fault_requires_reprepare', False):
            raise RuntimeError('Pump fault latched; end Live, verify zero and prepare a new session')
        if self.emergency_stop_reason_pending:
            raise RuntimeError("Save the emergency-stop reason before restoring preparation")
        if not self.get_operator_control_view_model()["restore_preparation"]["eligible"]:
            raise RuntimeError("Recovery remains blocked; inspect the current failure and cleanup status")
        if self.auto_state == STATE_CAMERA_ERROR:
            self.acknowledge_camera_recovery()
            if self.auto_state == STATE_CAMERA_ERROR:
                raise RuntimeError(self.status_message or "Camera cleanup is still pending")
            return True
        self.recording_failure_latched = False
        if self.emergency_stop_record:
            self.emergency_stop_record["recovery_required"] = False
        self.intake_mode = "MANUAL"
        self.enter_manual_capture_ready_state()
        self.set_status_message("Incomplete attempt retained. Confirm liquid path and authorize this restarted cycle before preview.", duration_sec=86400.0)
        return True

    def terminate_sequence(self):
        """Command-boundary adapter over the existing T-key sequence path."""

        if str(self.intake_mode or "").upper() != "AUTO":
            raise RuntimeError("pressure sequence mode is not active")
        if self.auto_state not in {
            STATE_MANUAL_BALANCE,
            STATE_MANUAL_CAPTURE_READY,
            STATE_AUTO_SEQUENCE_PREVIEW,
            STATE_PROMPT_NEXT,
        }:
            raise RuntimeError(
                "current pressure point is active; use guarded completion or stop"
            )
        self._handle_sequence_terminate_key(self.auto_state)
        if str(self.intake_mode or "").upper() == "AUTO":
            raise RuntimeError("pressure sequence termination was not accepted")
        # T-key terminate leaves intake MANUAL but keeps AUTO_SEQUENCE_PREVIEW.
        # The command boundary must re-enter capture-ready, matching the C-key
        # cancel path, or calibration/Capture stay blocked at state 12.
        self.enter_manual_capture_ready_state()
        return True

    def manual_capture_can_rearm(self) -> bool:
        """Expose the legacy manual PROMPT_NEXT -> ENTER standby transition."""
        return bool(
            self.auto_state == STATE_PROMPT_NEXT
            and str(self.intake_mode or "").upper() == "MANUAL"
            and not self.recording_failure_latched
            and not self.recording_expected_active
            and not self.early_finalize_context
            and not self.control_stop_context
            and not self.auto_advance_pending
            and not self.camera_is_stale
            and not self.camera_stall_latched
            and not self.pump_is_offline
            and all(
                not getattr(recorder, "is_recording", False)
                and getattr(recorder, "writer", None) is None
                for recorder in (self.recorder_ui, self.recorder_raw)
            )
        )

    def start_manual_capture_from_ui(self, raw_frame):
        """Command-boundary adapter over the existing ENTER manual path."""

        if raw_frame is None:
            raise RuntimeError("no live frame is available for manual capture")
        if self.manual_capture_can_rearm():
            self.enter_manual_capture_ready_state()
            self.set_status_message("Ready for the next manual point. Review pressure and click CAPTURE when ready.", duration_sec=6.0)
            return True
        if self.auto_state != STATE_MANUAL_CAPTURE_READY:
            raise RuntimeError("manual capture is not ready")
        if not self.start_manual_capture_session(raw_frame):
            raise RuntimeError("manual capture did not start")
        return True

    def cancel_operator_covers(self):
        """Revoke UI confirmations without changing pressure or acquisition."""
        self.close_early_finalize_cover()
        self.close_timed_fallback_cover()
        if self.pending_control_action == 'emergency_stop':
            self.pending_control_action = ''
            self.pending_control_until = 0.0
        return True

    def arm_emergency_stop(self):
        """Open the existing five-second emergency confirmation window."""

        if not self._state_allows_control_stop():
            raise RuntimeError("emergency stop is unavailable in the current state")
        now = time.time()
        if (
            self.pending_control_action == "emergency_stop"
            and now <= self.pending_control_until
        ):
            return True
        self._confirm_repeated_key(
            "emergency_stop",
            "X",
            'Confirm emergency stop again: set both pressures to zero and stop videos after 2 s.',
        )
        return True

    def request_emergency_stop(self, *, on_accepted=None):
        """Confirm an armed emergency stop through the existing X-key path."""

        if not (
            self.pending_control_action == "emergency_stop"
            and time.time() <= self.pending_control_until
        ):
            raise RuntimeError("emergency stop guard is not armed")
        if not self._handle_emergency_stop_key(on_accepted=on_accepted):
            raise RuntimeError("emergency stop was not accepted")
        return True

    def start_steady_gated_capture(
        self,
        raw_frame,
        *,
        recording_role="manual",
        apply_pressure=False,
        pressure_target=None,
        transition_from=None,
        point_metadata=None,
    ):
        if self.generation_state_selector is None and not self.supports_counted_capture():
            self.set_status_message(
                'The current cartridge does not support counted capture.'
            )
            print("\n[Builder] ⚠️ Current cartridge does not declare counting support; count-based capture is unavailable.")
            return False

        self.recording_failure_latched = False

        point_metadata = dict(point_metadata or {})
        try:
            point_metadata = self._bind_active_calibration_metadata(point_metadata)
        except (RuntimeError, ValueError) as exc:
            self.set_status_message(
                str(exc),
                duration_sec=7.0,
            )
            return False

        channel_target = None
        if self.scientific_mapping:
            channel_target = self._validate_channel_targets(pressure_target if pressure_target is not None else self.scientific_targets)
            point_metadata.update(pressure_targets_mbar=channel_target,
                pressure_before_mbar=dict(transition_from) if isinstance(transition_from, dict) else None,
                pressure_channel_configuration=self.scientific_channel_configuration,
                physical_pressure_channels=self.scientific_mapping, pressure_data_profile='channels-v1')
            target_oil, target_water = channel_target.get('oil', 0.0), channel_target.get('water', 0.0)
        else:
            target_oil, target_water = self._coerce_pressure_target(pressure_target)
        if apply_pressure:
            try:
                if channel_target is not None:
                    self._validate_channel_targets(channel_target)
                else:
                    self._validate_pressure_target("oil", target_oil)
                    self._validate_pressure_target("water", target_water)
            except PumpPressureSafetyError as exc:
                return self._handle_pressure_safety_error(exc)

        try:
            point_metadata = self._experience_point_metadata(point_metadata,
                channel_target or {"oil": target_oil, "water": target_water})
        except ValueError as exc:
            self.set_status_message(str(exc), duration_sec=8.0)
            return False
        self.production_experience_decision = dict(point_metadata.get("production_experience") or {})
        self._set_worker_analysis_enabled(not self._experience_suppressed())

        # Formal UI/RAW recordings carry the pressure-transition path in their
        # filenames so later manual review can identify the captured transition.
        transition_label = self._build_transition_filename_label(
            transition_from,
            channel_target if channel_target is not None else (target_oil, target_water),
        )
        self._arm_target(channel_target if channel_target is not None else (target_oil, target_water))
        self.reset_sequence_analysis_state()
        try:
            self.active_video_recording_policy = resolve_point_video_recording_policy(
                point_metadata,
                target_oil_mbar=target_oil,
                target_water_mbar=target_water,
            )
        except (TypeError, ValueError) as exc:
            self.set_status_message(f'Invalid recording policy: {exc}', duration_sec=8.0)
            return False
        point_metadata.setdefault(
            "steady_state_trigger_source", STEADY_TRIGGER_NOT_TRIGGERED
        )
        point_metadata.setdefault("steady_state_outcome", "pending_completion")
        point_metadata.setdefault("scientific_steady_state_claim", False)
        try:
            self._configure_condition_completion(point_metadata)
        except (TypeError, ValueError) as exc:
            self.set_status_message(f'Invalid point completion policy: {exc}', duration_sec=8.0)
            return False
        selected_streams = selection_for_policy(self.active_video_recording_policy)
        if self.active_video_recording_policy == NONE:
            if any(getattr(recorder, 'is_recording', False) or getattr(recorder, 'writer', None) is not None
                   for recorder in (self.recorder_ui, self.recorder_raw)) or self.pending_recording_stop_result:
                self.set_status_message('Finish the previous recording before starting a point without video.', duration_sec=8.0)
                return False
            point_metadata['recording_result'] = {
                stream: {'requested': False, 'file': None,
                         'status': {'requested': False, 'state': 'not_requested'}}
                for stream in ('ui', 'raw')}
        point_metadata = {**dict(point_metadata or {}),
                          "recording_streams": selected_streams.to_dict(),
                          "video_recording_policy": self.active_video_recording_policy,
                          "recording_requests": {key: "requested" if value else "not_requested"
                                                 for key, value in selected_streams.to_dict().items()}}
        self._start_writer_sequence_with_active_calibration(
            target_oil,
            target_water,
            transition_from=transition_from,
            point_metadata=point_metadata,
        )
        if self.generation_state_selector is not None:
            self._begin_generation_state_point()
        self.current_seq_start_time = time.time()
        self.current_seq_start_monotonic = time.monotonic()
        ts = time.strftime("%H%M%S")
        role = str(recording_role or "manual").lower()
        try:
            ui_filename = (
                f"{self.writer.current_seq_id}_{transition_label}_{role}_UI_{ts}.mp4"
            )
            if self.active_video_recording_policy == NONE:
                pass  # The data writer is active; neither video recorder is requested.
            elif self._ui_only_recording_active():
                if not callable(self.start_ui_only_recording):
                    raise RuntimeError("UI-only recorder callback is unavailable")
                self.start_ui_only_recording(
                    ui_filename,
                    raw_frame,
                    role,
                    self.active_video_recording_policy,
                )
            elif self.active_video_recording_policy == RAW_ONLY:
                if not callable(self.start_raw_only_recording):
                    raise RuntimeError("RAW-only recorder callback is unavailable")
                self.start_raw_only_recording(
                    f"{self.writer.current_seq_id}_{transition_label}_{role}_RAW_live_{ts}.mp4",
                    raw_frame, role, self.active_video_recording_policy,
                )
            else:
                self.start_dual_recording(
                    ui_filename,
                    f"{self.writer.current_seq_id}_{transition_label}_{role}_RAW_live_{ts}.mp4",
                    raw_frame,
                    role,
                )
            self.recording_expected_active = bool(selected_streams.ui or selected_streams.raw)
        except Exception as exc:
            self.recording_expected_active = False
            if str(self.intake_mode or "").upper() == "AUTO":
                self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
            policy_label = self.active_video_recording_policy
            message = f'{policy_label} failed to start; this point has not started: {type(exc).__name__}: {exc}'
            try:
                recording = self.stop_active_recording()
                updater = getattr(self.writer, 'update_current_point_metadata', None)
                if callable(updater):
                    updater({'interruption_reason': message,
                             'recording_result': {name: {'requested': requested, 'file': None,
                                 'status': recording[name + '_status']}
                                 for name, requested in selected_streams.to_dict().items()}})
                self.writer.abort_sequence()
            except Exception as cleanup_exc:
                message += f'; cleanup pending, point evidence retained: {type(cleanup_exc).__name__}: {cleanup_exc}'
            self.set_status_message(message, duration_sec=8.0)
            print(f"\n[Builder] ❌ {message}")
            return False

        self._begin_visual_admission_quarantine()

        if apply_pressure:
            if not self._apply_target(channel_target if channel_target is not None else (target_oil, target_water)):
                if self.auto_state != STATE_PUMP_ERROR:
                    self.stop_active_recording(link_raw_video=False)
                    self.writer.abort_sequence()
                return False
        self.auto_state = STATE_WAIT_HARDWARE
        return True

    def _bind_active_calibration_metadata(self, point_metadata):
        """Bind the authoritative active snapshot, never caller-supplied identity."""

        metadata = dict(point_metadata or {})
        workspace = self.calibration_workspace
        if workspace is None:
            raise RuntimeError(
                'Calibration authority unavailable; this point cannot verify its calibration identity.'
            )
        active_id = str(getattr(workspace, "active_snapshot_id", "") or "")
        if not active_id:
            raise RuntimeError(
                'No committed calibration snapshot; point recording cannot start.'
            )
        if (not bool(getattr(self.calibrator, 'is_calibrated', False))
                and metadata.get('condition_completion_policy', COMPLETION_STEADY_STATE) == COMPLETION_STEADY_STATE):
            from runtime_module.calibration_condition_units import require_pixel_condition_support
            require_pixel_condition_support(self.detector)
        self.writer.measurement_unit = 'um' if self.calibrator.is_calibrated else 'px'
        metadata['measurement_unit'] = self.writer.measurement_unit
        metadata['physical_scale_available'] = bool(self.calibrator.is_calibrated)
        metadata['calibration_id'] = active_id
        metadata["calibration_snapshot_id"] = active_id
        return metadata

    def _start_writer_sequence_with_active_calibration(
        self,
        target_oil,
        target_water,
        *,
        transition_from=None,
        point_metadata=None,
    ):
        """Create a point only after binding the active calibration authority."""

        metadata = self._bind_active_calibration_metadata(point_metadata)
        plugin = getattr(self.vision_worker, 'plugin', None)
        if plugin is not None:
            from data_module.algorithm_provenance import algorithm_snapshot
            metadata['actual_algorithm'] = algorithm_snapshot(plugin)
            metadata['algorithm_cartridge_id'] = metadata['actual_algorithm']['algorithm_cartridge_id']
            metadata['algorithm_version'] = metadata['actual_algorithm']['algorithm_version']
        if self.scientific_mapping:
            metadata.setdefault('pressure_targets_mbar', dict(self.scientific_targets))
            metadata.setdefault('pressure_before_mbar', dict(transition_from) if isinstance(transition_from, dict) else None)
            metadata.update(pressure_channel_configuration=self.scientific_channel_configuration,
                            physical_pressure_channels=self.scientific_mapping, pressure_data_profile='channels-v1')
            transition_from = None
        # Select a legacy signature before executing a side-effecting call.
        # A TypeError inside the writer may follow reservation or persistence;
        # it must propagate, never trigger a second point-start attempt.
        from inspect import signature
        start = self.writer.start_new_sequence
        declared = signature(start)
        try:
            declared.bind(target_oil, target_water,
                          transition_from=transition_from, point_metadata=metadata)
        except TypeError:
            if self.scientific_mapping:
                raise
            declared.bind(target_oil, target_water)
            start(target_oil, target_water)
            update_metadata = getattr(
                self.writer, "update_current_point_metadata", None
            )
            if callable(update_metadata):
                update_metadata(metadata)
        else:
            start(target_oil, target_water,
                  transition_from=transition_from, point_metadata=metadata)
        return metadata

    def _coerce_pressure_target(self, pressure_target):
        if pressure_target is None:
            return float(self.manual_p_oil), float(self.manual_p_water)
        oil_mbar, water_mbar = pressure_target
        return float(oil_mbar), float(water_mbar)

    def _build_transition_filename_label(self, from_pair, to_pair):
        if from_pair is None:
            self.unknown_transition_counter += 1
            from_text = f"UNKNOWN{self.unknown_transition_counter:03d}"
        else:
            from_text = self._format_pressure_pair_for_filename(from_pair)
        to_text = self._format_pressure_pair_for_filename(to_pair)
        return f"FROM_{from_text}_TO_{to_text}"

    def _format_pressure_pair_for_filename(self, pair):
        if isinstance(pair, dict):
            return '_'.join(f'{name}_{self._format_pressure_value_for_filename(value)}' for name, value in sorted(pair.items()))
        oil_mbar, water_mbar = pair
        return (
            f"O{self._format_pressure_value_for_filename(oil_mbar)}_"
            f"W{self._format_pressure_value_for_filename(water_mbar)}"
        )

    def _format_pressure_value_for_filename(self, value):
        rounded = int(round(float(value)))
        if rounded < 0:
            return f"N{abs(rounded):03d}"
        return f"{rounded:03d}"

    def recover_expired_pulses(self, current_time):
        """After a pressure pulse, restore the targets previously set by the user."""
        if self.pulse_oil_end_time > 0 and current_time >= self.pulse_oil_end_time:
            print(f"\n[Builder] 🛑 Oil pulse ended; restoring target pressure {self.pre_pulse_oil_target} mbar...")
            if self._apply_single_pressure("oil", self.pre_pulse_oil_target):
                self._set_transition_target(self.manual_p_oil, self.manual_p_water)
                self.vision_worker.reset()
            self.pulse_oil_end_time = 0.0

        if self.pulse_water_end_time > 0 and current_time >= self.pulse_water_end_time:
            print(f"\n[Builder] 🛑 Water pulse ended; restoring target pressure {self.pre_pulse_water_target} mbar...")
            if self._apply_single_pressure("water", self.pre_pulse_water_target):
                self._set_transition_target(self.manual_p_oil, self.manual_p_water)
                self.vision_worker.reset()
            self.pulse_water_end_time = 0.0

    def restore_after_pump_reconnect(self, raw_frame):
        if getattr(self, '_pump_fault_requires_reprepare', False):
            self.manual_p_oil = self.manual_p_water = 0.0
            self.scientific_targets = {k: 0.0 for k in self.scientific_mapping}
            self.auto_advance_pending = {}
            self.intake_mode = 'AUTO_RECOVERY'
            self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
            self.set_status_message('Pump communication restored at zero targets; end and prepare again before capture.', duration_sec=3600.0)
            return
        if self.scientific_mapping:
            self.scientific_targets = {k: 0.0 for k in self.scientific_mapping}
            self.auto_advance_pending = {}
            self.intake_mode = 'AUTO_RECOVERY'
            self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
            self.set_status_message('Reconnected at zero; reconfirm devices, mapping and liquid path before a new run.', duration_sec=3600.0)
            return
        if self.emergency_stop_reason_pending or self.emergency_stop_record.get("recovery_required"):
            # Reconnect policy has requested zero instead of the pre-stop targets.
            self.manual_p_oil = self.manual_p_water = 0.0
            self.emergency_stop_record["zero_on_reconnect"] = True
            self.emergency_stop_record["zero_command_accepted"] = True
            self.emergency_stop_record["recovery_required"] = True
            self.intake_mode = "AUTO_RECOVERY"
            self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
            self.set_status_message("Pump reconnected at zero target. Save the stop reason and restore preparation explicitly; capture will not restart.", duration_sec=3600.0)
            return
        if self.early_finalize_context:
            # A keep-data intervention must never fall through the generic AUTO
            # reconnect path, which would discard its transaction context.
            self.intake_mode = "AUTO_RECOVERY"
            self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
            self.set_status_message(
                'Pump reconnected. Reconcile retained-point data and plan state before continuing; automatic continuation is blocked.',
                duration_sec=3600.0,
            )
            return
        if str(self.intake_mode or "").upper() == "AUTO":
            # In pressure-sequence mode, reconnecting after a disconnection may only restore manual control.
            # Do not restart recording through the previous automatic workflow, as that would bypass operator confirmation.
            print("[Builder] 🔒 Pressure sequence remains paused after pump reconnect; confirm before continuing.")
            self.reset_sequence_analysis_state()
            self.auto_state = STATE_MANUAL_BALANCE
            self.set_status_message(
                'Pump reconnected. Pressure sequence remains paused; confirm before continuing.',
                duration_sec=5.0,
            )
            return

        if self.state_before_error in [
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
            STATE_RECORDING_STEADY,
        ]:
            print("[Builder] 🗑️ Acquisition interrupted: aborting the current point and returning to the pressure-ready wait.")
            self.auto_state = STATE_WAIT_HARDWARE
            self._set_transition_target(self.manual_p_oil, self.manual_p_water)
            self.writer.abort_sequence()
            self.vision_worker.reset()
            self.recent_diameters.clear()
            self.recent_tags.clear()
            self.recent_timestamps.clear()
            self.total_droplets = 0
            try:
                self._start_writer_sequence_with_active_calibration(
                    self.manual_p_oil,
                    self.manual_p_water,
                )
            except RuntimeError as exc:
                self.auto_state = STATE_MANUAL_BALANCE
                self.set_status_message(str(exc), duration_sec=8.0)
                return
            self._begin_generation_state_point()
            self.current_seq_start_time = time.time()
            self.current_seq_start_monotonic = time.monotonic()

            ts = time.strftime("%H%M%S")
            self.start_dual_recording(
                f"{self.writer.current_seq_id}_auto_UI_{ts}.mp4",
                f"{self.writer.current_seq_id}_auto_RAW_live_{ts}.mp4",
                raw_frame,
                "auto",
            )
            self._begin_visual_admission_quarantine()
            return

        if self.state_before_error == STATE_MANUAL_RECORDING:
            print("[Builder] 🗑️ Connection lost during manual recording: aborting the current point and returning to manual capture standby.")
            self.writer.abort_sequence()
            self.reset_sequence_analysis_state()
            self.auto_state = STATE_MANUAL_CAPTURE_READY
            return

        self.auto_state = (
            self.state_before_error
            if self.state_before_error is not None
            else STATE_MANUAL_BALANCE
        )

    def consume_droplet_events(self, new_droplet_events):
        """Consume the current batch of new-droplet events and advance recording logic according to the current state."""
        if getattr(self, '_fixed_recording_drain', None):
            return
        if self._experience_suppressed():
            return
        if self.non_point_control_active:
            # Conditioning video is evidence, not a reserved scientific point.
            return
        if not self.visual_admission_gate.allows_measurement():
            return
        if not new_droplet_events:
            return

        selector_view = self.get_generation_state_view_model()
        if (
            not self.generation_state_label_only
            and selector_view.get("phase") not in {"unavailable", "idle"}
            and not bool(selector_view.get("data_accepted"))
        ):
            return

        if self.auto_state not in [
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
            STATE_RECORDING_STEADY,
            STATE_MANUAL_RECORDING,
        ]:
            return

        for event in new_droplet_events:
            from data_module.measurement_units import event_value, pixel_event
            if not bool(getattr(event.droplet, "measurement_valid", False)) and not pixel_event(event.droplet):
                continue
            if getattr(event.droplet, "channel_valid", None) is not True:
                continue

            dia = event_value(event.droplet)
            tag = event.droplet.tag
            if dia is None:
                continue
            try:
                event_time = float(event.timestamp)
            except (TypeError, ValueError):
                event_time = time.monotonic()

            if self.generation_state_selector is not None:
                video_time = (
                    max(0.0, event_time - self.current_seq_start_monotonic)
                    if self.current_seq_start_monotonic > 0.0
                    else None
                )
                self.generation_state_selector.mark_first_accepted_event(
                    getattr(event, "frame_id", None), video_time
                )

            self.total_droplets += 1
            self.recent_diameters.append(dia)
            self.recent_tags.append(tag)
            self.recent_timestamps.append(event_time)
            del self.recent_diameters[:-200]
            del self.recent_tags[:-200]
            del self.recent_timestamps[:-200]

            if self.auto_state == STATE_MANUAL_RECORDING:
                self._log_droplet_to_writer(event_time, dia, tag, event=event)
                self.recorded_drops_count += 1
                if self.recorded_drops_count >= self.record_target_count:
                    real_mean = self._commit_recorded_sequence_fail_closed()
                    if real_mean is None:
                        break
                    self._mark_sequence_step_done_after_capture()
                    if self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
                        break
                    print(
                        f"\n[Builder] 🎉 Manual capture complete; summarizing the last {self.record_target_count} valid droplets. "
                        f"(mean: {real_mean:.1f}um)"
                    )
                    if self.auto_state != STATE_STARTUP_BASIS_HOLD:
                        self.auto_state = STATE_PROMPT_NEXT
                    break
                continue

            self._log_droplet_to_writer(event_time, dia, tag, event=event)

            if self.auto_state in [STATE_WAIT_HARDWARE, STATE_WAIT_MICRO_STEADY]:
                is_steady = False
                if self.active_completion_policy == COMPLETION_STEADY_STATE:
                    is_steady = self.detector.update(dia, event_time)

                if self.auto_state == STATE_WAIT_MICRO_STEADY:
                    if (
                        self.active_completion_policy == COMPLETION_STEADY_STATE
                        and self.advance_steady_state_timeout(event_time)
                    ):
                        break

                    if is_steady:
                        print(f"\n[Builder] 🎯 Condition gate passed; collecting {self.record_target_count} droplets...")
                        self._set_steady_state_provenance(
                            STEADY_TRIGGER_AUTOMATIC,
                            "final150_pending",
                        )
                        self.auto_state = STATE_RECORDING_STEADY
                        self.recorded_drops_count = 0
                        if (
                            self.generation_state_selector is not None
                            and not self.generation_state_label_only
                        ):
                            self.generation_state_selector.lock_for_final_count()

            elif self.auto_state == STATE_RECORDING_STEADY:
                self.recorded_drops_count += 1
                if self.recorded_drops_count >= self.record_target_count:
                    real_mean = self._commit_recorded_sequence_fail_closed()
                    if real_mean is None:
                        break
                    completed_step = self._mark_sequence_step_done_after_capture()
                    if self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
                        break
                    basis_hold_ready = self._return_to_runtime_basis_if_needed(completed_step)
                    if completed_step is not None and str(getattr(completed_step, "mode", "")) == "startup" and not basis_hold_ready:
                        break
                    is_closed_step = self._is_closed_hysteresis_step(completed_step)
                    if is_closed_step and not basis_hold_ready:
                        self.auto_advance_pending = {
                            "transition_from": self._step_channel_targets(completed_step),
                            "reason": "closed_hysteresis_internal_step_completed",
                        }
                    elif not basis_hold_ready:
                        self._stage_general_auto_advance(completed_step)
                    print(
                        f"\n[Builder] 🎉 Point saved; retaining the full droplet record and summarizing the last "
                        f"{self.record_target_count} droplets. (mean: {real_mean:.1f}um)"
                    )
                    if self.auto_state not in {
                        STATE_STARTUP_BASIS_HOLD,
                        STATE_AUTO_RECOVERY_REQUIRED,
                        STATE_PUMP_ERROR,
                    }:
                        self.auto_state = STATE_PROMPT_NEXT
                    break

    def advance_steady_state_timeout(self, current_time=None):
        """Advance the wait timeout even when vision emits no droplet event."""
        if self.active_completion_policy != COMPLETION_STEADY_STATE:
            return False
        if not self.visual_admission_gate.allows_measurement():
            return False
        if self.auto_state != STATE_WAIT_MICRO_STEADY:
            return False
        if (
            self.generation_state_selector is not None
            and not self.generation_state_label_only
        ):
            # Steady-state time belongs only to a measurable active recipe.
            # Selection, switching, failure, and timed no-recipe observation
            # have separate clocks and must not inherit the detector timeout.
            if self.generation_state_selector.phase is not SelectorPhase.ACTIVE:
                return False

        tick = getattr(self.detector, "tick", None)
        if callable(tick):
            tick(current_time)
        if not bool(getattr(self.detector, "is_timeout", False)):
            return False

        print(f"\n[⚠️ Warning] Condition gate timeout ({self.detector.timeout_sec}s).")
        print(">> Action: current uncommitted point aborted; calibration retained. Returning to the next-action prompt.")
        print("\a\a\a")
        self._set_steady_state_provenance(
            outcome="steady_wait_timeout",
            interruption_reason="steady_state_timeout",
        )
        self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
        try:
            recording = self.stop_active_recording()
            self._persist_sequence_attempt_outcome("steady_state_timeout", evidence=recording)
            self.writer.abort_sequence()
        except Exception as exc:
            self.set_status_message(f"steady_state_timeout: cleanup pending; evidence retained: {exc}", duration_sec=86400.0)
            return False
        self.auto_state = STATE_PROMPT_NEXT
        self.set_status_message(
            'Steady-state wait timed out. This does not classify the scene as no droplets; choose the next action.',
            duration_sec=8.0,
        )
        return True

    def _update_pressure_transition_readiness(self):
        if self.scientific_mapping:
            return self.transition_manager.update_channels(self.scientific_actual, sample_token=self.pressure_ready_sample_id)
        if bool(getattr(self.transition_manager, "uses_sample_token", False)):
            return self.transition_manager.update(
                self.real_p_oil,
                self.real_p_water,
                sample_token=self.pressure_ready_sample_id,
            )
        return self.transition_manager.update(self.real_p_oil, self.real_p_water)

    def advance_wait_hardware(self):
        if self.auto_state not in {STATE_WAIT_HARDWARE, STATE_STARTUP_BASIS_HOLD}:
            return

        is_hw_ready = self._update_pressure_transition_readiness()
        if self.control_sequence_context:
            self._advance_evidence_only_control_step(is_hw_ready)
            return
        if self.auto_state == STATE_STARTUP_BASIS_HOLD:
            if is_hw_ready and not self.basis_pressure_ready:
                self.basis_pressure_ready = True
                self.set_status_message(
                    'Run-basis pressure converged; confirm to continue.',
                    duration_sec=3600.0,
                )
            elif self.transition_manager.is_timeout:
                self._enter_basis_hold_recovery(
                    "basis_pressure_convergence",
                    TimeoutError("runtime basis did not pass the global pressure-ready gate"),
                )
            return

        if is_hw_ready:
            selector = self.generation_state_selector
            if selector is not None:
                selector.set_pressure_ready(True)
                if not self.visual_admission_gate.allows_measurement():
                    self.set_status_message(
                        'Pressure converged; waiting for the visual admission delay.', duration_sec=3.0
                    )
                    return
                phase = selector.phase
                if self._experience_suppressed() or self.generation_state_label_only or phase in {
                    SelectorPhase.ACTIVE,
                    SelectorPhase.LOCKED,
                }:
                    print(
                        "\n[Builder] 🛬 Pressure ready; "
                        "evaluating the configured completion condition..."
                    )
                    self.detector.reset()
                    self.auto_state = STATE_WAIT_MICRO_STEADY
                    self._start_condition_timer_after_admission()
                elif phase is SelectorPhase.TIMED_OBSERVATION:
                    self.set_status_message(
                        f'Pressure converged; observation without a recipe for {_timed_observation_label(selector)} has started.'
                    )
                else:
                    self.set_status_message('Pressure converged; confirm the current generation state.')
            else:
                if not self.visual_admission_gate.allows_measurement():
                    self.set_status_message(
                        'Pressure converged; waiting for the visual admission delay.', duration_sec=3.0
                    )
                    return
                print(
                    "\n[Builder] 🛬 Pressure ready; "
                    "evaluating the configured completion condition..."
                )
                self.detector.reset()
                self.auto_state = STATE_WAIT_MICRO_STEADY
                self._start_condition_timer_after_admission()
        elif self.transition_manager.is_timeout:
            print("\n[⚠️ Warning] Pressure-ready timeout; stopping acquisition and returning to standby.")
            print("\a\a\a")
            self._set_steady_state_provenance(
                outcome="pressure_readiness_timeout",
                interruption_reason="pressure_readiness_timeout",
            )
            if self.continuous_condition_window:
                self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
                try:
                    recording = self.stop_active_recording()
                    self.mark_sequence_interrupted("pressure_readiness_timeout")
                    self.writer.quarantine_current_sequence("pressure_readiness_timeout", evidence=recording)
                except Exception as exc:
                    self.set_status_message(f"Pressure readiness timed out; cleanup pending: {exc}", duration_sec=86400.0)
                    return
                self.set_status_message("Pressure readiness timed out; incomplete evidence retained. Restart from the declared cycle anchor and reauthorize.", duration_sec=86400.0)
                return
            self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
            try:
                recording = self.stop_active_recording()
                self._persist_sequence_attempt_outcome("pressure_readiness_timeout", evidence=recording)
                self.writer.abort_sequence()
            except Exception as exc:
                self.set_status_message(f"pressure_readiness_timeout: cleanup pending; evidence retained: {exc}", duration_sec=86400.0)
                return False
            self.auto_state = STATE_PROMPT_NEXT

    def update_preparation_targets(self, targets: dict[str, float]) -> None:
        """Apply preparation setpoints on the owning runtime thread, after pump success."""
        self.scientific_targets.update({
            name: value for name, value in targets.items() if name in self.scientific_mapping
        })
        if "oil" in targets:
            self.manual_p_oil = targets["oil"]
        if "water" in targets:
            self.manual_p_water = targets["water"]

    def invalidate_liquid_path_confirmation(self) -> None:
        self._call_required_auto_module("invalidate_manual_priming")

    def prepare_channel_shutdown(self) -> None:
        """Freeze advancement before the lifecycle owner requests pressure zero."""
        self.auto_advance_pending.clear()
        self.control_sequence_context.clear()
        self.control_stop_context.clear()
        self.condition_timer.stop()
        self.pressure_condition_clock.invalidate('Control stopped; readiness requires new samples')
        self.auto_state = STATE_AUTO_RECOVERY_REQUIRED

    def acknowledge_reservoir_check(self) -> None:
        self.last_refill_time = time.time()

    def _sequence_action_blocked(self):
        if self.emergency_stop_reason_pending or self.control_stop_context:
            self.set_status_message("Finish stop evidence and reason recording before continuing.")
            return True
        return self.auto_state == STATE_CAMERA_ERROR

    def request_sequence_preview(self):
        """Shared production and legacy entry; retains standby and recovery guards."""
        if self._sequence_action_blocked():
            return True
        return self._handle_auto_mode_key(self.auto_state)

    def cancel_sequence_preview(self):
        if self._sequence_action_blocked():
            return True
        if self.auto_state != STATE_AUTO_SEQUENCE_PREVIEW:
            return False
        self._call_auto_module("exit", default=None)
        self.intake_mode = "MANUAL"
        self.enter_manual_capture_ready_state()
        self.set_status_message(
            "Pressure sequence execution cancelled; manual recording remains ready.",
            duration_sec=4.0,
        )
        return True

    def handle_key_event(self, key, state_for_key, raw_frame):
        if self.emergency_stop_reason_pending:
            if key in (ord("x"), ord("X")):
                self._show_legacy_emergency_stop_reason()
            self.set_status_message("Pressure stop requested; save the emergency-stop reason before continuing.", duration_sec=8.0)
            return True
        if self.control_stop_context:
            self.set_status_message('Collecting the 2 s evidence tail after stop; please wait.', duration_sec=2.0)
            return True
        if state_for_key == STATE_CAMERA_ERROR:
            if key == 13:
                return self.acknowledge_camera_recovery()
            return True

        if key in [ord("z"), ord("Z")]:
            return self._handle_no_drop_key()

        if key in [ord("a"), ord("A")]:
            return self.request_sequence_preview()

        if key in [ord("y"), ord("Y")]:
            try:
                result = self._call_required_auto_module(
                    "confirm_manual_priming",
                    "",
                    "main_keyboard_y",
                )
            except Exception as exc:
                self.set_status_message(f'Liquid-path confirmation failed: {exc}', duration_sec=5.0)
                return True
            if bool(dict(result or {}).get("confirmed")):
                self.set_status_message(
                    'Audit recorded: operator confirmed liquid-path establishment.',
                    duration_sec=8.0,
                )
            return True

        if key in [ord("x"), ord("X")]:
            if self._handle_emergency_stop_key():
                return True

        if key in [ord("g"), ord("G")]:
            if self._handle_manual_bad_point_discard_key():
                return True

        if key in [ord("t"), ord("T")] and self._handle_sequence_terminate_key(
            state_for_key
        ):
            return True

        if key == 13 and self._handle_sequence_confirm_step_key(state_for_key, raw_frame):
            return True

        if state_for_key == STATE_STARTUP_BASIS_HOLD and key == 13:
            return self._confirm_startup_basis_hold(raw_frame)

        if state_for_key == STATE_MANUAL_CAPTURE_READY and key == 13:
            if self.start_manual_capture_session(raw_frame):
                print("\n[Builder] 🎬 Manual mode started: recording the pressure transition and condition-gate wait, then saving the last 150 droplets.")
            return True

        if state_for_key == STATE_MANUAL_CAPTURE_READY and key in [ord("f"), ord("F")]:
            self.set_status_message('Press ENTER to start manual steady-gated capture. F forces recording only while waiting for steady state.')
            return True

        if state_for_key == STATE_WAIT_MICRO_STEADY and key in [ord("f"), ord("F")]:
            if self.active_completion_policy == COMPLETION_OPERATOR:
                return self._complete_operator_condition()
            if self.active_completion_policy != COMPLETION_STEADY_STATE:
                self.set_status_message(
                    'This point uses a fixed-duration policy. F cannot mark it steady or complete it early.',
                    duration_sec=6.0,
                )
                return True
            selector_view = self.get_generation_state_view_model()
            if (
                not self.generation_state_label_only
                and selector_view.get("phase") not in {"unavailable", "active"}
            ):
                self.set_status_message('F cannot bypass state confirmation, recipe switching or observation without a recipe.')
                return True
            if not self.supports_counted_capture():
                self.set_status_message(
                    'The current cartridge does not support AUTO counted capture.'
                )
                print("\n[Builder] ⚠️ Current cartridge does not declare counting support; AUTO count-based recording is unavailable.")
                return True
            print("\n[Builder] ⚡ Operator override: bypassing the condition gate and starting the 150-droplet capture.")
            self._set_steady_state_provenance(
                STEADY_TRIGGER_OPERATOR_FORCED,
                "final150_pending",
            )
            self.auto_state = STATE_RECORDING_STEADY
            self.recorded_drops_count = 0
            if (
                self.generation_state_selector is not None
                and not self.generation_state_label_only
            ):
                self.generation_state_selector.lock_for_final_count()
            return True

        if state_for_key in {
            STATE_MANUAL_BALANCE,
            STATE_MANUAL_CAPTURE_READY,
        } and self._handle_manual_balance_key(key):
            return True

        if key in [ord("r"), ord("R")]:
            self._handle_record_key(raw_frame)
            return True

        if state_for_key == STATE_CONFIRM_BALANCE:
            if key == 13:
                self.auto_state = STATE_PRE_CALIBRATION
                return True
            if key in [ord("c"), ord("C")]:
                self.auto_state = STATE_MANUAL_BALANCE
                return True

        elif state_for_key == STATE_PRE_CALIBRATION:
            if key == 13:
                if bool(getattr(self.calibrator, "geometry_ready", getattr(self.calibrator, "is_calibrated", False))):
                    self.enter_manual_capture_ready_state()
                    self.set_status_message(
                        'Channel calibration retained; manual pressure adjustment and capture are ready.',
                        duration_sec=5.0,
                    )
                else:
                    self.set_status_message(
                        'No reusable calibration; start calibration first.',
                        duration_sec=4.0,
                    )
                return True
            if key == ord(" "):
                if self.calibration_workspace is not None:
                    return self.request_calibration_workspace()
                self.auto_state = STATE_CALIBRATING
                self.calibration_frames.clear()
                self.calibrator.reset()
                return True
            if key in [ord("c"), ord("C")]:
                self.auto_state = STATE_CONFIRM_BALANCE
                return True

        elif state_for_key == STATE_CONFIRM_CALIBRATION:
            if key == 13:
                if not self.commit_calibration_workspace():
                    return True
                print("\n[Builder] Calibration confirmed; entering manual condition-gated recording.")
                if self.start_manual_capture_session(raw_frame):
                    print("\n[Builder] 🎬 Manual mode started: waiting for pressure readiness and the condition gate.")
                return True
            if key == ord(" "):
                if not self.commit_calibration_workspace():
                    return True
                print("\n[Builder] Calibration confirmed and retained; entering manual capture standby.")
                self.enter_manual_capture_ready_state()
                return True
            if key in [ord("c"), ord("C")]:
                self.cancel_calibration_workspace("operator_redo")
                self.auto_state = STATE_PRE_CALIBRATION
                return True

        elif state_for_key == STATE_MANUAL_CAPTURE_READY:
            if key in [ord("c"), ord("C")]:
                self.cancel_calibration_workspace("operator_requested_recalibration")
                self.auto_state = STATE_PRE_CALIBRATION
                return True
            if key in [ord("m"), ord("M")]:
                self.auto_state = STATE_MANUAL_BALANCE
                return True

        elif state_for_key == STATE_AUTO_SEQUENCE_PREVIEW:
            if key == 13:
                return self._begin_auto_sequence_step(raw_frame)
            if key in [ord("c"), ord("C"), 27]:
                return self.cancel_sequence_preview()

        elif state_for_key == STATE_PROMPT_NEXT:
            if key in [ord("m"), ord("M")]:
                if str(self.intake_mode or "").upper() != "AUTO":
                    self.auto_state = STATE_MANUAL_BALANCE
                    return True
                sequence_status = self.get_pressure_sequence_status()
                if (
                    sequence_status.get("current_step") is not None
                    or int(sequence_status.get("queued_steps", 0) or 0) > 0
                ):
                    self.set_status_message(
                        'Unfinished sequence points remain; continue the sequence or use explicit termination.',
                        duration_sec=6.0,
                    )
                    return True
                try:
                    self._call_required_auto_module(
                        "complete",
                        "operator_returned_to_manual_after_sequence_completion",
                    )
                except Exception as exc:
                    self._enter_auto_recovery("complete_sequence_for_manual_return", exc)
                    return True
                self.pump_is_offline = False
                self.pump_error_count = 0
                self.intake_mode = "MANUAL"
                self.enter_manual_capture_ready_state()
                self.set_status_message(
                    'Exited pressure sequence mode; calibration retained. Adjust pressure manually and start capture when ready.',
                    duration_sec=6.0,
                )
                return True

            if key == 13:
                if str(self.intake_mode or "").upper() == "AUTO" and self.is_automation_available():
                    return self._begin_auto_sequence_step(raw_frame)
                print(
                    f"\n[Builder] Current point (O:{self.manual_p_oil}, W:{self.manual_p_water}) "
                    "is ready for manual capture again."
                )
                self.enter_manual_capture_ready_state()
                return True

            if key in [ord("t"), ord("T")]:
                self.pump_is_offline = False
                self.pump_error_count = 0
                next_targets = self.request_next_targets()
                if next_targets is None:
                    return True

                next_oil, next_water = next_targets
                previous_targets = (self.manual_p_oil, self.manual_p_water)
                if not self.start_steady_gated_capture(
                    raw_frame,
                    recording_role="terminal",
                    apply_pressure=True,
                    pressure_target=(next_oil, next_water),
                    transition_from=previous_targets,
                ):
                    return True
                appended_step = self._append_custom_pressure_step_to_sequence(
                    self.manual_p_oil,
                    self.manual_p_water,
                    note="operator_entered_prompt_next_T",
                )
                print(
                    f"\n[Builder] ✅ New targets (O:{self.manual_p_oil}, W:{self.manual_p_water}); "
                    "terminal continuous recording started; waiting for the condition gate."
                )
                if appended_step is not None:
                    print(
                        f"[Builder] 🧾 Added to pressure sequence plan: {appended_step.step_id}"
                    )
                return True

        return False

    def _handle_no_drop_key(self, remark="REGIME:NO_DROP_OR_UNSTABLE", allowed_states=None):
        valid_states = allowed_states or [
            STATE_MANUAL_BALANCE,
            STATE_MANUAL_CAPTURE_READY,
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
        ]
        if self.auto_state not in valid_states:
            return False

        print(
            f"\n[Builder] 🚫 Marking point (O:{self.manual_p_oil}, W:{self.manual_p_water}) "
            "as no droplet generation / continuous flow..."
        )
        if self.auto_state in [STATE_MANUAL_BALANCE, STATE_MANUAL_CAPTURE_READY]:
            try:
                self._start_writer_sequence_with_active_calibration(
                    self.manual_p_oil,
                    self.manual_p_water,
                )
            except RuntimeError as exc:
                self.set_status_message(str(exc), duration_sec=8.0)
                return False
            self.current_seq_start_time = time.time()
            self.current_seq_start_monotonic = time.monotonic()

        if self.auto_state not in [STATE_MANUAL_BALANCE, STATE_MANUAL_CAPTURE_READY]:
            self.stop_active_recording()

        current_scale = self.calibrator.um_per_pixel if self.calibrator.is_calibrated else None
        try:
            self.writer.commit_no_drop_sequence(remark=remark, um_per_pixel=current_scale)
        except TypeError:
            self.writer.commit_no_drop_sequence(um_per_pixel=current_scale)

        if self.auto_state != STATE_MANUAL_BALANCE:
            self.auto_state = STATE_PROMPT_NEXT
        return True

    def _handle_emergency_stop_key(self, *, on_accepted=None):
        if not self._state_allows_control_stop():
            return False
        if not self._confirm_repeated_key(
            "emergency_stop",
            "X",
            'Press X again to confirm emergency stop: set both pressures to zero; stop videos after 2 s.',
        ):
            return True

        if on_accepted is not None:
            on_accepted()
        # Stopping pressure must not depend on the audit disk being writable.
        self.auto_advance_pending = {}
        self.condition_timer.stop()
        self.control_sequence_context.clear()
        self.pulse_oil_end_time = 0.0
        self.pulse_water_end_time = 0.0
        zero_accepted = self._apply_control_stop_target(self._zero_target())
        self._begin_emergency_stop_record(zero_accepted)
        audit_error = None
        if str(self.intake_mode or "").upper() == "AUTO":
            try:
                self._call_required_auto_module(
                    "mark_emergency_stop",
                    "operator_emergency_stop_by_X",
                )
            except Exception as exc:
                audit_error = exc
                self.emergency_stop_record["recovery_required"] = True
                self.emergency_stop_record["sequence_audit_error"] = f"{type(exc).__name__}: {exc}"
        if not zero_accepted:
            self._show_legacy_emergency_stop_reason()
            return True
        self._stage_control_stop(
            action_code="emergency_stop",
            remark=MANUAL_EMERGENCY_STOP_REMARK,
            keep_video_links=True,
            delete_video_assets=False,
            completion_message='Emergency stop executed; pressure targets set to zero and current point marked interrupted.',
            recovery_error=audit_error,
        )
        self._show_legacy_emergency_stop_reason()
        return True

    def _begin_emergency_stop_record(self, zero_accepted: bool, *, initialization_id: str = '') -> None:
        try:
            sequence = self._call_auto_module("get_sequence_summary", default={}) or {}
            step = sequence.get("current_step") or {}
        except Exception:
            sequence, step = {}, {}
        self.emergency_stop_record = {
            "event_id": uuid.uuid4().hex,
            "run_id": str(getattr(self.writer, "run_id", "")),
            "point_id": '' if initialization_id else str(getattr(self.writer, "current_point_id", "") or ""),
            "seq_id": '' if initialization_id else str(getattr(self.writer, "current_seq_id", "") or ""),
            "initialization_id": initialization_id,
            "plan_id": str(sequence.get("plan_id") or ""),
            "step_id": str(step.get("step_id") or ""),
            "requested_wall_time": time.time(), "requested_monotonic_sec": time.monotonic(),
            "zero_command_accepted": bool(zero_accepted),
            "reason_state": "pending", "reason_code": "", "operator_note": "",
            "recovery_required": not zero_accepted,
        }
        self.emergency_stop_reason_pending = True
        try:
            self._persist_emergency_stop_record(self.emergency_stop_record)
        except Exception as exc:
            self.emergency_stop_record["save_error"] = f"{type(exc).__name__}: {exc}"

    def _persist_emergency_stop_record(self, record: dict[str, Any]) -> None:
        directory = Path(self.writer.output_dir) / "run_evidence" / "emergency_stops"
        gate = getattr(self, 'stop_reason_gate', None)
        if gate is not None:
            gate.persist(record, directory / (str(record['event_id']) + '.json'))
            return
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (str(record["event_id"]) + ".json")
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)

    def _show_legacy_emergency_stop_reason(self) -> None:
        # The old HighGUI/Tk entry already owns this non-blocking reason dialog.
        # The production Qt entry renders the same pending record from its snapshot.
        if callable(self.request_early_finalize_tag):
            try:
                self.request_early_finalize_tag()
            except Exception as exc:
                self.set_status_message(f"Emergency reason dialog unavailable; reason remains pending: {exc}", duration_sec=3600.0)

    def submit_emergency_stop_reason(self, tag_code, operator_note=""):
        if not self.emergency_stop_reason_pending:
            raise RuntimeError("No emergency-stop reason is pending")
        code, note = str(tag_code or "").strip(), str(operator_note or "").strip()
        if code not in EARLY_FINALIZE_TAGS or (code == "CUSTOM" and not note):
            raise ValueError("Select a reason; CUSTOM requires an operator note")
        record = dict(self.emergency_stop_record)
        record.update(reason_code=code, operator_note=note, reason_state="recorded",
                      recorded_wall_time=time.time())
        record.pop("save_error", None)
        try:
            self._persist_emergency_stop_record(record)
        except Exception as exc:
            self.emergency_stop_record["save_error"] = f"{type(exc).__name__}: {exc}"
            self.set_status_message(f"Emergency-stop reason not saved; retry required: {exc}", duration_sec=3600.0)
            raise
        self.emergency_stop_record = record
        self.emergency_stop_reason_pending = False
        if not self.control_stop_context and self.auto_state == STATE_OPERATOR_FINALIZING and not record.get("recovery_required"):
            self.auto_state = STATE_PROMPT_NEXT
        self.set_status_message("Emergency-stop reason saved. Review the interrupted run before continuing.", duration_sec=8.0)
        return True

    def _handle_manual_bad_point_discard_key(self):
        if not self._state_allows_control_stop():
            return False
        if not self._confirm_repeated_key(
            "bad_point_discard",
            "G",
            'Press G again to discard this bad point: return to basis, stop videos after 2 s and delete current video assets.',
        ):
            return True

        note_callback = self.request_bad_point_note if callable(self.request_bad_point_note) else None
        if self.request_bad_point_note_async and note_callback is not None:
            if self.bad_point_request_pending:
                self.set_status_message(
                    'The bad-point reason dialog is open; complete or cancel the current selection.',
                    duration_sec=3.0,
                )
                return True
            self.bad_point_request_pending = True
            try:
                opened = note_callback(self._complete_bad_point_discard_request)
            except Exception as exc:
                self.bad_point_request_pending = False
                self.set_status_message(
                    f'Failed to open the bad-point reason dialog: {exc}', duration_sec=5.0
                )
                return True
            if opened is False:
                self.bad_point_request_pending = False
                self.set_status_message(
                    'Bad-point reason dialog unavailable; no pressure or recording action was taken.',
                    duration_sec=5.0,
                )
            return True

        requested_record = ""
        if note_callback is not None:
            try:
                requested_record = note_callback()
            except Exception:
                requested_record = ""
        if requested_record is None:
            self.set_status_message('Bad-point discard cancelled.', duration_sec=3.0)
            return True

        return self._complete_bad_point_discard_request(requested_record)

    def _complete_bad_point_discard_request(self, requested_record):
        self.bad_point_request_pending = False
        if requested_record is None:
            self.set_status_message('Bad-point discard cancelled.', duration_sec=3.0)
            return True

        bad_record = normalize_bad_point_record(requested_record)
        bad_record["action_code"] = ACTION_MARK_BAD_BY_G
        if str(self.intake_mode or "").upper() == "AUTO":
            try:
                self._call_required_auto_module("mark_bad_point_record", bad_record)
            except Exception as exc:
                self._enter_auto_recovery("mark_bad_point_record", exc)
                return True
        reason = str(bad_record.get("reason_label") or bad_record.get("reason_code") or "bad point")
        basis_target = self._controlled_stop_basis_target()
        if not self._apply_control_stop_target(basis_target):
            return True
        self._stage_control_stop(
            action_code="bad_point_discard",
            remark=bad_record["regime_code"],
            keep_video_links=False,
            delete_video_assets=True,
            completion_message=f'Bad point discarded: {reason}; current video assets deleted.',
        )
        return True

    def _state_allows_control_stop(self):
        return self.auto_state in [
            STATE_MANUAL_BALANCE,
            STATE_MANUAL_CAPTURE_READY,
            STATE_AUTO_SEQUENCE_PREVIEW,
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
            STATE_RECORDING_STEADY,
            STATE_MANUAL_RECORDING,
            STATE_PROMPT_NEXT,
        ]

    def _confirm_repeated_key(self, action_code, key_label, message):
        now = time.time()
        if self.pending_control_action == action_code and now <= self.pending_control_until:
            self.pending_control_action = ""
            self.pending_control_until = 0.0
            return True
        self.pending_control_action = action_code
        self.pending_control_until = now + 5.0
        self.set_status_message(message, duration_sec=5.0)
        print(f"\n[Builder] ⚠️ {message}")
        return False

    def _controlled_stop_basis_target(self):
        if self.scientific_mapping:
            return self._validate_channel_targets(self.get_pressure_sequence_status().get('pressure_basis_mbar'))
        summary = self.get_pressure_sequence_status()
        if bool(summary.get("basis_confirmed")):
            return (
                _required_float(summary, "basis_oil_mbar", "confirmed run basis"),
                _required_float(summary, "basis_water_mbar", "confirmed run basis"),
            )
        return (
            float(self.controlled_stop_basis_oil_mbar),
            float(self.controlled_stop_basis_water_mbar),
        )

    def _apply_control_stop_target(self, target):
        if not self._apply_target(target):
            return False
        self._arm_target(target)
        return True

    def _stage_control_stop(
        self,
        *,
        action_code,
        remark,
        keep_video_links,
        delete_video_assets,
        completion_message,
        recovery_error=None,
    ):
        source_state = self.auto_state
        delay = max(0.0, float(self.control_stop_video_delay_sec or 0.0))
        recording_active = bool(self.recorder_ui.is_recording or self.recorder_raw.is_recording)
        now = time.monotonic()
        self.control_stop_context = {
            "action_code": str(action_code),
            "remark": str(remark),
            "keep_video_links": bool(keep_video_links),
            "delete_video_assets": bool(delete_video_assets),
            "completion_message": str(completion_message),
            "source_state": source_state,
            "tail_deadline": now + delay if recording_active else now,
            "recovery_error": recovery_error,
        }
        self.auto_state = STATE_OPERATOR_FINALIZING
        self.set_status_message('Pressure command sent; retaining the 2 s video and pressure tail.', duration_sec=3.0)
        if self.control_stop_context["tail_deadline"] <= now:
            self.advance_control_stop(now)

    def advance_control_stop(self, current_time=None):
        if not self.control_stop_context:
            return False
        now = time.monotonic() if current_time is None else float(current_time)
        context = self.control_stop_context
        if now < float(context["tail_deadline"]):
            return False

        recording_info = self.stop_active_recording(
            link_raw_video=bool(context["keep_video_links"])
        )
        if bool(context["delete_video_assets"]):
            self._delete_recording_assets(recording_info.get("paths", []))
            self._clear_writer_video_links()
        committed = self._commit_control_outcome(
            context["remark"],
            keep_video_links=bool(context["keep_video_links"]),
            source_state=context["source_state"],
        )
        message = str(context["completion_message"])
        if not committed:
            message += ' Calibration authority is missing; no data point was created.'
        self.control_stop_context = {}
        if context["action_code"] == "emergency_stop":
            self.emergency_stop_record["stop_finalized"] = True
            try:
                self._persist_emergency_stop_record(self.emergency_stop_record)
            except Exception as exc:
                self.emergency_stop_record["save_error"] = f"{type(exc).__name__}: {exc}"
        if context.get("recovery_error") is not None:
            self._enter_auto_recovery("mark_emergency_stop_after_zero", context["recovery_error"])
            return True
        if context["action_code"] == "emergency_stop" and self.emergency_stop_reason_pending:
            self.auto_state = STATE_OPERATOR_FINALIZING
            self.set_status_message("Pressure stop completed; select and save the emergency-stop reason.", duration_sec=3600.0)
            return True
        self.auto_state = STATE_PROMPT_NEXT
        self.set_status_message(message, duration_sec=5.0)
        print(f"\n[Builder] {message}")
        return True

    def _clear_writer_video_links(self):
        videos = getattr(self.writer, "current_videos", None)
        if isinstance(videos, list):
            videos.clear()

    def _commit_control_outcome(self, remark, *, keep_video_links, source_state=None):
        if self.non_point_control_active:
            # A conditioning stop is evidence, not a failed scientific point.
            self.non_point_control_active = False
            return True
        effective_state = self.auto_state if source_state is None else source_state
        if effective_state in [STATE_MANUAL_BALANCE, STATE_MANUAL_CAPTURE_READY, STATE_AUTO_SEQUENCE_PREVIEW, STATE_PROMPT_NEXT]:
            try:
                self._start_writer_sequence_with_active_calibration(
                    self.manual_p_oil,
                    self.manual_p_water,
                )
            except RuntimeError as exc:
                self.set_status_message(str(exc), duration_sec=8.0)
                return False
            self.current_seq_start_time = time.time()
            self.current_seq_start_monotonic = time.monotonic()
        if not keep_video_links:
            self._clear_writer_video_links()
        # An emergency remains excluded from accepted measurements. Record
        # the retained, unaccepted rows separately from that zero total.
        if remark == MANUAL_EMERGENCY_STOP_REMARK and getattr(self.writer, "current_buffer", None):
            update = getattr(self.writer, "update_current_point_metadata", None)
            if callable(update):
                update({"interrupted_observation_count": len(self.writer.current_buffer),
                        "interrupted_observations_accepted": False})
        current_scale = self.calibrator.um_per_pixel if self.calibrator.is_calibrated else None
        try:
            self.writer.commit_no_drop_sequence(remark=remark, um_per_pixel=current_scale)
        except TypeError:
            self.writer.commit_no_drop_sequence(um_per_pixel=current_scale)
        return True

    def _handle_sequence_terminate_key(self, state_for_key=None):
        if str(self.intake_mode or "").upper() != "AUTO":
            return False
        if not self.is_automation_available():
            return False
        safe_states = {
            STATE_MANUAL_BALANCE,
            STATE_MANUAL_CAPTURE_READY,
            STATE_AUTO_SEQUENCE_PREVIEW,
            STATE_PROMPT_NEXT,
        }
        if state_for_key is not None and state_for_key not in safe_states:
            self.set_status_message(
                'Point running or recovering. Use the guarded end or emergency-stop controls; direct sequence exit is unavailable.',
                duration_sec=6.0,
            )
            return True
        terminate = getattr(self.auto_module, "terminate", None)
        if not callable(terminate):
            self.set_status_message('Sequence termination interface unavailable; AUTO remains active.', duration_sec=5.0)
            return True
        try:
            terminate("operator_terminated_by_T")
        except Exception as exc:
            message = f'Pressure sequence termination failed; AUTO remains active: {type(exc).__name__}: {exc}'
            self.set_status_message(message, duration_sec=6.0)
            print(f"\n[Builder] ⚠️ {message}")
            return True
        self._call_auto_module("exit", default=None)
        self.intake_mode = "MANUAL"
        self.set_status_message('Exited pressure sequence mode; manual workflow remains available.', duration_sec=4.0)
        print("\n[Builder] Pressure sequence stopped by operator; returning to manual workflow.")
        return True

    def _handle_sequence_confirm_step_key(self, state_for_key, raw_frame=None):
        if str(self.intake_mode or "").upper() != "AUTO":
            return False
        if not self.is_automation_available():
            return False
        allowed_states = {STATE_AUTO_SEQUENCE_PREVIEW, STATE_PROMPT_NEXT}
        if state_for_key not in allowed_states:
            return False
        self._begin_auto_sequence_step(raw_frame)
        # This key was handled even if startup failed. Returning its success
        # value would fall through to the legacy ENTER branch and start twice.
        return True

    def _begin_auto_sequence_step(self, raw_frame):
        return self._begin_auto_sequence_step_with_context(raw_frame)

    def _begin_auto_sequence_step_with_context(
        self,
        raw_frame,
        *,
        transition_from_override=None,
        confirmation_source="operator",
    ):
        pause = getattr(self, 'sequence_pause', None)
        if pause is not None and pause.blocking:
            self.auto_advance_pending = {}
            raise RuntimeError('Sequence paused. Confirm refill and an approved preparation path before continuing')
        if self.auto_state == STATE_AUTO_SEQUENCE_PREVIEW:
            try:
                start_context = {
                    **self.experiment_identity,
                    "confirmation": "operator_confirmed_by_ENTER" if confirmation_source == "operator" else confirmation_source,
                    "active_calibration_snapshot_id": str(
                        getattr(self.calibration_workspace, "active_snapshot_id", "")
                        or ""
                    ),
                }
                started = bool(
                    self._call_required_auto_module(
                        "confirm_sequence_start",
                        start_context,
                    )
                )
            except Exception as exc:
                self._enter_auto_recovery("confirm_sequence_start", exc)
                return True
            if not started:
                self.set_status_message('The pressure sequence could not start from preview.', duration_sec=4.0)
                return False
        summary = self.get_pressure_sequence_status()
        current_step = summary.get("current_step") if isinstance(summary, dict) else None
        metadata = current_step.get("metadata", {}) if isinstance(current_step, dict) else {}
        if (
            isinstance(current_step, dict)
            and str(current_step.get("acquisition_policy") or "")
            == ACQUISITION_EVIDENCE_ONLY
            and metadata.get("pressure_applied") is True
        ):
            self._enter_auto_recovery(
                "resume_evidence_only_control_step",
                RuntimeError("control step cannot resume after its pressure-applied boundary"),
            )
            return True
        if metadata.get("pressure_applied") is True and current_step is not None:
            previous_targets = self.current_channel_targets() if self.scientific_mapping else (self.manual_p_oil, self.manual_p_water)
            if self.scientific_mapping:
                channel_targets = self._step_channel_targets(current_step)
                if not isinstance(channel_targets, dict):
                    raise ValueError('Expected complete channel targets')
                self.scientific_targets = channel_targets
            self.manual_p_oil = float(current_step.get("target_oil_mbar", self.manual_p_oil))
            self.manual_p_water = float(current_step.get("target_water_mbar", self.manual_p_water))
            started = self.start_steady_gated_capture(
                raw_frame,
                recording_role="auto",
                apply_pressure=False,
                pressure_target=self._step_channel_targets(current_step),
                transition_from=(
                    transition_from_override
                    if transition_from_override is not None
                    else previous_targets
                ),
                point_metadata=self._point_metadata_for_sequence_step(current_step),
            )
            if started:
                step_id = str(current_step.get("step_id", "-"))
                self.set_status_message(f'Started recording from applied sequence point {step_id}.', duration_sec=5.0)
            return bool(started)

        source = str(confirmation_source or "operator")
        automatic = source == "run_level_auto_advance_opt_in"
        try:
            step = self._call_required_auto_module(
                "confirm_current_step",
                source if automatic else (
                    "operator_confirmed_by_ENTER"
                    if source == "operator"
                    else source
                ),
                source,
            )
        except Exception as exc:
            self._enter_auto_recovery("confirm_current_step", exc)
            return True
        if step is None:
            self.set_status_message('The pressure sequence has no next step to confirm.', duration_sec=4.0)
            print("\n[Builder] ⚠️ No pressure sequence step is available to confirm.")
            return False

        oil_target = float(getattr(step, "target_oil_mbar", 0.0))
        water_target = float(getattr(step, "target_water_mbar", 0.0))
        step_id = str(getattr(step, "step_id", "-"))

        if str(getattr(step, "acquisition_policy", "")) == ACQUISITION_EVIDENCE_ONLY:
            return self._begin_evidence_only_control_step(
                step,
                confirmation_source=source,
            )

        previous_targets = self.current_channel_targets() if self.scientific_mapping else (self.manual_p_oil, self.manual_p_water)
        started = self.start_steady_gated_capture(
            raw_frame,
            recording_role="auto",
            apply_pressure=True,
            pressure_target=self._step_channel_targets(step),
            transition_from=(
                transition_from_override
                if transition_from_override is not None
                else previous_targets
            ),
            point_metadata=self._point_metadata_for_sequence_step(step),
        )
        if not started:
            return False
        try:
            self._call_required_auto_module(
                "mark_current_pressure_applied",
                source if source != "operator" else "operator_confirmed_by_ENTER",
            )
        except Exception as exc:
            self._enter_auto_recovery("mark_current_pressure_applied", exc)
            return True
        self.set_status_message(
            f'Confirmed and started sequence point {step_id}: O/W {oil_target:.0f}/{water_target:.0f}',
            duration_sec=5.0,
        )
        policy = str(
            getattr(step, "completion_policy", None)
            or COMPLETION_STEADY_STATE
        )
        completion_text = {
            COMPLETION_FIXED_DURATION: 'Starting fixed-duration observation',
            COMPLETION_OPERATOR: 'Awaiting explicit operator completion',
        }.get(policy, 'Waiting for steady state')
        print(
            f"\n[Builder] ✅ Sequence point {step_id} confirmed; applying target pressures "
            f"(O:{oil_target}, W:{water_target}); starting "
            f"{self.active_video_recording_policy}; {completion_text}."
        )
        return True

    def advance_auto_sequence_runtime(self, raw_frame):
        """Start a generated internal step on the next available live frame."""

        pause = getattr(self, 'sequence_pause', None)
        if pause is not None and pause.blocking:
            self.auto_advance_pending = {}
            return False
        if not self.auto_advance_pending or self.auto_state != STATE_PROMPT_NEXT:
            return False
        pending = dict(self.auto_advance_pending)
        self.auto_advance_pending = {}
        return self._begin_auto_sequence_step_with_context(
            raw_frame,
            transition_from_override=pending.get("transition_from"),
            confirmation_source=str(pending.get("reason") or "operator"),
        )

    def _begin_evidence_only_control_step(self, step, *, confirmation_source):
        """Apply control pressure, optionally recording outside Dataset points."""

        if not bool(getattr(self.calibrator, "geometry_ready", getattr(self.calibrator, "is_calibrated", False))):
            self._enter_auto_recovery(
                "control_step_calibration_gate",
                RuntimeError("control workflow requires a confirmed calibration snapshot"),
            )
            return True
        if bool(getattr(self.recorder_ui, "is_recording", False)) or bool(
            getattr(self.recorder_raw, "is_recording", False)
        ):
            self._enter_auto_recovery(
                "control_step_recorder_gate",
                RuntimeError("control workflow cannot start while a recorder is active"),
            )
            return True
        oil_target = float(getattr(step, "target_oil_mbar", 0.0))
        water_target = float(getattr(step, "target_water_mbar", 0.0))
        target = self._step_channel_targets(step)
        self.non_point_control_active = True
        self.active_video_recording_policy = 'none'
        if step.step_purpose == "conditioning":
            try:
                if self.control_recording is None:
                    from contracts_module.recording_selection import recording_selection
                    metadata = dict(step.metadata or {})
                    if any(key in metadata for key in ('recording_streams', 'video_recording_policy')):
                        selected = recording_selection(metadata)
                        if selected.ui or selected.raw:
                            raise RuntimeError('Control recording service is unavailable')
                else:
                    self.control_recording.start_step(step, self.get_pressure_sequence_status())
                    self.active_video_recording_policy = self.control_recording.selection.policy
            except Exception as exc:
                self._enter_auto_recovery("control_recording_start", exc)
                return True
        self._arm_target(target)
        if not self._apply_target(target):
            self._enter_auto_recovery("control_pressure_apply", RuntimeError('Control pressure command failed'))
            return True
        try:
            self._call_required_auto_module(
                "mark_current_pressure_applied",
                str(confirmation_source or "run_level_auto_advance_opt_in"),
            )
        except Exception as exc:
            self._enter_auto_recovery("mark_control_pressure_applied", exc)
            return True
        policy = str(getattr(step, "completion_policy", ""))
        duration = getattr(step, "condition_duration_sec", None)
        self.condition_timer.stop()
        if policy == COMPLETION_FIXED_DURATION:
            if duration is None:
                self._enter_auto_recovery(
                    "control_step_duration_contract",
                    ValueError("fixed-duration control step has no duration"),
                )
                return True
            self.condition_timer.configure(float(duration))
        self.control_sequence_context = {
            "step_id": str(getattr(step, "step_id", "")),
            "step_purpose": str(getattr(step, "step_purpose", "")),
            "completion_policy": policy,
            "duration_sec": duration,
            "phase": "pressure_convergence",
            "pressure_command_monotonic_sec": time.monotonic(),
        }
        self.auto_state = STATE_WAIT_HARDWARE
        if self.control_recording is not None and self.control_recording.owned:
            try:
                self.control_recording.boundary('pressure_command_accepted', dict(self.control_sequence_context))
            except Exception as exc:
                self._enter_auto_recovery('control_recording_command_evidence', exc)
                return True
        self.set_status_message(
            f"Control step {self.control_sequence_context['step_purpose']}: waiting for measured pressure convergence.",
            duration_sec=5.0,
        )
        return True

    def _advance_evidence_only_control_step(self, is_hw_ready):
        context = self.control_sequence_context
        if not context:
            return False
        now = time.monotonic()
        if context.get("phase") == "recording_stop":
            return self._complete_evidence_only_control_step(now)
        if self.transition_manager.is_timeout:
            self.condition_timer.pause(now)
            self._enter_auto_recovery(
                "control_step_pressure_convergence",
                TimeoutError("control pressure did not pass the global readiness gate"),
            )
            return True
        if not is_hw_ready:
            return False
        if context.get("phase") == "pressure_convergence":
            context["phase"] = "dwell"
            context["pressure_ready_monotonic_sec"] = now
            self._call_auto_module(
                "record_current_step_evidence",
                "control_pressure_ready",
                {
                    **dict(context),
                    "pressure_clock": self.pressure_condition_clock.snapshot(now),
                },
                default=None,
            )
            if context.get("completion_policy") == COMPLETION_PRESSURE_READY:
                return self._complete_evidence_only_control_step(now)
            self.condition_timer.start(now)
        in_range = self.pressure_condition_clock.in_range(
            self.real_p_oil,
            self.real_p_water,
        )
        if not in_range:
            self.condition_timer.pause(now)
            self.set_status_message('Measured pressure drifted during the control step; the protocol wait timer is paused.', duration_sec=3.0)
            return False
        if self.condition_timer.state == "paused":
            self.condition_timer.start(now)
        if self.condition_timer.advance(now):
            return self._complete_evidence_only_control_step(now)
        return False

    def _complete_evidence_only_control_step(self, now):
        video = self.control_recording
        if video is not None and video.owned:
            try:
                if self.control_sequence_context.get("phase") != "recording_stop":
                    self.control_sequence_context["condition_timer"] = self.condition_timer.snapshot(now)
                    self.control_sequence_context["duration_completed_monotonic_sec"] = float(now)
                    self.control_sequence_context["phase"] = "recording_stop"
                    self.condition_timer.stop()
                    video.request_stop('step_completed')
                    video.boundary('duration_completed', dict(self.control_sequence_context))
                if not video.poll_stop():
                    return False
                self.control_sequence_context['recording_ref'] = video.path.relative_to(video.root).as_posix()
                self.control_sequence_context['post_duration_hold_sec'] = max(0.0,
                    now-self.control_sequence_context['duration_completed_monotonic_sec'])
                video.boundary('recording_finalized_before_next_pressure', {
                    'post_duration_hold_sec': self.control_sequence_context['post_duration_hold_sec']})
            except Exception as exc:
                self._enter_auto_recovery('control_recording_finalize', exc)
                return True
        context = dict(self.control_sequence_context)
        context["completed_monotonic_sec"] = float(now)
        context.setdefault("condition_timer", self.condition_timer.snapshot(now))
        context["pressure_clock"] = self.pressure_condition_clock.snapshot(now)
        self._call_auto_module(
            "record_current_step_evidence",
            "control_step_completed",
            context,
            default=None,
        )
        completed_step = self._mark_sequence_step_done_after_capture()
        self.control_sequence_context = {}
        self.non_point_control_active = False
        self.condition_timer.stop()
        if completed_step is None or self.auto_state == STATE_AUTO_RECOVERY_REQUIRED:
            return True
        if str(getattr(completed_step, "step_purpose", "")) == STEP_PURPOSE_TERMINAL_BASIS:
            terminal_action = str(
                dict(getattr(completed_step, "metadata", {}) or {}).get(
                    "terminal_action", "return_manual_ready"
                )
            )
            summary = self.get_pressure_sequence_status()
            next_step = summary.get("next_step") if isinstance(summary, dict) else None
            if (dict(getattr(completed_step, 'metadata', {}) or {}).get('queue_entry_end')
                    and isinstance(next_step, dict) and terminal_action == 'return_manual_ready'):
                self.auto_advance_pending = {}
                self.auto_state = STATE_PROMPT_NEXT
                self.set_status_message(
                    'Template ended: hold the terminal step target and confirm the next queue entry. '
                    'For cleaning/refill at this endpoint, End Live, verify zero, and open a new Prepare session; '
                    'a handoff does not establish continuous history.', duration_sec=3600.0)
                return True
            if terminal_action in {"release_startup_gate", "continue_plan"} and isinstance(
                next_step, dict
            ):
                self._stage_general_auto_advance(completed_step)
                self.auto_state = STATE_PROMPT_NEXT
                self.set_status_message(
                    'Platform startup gate released; subsequent rows retain their plan confirmations and safety gates.',
                    duration_sec=12.0,
                )
                return True
            try:
                self._call_required_auto_module(
                    "complete",
                    "terminal basis actual pressure passed the global readiness gate",
                )
            except Exception as exc:
                self._enter_auto_recovery("complete_pressure_workflow_terminal", exc)
                return True
            self._call_auto_module("exit", default=None)
            self.intake_mode = "MANUAL"
            self.enter_manual_capture_ready_state()
            self.set_status_message(
                'Pressure workflow finished at the terminal step target.',
                duration_sec=12.0,
            )
            return True
        self._stage_general_auto_advance(completed_step)
        self.auto_state = STATE_PROMPT_NEXT
        return True

    def _mark_sequence_step_done_after_capture(self):
        if str(self.intake_mode or "").upper() != "AUTO":
            return None
        if not self.is_automation_available():
            return None
        try:
            completed = self._call_required_auto_module("mark_current_done")
            if completed is not None:
                self.sequence_decision_wait_started = time.monotonic()
            return completed
        except Exception as exc:
            self._enter_auto_recovery("mark_current_done", exc)
            return None

    def _stage_general_auto_advance(self, completed_step):
        """Stage only explicitly opted-in, non-confirmed ordinary next steps."""

        pause = getattr(self, 'sequence_pause', None)
        if pause is not None and pause.blocking:
            self.auto_advance_pending = {}
            return False
        if completed_step is None or self._is_closed_hysteresis_step(completed_step):
            return False
        if not bool(getattr(self.calibrator, "geometry_ready", getattr(self.calibrator, "is_calibrated", False))):
            return False
        summary = self.get_pressure_sequence_status()
        next_step = summary.get("next_step") if isinstance(summary, dict) else None
        if not bool(summary.get("auto_advance_enabled")) or not isinstance(next_step, dict):
            return False
        if bool(next_step.get("requires_operator_confirmation", True)):
            return False
        if summary.get("basis_hold_pending") is True:
            return False
        self.auto_advance_pending = {
            "transition_from": self._step_channel_targets(completed_step),
            "reason": "run_level_auto_advance_opt_in",
        }
        return True

    def _return_to_runtime_basis_if_needed(self, completed_step, *, apply_pressure=True):
        if completed_step is None:
            return False
        mode = str(getattr(completed_step, "mode", "") or "").lower()
        is_closed_step = bool(
            mode == "step"
            and (getattr(completed_step, "metadata", {}) or {}).get(
                "pressure_sequence_mode"
            )
            == STEP_SEQUENCE_MODE
        )
        if mode != "startup" and not is_closed_step:
            return False
        if is_closed_step:
            summary = self.get_pressure_sequence_status()
            if summary.get("basis_hold_pending") is not True:
                return False
        basis_oil = float(getattr(completed_step, "basis_oil_mbar", 0.0))
        basis_water = float(getattr(completed_step, "basis_water_mbar", 0.0))
        basis_target = self._step_channel_targets(completed_step, basis=True)
        if apply_pressure and not self._apply_target(basis_target):
            if self.auto_state != STATE_PUMP_ERROR:
                self._enter_basis_hold_recovery(
                    "basis_return_command",
                    RuntimeError("confirmed startup basis was rejected by the pressure boundary"),
                )
            return False
        self._arm_target(basis_target)
        self.basis_pressure_ready = False
        self.auto_state = STATE_STARTUP_BASIS_HOLD
        self.set_status_message(
            (
                'Hysteresis step group ended; waiting for run-basis pressure convergence.'
                if is_closed_step
                else 'Startup point completed; waiting for run-basis pressure convergence.'
            ),
            duration_sec=3600.0,
        )
        return True

    def _enter_basis_hold_recovery(self, operation, exc):
        self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
        self.intake_mode = "AUTO_RECOVERY"
        message = (
            f'Run basis wait failed ({operation}）：{type(exc).__name__}: {exc}; current point data and terminal state remain unchanged; automatic continuation is blocked.'
        )
        self.set_status_message(message, duration_sec=3600.0)
        print(f"\n[Builder] ❌ {message}")

    def _confirm_startup_basis_hold(self, raw_frame):
        summary = self.get_pressure_sequence_status()
        is_closed_step = summary.get("pressure_sequence_mode") == STEP_SEQUENCE_MODE
        if not self.basis_pressure_ready:
            self.set_status_message(
                'Run-basis pressure has not converged; the next pressure group cannot start.',
                duration_sec=4.0,
            )
            return True
        if int(summary.get("queued_steps", 0) or 0) <= 0:
            try:
                self._call_required_auto_module(
                    "complete",
                    "operator_confirmed_final_basis_hold",
                )
            except Exception as exc:
                self._enter_auto_recovery("complete", exc)
                return True
            self.intake_mode = "MANUAL"
            self.basis_pressure_ready = False
            self.enter_manual_capture_ready_state()
            self.set_status_message(
                (
                    'Hysteresis step group completed; calibration retained and manual standby restored.'
                    if is_closed_step
                    else 'Startup sequence completed; calibration retained and manual standby restored.'
                ),
                duration_sec=5.0,
            )
            return True
        try:
            self._call_required_auto_module(
                "confirm_startup_basis_hold",
                "operator_confirmed_basis_hold_by_ENTER",
            )
        except Exception as exc:
            self._enter_auto_recovery("confirm_startup_basis_hold", exc)
            return True
        self.auto_state = STATE_PROMPT_NEXT
        self.basis_pressure_ready = False
        return self._begin_auto_sequence_step(raw_frame)

    def open_early_finalize_cover(self):
        if not self._early_finalize_is_eligible():
            self.early_finalize_cover_armed = False
            self.early_finalize_cover_armed_until = 0.0
            self.set_status_message('This action is available only for recording points in startup or closed-loop hysteresis mode.', duration_sec=4.0)
            return False
        self.early_finalize_cover_armed = True
        self.early_finalize_cover_armed_until = time.monotonic() + max(
            1.0,
            float(self.early_finalize_cover_timeout_sec),
        )
        self.timed_fallback_cover_armed = False
        self.timed_fallback_cover_armed_until = 0.0
        summary = self.get_pressure_sequence_status()
        message = (
            'Step-boundary guard open. Click again to end this point and turn or finish according to the current phase.'
            if summary.get("closed_hysteresis_active")
            else 'Guard open. Click the red button again to return to the run basis and retain this point.'
        )
        self.set_status_message(message, duration_sec=5.0)
        return True

    def close_early_finalize_cover(self):
        self.early_finalize_cover_armed = False
        self.early_finalize_cover_armed_until = 0.0

    def open_timed_fallback_cover(self):
        if not self._timed_fallback_is_eligible():
            self.timed_fallback_cover_armed = False
            self.timed_fallback_cover_armed_until = 0.0
            self.set_status_message(
                f'Only AUTO dual-video recording before the final 150 drops can switch to {_timed_observation_label(self.generation_state_selector)} observation.',
                duration_sec=5.0,
            )
            return False
        self.timed_fallback_cover_armed = True
        self.timed_fallback_cover_armed_until = time.monotonic() + max(
            1.0,
            float(self.timed_fallback_cover_timeout_sec),
        )
        self.early_finalize_cover_armed = False
        self.early_finalize_cover_armed_until = 0.0
        self.set_status_message(
            f'Observation guard open. Confirmation keeps pressure unchanged and starts {_timed_observation_label(self.generation_state_selector)} observation without measurement.',
            duration_sec=5.0,
        )
        return True

    def close_timed_fallback_cover(self):
        self.timed_fallback_cover_armed = False
        self.timed_fallback_cover_armed_until = 0.0

    def request_operator_timed_observation(self):
        if not self.timed_fallback_cover_armed or not self._timed_fallback_is_eligible():
            self.close_timed_fallback_cover()
            return False
        selector = self.generation_state_selector
        if selector is None:
            self.close_timed_fallback_cover()
            return False
        self.close_timed_fallback_cover()
        self.early_finalize_cover_armed = False
        self.early_finalize_cover_armed_until = 0.0
        cancel_pending = getattr(self.vision_recipe_dispatcher, "cancel_pending", None)
        if callable(cancel_pending):
            cancel_pending()
        transition = dict(
            selector.enter_operator_timed_observation(
                "operator_declared_recipe_unusable"
            )
        )
        self.operator_timed_observation_context = {
            "confirmed_wall_time_sec": time.time(),
            "source_recipe_id": str(transition.get("source_recipe_id") or ""),
            "duration_sec": float(
                transition.get("timed_observation_sec")
                or _timed_observation_seconds(selector)
            ),
            "formal_measurements_suppressed": True,
            "pressure_command_issued": False,
        }
        self._reset_recipe_local_analysis()
        self._update_generation_point_metadata()
        self.set_status_message(
            f'Switched to {_timed_observation_label(selector)} observation. Pressure and both videos continue; formal droplet measurements remain empty.',
            duration_sec=8.0,
        )
        return True

    def request_operator_early_finalize(self):
        if not self.early_finalize_cover_armed or not self._early_finalize_is_eligible():
            self.early_finalize_cover_armed = False
            self.early_finalize_cover_armed_until = 0.0
            return False
        summary = self.get_pressure_sequence_status()
        current = summary.get("current_step") or {}
        if not isinstance(current, dict):
            raise ValueError("current pressure-sequence step is unavailable")
        basis_oil = _required_float(current, "basis_oil_mbar", "current step")
        basis_water = _required_float(current, "basis_water_mbar", "current step")
        requested_at = time.time()
        current_metadata = dict(current.get("metadata") or {})
        is_closed_step = bool(
            str(current.get("mode") or "").lower() == "step"
            and current_metadata.get("pressure_sequence_mode") == STEP_SEQUENCE_MODE
        )
        transition_from = (
            float(current.get("target_oil_mbar", self.manual_p_oil)),
            float(current.get("target_water_mbar", self.manual_p_water)),
        )
        action_target = (
            self._closed_step_finalize_target(summary, current)
            if is_closed_step
            else (basis_oil, basis_water)
        )
        if self.scientific_mapping:
            transition_from = self._step_channel_targets(current)
            action_target = (self._closed_step_finalize_target(summary, current)
                             if is_closed_step else self._step_channel_targets(current, basis=True))
        self.early_finalize_cover_armed = False
        self.early_finalize_cover_armed_until = 0.0
        self.early_finalize_context = {
            "step_id": str(current.get("step_id") or ""),
            "operator_finalize_transaction_id": uuid.uuid4().hex,
            "operator_finalize_request_time": requested_at,
            "basis_oil_mbar": basis_oil,
            "basis_water_mbar": basis_water,
            "tail_deadline": time.monotonic() + float(self.control_stop_video_delay_sec),
            "recording_stopped": False,
            "tag_code": "",
            "operator_note": "",
            "finalize_kind": "step_boundary" if is_closed_step else "startup_keep",
            "pressure_sequence_mode": current_metadata.get("pressure_sequence_mode", ""),
            "segment_id": current_metadata.get("segment_id", ""),
            "transition_from": transition_from,
            "post_finalize_target": action_target,
            "commit_started": False,
            "prepare_persisted": False,
            "writer_commit_attempted": False,
            "dataset_commit_succeeded": False,
            "dataset_marker_persisted": False,
            "recovery_retry_safe": False,
        }
        # Latch first so counting freezes even if the basis command fails.
        self.auto_state = STATE_OPERATOR_FINALIZING
        if not self._apply_target(action_target):
            self.early_finalize_context["basis_return_command_succeeded"] = False
            if self.auto_state != STATE_PUMP_ERROR:
                try:
                    self.early_finalize_context["recording"] = self.stop_active_recording(
                        link_raw_video=True
                    )
                    self.early_finalize_context["recording_stopped"] = True
                    self.early_finalize_context["recorder_stop_time"] = time.time()
                except Exception as stop_exc:
                    self.early_finalize_context["recorder_stop_error"] = str(stop_exc)
                self._enter_finalize_recovery(
                    "basis_return_command",
                    RuntimeError("operator-finalize pressure target could not be applied"),
                )
            return False
        self._arm_target(action_target)
        self.early_finalize_context["basis_return_command_succeeded"] = True
        self.early_finalize_context["basis_return_command_time"] = time.time()
        self.set_status_message(
            (
                'Step-boundary action triggered. Both videos stop after the 2 s tail; select the point label.'
                if is_closed_step
                else 'Retaining this point: pressure returned to basis; both videos stop after the 2 s tail. Select a label.'
            ),
            duration_sec=8.0,
        )
        if callable(self.request_early_finalize_tag):
            self.request_early_finalize_tag()
        return True

    def submit_operator_finalize_tag(self, tag_code, operator_note=""):
        if self.emergency_stop_reason_pending:
            return self.submit_emergency_stop_reason(tag_code, operator_note)
        if self.auto_state != STATE_OPERATOR_FINALIZING or not self.early_finalize_context:
            raise ValueError('No retained-point finalization is awaiting a label')
        if str(self.early_finalize_context.get("tag_code") or "").strip():
            raise ValueError('The completion label is already submitted and cannot be overwritten during video finalization')
        tag = str(tag_code or "").strip().upper()
        note = str(operator_note or "").strip()
        if tag not in EARLY_FINALIZE_TAGS:
            raise ValueError(f"unsupported operator-finalize tag: {tag}")
        if tag == "CUSTOM" and not note:
            raise ValueError('A CUSTOM label requires a note')
        self.early_finalize_context["tag_code"] = tag
        self.early_finalize_context["operator_note"] = note
        if self.early_finalize_context.get("finalize_kind") == "step_boundary":
            self.early_finalize_context["boundary_observation"] = self._boundary_observation_for_tag(
                tag,
                note,
            )
            if tag in {"HARDWARE_ISSUE", "CUSTOM"}:
                basis_target = (
                    float(self.early_finalize_context["basis_oil_mbar"]),
                    float(self.early_finalize_context["basis_water_mbar"]),
                )
                if self.scientific_mapping:
                    basis_target = self._validate_channel_targets(self.get_pressure_sequence_status().get("pressure_basis_mbar"))
                if not self._apply_target(basis_target):
                    raise RuntimeError('Interruption label confirmed, but the run-basis pressure command failed')
                self._arm_target(basis_target)
                self.early_finalize_context["post_finalize_target"] = basis_target
        self._try_complete_operator_finalize()
        return True

    def advance_operator_finalize(self, current_time=None):
        if self.auto_state != STATE_OPERATOR_FINALIZING or not self.early_finalize_context:
            return False
        now = time.monotonic() if current_time is None else float(current_time)
        context = self.early_finalize_context
        if not context.get("recording_stopped") and now >= float(context["tail_deadline"]):
            try:
                recording = self.stop_active_recording(link_raw_video=True)
                ui_name = str(recording.get("ui_name") or "")
                if ui_name and ui_name not in getattr(self.writer, "current_videos", []):
                    self.writer.link_video(ui_name)
                context["recording_stopped"] = True
                context["recorder_stop_time"] = now
                context["recording"] = recording
            except Exception as exc:
                self._enter_finalize_recovery("recorder_stop", exc)
                return False
        self._try_complete_operator_finalize()
        return True

    def _try_complete_operator_finalize(self):
        context = self.early_finalize_context
        if (
            not context
            or context.get("commit_started")
            or not context.get("recording_stopped")
            or not context.get("tag_code")
        ):
            return False
        context["commit_started"] = True
        diameters = [float(row[2]) for row in list(getattr(self.writer, "current_buffer", []))]
        timestamps = [float(row[1]) for row in list(getattr(self.writer, "current_buffer", []))]
        mean_dia = float(np.mean(diameters)) if diameters else 0.0
        std_dia = float(np.std(diameters)) if diameters else 0.0
        frequency = 0.0
        if len(timestamps) > 1 and timestamps[-1] > timestamps[0]:
            frequency = (len(timestamps) - 1) / (timestamps[-1] - timestamps[0])
        scale = (
            float(getattr(self.calibrator, "um_per_pixel", 0.0) or 0.0)
            if bool(getattr(self.calibrator, "is_calibrated", False))
            else 0.0
        )
        self._set_steady_state_provenance(
            outcome="operator_early_finalized",
            interruption_reason=str(context.get("tag_code") or "operator_early_finalize"),
        )
        self._finalize_generation_provenance("operator_early_finalize")
        context["retained_droplet_count"] = len(diameters)
        context["operator_finalize_commit_time"] = time.time()
        try:
            update_metadata = getattr(self.writer, "update_current_point_metadata", None)
            if callable(update_metadata):
                update_metadata(
                    {
                        "pressure_sequence_mode": context.get("pressure_sequence_mode", ""),
                        "segment_id": context.get("segment_id", ""),
                        "boundary_observation": dict(context.get("boundary_observation") or {}),
                        "operator_finalize_transaction_id": context.get(
                            "operator_finalize_transaction_id", ""
                        ),
                    }
                )
            if not context.get("prepare_persisted"):
                self._call_required_auto_module(
                    "prepare_operator_finalize",
                    dict(context),
                )
                context["prepare_persisted"] = True
            if not context.get("dataset_commit_succeeded"):
                context["writer_commit_attempted"] = True
                dataset_result = self.writer.commit_operator_finalized_sequence(
                    tag_code=context["tag_code"],
                    operator_note=context.get("operator_note", ""),
                    mean_dia=mean_dia,
                    std_dia=std_dia,
                    seq_hz=frequency,
                    um_per_pixel=scale,
                    transaction_id=context["operator_finalize_transaction_id"],
                    record_status=(
                        "step_boundary_operator_finalized"
                        if context.get("finalize_kind") == "step_boundary"
                        else "operator_early_finalized"
                    ),
                )
                context["dataset_commit_succeeded"] = True
                context["operator_finalize_dataset_result"] = (
                    dict(dataset_result) if isinstance(dataset_result, dict) else {}
                )
                context["recovery_retry_safe"] = True
            if not context.get("dataset_marker_persisted"):
                self._call_required_auto_module(
                    "mark_operator_finalize_dataset_committed",
                    dict(context),
                )
                context["dataset_marker_persisted"] = True
            completed_step = self._call_required_auto_module(
                "mark_operator_finalized",
                dict(context),
            )
        except Exception as exc:
            context["commit_started"] = False
            context["recovery_retry_safe"] = bool(
                context.get("dataset_commit_succeeded")
                or not context.get("writer_commit_attempted")
            )
            self._enter_finalize_recovery("operator_finalize_commit", exc)
            return False
        finalized_context = dict(context)
        self.early_finalize_context = {}
        basis_hold = self._return_to_runtime_basis_if_needed(completed_step, apply_pressure=False)
        if (
            finalized_context.get("finalize_kind") == "step_boundary"
            and not basis_hold
            and self.get_pressure_sequence_status().get("queued_steps", 0)
        ):
            self.auto_advance_pending = {
                "transition_from": finalized_context.get("transition_from"),
                "reason": "operator_confirmed_step_boundary",
            }
            self.auto_state = STATE_PROMPT_NEXT
            self.set_status_message('Step boundary recorded; automatically continuing to the next point in this group.', duration_sec=5.0)
        else:
            self.set_status_message(
                'Point retained with the operator label. Pressure remains at the confirmed run basis; awaiting manual continuation.',
                duration_sec=7.0,
            )
        return True

    def retry_operator_finalize_persistence(self):
        """Retry only when the transaction state proves no duplicate writer call."""

        context = self.early_finalize_context
        if not context or not context.get("recovery_retry_safe"):
            self.set_status_message(
                'Retained-point write outcome is uncertain; automatic retry is blocked. Reconcile the dataset first.',
                duration_sec=8.0,
            )
            return False
        self.intake_mode = "AUTO"
        self.auto_state = STATE_OPERATOR_FINALIZING
        context["commit_started"] = False
        return bool(self._try_complete_operator_finalize())

    def _enter_finalize_recovery(self, operation, exc):
        self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
        self.intake_mode = "AUTO_RECOVERY"
        committed = bool(self.early_finalize_context.get("dataset_commit_succeeded"))
        detail = (
            'Dataset committed; retry only plan finalization. Data will not be written again.'
            if committed
            else 'Data write outcome is unconfirmed. Available buffers and files are retained; reconcile before retrying.'
        )
        message = f'Retained-point finalization failed ({operation}）：{type(exc).__name__}: {exc}；{detail}'
        self.set_status_message(message, duration_sec=3600.0)
        print(f"\n[Builder] ❌ {message}")

    def _early_finalize_is_eligible(self):
        if str(self.intake_mode or "").upper() != "AUTO":
            return False
        if self.auto_state not in {
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
            STATE_RECORDING_STEADY,
        }:
            return False
        summary = self._call_auto_module("get_sequence_summary", default={})
        current = summary.get("current_step") if isinstance(summary, dict) else None
        if not isinstance(current, dict):
            return False
        mode = str(current.get("mode") or "").lower()
        metadata = dict(current.get("metadata") or {})
        if mode != "startup" and not (
            mode == "step" and metadata.get("pressure_sequence_mode") == STEP_SEQUENCE_MODE
        ):
            return False
        if summary.get("basis_confirmed") is not True:
            return False
        return self._required_recorders_are_active()

    def _timed_fallback_is_eligible(self):
        if self.active_completion_policy == COMPLETION_FIXED_DURATION:
            return False
        current = self.get_pressure_sequence_status().get("current_step") or {}
        if current.get("completion_policy") == COMPLETION_FIXED_DURATION:
            return False
        if str(self.intake_mode or "").upper() != "AUTO":
            return False
        if self.auto_state not in {STATE_WAIT_HARDWARE, STATE_WAIT_MICRO_STEADY}:
            return False
        view = self.get_generation_state_view_model()
        if str(view.get("phase") or "") not in {"active", "failed"}:
            return False
        if not str(view.get("selected_state_id") or view.get("active_state_id") or ""):
            return False
        return self._required_recorders_are_active()

    @staticmethod
    def _closed_step_action_label(segment, *, armed, returns_to_basis=False):
        if returns_to_basis:
            return 'NO DROP -> STOP LOOP' if armed else 'ARM LOOP END'
        labels = {
            SEGMENT_DESCEND_BOUNDARY: (
                "ARM LOWER BOUND",
                "NO DROP -> TURN UP",
            ),
            SEGMENT_ASCEND_CLOSURE: (
                "ARM ASCENT CHECK",
                "NO DROP -> NEXT UP",
            ),
            SEGMENT_DESCEND_RETURN: (
                "ARM RETURN CHECK",
                "NO DROP -> STOP LOOP",
            ),
        }
        pair = labels.get(str(segment), ("ARM STEP ACTION", "CONFIRM STEP ACTION"))
        return pair[1] if armed else pair[0]

    def _point_metadata_for_sequence_step(self, step):
        if step is None:
            return {}
        if isinstance(step, dict):
            source = dict(step)
            metadata = dict(source.get("metadata") or {})
        else:
            source = {
                "step_id": getattr(step, "step_id", ""),
                "mode": getattr(step, "mode", ""),
                "group_id": getattr(step, "group_id", ""),
                "requires_operator_confirmation": getattr(
                    step, "requires_operator_confirmation", True
                ),
                "completion_policy": getattr(
                    step, "completion_policy", COMPLETION_STEADY_STATE
                ),
                "condition_duration_sec": getattr(
                    step, "condition_duration_sec", None
                ),
                "step_purpose": getattr(step, "step_purpose", "measurement"),
                "acquisition_policy": getattr(
                    step, "acquisition_policy", "dataset_point"
                ),
            }
            metadata = dict(getattr(step, "metadata", {}) or {})
        summary = self._call_auto_module("get_sequence_summary", default={})
        summary = dict(summary) if isinstance(summary, dict) else {}
        return {
            **metadata,
            **({'automatic_liquid_path': dict(summary['automatic_liquid_path'])}
               if summary.get('automatic_liquid_path') else {}),
            "pressure_sequence_plan_id": str(summary.get("plan_id") or ""),
            "pressure_sequence_plan_study_kind": str(
                metadata.get('queue_source_study_kind', summary.get("study_kind")) or ""
            ),
            "pressure_sequence_source_template_plan_id": str(
                summary.get("source_template_plan_id") or ""
            ),
            "pressure_sequence_source_template_sha256": str(
                summary.get("source_template_sha256") or ""
            ),
            "pressure_sequence_workflow_profile_id": str(
                summary.get("workflow_profile_id") or ""
            ),
            "pressure_sequence_step_id": str(source.get("step_id") or ""),
            "pressure_sequence_builder_mode": str(source.get("mode") or ""),
            "pressure_sequence_group_id": str(source.get("group_id") or ""),
            "condition_completion_policy": str(
                source.get("completion_policy") or COMPLETION_STEADY_STATE
            ),
            "condition_duration_sec": source.get("condition_duration_sec"),
            "pressure_sequence_step_purpose": str(
                source.get("step_purpose") or "measurement"
            ),
            "pressure_sequence_acquisition_policy": str(
                source.get("acquisition_policy") or "dataset_point"
            ),
            "requires_operator_confirmation": bool(
                source.get("requires_operator_confirmation", True)
            ),
        }

    @staticmethod
    def _is_closed_hysteresis_step(step):
        return bool(
            step is not None
            and str(getattr(step, "mode", "") or "").lower() == "step"
            and (getattr(step, "metadata", {}) or {}).get("pressure_sequence_mode")
            == STEP_SEQUENCE_MODE
        )

    @staticmethod
    def _closed_step_returns_to_basis(summary, current):
        metadata = dict(current.get('metadata') or {})
        group = dict(summary.get('closed_hysteresis_group') or {})
        segment = str(metadata.get('segment_id') or '')
        return (
            (segment == SEGMENT_DESCEND_BOUNDARY and group.get('last_drop_target_mbar') is None)
            or segment == SEGMENT_DESCEND_RETURN
            or (segment == SEGMENT_ASCEND_CLOSURE
                and _required_float(metadata, 'stepped_target_mbar', 'closed-step metadata')
                >= _required_float(group, 'closure_target_mbar', 'closed-hysteresis group'))
        )

    def _closed_step_finalize_target(self, summary, current):
        metadata = dict(current.get("metadata") or {})
        group = dict(summary.get("closed_hysteresis_group") or {})
        segment = str(metadata.get("segment_id") or "")
        basis = (
            _required_float(current, "basis_oil_mbar", "closed-step basis"),
            _required_float(current, "basis_water_mbar", "closed-step basis"),
        )
        if self.scientific_mapping:
            basis = self._step_channel_targets(current, basis=True)
        stepped_name = str(group.get("stepped_logical_name") or metadata.get("stepped_logical_name") or "")
        fixed_name = str(group.get("fixed_logical_name") or metadata.get("fixed_logical_name") or "")
        step_value = float(group.get("step_mbar", 0.0) or 0.0)
        current_stepped = _required_float(
            metadata, "stepped_target_mbar", "closed-step metadata"
        )
        if LiveFlowController._closed_step_returns_to_basis(summary, current):
            return basis
        next_stepped = current_stepped + step_value
        if self.scientific_mapping or group.get("pressure_channel_configuration"):
            spec = ClosedHysteresisStepSpec.from_mapping(group)
            if self.scientific_mapping:
                return self._validate_channel_targets(spec.pressure_targets(next_stepped))
            return spec.pressure_pair(next_stepped)
        fixed_target = _required_float(
            group, "fixed_target_mbar", "closed-hysteresis group"
        )
        if fixed_name == "oil" and stepped_name == "water":
            return fixed_target, next_stepped
        if fixed_name == "water" and stepped_name == "oil":
            return next_stepped, fixed_target
        raise ValueError('Closed-loop hysteresis group lacks valid channel roles')

    @staticmethod
    def _boundary_observation_for_tag(tag, note):
        status = {
            "NO_DROPLET_GENERATION": BOUNDARY_NO_DROP_CONFIRMED,
            "BACKFLOW_OBSERVED": BOUNDARY_BACKFLOW_SUSPECTED,
        }.get(str(tag), "UNDECIDED")
        confirmed = status != "UNDECIDED"
        return {
            "decision_status": status,
            "decision_source": BOUNDARY_SOURCE_MANUAL,
            "observed_at": str(time.time()),
            "observation_duration_sec": None,
            "confidence": None,
            "evidence": str(note or tag),
            "operator_confirmed": confirmed,
            "automation_authorized": False,
        }

    def _append_custom_pressure_step_to_sequence(
        self, oil_mbar, water_mbar, note=""
    ) -> Any | None:
        """
        Preserve the old terminal next-pressure workflow while also recording
        that operator-entered pressure pair into the sequence plan/audit path.
        """
        if not self.is_automation_available():
            return None
        try:
            return self._call_auto_module(
                "append_custom_step",
                float(oil_mbar),
                float(water_mbar),
                str(note or ""),
                default=None,
            )
        except Exception:
            return None

    def _handle_auto_mode_key(self, state_for_key):
        allowed_states = {
            STATE_MANUAL_BALANCE,
            STATE_CONFIRM_BALANCE,
            STATE_PRE_CALIBRATION,
            STATE_CONFIRM_CALIBRATION,
            STATE_MANUAL_CAPTURE_READY,
            STATE_PROMPT_NEXT,
        }
        if state_for_key not in allowed_states:
            self.set_status_message('AUTO can be entered only from standby or manual mode.')
            print("\n[Builder] ⚠️ AUTO mode is unavailable in the current state.")
            return True

        if state_for_key in {
            STATE_MANUAL_BALANCE,
            STATE_CONFIRM_BALANCE,
            STATE_PRE_CALIBRATION,
        }:
            if callable(self.request_sequence_editor):
                try:
                    self.request_sequence_editor()
                except Exception as exc:
                    self.set_status_message(f'Pressure sequence editor unavailable: {exc}', duration_sec=5.0)
                    return True
                self.set_status_message(
                    'The sequence can be edited now; channel calibration is required before AUTO execution.',
                    duration_sec=5.0,
                )
                return True

        if not self.is_automation_available():
            reason = str(
                self._call_auto_module(
                    "get_unavailable_reason",
                    default='No AUTO module is available.',
                )
            )
            self.set_status_message(reason)
            print(f"\n[Builder] ⚠️ {reason}")
            return True

        pre_entry_summary = self.get_pressure_sequence_status()
        if pre_entry_summary.get("basis_hold_pending") is True:
            try:
                self._call_required_auto_module("resume_startup_basis_hold")
            except Exception as exc:
                self._enter_auto_recovery("resume_startup_basis_hold", exc)
                return True
            self.intake_mode = "AUTO"
            self.auto_state = STATE_STARTUP_BASIS_HOLD
            self.basis_pressure_ready = False
            basis_oil = _required_float(
                pre_entry_summary, "basis_hold_oil_mbar", "startup basis hold"
            )
            basis_water = _required_float(
                pre_entry_summary, "basis_hold_water_mbar", "startup basis hold"
            )
            self._arm_target(self._validate_channel_targets(pre_entry_summary.get("pressure_basis_mbar")) if self.scientific_mapping else (basis_oil, basis_water))
            self.set_status_message(
                'Run-basis wait restored; pressure must converge again before confirmation.',
                duration_sec=3600.0,
            )
            return True

        enter_context = {
            "state": self.auto_state,
            "manual_p_oil": self.manual_p_oil,
            "manual_p_water": self.manual_p_water,
            "intake_mode": self.intake_mode,
        }
        entered = bool(self._call_auto_module("enter", enter_context, default=False))
        if not entered:
            reason = str(
                self._call_auto_module(
                    "get_unavailable_reason",
                    default='The AUTO module rejected this activation request.',
                )
            )
            self.set_status_message(reason)
            print(f"\n[Builder] ⚠️ {reason}")
            return True

        self.intake_mode = "AUTO"
        mode_label = str(self._call_auto_module("get_mode_label", default="AUTO")).upper()
        summary = self.get_pressure_sequence_status()
        if int(summary.get("queued_steps", 0) or 0) <= 0 and not summary.get("current_step"):
            self._call_auto_module("exit", default=None)
            self.intake_mode = "MANUAL"
            if state_for_key in [STATE_CONFIRM_CALIBRATION, STATE_MANUAL_CAPTURE_READY]:
                self.enter_manual_capture_ready_state()
            self.set_status_message('No pressure sequence available; manual recording remains ready.', duration_sec=5.0)
            print("\n[Builder] ⚠️ No pressure sequence available; remaining in manual recording standby.")
            return True

        try:
            self._preflight_pressure_sequence_targets(summary)
        except Exception as exc:
            self._call_auto_module("exit", default=None)
            self.intake_mode = "MANUAL"
            message = f'Pressure sequence safety preflight failed: {exc}'
            self.set_status_message(message, duration_sec=6.0)
            print(f"\n[Builder] ⚠️ {message}")
            return True

        self.auto_state = STATE_AUTO_SEQUENCE_PREVIEW
        self.set_status_message(f'AUTO ready: {mode_label}; confirm the sequence to start.')
        print(f"\n[Builder] ✅ AUTO mode ready: {mode_label}")
        self._print_sequence_preview()
        return True

    def _preflight_pressure_sequence_targets(self, summary):
        """Validate every queued target before any row can become ACTIVE."""
        from automation_module.sequences.pressure_channel_configuration import channel_configuration_from_metadata, legacy_oil_water_configuration
        configuration = channel_configuration_from_metadata(summary)
        if self.scientific_mapping:
            if configuration.to_dict() != self.scientific_channel_configuration:
                raise PumpPressureSafetyError('Template channel configuration differs from confirmed run; return to Prepare')
        elif not legacy_oil_water_configuration(configuration):
            raise PumpPressureSafetyError('This legacy session cannot execute generic channels; use the production Prepare entry')
        total = max(
            1,
            int(summary.get("queued_steps", 0) or 0),
            int(summary.get("total_steps", 0) or 0),
        )
        preview = self._call_auto_module(
            "get_sequence_preview",
            total,
            default={},
        )
        steps = preview.get("steps", []) if isinstance(preview, dict) else []
        expected = int(preview.get("total_active_steps", 0) or 0) if isinstance(preview, dict) else 0
        if expected and len(steps) != expected:
            raise PumpPressureSafetyError(
                f"sequence preview is incomplete ({len(steps)}/{expected} rows)"
            )
        for item in steps:
            if not isinstance(item, dict):
                raise PumpPressureSafetyError("sequence preview contains an invalid row")
            if self.scientific_mapping:
                if (item.get('metadata') or {}).get('pressure_sequence_mode') == STEP_SEQUENCE_MODE:
                    group = dict((summary.get('closed_hysteresis_groups') or {}).get(item.get('group_id')) or {})
                    spec = ClosedHysteresisStepSpec.from_mapping(group)
                    # Validate the whole possible dynamic range, not just its
                    # single realized initial point. Physical limits stay authoritative.
                    self._validate_channel_targets(spec.pressure_targets(spec.closure_target_mbar))
                    assert spec.stepped_safe_min_mbar is not None
                    self._validate_channel_targets(spec.pressure_targets(spec.stepped_safe_min_mbar))
                self._step_channel_targets(item)
                self._step_channel_targets(item, basis=True)
            else:
                self.validate_pressure_pair_for_editor(item.get("target_oil_mbar"), item.get("target_water_mbar"))
            if item.get("acquisition_policy") == "dataset_point":
                self._experience_point_metadata(self._point_metadata_for_sequence_step(item),
                    self._step_channel_targets(item) if self.scientific_mapping else
                    {"oil": item.get("target_oil_mbar"), "water": item.get("target_water_mbar")})
                resolve_point_video_recording_policy(
                    self._point_metadata_for_sequence_step(item),
                    target_oil_mbar=float(item["target_oil_mbar"]),
                    target_water_mbar=float(item["target_water_mbar"]),
                )

    def _print_sequence_preview(self):
        preview = self._call_auto_module("get_sequence_preview", 12, default={})
        steps = preview.get("steps", []) if isinstance(preview, dict) else []
        total = int(preview.get("total_active_steps", 0) or 0) if isinstance(preview, dict) else 0
        print(f"[Builder] Pressure sequence preview: {total} pending points.")
        for item in steps:
            print(
                "  - "
                f"{item.get('index')}. {item.get('step_id')} "
                f"[{item.get('mode')}] "
                f"O:{float(item.get('target_oil_mbar', 0.0)):.0f} "
                f"W:{float(item.get('target_water_mbar', 0.0)):.0f}"
            )
        if total > len(steps):
            print(f"  ... {total - len(steps)} additional points omitted from the terminal preview.")
        print("[Builder] ENTER: start current sequence | C/ESC: cancel AUTO")

    def _current_pressure_context(self) -> dict[str, Any]:
        if self.scientific_mapping:
            return {'channel_targets_mbar': dict(self.scientific_targets),
                    'channel_actual_mbar': dict(self.scientific_actual), 'pressure_data_profile': 'channels-v1'}
        return {
            "oil_target_mbar": self.manual_p_oil,
            "water_target_mbar": self.manual_p_water,
            "oil_real_mbar": self.real_p_oil,
            "water_real_mbar": self.real_p_water,
        }

    def _log_droplet_to_writer(self, event_time, dia, tag, event=None):
        pressure_context = self._current_pressure_context()
        condition_snapshot = self.condition_timer.snapshot(float(event_time))
        unresolved = self.auto_state in {
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
        }
        pressure_context.update(
            {
                "pressure_group_assignment": (
                    "unresolved_transition_origin"
                    if unresolved
                    else "confirmed_current_group_recording_phase"
                ),
                "pressure_group_assignment_reason": (
                    "no_validated_previous_vs_current_origin_gate"
                    if unresolved
                    else "steady_or_operator_confirmed_recording_phase"
                ),
                "transition_elapsed_sec": (
                    max(0.0, float(event_time) - self.current_seq_start_monotonic)
                    if self.current_seq_start_monotonic > 0.0
                    else ""
                ),
                "condition_clock_elapsed_sec": condition_snapshot.get(
                    "elapsed_sec", ""
                ),
                "condition_clock_state": condition_snapshot.get("state", ""),
                "condition_clock_duration_sec": condition_snapshot.get(
                    "duration_sec", ""
                ),
            }
        )
        align_droplet = getattr(self.timeline_synchronizer, "align_droplet", None)
        if callable(align_droplet):
            droplet = getattr(event, "droplet", None)
            droplet_id = getattr(droplet, "id", None)
            resolve_id = getattr(self.writer, "next_point_droplet_id", None)
            if callable(resolve_id):
                droplet_id = resolve_id(droplet)
            if droplet_id is None:
                droplet_id = self.total_droplets
            alignment = cast(Any, align_droplet)(
                point_id=getattr(
                    self.writer,
                    "current_point_id",
                    getattr(self.writer, "current_seq_id", "POINT_UNKNOWN"),
                ),
                droplet_id=droplet_id,
                frame_id=getattr(event, "frame_id", None),
                timestamp_monotonic_ns=int(round(float(event_time) * 1_000_000_000.0)),
            )
            pressure_context.update(alignment.to_legacy_writer_context())
            if event is not None and isinstance(getattr(event, "meta", None), dict):
                event.meta["timeline_alignment"] = {
                    "valid": bool(alignment.valid),
                    "reason": alignment.reason,
                    "pressure_sample_id": alignment.pressure_sample_id,
                    "timeline_path": alignment.timeline_path,
                }
        if event is not None and isinstance(getattr(event, "meta", None), dict):
            event.meta["pressure_group_assignment"] = pressure_context[
                "pressure_group_assignment"
            ]
        try:
            self.writer.log_droplet(
                event_time,
                dia,
                tag,
                pressure_context=pressure_context,
                event_context=event,
                provenance_context=(
                    self.generation_state_selector.current_context()
                    if self.generation_state_selector is not None
                    else {}
                ),
            )
        except TypeError:

            # three-argument shape. Keep them compatible while real writer gets
            # pressure context.
            self.writer.log_droplet(event_time, dia, tag)
        if self.active_completion_policy == COMPLETION_FIXED_DURATION:
            formatter = getattr(self.writer, "format_fixed_batch", None)
            if callable(formatter):
                formatter()

    def _handle_record_key(self, raw_frame):
        if self.auto_state in [
            STATE_WAIT_HARDWARE,
            STATE_WAIT_MICRO_STEADY,
            STATE_RECORDING_STEADY,
            STATE_MANUAL_RECORDING,
        ]:
            self.is_marking_event = not self.is_marking_event
            current_t = time.strftime("%H:%M:%S")
            if self.is_marking_event:
                self.writer.mark_event(f"Start:{current_t}")
            else:
                self.writer.mark_event(f"End:{current_t}")
            return

        if self.recorder_ui.is_recording or self.recorder_raw.is_recording:
            if self.recorder_ui.is_recording:
                self.recorder_ui.stop()

            final_raw_name = None
            if self.recorder_raw.is_recording:
                final_raw_name = self.recorder_raw.stop()

            if final_raw_name:
                self.writer.link_video(final_raw_name)
            return

        ts = time.strftime("%H%M%S")
        self.start_dual_recording(
            f"manual_UI_O{int(self.manual_p_oil)}_W{int(self.manual_p_water)}_{ts}.mp4",
            f"manual_RAW_live_O{int(self.manual_p_oil)}_W{int(self.manual_p_water)}_{ts}.mp4",
            raw_frame,
            "manual",
        )

    def _handle_manual_balance_key(self, key):
        if self.scientific_mapping:
            return False
        if key in [ord("u"), ord("U")]:
            if self.pulse_oil_end_time == 0:
                self.pre_pulse_oil_target = self.manual_p_oil
                target = self.manual_p_oil + self.pulse_delta_mbar
                if self._apply_single_pressure("oil", target):
                    self.pulse_oil_end_time = time.monotonic() + self.pulse_duration_sec
            return True

        if key in [ord("i"), ord("I")]:
            if self.pulse_water_end_time == 0:
                self.pre_pulse_water_target = self.manual_p_water
                target = self.manual_p_water + self.pulse_delta_mbar
                if self._apply_single_pressure("water", target):
                    self.pulse_water_end_time = time.monotonic() + self.pulse_duration_sec
            return True

        if key == 13:
            self.auto_state = STATE_CONFIRM_BALANCE
            return True

        if key == ord("o"):
            self._apply_single_pressure("oil", self.manual_p_oil + self.step_coarse)
            return True

        if key == ord("O"):
            self._apply_single_pressure("oil", self.manual_p_oil + self.step_fine)
            return True

        if key == ord("l"):
            self._apply_single_pressure("oil", max(0.0, self.manual_p_oil - self.step_coarse))
            return True

        if key == ord("L"):
            self._apply_single_pressure("oil", max(0.0, self.manual_p_oil - self.step_fine))
            return True

        if key == ord("w"):
            self._apply_single_pressure("water", self.manual_p_water + self.step_coarse)
            return True

        if key == ord("W"):
            self._apply_single_pressure("water", self.manual_p_water + self.step_fine)
            return True

        if key == ord("s"):
            self._apply_single_pressure("water", max(0.0, self.manual_p_water - self.step_coarse))
            return True

        if key == ord("S"):
            self._apply_single_pressure("water", max(0.0, self.manual_p_water - self.step_fine))
            return True

        return False

    def _call_required_auto_module(self, method_name, *args) -> Any:
        """Call a state-changing AUTO operation without hiding persistence failures."""

        method = getattr(self.auto_module, method_name, None)
        if not callable(method):
            raise RuntimeError(f"AUTO module is missing required operation: {method_name}")
        return method(*args)

    def _enter_auto_recovery(self, operation, exc, *, recording_stop_error=None):
        """Stop acquisition-side effects and block AUTO after a critical mutation fails."""

        storage_handler = getattr(self, "storage_failure_handler", None)
        if isinstance(exc, OSError) and callable(storage_handler):
            storage_handler(exc)
            return

        # Non-point recording failures must request zero before any disk/video
        # cleanup. Keep normal scientific recovery behavior outside this path.
        non_point = self.non_point_control_active
        zero_error = None
        if non_point:
            self.auto_advance_pending = {}
            self.pulse_oil_end_time = self.pulse_water_end_time = 0.0
            try:
                if not self._apply_control_stop_target(self._zero_target()):
                    zero_error = 'zero command not accepted; valid zero readback still required'
            except Exception as zero_exc:
                zero_error = f'{type(zero_exc).__name__}: {zero_exc}'
        self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
        self.intake_mode = "AUTO_RECOVERY"
        self.auto_advance_pending = {}
        self.auto_recovery_cleanup_pending = True
        condition_timer = getattr(self, "condition_timer", None)
        stop_timer = getattr(condition_timer, "stop", None)
        if callable(stop_timer):
            stop_timer()
        control_context = getattr(self, "control_sequence_context", None)
        if isinstance(control_context, dict):
            control_context.clear()
        else:
            self.control_sequence_context = {}
        cleanup_errors = [zero_error] if zero_error else []
        try:
            if recording_stop_error is not None:
                raise recording_stop_error
            self.stop_active_recording(link_raw_video=False)
        except Exception as cleanup_exc:
            cleanup_errors.append(f"recording stop: {cleanup_exc}")
        else:
            try:
                if not non_point:
                    self.writer.abort_sequence()
            except Exception as cleanup_exc:
                cleanup_errors.append(f"writer abort: {cleanup_exc}")
            else:
                self.auto_recovery_cleanup_pending = False
        recovery_audit = getattr(
            getattr(self, "auto_module", None),
            "record_current_step_evidence",
            None,
        )
        if callable(recovery_audit):
            try:
                recovery_audit(
                    "auto_recovery_entered",
                    {
                        "operation": str(operation or ""),
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "cleanup_errors": list(cleanup_errors),
                    },
                )
            except Exception as audit_exc:
                cleanup_errors.append(
                    f"recovery audit: {type(audit_exc).__name__}: {audit_exc}"
                )
        self.auto_state = STATE_AUTO_RECOVERY_REQUIRED
        self.intake_mode = "AUTO_RECOVERY"
        detail = f"{type(exc).__name__}: {exc}"
        if cleanup_errors:
            detail += " | cleanup: " + "; ".join(cleanup_errors)
        message = f'AUTO operation failed; review recovery before continuing ({operation}): {detail}'
        self.set_status_message(message, duration_sec=3600.0)
        print(f"\n[Builder] ❌ {message}")

    def _call_auto_module(self, method_name, *args, default=None) -> Any:
        """Best-effort boundary for optional display/read-only AUTO capabilities."""
        method = getattr(self.auto_module, method_name, None)
        if not callable(method):
            return default
        try:
            return method(*args)
        except Exception:
            return default
