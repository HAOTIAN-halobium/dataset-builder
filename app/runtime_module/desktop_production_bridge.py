"""Thin production projections for the Desktop Qt presentation.

This module converts already-authoritative runtime state into UI contracts. It
does not call hardware, execute pressure plans, record frames or write data.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from automation_module.sequences.pressure_channel_configuration import (
    PressureChannelConfiguration,
)
from contracts_module.hardware_backend_contract import PumpChannelDescriptor
from runtime_module.ui_context_builder import FixedWindowDisplay
from runtime_module.prepare_configuration import (
    PREPARE_REQUEST_SCHEMA,
    PrepareConfigurationSession,
    PrepareReceipt,
)
from ui_module.live_run_snapshot import (
    LIVE_RUN_SNAPSHOT_SCHEMA,
    project_generation_state_view_model,
    project_pressure_channels,
)


def build_prepare_request_for_live_run(
    *,
    run_request: Any,
    channel_configuration: PressureChannelConfiguration | None,
    physical_channels: Mapping[str, int],
    pressure_template_path: str = "",
) -> dict[str, Any]:
    """Represent the parent-approved configuration without discovering hardware."""

    envelope = getattr(run_request, "pump_run_envelope_mbar", None)
    envelope_payload = (
        None
        if envelope is None
        else {"min_mbar": float(envelope[0]), "max_mbar": float(envelope[1])}
    )
    selections = {
        "camera": getattr(run_request, "camera_adapter_selection", None),
        "pressure": getattr(run_request, "pressure_adapter_selection", None),
    }
    hardware_adapters = {
        key: selection.to_dict()
        for key, selection in selections.items()
        if selection is not None
    }
    hardware_capabilities = {
        key: selection.capability_evidence.to_dict()
        for key, selection in selections.items()
        if selection is not None
    }
    pressure_selection = selections.get("pressure")
    capability_indices = (
        ()
        if pressure_selection is None
        else pressure_selection.capability_evidence.physical_channel_indices
    )
    return {
        "schema_version": PREPARE_REQUEST_SCHEMA,
        "available_physical_channels": sorted(
            {
                int(index)
                for index in (capability_indices or physical_channels.values())
            }
        ),
        "hardware_capabilities": hardware_capabilities,
        "values": {
            "output_root": str(getattr(run_request, "output_dir", "")),
            "channel_width_um": float(
                getattr(run_request, "channel_width_um", 0.0)
            ),
            "channel_height_um": float(
                getattr(run_request, "channel_height_um", 0.0)
            ),
            "generation_direction": str(
                getattr(run_request, "generation_direction", "")
            ),
            "pressure_template_path": str(pressure_template_path or ""),
            "pressure_channel_configuration": (
                None
                if channel_configuration is None
                else channel_configuration.to_dict()
            ),
            "physical_channels": {
                str(key): int(value) for key, value in physical_channels.items()
            },
            "pressure_envelope_mbar": envelope_payload,
            "checklist": {},
            "chip_roi_summary": {
                "profile_id": str(
                    getattr(run_request, "chip_geometry_profile_id", "") or ""
                ),
                "status": "deferred_to_runtime_preflight",
            },
            "hardware_adapters": hardware_adapters,
            "value_sources": {
                "output_root": "run_confirmed",
                "channel_width_um": "run_confirmed",
                "channel_height_um": "run_confirmed",
                "generation_direction": "run_confirmed",
                "pressure_template_path": "run_confirmed",
                "pressure_channel_mapping": "run_confirmed",
                "pressure_envelope_mbar": "run_confirmed",
                "run_checklist": "parent_runtime_admission",
                "chip_roi_summary": "runtime_preflight_deferred",
                "hardware_adapters": "run_confirmed",
            },
        },
    }


def build_production_prepare_session(
    *,
    run_request: Any,
    channel_configuration: PressureChannelConfiguration | None,
    physical_channels: Mapping[str, int],
    config_path: str | Path,
    pressure_template_path: str = "",
) -> PrepareConfigurationSession:
    """Create the editable Qt authority before any device is constructed."""

    selections = {
        "camera": getattr(run_request, "camera_adapter_selection", None),
        "pressure": getattr(run_request, "pressure_adapter_selection", None),
    }
    if any(selection is None for selection in selections.values()):
        raise ValueError("production Prepare requires camera and pressure selections")
    request = build_prepare_request_for_live_run(
        run_request=run_request,
        channel_configuration=channel_configuration,
        physical_channels=physical_channels,
        pressure_template_path=pressure_template_path,
    )
    return PrepareConfigurationSession.from_request(request, config_path=config_path)


def apply_prepare_receipt_to_live_run_request(
    run_request: Any,
    receipt: PrepareReceipt,
) -> Any:
    """Return the parent request represented by one confirmed Prepare receipt."""

    selections = dict(receipt.draft.hardware_adapters)
    camera = selections.get("camera")
    pressure = selections.get("pressure")
    if camera is None or pressure is None:
        raise ValueError("confirmed Prepare receipt requires camera and pressure adapters")
    updated = replace(
        run_request,
        channel_width_um=float(receipt.draft.channel_width_um),
        channel_height_um=float(receipt.draft.channel_height_um),
        generation_direction=str(receipt.draft.generation_direction),
        output_dir=str(receipt.draft.output_root),
        camera_adapter_selection=camera,
        pressure_adapter_selection=pressure,
    )
    return updated.with_pump_selection(
        dict(receipt.draft.physical_channels),
        receipt.draft.pressure_envelope_mbar,
    )


def _recording_state(active: bool) -> dict[str, Any]:
    return {
        "active": bool(active),
        "state": "recording" if active else "standby",
        "path": None,
        "queue": None,
        "queue_high_water": None,
        "dropped": 0,
        "errors": 0,
        "failed": False,
    }


def _runtime_recording_state(
    recording: Mapping[str, Any],
    prefix: str,
    *,
    active_fallback: bool,
    requested: bool = True,
) -> dict[str, Any]:
    active_value = recording.get(f"{prefix}_active")
    active = bool(active_fallback if active_value is None else active_value)
    if not requested and not active:
        return {"active": False, "requested": False, "state": "not_requested",
                "path": None, "failed": False, "errors": None,
                "status_scope": "current_selection"}
    state = recording.get(f"{prefix}_state")
    return {
        "active": active,
        "requested": requested,
        "state": str(state or ("recording" if active else "standby")),
        "path": recording.get(f"{prefix}_path"),
        "queue": recording.get(f"{prefix}_queue"),
        "queue_high_water": recording.get(f"{prefix}_queue_high_water"),
        "dropped": recording.get(f"{prefix}_dropped"),
        "errors": recording.get(f"{prefix}_errors"),
        "failed": bool(recording.get(f"{prefix}_failed", False)),
        "status_scope": str(recording.get(f"{prefix}_status_scope") or "unavailable"),
    }


def _command(
    command_id: str,
    available: bool,
    reason: str,
    *,
    guard_state: str = "none",
) -> dict[str, Any]:
    return {
        "command_id": command_id,
        "available": bool(available),
        "reason": str(reason),
        "guard_state": str(guard_state),
        "pending_command_id": None,
    }


class ProductionLiveRunSnapshotBuilder:
    """Monotonic projector from the existing live UI context."""

    def __init__(
        self,
        *,
        run_id: str,
        output_root: str,
        pressure_template_path: str,
        channel_configuration: PressureChannelConfiguration,
        physical_channels: Mapping[str, int],
        pump_mode: str,
        pressure_channel_descriptors: Sequence[PumpChannelDescriptor] = (),
        initial_revision: int = 0,
    ) -> None:
        self._revision = max(0, int(initial_revision))
        self.fixed_window = FixedWindowDisplay()
        self._run_id = str(run_id or "")
        self._output_root = str(output_root or "")
        self._pressure_template_path = str(pressure_template_path or "")
        self._channel_configuration = channel_configuration
        self._physical_channels = {
            str(key): int(value) for key, value in physical_channels.items()
        }
        self._pump_mode = str(pump_mode or "")
        self._pressure_channel_descriptors = tuple(pressure_channel_descriptors)

    def build(
        self,
        ui_context: Mapping[str, Any],
        *,
        operator_controls: Mapping[str, Any] | None = None,
        frame_age_sec: float | None = None,
        presentation_health: Mapping[str, Any] | None = None,
        terminal_state: str = "running",
        terminal_receipt_path: str | None = None,
        structured_evidence_path: str | None = None,
        resource_release_state: str = "not_requested",
        faults: list[Mapping[str, Any]] | None = None,
        receipt_status: Mapping[str, Any] | None = None,
        lifecycle_status: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._revision += 1
        data = dict(ui_context)
        runtime_status = dict(data.get("runtime_status") or {})
        acquisition_status = dict(runtime_status.get("acquisition") or {})
        vision_status = dict(runtime_status.get("vision") or {})
        recording_status = dict(runtime_status.get("recording") or {})
        receipt = dict(receipt_status or {})
        lifecycle = dict(lifecycle_status or {})
        sequence = dict(data.get("pressure_sequence") or {})
        generation = dict(data.get("generation_state") or {})
        calibration = dict(data.get("calibration_workspace") or {})
        controls = dict(operator_controls or {})
        timer = dict(sequence.get("condition_timer") or {})
        current_step = dict(sequence.get("current_step") or {})
        next_step = dict(sequence.get("next_step") or {})
        workflow = dict(data.get("workflow_state") or {})

        actuals: dict[str, float | None] = {}
        targets: dict[str, float | None] = {}
        for channel in self._channel_configuration.channels:
            role = str(channel.runtime_role or "")
            if role == "oil":
                actuals[channel.channel_id] = data.get("real_o")
                targets[channel.channel_id] = data.get("target_o")
            elif role == "water":
                actuals[channel.channel_id] = data.get("real_w")
                targets[channel.channel_id] = data.get("target_w")
            else:
                actuals[channel.channel_id] = None
                targets[channel.channel_id] = None
        descriptors_by_index = {
            descriptor.physical_index: descriptor
            for descriptor in self._pressure_channel_descriptors
            if descriptor.physical_index is not None
        }
        if data.get('channel_targets_mbar'):
            targets = dict(data['channel_targets_mbar'])
            actuals = dict(data.get('channel_actual_mbar') or {})
        runtime_channels = []
        for channel in self._channel_configuration.channels:
            physical_index = self._physical_channels.get(channel.channel_id)
            descriptor = (
                descriptors_by_index.get(physical_index)
                if physical_index is not None
                else None
            )
            runtime_channels.append(
                {
                    "logical_id": channel.channel_id,
                    "physical_index": physical_index,
                    "physical_channel_id": (
                        descriptor.channel_id if descriptor is not None else ""
                    ),
                    "physical_name": (
                        descriptor.display_name if descriptor is not None else ""
                    ),
                    "controller_id": (
                        descriptor.controller_id if descriptor is not None else ""
                    ),
                    "target": targets.get(channel.channel_id),
                    "actual": actuals.get(channel.channel_id),
                    "execution_supported": bool(
                        channel.channel_id in self._physical_channels
                    ),
                }
            )
        pressure_channels = project_pressure_channels(
            self._channel_configuration,
            runtime_channels,
        )

        early = dict(controls.get("operator_finalize") or {})
        timed = dict(controls.get("operator_timed_fallback") or {})
        emergency = dict(controls.get("emergency_stop") or {})
        emergency_reason = dict(controls.get("emergency_stop_reason") or {})
        generation_projection = project_generation_state_view_model(generation)
        can_select = bool(generation.get("can_select"))
        can_confirm = bool(generation.get("can_confirm"))
        can_cancel = bool(generation.get("can_cancel_switch"))
        state_value = workflow.get("state_value", data.get("state"))
        state_name = str(
            workflow.get("state_name")
            or workflow.get("state_label")
            or state_value
            or "unknown"
        )
        intake_auto = str(data.get("intake_mode") or "").upper().startswith("AUTO")
        confirm_available = bool(
            controls.get(
                "sequence_confirm_eligible",
                intake_auto
                and sequence.get("execution_phase") in {"preview", "prompt_next"},
            )
        )
        terminate_available = bool(
            controls.get(
                "sequence_terminate_eligible",
                intake_auto and sequence.get("active"),
            )
        )
        manual_capture_available = bool(
            controls.get(
                "manual_capture_eligible",
                "MANUAL_CAPTURE_READY" in state_name.upper() or state_value == 2,
            )
        )
        emergency_available = bool(emergency.get("eligible", False))
        emergency_armed = bool(emergency.get("cover_armed", False))
        load_sequence_available = bool(
            sequence.get("can_load_template") and controls.get("sequence_load_eligible", False)
        )
        # Prompt-next is also used after the final point. The state alone
        # cannot prove that there is a pending point to confirm.
        confirm_available = confirm_available and bool(current_step or next_step or sequence.get("basis_hold"))
        basis_confirmation_required = bool(
            sequence.get("basis_confirmation_required")
        )
        basis_confirmation_available = bool(
            basis_confirmation_required
            and sequence.get("basis_reconfirm_allowed")
            and not sequence.get("active")
        )
        preview_control = dict(controls.get("sequence_preview") or {})
        startup_block_reason = str(preview_control.get("reason") or sequence.get("startup_block_reason") or "")
        run_setup_available = bool(sequence.get("total_steps")) and not bool(sequence.get("active") or sequence.get("terminated"))
        start_auto_available = bool(
            int(sequence.get("total_steps") or 0) > 0
            and not sequence.get("active")
            and not sequence.get("terminated")
            and not startup_block_reason
            and bool(preview_control.get("eligible", False))
            and (
                not basis_confirmation_required
                or sequence.get("basis_confirmed") is True
            )
        )

        measurement = {
            "available": bool(data.get("measurement_available", False))
            and isinstance(data.get("metrics_mean"), (int, float))
            and data["metrics_mean"] > 0,
            "frame_id": data.get("measurement_frame_id"),
            "count": int(data.get("drops_count") or 0),
            "target_count": int(data.get("target_count") or 0),
            "cumulative_count": data.get("metrics_total"),
            "mean": data.get("metrics_mean"),
            "std": data.get("metrics_std"),
            "frequency_hz": data.get("metrics_hz"),
            "unit": str(data.get("metrics_unit") or "px"),
            "scale_um_per_px": data.get("scale_um_per_px"),
            "current_tag": str(data.get("current_tag") or ""),
        }
        fixed = data.get("fixed_measurement")
        if fixed is not None:
            measurement.update(fixed)
            active = bool(
                fixed["running"] and data.get("measurement_available")
                and data.get("vision_counting_available") and not data.get("camera_stale")
            )
            measurement["available"] = active and fixed["recent_count"] > 0
            measurement["no_recent_counts"] = active and fixed["recent_count"] == 0
            if not active:
                measurement.update(frequency_hz=None, mean=None, std=None)
        elif "fixed_measurement" in data and sequence.get("condition_completion_policy") == "fixed_duration":
            # Between points the writer no longer owns the preceding sample.
            measurement.update(available=False, frequency_hz=None, mean=None, std=None, cumulative_count=None)
        camera_info = dict(data.get("camera_info") or {})
        camera_mode = str(camera_info.get("source") or data.get("camera_source") or "")
        camera_simulated = bool(camera_info.get("synthetic")) or camera_mode.lower() in {"synthetic", "simulated"}
        effective_mode = self._pump_mode
        if camera_mode and not camera_simulated and self._pump_mode.upper() == "SIMULATED":
            effective_mode = "REAL CAMERA · SIMULATED PRESSURE"
        camera_stale = acquisition_status.get("stale", data.get("camera_stale"))
        camera_running = acquisition_status.get("running")
        source_path = str(sequence.get("source_template_path") or self._pressure_template_path)
        has_plan = bool(sequence.get("total_steps"))
        health = dict(presentation_health or {})
        return {
            "schema_version": LIVE_RUN_SNAPSHOT_SCHEMA,
            "revision": self._revision,
            "captured_monotonic_sec": time.monotonic(),
            "captured_wall_time_local": datetime.now().astimezone().isoformat(),
            "identity": {
                "run_id": self._run_id,
                "project_name": Path(self._output_root).name or "Dataset Builder",
                "output_root": self._output_root,
                "application_version": "Desktop",
                "edition": "instrument_candidate",
                "effective_mode": effective_mode,
            },
            "workflow": {
                "stage": "run",
                "state_value": state_value,
                "state_name": state_name,
                "intake_mode": str(data.get("intake_mode") or ""),
                "automation_status": str(data.get("automation_status") or ""),
                "status_message": str(data.get("status_message") or ""),
                "blocking_reason": None,
            },
            "hardware": {
                "camera": {
                    "source": str(data.get("camera_source") or ""),
                    "device_identity": str(camera_info.get("device_id") or camera_info.get("serial_number") or ""),
                    "mode": camera_mode,
                    "is_simulated": camera_simulated,
                    "running": camera_running,
                    "stale": camera_stale,
                    "health_state": acquisition_status.get("health_state", "not_reported"),
                    "requested_fps": None,
                    "delivery_fps": data.get("camera_fps"),
                },
                "pump": {
                    "mode": self._pump_mode,
                    "connected": not bool(data.get("pump_is_offline", False)),
                    "offline": bool(data.get("pump_is_offline", False)),
                    "mapping_confirmed": bool(self._physical_channels),
                    "channels": pressure_channels,
                },
            },
            "plan": {
                "emergency_stop_reason": emergency_reason,
                "template_path": source_path,
                "schema_version": sequence.get("schema_version") if has_plan else None,
                "plan_id": str(sequence.get("plan_id") or ""),
                "validation_state": "loaded_runtime_plan" if has_plan else "no_plan",
                "compatibility_state": "startup_conditions_pending" if has_plan and startup_block_reason else "admitted_runtime_plan" if has_plan and sequence.get("active") else "runtime_preview_available" if start_auto_available else "not_evaluated",
                "entered": bool(sequence.get("active")),
                "active": bool(sequence.get("active")),
                "execution_phase": str(sequence.get("execution_phase") or ""),
                "queued_steps": int(sequence.get("queued_steps") or 0),
                "total_steps": int(sequence.get("total_steps") or 0),
                "current_step": current_step or None,
                "next_step": next_step or None,
                "decision_waiting": bool(sequence.get("decision_waiting")),
                "decision_wait_elapsed_sec": sequence.get("decision_wait_elapsed_sec"),
                "decision_hold_targets": dict(sequence.get("decision_hold_targets") or {}),
                "steps": [
                    dict(item)
                    for item in list(sequence.get("steps") or [])
                    if isinstance(item, Mapping)
                ],
                "can_load_template": load_sequence_available,
                "template_load_warning": str(sequence.get("template_load_warning") or ""),
                "timed_observation_sec": timed.get("duration_sec", 360),
                "startup_block_reason": startup_block_reason,
                "manual_priming_required": bool(sequence.get("manual_priming_required")),
                "automatic_liquid_path": dict(sequence.get("automatic_liquid_path") or {}),
                "manual_priming_confirmed": bool(sequence.get("manual_priming_confirmed")),
                "manual_priming_confirmed_at": str(sequence.get("manual_priming_confirmed_at") or ""),
                "basis_confirmation_required": basis_confirmation_required,
                "basis_hold": bool(sequence.get("basis_hold")),
                "basis_reconfirm_allowed": bool(
                    sequence.get("basis_reconfirm_allowed")
                ),
                "auto_advance_enabled": bool(
                    sequence.get("auto_advance_enabled")
                ),
                "basis": {
                    **({"target_pressures_mbar": dict(sequence["pressure_basis_mbar"])}
                       if isinstance(sequence.get("pressure_basis_mbar"), Mapping) else {}),
                    "confirmed": bool(sequence.get("basis_confirmed")),
                    "targets": [
                        {
                            "logical_id": channel.channel_id,
                            "value": (
                                sequence.get("basis_oil_mbar")
                                if channel.runtime_role == "oil"
                                else sequence.get("basis_water_mbar")
                                if channel.runtime_role == "water"
                                else None
                            ),
                            "unit": "mbar",
                        }
                        for channel in self._channel_configuration.channels
                    ],
                    "pressure_ready": bool(sequence.get("basis_pressure_ready")),
                },
                "completion": {
                    "policy": str(sequence.get("condition_completion_policy") or ""),
                    "state": str(timer.get("state") or ""),
                    "elapsed_sec": timer.get("elapsed_sec"),
                    "required_sec": timer.get("duration_sec", timer.get("required_sec")),
                    "readiness": {
                        "pressure_ready": bool(
                            dict(sequence.get("pressure_condition_clock") or {}).get("pressure_ready")
                            or generation.get("pressure_ready")
                            or sequence.get("basis_pressure_ready")
                        ),
                        "measurement_count": measurement["count"],
                        "measurement_target": measurement["target_count"],
                    },
                },
                "pressure_condition_clock": dict(
                    sequence.get("pressure_condition_clock") or {}
                ),
                "manual_capture_rearm": bool(controls.get("manual_capture_rearm")),
                "operator_finalize": {
                    "eligible": bool(early.get("eligible")),
                    "pending": bool(early.get("pending")),
                    "awaiting_tag": bool(early.get("awaiting_tag")),
                    "tag_submitted": bool(early.get("tag_submitted")),
                    "recovery": bool(early.get("recovery")),
                    "retry_safe": bool(early.get("retry_safe")),
                    "mode_label": str(early.get("mode_label") or ""),
                    "button_label": str(early.get("button_label") or ""),
                    "action_targets_mbar": dict(early.get("action_targets_mbar") or {}),
                    "action_target_error": str(early.get("action_target_error") or ""),
                    "tag_options": [
                        dict(item)
                        for item in list(early.get("tag_options") or [])
                        if isinstance(item, Mapping)
                    ],
                },
            },
            "acquisition": {
                "frame_id": int(data.get("frame_id") or 0),
                "frame_age_sec": frame_age_sec if frame_age_sec is not None else acquisition_status.get("frame_age_sec"),
                "acquisition_fps": data.get("acquisition_fps"),
                "main_consumed_fps": data.get("fps"),
                "buffer_size": acquisition_status.get("buffer_size"),
                "buffer_capacity": acquisition_status.get("buffer_capacity"),
                "buffer_overwrites": acquisition_status.get("buffer_overwrites"),
                "none_frames": acquisition_status.get("none_frames"),
                "exceptions": acquisition_status.get("exceptions"),
            },
            "vision": {
                "running": vision_status.get("running"),
                "analysis_fps": vision_status.get("fps"),
                "plugin": str(
                    vision_status.get("plugin")
                    or data.get("steady_state_cartridge")
                    or ""
                ),
                "profile": "",
                "counting_available": bool(data.get("vision_counting_available")),
                "regime_available": bool(data.get("vision_regime_available")),
                "tuning_available": bool(data.get("vision_tuning_available")),
                "measurement": measurement,
                "calibration": calibration,
                "generation_label": generation_projection,
            },
            "recording": {
                "ui": _runtime_recording_state(
                    recording_status,
                    "ui",
                    active_fallback=bool(data.get("ui_recording")),
                    requested=(data.get("recording_streams") or {}).get("ui", True),
                ),
                "raw": _runtime_recording_state(
                    recording_status,
                    "raw",
                    active_fallback=bool(data.get("raw_recording")),
                    requested=(data.get("recording_streams") or {}).get("raw", True),
                ),
                "buffer": _recording_state(bool(data.get("buffer_recording"))),
            },
            "presentation_health": {
                "ui_fps": health.get("ui_fps"),
                "last_present_age_sec": health.get("last_present_age_sec"),
                "stalls": int(health.get("stalls") or 0),
                "surface_state": str(health.get("surface_state") or "running"),
                "ep_runtime_notice": dict(data.get("ep_runtime_notice") or {}),
            },
            "evidence": {
                "terminal_state": str(terminal_state),
                "terminal_receipt_path": (
                    terminal_receipt_path
                    or receipt.get("terminal_receipt_path")
                ),
                "human_receipt_path": receipt.get("human_receipt_path"),
                "structured_evidence_path": (
                    structured_evidence_path
                    or receipt.get("structured_evidence_ref")
                ),
                "completed_phases": list(receipt.get("completed_phases") or []),
                "last_completed_stage": str(
                    receipt.get("last_completed_stage") or ""
                ),
                "artifacts": [
                    dict(item)
                    for item in list(receipt.get("artifacts") or [])
                    if isinstance(item, Mapping)
                ],
                "resource_release_state": str(
                    lifecycle.get("state")
                    or resource_release_state
                ),
                "owned_resources": list(lifecycle.get("owned_resources") or []),
            },
            "runtime_status": runtime_status,
            "faults": [
                dict(item)
                for item in list(
                    faults
                    if faults is not None
                    else runtime_status.get("faults") or []
                )
                if isinstance(item, Mapping)
            ],
            "commands": [
                _command(
                    "application.request_controlled_exit",
                    True,
                    "Requests the parent-owned controlled cleanup path",
                ),
                _command(
                    "plan.load_pressure_sequence",
                    load_sequence_available,
                    "Load or replace the template before this run starts"
                    if load_sequence_available
                    else str(sequence.get("template_load_block_reason") or "Return to idle Live preparation before loading a template"),
                ),
                _command(
                    "plan.confirm_startup_basis",
                    basis_confirmation_available,
                    "Loaded sequence requires this run's explicit basis confirmation"
                    if basis_confirmation_available
                    else "Run-basis confirmation is unavailable or already locked",
                ),
                _command(
                    "plan.confirm_manual_priming",
                    run_setup_available and bool(sequence.get("manual_priming_required")) and not bool(sequence.get("liquid_path_ready")),
                    "Record this run's operator liquid-path confirmation; no pressure is applied",
                ),
                _command(
                    "plan.set_auto_advance_enabled",
                    run_setup_available,
                    "Authorize automatic transitions for this run; required per-step confirmations remain",
                ),
                _command(
                    "plan.cancel_preview",
                    bool(preview_control.get("active")),
                    "Cancel preview without applying pressure",
                ),
                _command("run.restore_preparation", bool(dict(controls.get("restore_preparation") or {}).get("eligible")), "Recheck recovery and return to run preparation; no pressure is applied"),
                _command(
                    "plan.start_auto",
                    start_auto_available,
                    "Loaded sequence and run basis are ready for AUTO preview"
                    if start_auto_available
                    else startup_block_reason or "Load a sequence and complete run preparation",
                ),
                _command(
                    "plan.confirm_current_step",
                    confirm_available,
                    "Current sequence state accepts confirmation"
                    if confirm_available
                    else "No confirmable pressure-sequence step",
                ),
                _command(
                    "run.confirm_calibration",
                    bool(calibration.get("candidate_available"))
                    and bool(calibration.get("action_available")),
                    "Confirm the candidate calibration before capture",
                ),
                _command(
                    "run.cancel_calibration",
                    str(calibration.get("phase")) in {"collecting", "preview"},
                    "Discard the candidate; CALIBRATE starts another attempt",
                ),
                _command(
                    "run.open_calibration_workspace",
                    bool(calibration.get("action_available")),
                    str(
                        calibration.get("reason")
                        or "Open the existing calibration workspace"
                    ),
                ),
                _command(
                    "plan.terminate_sequence",
                    terminate_available,
                    "Active pressure sequence"
                    if terminate_available
                    else "No active pressure sequence",
                ),
                _command(
                    "run.end_live_session",
                    True,
                    "Stop Live resources and keep the seven-route shell for Offline",
                ),
                _command(
                    "run.dismiss_ep_runtime_notice",
                    bool((data.get("ep_runtime_notice") or {}).get("visible")),
                    "Dismiss the reservoir reminder"
                    if bool((data.get("ep_runtime_notice") or {}).get("visible"))
                    else "Reservoir reminder is not showing",
                ),
                _command(
                    "run.start_manual_capture",
                    manual_capture_available,
                    "Manual capture-ready state"
                    if manual_capture_available
                    else "Manual capture is not ready",
                ),
                _command("run.select_generation_label", can_select, generation.get("selection_status_message", "")),
                _command("run.confirm_generation_label", can_confirm, generation.get("selection_status_message", "")),
                _command("run.cancel_generation_switch", can_cancel, generation.get("selection_status_message", "")),
                _command(
                    "run.request_early_completion",
                    bool(early.get("eligible")),
                    "Current point permits guarded early completion",
                    guard_state="armed" if early.get("cover_armed") else "closed",
                ),
                _command(
                    "run.submit_completion_tag",
                    bool(
                        early.get("awaiting_tag")
                        and not early.get("tag_submitted")
                        and not early.get("recovery")
                    ),
                    "Retained data are waiting for an explicit operator tag"
                    if early.get("awaiting_tag")
                    else "No retained-data completion is waiting for a tag",
                ),
                _command(
                    "run.retry_completion_persistence",
                    bool(early.get("recovery") and early.get("retry_safe")),
                    "The parent transaction proves that persistence retry is safe"
                    if early.get("retry_safe")
                    else "Persistence retry is not proven safe",
                ),
                _command(
                    "run.request_timed_observation",
                    bool(timed.get("eligible")),
                    "Current state permits guarded six-minute observation",
                    guard_state="armed" if timed.get("cover_armed") else "closed",
                ),
                _command(
                    "run.emergency_stop",
                    emergency_available,
                    "Current state permits guarded emergency stop",
                    guard_state="armed" if emergency_armed else "closed",
                ),
                _command("run.submit_emergency_stop_reason", bool(emergency_reason.get("pending")),
                         "Record the reason after the zero-pressure command"),
                _command("run.cancel_operator_covers", True,
                         "Close operator confirmation covers without changing pressure"),
            ],
        }


__all__ = [
    "ProductionLiveRunSnapshotBuilder",
    "apply_prepare_receipt_to_live_run_request",
    "build_prepare_request_for_live_run",
    "build_production_prepare_session",
]
