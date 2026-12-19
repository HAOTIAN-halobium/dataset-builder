# -*- coding: utf-8 -*-

from __future__ import annotations

from config.application_paths import ACQUISITION_ROOT

from pathlib import Path
from typing import Any, Dict, Optional

from .auto_module_interface import AutoModuleInterface
from .sequences.pressure_sequence import REGIME_NO_DROP_SUSPECTED_BACKFLOW, normalize_bad_point_record
from .sequences.pressure_sequence_controller import PressureSequenceController
from .sequences.pressure_sequence_editor_service import (
    PressureSequenceEditorPorts,
    PressureSequenceEditorService,
)
from .sequences.platform_startup_profile import PlatformStartupProfile
from .sequences.startup_basis_preferences import StartupBasisPreferenceStore


class PressureSequenceAutoModule(AutoModuleInterface):
    """
    sequence pressure-sequence AUTO prototype.

    Provides entry, audit, bad-point marking, and interruption interfaces; the first version does
    not implement unattended closed-loop operation.
    """

    module_id = "pressure_sequence"

    def __init__(self, output_dir: Optional[str] = None):
        self.output_dir = Path(output_dir) if output_dir else None
        self.template_path: Optional[Path] = None
        self.controller: Optional[PressureSequenceController] = None
        self.entered = False
        self.basis_preferences: Optional[StartupBasisPreferenceStore] = None
        self.pressure_trace_reference = "pressure_trace_v2.csv"

    def configure_output_dir(
        self,
        output_dir: str,
        template_path: Optional[str] = None,
        *,
        start_new_run: bool = False,
        resume_run_id: Optional[str] = None,
        pressure_trace_reference: Optional[str] = None,
    ) -> None:
        self.output_dir = Path(output_dir)
        self.basis_preferences = StartupBasisPreferenceStore(self.output_dir)
        self.template_path = Path(template_path) if template_path else None
        if pressure_trace_reference is not None:
            self.pressure_trace_reference = str(pressure_trace_reference)
        if self.controller is None:
            self.controller = PressureSequenceController.create_for_output_dir(
                self.output_dir,
                template_path=self.template_path,
                start_new_run=bool(start_new_run),
                resume_run_id=resume_run_id,
            )
        self.controller.set_pressure_trace_reference(self.pressure_trace_reference)

    def list_saved_runs(self):
        if self.output_dir is None:
            return []
        return PressureSequenceController.saved_runs(self.output_dir)

    def new_run(self) -> Dict[str, Any]:
        """Start an explicit empty run without reusing the prior run's queue."""

        if self.output_dir is None:
            self.output_dir = ACQUISITION_ROOT
        if self.entered or (self.controller is not None and self.controller.active):
            raise ValueError("cannot replace the pressure-sequence run while AUTO is active")
        self.controller = PressureSequenceController.create_for_output_dir(
            self.output_dir,
            start_new_run=True,
        )
        self.controller.set_pressure_trace_reference(self.pressure_trace_reference)
        return self.get_sequence_summary()

    def resume_run(self, run_id: str) -> Dict[str, Any]:
        """Resume only the run explicitly selected by the operator."""

        if self.output_dir is None:
            self.output_dir = ACQUISITION_ROOT
        if self.entered or (self.controller is not None and self.controller.active):
            raise ValueError("cannot replace the pressure-sequence run while AUTO is active")
        self.controller = PressureSequenceController.create_for_output_dir(
            self.output_dir,
            resume_run_id=str(run_id),
        )
        self.controller.set_pressure_trace_reference(self.pressure_trace_reference)
        return self.get_sequence_summary()

    def quarantine_corrupt_plan(self, path: str):
        return PressureSequenceController.quarantine_plan(path)

    def is_available(self) -> bool:
        return True

    def get_unavailable_reason(self) -> str:
        if self.controller is not None:
            return str(getattr(self.controller, "last_preview_block_reason", "") or "")
        return ""

    def get_mode_label(self) -> str:
        return "PRESSURE_SEQUENCE"

    def enter(self, context: Optional[Dict[str, Any]] = None) -> bool:
        self._ensure_controller()
        assert self.controller is not None
        prepared = self.controller.prepare_preview(context=context or {})
        self.entered = bool(prepared)
        return bool(prepared)

    def exit(self) -> None:
        self.entered = False

    def confirm_sequence_start(self, context: Optional[Dict[str, Any]] = None) -> bool:
        """Activate the first row only after the operator confirms preview."""
        self._ensure_controller()
        assert self.controller is not None
        if not self.entered:
            return False
        return bool(self.controller.start(context=context or {}))

    def create_editor_service(
        self,
        *,
        pressure_pair_validator=None,
        safety_limits_getter=None,
        current_pressure_getter=None,
        platform_startup_profile_path=None,
    ) -> PressureSequenceEditorService:
        """Build an editor through narrow callbacks; no runtime object leaks out."""
        self._ensure_controller()
        profile_path = (
            Path(platform_startup_profile_path)
            if platform_startup_profile_path is not None
            else None
        )

        def get_platform_startup_profile():
            if profile_path is None or not profile_path.is_file():
                return {}
            payload = PlatformStartupProfile.load_json(profile_path).to_dict()
            payload["source_profile_path"] = str(profile_path)
            return payload

        ports = PressureSequenceEditorPorts(
            plan_getter=lambda: self._editor_controller().plan,
            append_custom_step=lambda oil, water, note, **options: self._editor_controller().append_custom_step(
                oil,
                water,
                note=note,
                refresh_transition=False,
                **options,
            ),
            commit_edit=lambda event, step_id, payload: self._editor_controller().commit_editor_mutation(
                event,
                step_id,
                payload,
            ),
            load_template=lambda path: self._editor_controller().load_template_plan(path),
            template_load_block_reason=lambda: self._editor_controller().template_load_block_reason(),
            export_template=lambda path, name: self._editor_controller().export_template(
                path,
                template_name=name,
            ),
            flush=lambda: self._editor_controller().flush_derived_metadata(),
            new_run=self.new_run,
            resume_run=self.resume_run,
            list_saved_runs=self.list_saved_runs,
            quarantine_corrupt_plan=self.quarantine_corrupt_plan,
            append_startup_step=lambda oil, water, note, **options: self._editor_controller().append_startup_step(
                oil,
                water,
                note=note,
                refresh_transition=False,
                **options,
            ),
            configure_step_execution=lambda step_id, policy, duration, confirm: self._editor_controller().configure_pending_step_execution(
                step_id,
                completion_policy=policy,
                condition_duration_sec=duration,
                requires_operator_confirmation=confirm,
            ),
            set_auto_advance_enabled=lambda enabled: self._editor_controller().set_auto_advance_enabled(
                enabled
            ),
            append_closed_hysteresis_group=lambda config, note: self._editor_controller().append_closed_hysteresis_group(
                config,
                note=note,
            ),
            remove_pending_locked_group=lambda group_id: self._editor_controller().remove_pending_locked_group(
                group_id
            ),
            select_builder_mode=lambda mode: self._editor_controller().select_builder_mode(mode),
            confirm_startup_basis=lambda oil, water, note, override: self._editor_controller().confirm_startup_basis(
                oil,
                water,
                note=note,
                override_out_of_tolerance=override,
            ),
            confirm_channel_basis=lambda values, note, override: self._editor_controller().confirm_channel_basis(
                values, note=note, override_out_of_tolerance=override),
            remembered_basis_getter=lambda: self._basis_store().read(),
            remembered_basis_saver=lambda oil, water: self._basis_store().write(oil, water),
            current_pressure_getter=current_pressure_getter,
            validate_pressure_pair=pressure_pair_validator,
            safety_limits_getter=safety_limits_getter,
            platform_startup_profile_getter=get_platform_startup_profile,
            apply_platform_startup_profile=lambda payload, sources: self._editor_controller().apply_platform_startup_profile(
                payload,
                effective_value_sources=sources,
            ),
            confirm_manual_priming=lambda note, source: self._editor_controller().confirm_manual_priming(
                note=note,
                confirmation_source=source,
            ),
        )
        return PressureSequenceEditorService(ports)

    def _editor_controller(self) -> PressureSequenceController:
        self._ensure_controller()
        assert self.controller is not None
        return self.controller

    def update(self, runtime_snapshot: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        return None

    def get_sequence_summary(self) -> Dict[str, Any]:
        if self.controller is None:
            return {"available": True, "entered": False, "active": False, "queued_steps": 0}
        summary = self.controller.summary()
        summary["available"] = True
        summary["entered"] = bool(self.entered)
        summary["run_id"] = self.controller.run_id
        return summary

    def get_sequence_preview(self, limit: int = 12) -> Dict[str, Any]:
        return self._editor_controller().sequence_preview(limit=limit)

    def append_custom_step(self, oil_mbar: float, water_mbar: float, note: str = ""):
        """Append an operator-entered custom pressure pair to the run plan."""
        return self._editor_controller().append_custom_step(
            oil_mbar,
            water_mbar,
            note=note,
        )

    def set_basis(self, oil_mbar: float, water_mbar: float, note: str = "") -> None:
        """Set the basis pressure used by startup/step plan builders."""
        self._editor_controller().set_basis(oil_mbar, water_mbar, note=note)

    def append_startup_steps(self, targets, basis=None, note: str = ""):
        """Append startup-mode planned pressure points; this does not run them."""
        return self._editor_controller().append_startup_steps(targets, basis=basis, note=note)

    def append_step_group(self, start, delta, count: int, basis=None, exclude_indices=None, note: str = ""):
        """Append one locked step-mode pressure group; this does not run it."""
        return self._editor_controller().append_step_group(
            start,
            delta,
            count,
            basis=basis,
            exclude_indices=exclude_indices,
            note=note,
        )

    def append_closed_hysteresis_group(self, config, note: str = ""):
        """Append one manual group definition without applying pressure."""
        return self._editor_controller().append_closed_hysteresis_group(dict(config or {}), note=note)

    def exclude_step(self, step_id: str, note: str = ""):
        return self._editor_controller().exclude_step(step_id, note=note)

    def export_template(self, path: str, template_name: str = ""):
        return self._editor_controller().export_template(path, template_name=template_name)

    def load_template_plan(self, path: str):
        return self._editor_controller().load_template_plan(path)

    def confirm_current_step(
        self,
        note: str = "",
        confirmation_source: str = "operator",
    ):
        return self._editor_controller().confirm_current_step(
            note=note,
            confirmation_source=confirmation_source,
        )

    def mark_current_pressure_applied(self, note: str = ""):
        return self._editor_controller().mark_current_pressure_applied(note=note)

    def mark_current_done(self):
        if self.controller is None:
            return None
        return self.controller.mark_current_done()

    def record_current_step_evidence(self, event: str, payload) -> None:
        self._editor_controller().record_current_step_evidence(
            str(event),
            dict(payload or {}),
        )

    def invalidate_manual_priming(self) -> None:
        self._editor_controller().invalidate_manual_priming()

    def confirm_manual_priming(
        self,
        note: str = "",
        confirmation_source: str = "operator",
    ):
        return self._editor_controller().confirm_manual_priming(
            note=note,
            confirmation_source=confirmation_source,
        )

    def record_boundary_observation(self, observation, step_id=None):
        return self._editor_controller().record_boundary_observation(
            dict(observation or {}),
            step_id=step_id,
        )

    def mark_operator_finalized(self, record):
        return self._editor_controller().mark_operator_finalized(dict(record or {}))

    def prepare_operator_finalize(self, record):
        return self._editor_controller().prepare_operator_finalize(dict(record or {}))

    def mark_operator_finalize_dataset_committed(self, record):
        return self._editor_controller().mark_operator_finalize_dataset_committed(dict(record or {}))

    def enter_startup_basis_hold(self, record):
        return self._editor_controller().enter_startup_basis_hold(dict(record or {}))

    def resume_startup_basis_hold(self):
        result = self._editor_controller().resume_startup_basis_hold()
        self.entered = True
        return result

    def confirm_startup_basis_hold(self, note: str = ""):
        return self._editor_controller().confirm_startup_basis_hold(note=note)

    def complete(self, note: str = "") -> None:
        self._editor_controller().complete(note=note)
        self.entered = False

    def mark_bad_point(self, note: str = "") -> None:
        if self.controller is None:
            return
        self.controller.mark_current_bad(
            note=note,
            regime_code=REGIME_NO_DROP_SUSPECTED_BACKFLOW,
        )

    def mark_bad_point_record(self, record) -> None:
        """Record the structured bad-point reason payload."""
        if self.controller is None:
            return
        bad_record = normalize_bad_point_record(record)
        self.controller.mark_current_bad(record=bad_record)

    def mark_interrupted(self, note: str = "") -> None:
        if self.controller is None:
            return
        self.controller.mark_interrupted(note=note)

    def mark_emergency_stop(self, note: str = "") -> None:
        if self.controller is None:
            return
        self.controller.mark_emergency_stop(note=note)

    def terminate(self, note: str = "") -> None:
        if self.controller is None:
            self.entered = False
            return
        self.controller.terminate(note=note)
        self.entered = False

    def _ensure_controller(self) -> None:
        if self.controller is not None:
            return
        if self.output_dir is None:
            self.output_dir = ACQUISITION_ROOT
        self.controller = PressureSequenceController.create_for_output_dir(
            self.output_dir,
            template_path=self.template_path,
        )

    def _basis_store(self) -> StartupBasisPreferenceStore:
        if self.output_dir is None:
            self.output_dir = ACQUISITION_ROOT
        if self.basis_preferences is None:
            self.basis_preferences = StartupBasisPreferenceStore(self.output_dir)
        return self.basis_preferences
